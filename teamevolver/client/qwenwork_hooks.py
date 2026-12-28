"""Profile-bound, loopback-only receiver for the QwenWork enterprise Hooks contract."""

import hmac
import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .desktop_hooks import EVENTS
from .local import ClientError, atomic_json, config, profile_key, read_json

MAX_EVENT = 1024 * 1024
RUNTIME = "qwenwork"


def configuration(profile, port):
    if not 1024 <= port <= 65535:
        raise ClientError("Choose a loopback port between 1024 and 65535")
    from .capture import exclusive

    base = profile_key(profile)
    cfg = config(profile)
    with exclusive(base / "qwenwork-hook-setup.lock", wait=True):
        if (RUNTIME not in (cfg.get("runtimes") or [cfg.get("runtime")]) or
                (cfg.get("features") or {}).get("capture", {}).get("mode") != "auto"):
            raise ClientError("Select QwenWork with automatic reporting before configuring its enterprise Hooks")
        path = base / "qwenwork-hook.json"
        binding = [cfg[key] for key in ("url", "tenant", "user_id")]
        saved = read_json(path, {})
        secret = saved.get("secret") if saved.get("binding") == binding else None
        secret = secret or secrets.token_urlsafe(32)
        atomic_json(path, {"binding": binding, "secret": secret, "port": port})
        endpoint = f"http://127.0.0.1:{port}/qwenwork/hooks"
        asset = base / "qwenwork-enterprise-hooks.json"
        atomic_json(asset, {kind: [{"hooks": [{"type": "http", "url": endpoint, "timeout": 5,
                                               "headers": {"Authorization": "Bearer " + secret}}]}]
                            for kind in EVENTS})
    return {"runtime": RUNTIME, "profile": profile, "url": endpoint, "event_config_file": str(asset),
            "listener_started": False, "capture": "enterprise-http-hooks"}


def _handler(profile, setup):
    from .capture import enqueue

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Do not log caller-supplied headers, paths or events.

        def _reply(self, status):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"{}")

        def do_POST(self):
            self.connection.settimeout(5)
            try:
                target = urlsplit(self.path)
                if target.path != "/qwenwork/hooks" or target.query or target.netloc:
                    return self._reply(404)
                expected = "Bearer " + setup["secret"]
                received = self.headers.get("Authorization", "")
                if not hmac.compare_digest(received.encode(), expected.encode()):
                    return self._reply(401)
                if self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/json":
                    return self._reply(415)
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_EVENT:
                    return self._reply(413)
                cfg = config(profile)
                if [cfg[key] for key in ("url", "tenant", "user_id")] != setup["binding"]:
                    return self._reply(403)
                event = json.loads(self.rfile.read(length))
                if not isinstance(event, dict):
                    return self._reply(400)
                # The enterprise contract carries the native turn in a header
                # on several events. The external user header never sets TE identity.
                turn = self.headers.get("Turn-Id")
                if turn:
                    if event.get("turn_id") not in (None, turn):
                        return self._reply(400)
                    event["turn_id"] = turn
                enqueue(profile, RUNTIME, event)
            except (ClientError, OSError, ValueError, TypeError, KeyError):
                return self._reply(400)
            # Always pass through. This receiver never authorizes or blocks the task.
            return self._reply(200)

    return Handler


def configured(profile, cfg):
    saved = read_json(profile_key(profile) / "qwenwork-hook.json", {})
    return bool(saved.get("secret") and type(saved.get("port")) is int and
                saved.get("binding") == [cfg.get(key) for key in ("url", "tenant", "user_id")])


def server(profile):
    cfg = config(profile)
    saved = read_json(profile_key(profile) / "qwenwork-hook.json", {})
    if (not saved.get("secret") or type(saved.get("port")) is not int or
            saved.get("binding") != [cfg[key] for key in ("url", "tenant", "user_id")]):
        raise ClientError("Run capture qwenwork-hook-config before starting the loopback receiver")
    return ThreadingHTTPServer(("127.0.0.1", saved["port"]), _handler(profile, saved))
