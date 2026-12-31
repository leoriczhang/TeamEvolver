"""Verify and install released bundles; keep local conflicts unless explicitly replaced."""

import base64
import hashlib
import os
import re
import shutil
import stat
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

from . import skill_history
from .local import ClientError, atomic_json, fingerprint, home, profile_key, read_json
from .transcripts import obj

NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
_HEADER = re.compile(rb"\A---[ \t]*\r?\n(?P<header>.*?)^---[ \t]*(?:\r?\n|\Z)", re.DOTALL | re.MULTILINE)
_NAME_FIELD = re.compile(rb"""^(?:name|'name'|"name")[ \t]*:[^\r\n]*(\r?\n)(?:[ \t]+[^\r\n]*\r?\n)*""",
                         re.MULTILINE)


def default_skill_dir(runtime):
    if runtime == "antigravity":
        from .antigravity import customization_dir

        return customization_dir() / "skills"
    if runtime == "codex":
        return Path.home() / ".agents" / "skills"
    if runtime == "claude-code":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "skills"
    if runtime == "deepseek-harness":
        return Path(os.environ.get("DSH_AGENTS_HOME") or Path.home() / ".agents").expanduser() / "skills"
    if runtime == "workbuddy":
        return Path.home() / ".codebuddy" / "skills"
    if runtime == "doubao-work":
        from . import doubao_work

        root = doubao_work.default_skill_dir()
        if root is not None:
            return root
    if runtime in {"opencode", "cursor", "qoder", "hermes-agent", "pi-agent", "zcode", "kimi-code"}:
        from . import native_hooks

        return {"opencode": native_hooks.opencode_home, "cursor": native_hooks.cursor_home,
                "qoder": native_hooks.qoder_home, "hermes-agent": native_hooks.hermes_home,
                "pi-agent": native_hooks.pi_home, "zcode": native_hooks.zcode_home,
                "kimi-code": native_hooks.kimi_home}[runtime]() / "skills"
    if runtime == "trae":
        override = os.environ.get("TRAE_SKILLS_DIR")
        if override:
            return Path(override).expanduser()
        for candidate in (Path.home() / ".trae-cn" / "skills", Path.home() / ".trae" / "skills"):
            if candidate.exists():
                return candidate
        return Path.home() / ".trae-cn" / "skills"
    raise ClientError("For this runtime, pass its configured Skills directory with --dest")


def hash_tree(files):
    digest = hashlib.sha256()
    for path, value in sorted(files.items()):
        digest.update(f"{path}\0{hashlib.sha256(value).hexdigest()}\0{len(value)}\n".encode())
    return digest.hexdigest()


def safe_path(path):
    if (not isinstance(path, str) or not path or "\\" in path or ":" in path or any(ord(c) < 32 for c in path)
            or any(s in {"", ".", "..", ".git"} for s in path.split("/"))
            or PurePosixPath(path).is_absolute()):
        raise ClientError("Invalid file path in a Skill bundle")
    return path


def unpack(bundle):
    files, seen = {}, set()
    try:
        for record in bundle["files"]:
            path = safe_path(record["path"])
            folded = path.casefold()
            if folded in seen:
                raise ClientError("Duplicate file path in Skill bundle")
            seen.add(folded)
            files[path] = base64.b64decode(record["content_b64"], validate=True)
        if not files.get("SKILL.md") or not isinstance(bundle["skill_id"], str) or not bundle["skill_id"]:
            raise ClientError("Skill bundle lacks SKILL.md or identity")
        if type(bundle["version"]) is not int or bundle["version"] <= 0:
            raise ClientError("Skill bundle has no released version")
        if hash_tree(files) != bundle.get("tree_sha256"):
            raise ClientError("Skill bundle tree hash mismatch")
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, ClientError):
            raise
        raise ClientError("Invalid Skill bundle") from exc
    return files


def index_path(profile):
    return profile_key(profile) / "skills.json"


def _local_digest(receipt):
    return receipt.get("local_tree_sha256") or receipt.get("tree_sha256")


def installed_skills(profile, runtime=None):
    """List verified installed team Skills (excluding the te-connect entrypoint)."""
    root = skill_dest(profile, runtime) if runtime else None
    if runtime and root is None:
        return []
    root = root.resolve() if root is not None else None
    index = read_json(index_path(profile), {})
    rows = []
    for path, item in index.items() if isinstance(index, dict) else ():
        if not isinstance(item, dict) or item.get("name") == "te-connect":
            continue
        target = Path(path)
        if root is not None and target.parent != root:
            continue
        if not target.is_dir() or target.is_symlink() or not (target / "SKILL.md").is_file():
            continue
        try:
            if _local_digest(item) and local_hash(target) != _local_digest(item):
                continue
        except (ClientError, OSError):
            continue
        rows.append({
            "name": str(item.get("name") or target.name),
            "version": item.get("version"),
            "skill_id": str(item.get("skill_id") or ""),
            "path": str(target),
            **({"local_name": target.name} if target.name != item.get("name", target.name) else {}),
        })
    return sorted(rows, key=lambda row: (row["name"], row["path"]))


def install(profile, skill_root, bundles, *, names=None, preview=False, entrypoint=False, retired=(),
            continue_on_conflict=False, replace_local=False):
    from .capture import exclusive

    base = profile_key(profile)
    with ExitStack() as locks:
        adopt_identical = not entrypoint
        if adopt_identical and not preview:
            locks.enter_context(exclusive(base / "capture.lock", wait=True))
            pending = any((base / "capture-pending" / (p.name.split(".", 1)[0] + ".json")).is_file()
                          for p in (base / "capture-inbox").glob("*.json"))
            if replace_local and pending:
                raise ClientError("有会话正在等待上报确认，请稍后再替换本机 Skill。")
            adopt_identical = not pending
        locks.enter_context(exclusive(home() / "skill-destinations.lock", wait=True))
        locks.enter_context(exclusive(base / "skills.lock"))
        root = skill_root.expanduser().resolve()
        owners = {} if entrypoint else _other_owners(profile, root)
        results = _install(profile, root, bundles, names=names, preview=preview, entrypoint=entrypoint,
                           owners=owners, continue_on_conflict=continue_on_conflict, replace_local=replace_local,
                           adopt_identical=adopt_identical)
        if retired and not names and not entrypoint:
            results.extend(_retire(profile, root, bundles, retired, preview, owners))
        return results


def _other_owners(profile, root):
    """Read installation receipts while holding the shared Skill write lock."""
    owners = {}
    for path in sorted((home() / "profiles").glob("*/skills.json")):
        name = path.parent.name
        if name == profile:
            continue
        for target, _ in _receipts_in_root(read_json(path, {}), root):
            if target.name != "te-connect":
                owners.setdefault(target.name, name)
    return owners


def _receipts_in_root(index, root):
    for path, receipt in index.items() if isinstance(index, dict) else ():
        target = Path(path)
        if not isinstance(receipt, dict) or not NAME.fullmatch(target.name):
            continue
        try:
            parent = target.parent.resolve()
            if parent == root or parent.samefile(root):
                yield target, receipt
        except OSError:
            continue


def alias_messages(results):
    return [f"同名 Skill「{row['name']}」已独立同步，在 Agent 中使用「{row['local_name']}」。"
            for row in results if row.get("local_name")
            and row.get("state") in ("installed", "unchanged", "adopted", "replaced_local")]


def _alias_target(root, name, profile, reserved):
    safe_profile = re.sub(r"[^a-z0-9]+", "-", profile.lower()).strip("-")[:24].rstrip("-") or "connection"
    stem = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
    digest = fingerprint(profile, name)[:8]
    for index in range(256):
        suffix = f"-{safe_profile}" + (f"-{digest}-{index}" if index else "")
        base = stem[:64 - len(suffix)].rstrip("-") + suffix
        candidate = root / base
        if base not in reserved and not (candidate.exists() or candidate.is_symlink()):
            return candidate
    raise ClientError(f"No unused local name for Skill: {name}")


def _with_local_name(files, local_name):
    raw = files["SKILL.md"]
    header = _HEADER.match(raw)
    if header is None:
        raise ClientError("Cannot install a same-named Skill without valid SKILL.md frontmatter")
    new_header, count = _NAME_FIELD.subn(lambda m: b"name: " + local_name.encode("ascii") + m[1], header["header"])
    if count != 1:
        raise ClientError("Cannot assign a local name: SKILL.md requires exactly one name field")
    start, end = header.span("header")
    return {**files, "SKILL.md": raw[:start] + new_header + raw[end:]}


def _retire(profile, root, bundles, retired, preview, owners):
    """Remove only an older, unchanged, receipt-owned installation on explicit retirement."""
    live = {b["name"] for b in bundles}
    index = read_json(index_path(profile), {})
    installed = {record.get("name"): target for target, record in _receipts_in_root(index, root)}
    results = []
    for row in retired:
        row = obj(row)
        name, reason = row.get("name"), row.get("reason")
        if (not isinstance(name, str) or not NAME.fullmatch(name) or name == "te-connect" or name in live
                or reason not in ("merged", "deleted") or (reason == "merged" and not row.get("target"))
                or not isinstance(row.get("skill_id"), str) or not row["skill_id"]):
            continue
        target = installed.get(name)
        if target is None or target.name in owners:
            continue
        old = index.get(str(target))
        if (not old or old.get("name") != name or old.get("skill_id") != row["skill_id"]
                or not _local_digest(old) or type(old.get("version")) is not int
                or type(row.get("version")) is not int or not 0 < old["version"] < row["version"]):
            continue
        try:
            changed = target.is_symlink() or (target.exists() and local_hash(target) != _local_digest(old))
        except (OSError, ClientError):
            changed = True
        state = "locally_modified" if changed else "would_retire" if preview else "retired"
        if not changed and not preview:
            if target.exists():
                # Unlink the public name first; only delete the tree we have rechecked.
                work = Path(tempfile.mkdtemp(prefix=".te-retire-", dir=root))
                moved = work / target.name
                try:
                    target.rename(moved)  # same filesystem as the installed directory
                    try:
                        prior = local_files(moved)
                        if hash_tree(prior) != _local_digest(old):
                            raise ClientError(f"Skill changed during retirement: {name}")
                        skill_history.close_install(profile, target, old, prior.get("SKILL.md"), time.time())
                    except BaseException:
                        if target.exists() or target.is_symlink():
                            raise ClientError(f"Skill recreated during retirement; preserved original at {moved}")
                        moved.rename(target)
                        raise
                    shutil.rmtree(moved)
                finally:
                    if not moved.exists() and not moved.is_symlink():
                        work.rmdir()
            index.pop(str(target))
            atomic_json(index_path(profile), index)
        results.append({"name": name, "state": state, "version": row["version"], "reason": reason,
                        **({"local_name": target.name} if target.name != name else {}),
                        **({"target": row["target"]} if reason == "merged" else {})})
    return results


def _looks_like_entrypoint(target):
    try:
        header = (target / "SKILL.md").read_text(encoding="utf-8")[:2000]
    except (OSError, UnicodeError):
        return False
    return "name: te-connect" in header


def _install(profile, root, bundles, *, names, preview, entrypoint, owners, continue_on_conflict, replace_local,
             adopt_identical):
    index = read_json(index_path(profile), {})
    selected = set(names or [])
    offered = {}
    for bundle in bundles:
        name = obj(bundle).get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in offered:
            raise ClientError("Invalid or duplicate name in released Skill library")
        offered[name] = bundle
    if selected - offered.keys():
        raise ClientError("Requested Skill is not in the published library")
    own = {item.get("name"): target for target, item in _receipts_in_root(index, root)}
    own_targets = {target.name for target in own.values()}
    reserved = set(offered) | set(owners) | own_targets
    plan, results = [], []
    for name, bundle in sorted(offered.items()):
        if name == "te-connect" and not entrypoint:
            if name in selected:
                raise ClientError("te-connect is reserved for the TE client entrypoint")
            continue
        if selected and name not in selected:
            continue
        target = own.get(name)
        if target is None:
            target = root / name
            if name in owners or name in own_targets:
                target = _alias_target(root, name, profile, reserved)
                reserved.add(target.name)
        # Validate the published bytes even when local policy will retain a conflicting file.
        files = unpack(bundle)
        if target.name != name:
            files = _with_local_name(files, target.name)
        old = index.get(str(target))
        same = False
        allow_unmanaged = False
        replace_digest = None
        adopt_digest = None
        conflict = "" if entrypoint else _installed_conflict(target, old, owners)
        if (adopt_identical or replace_local) and conflict in {"unmanaged", "locally_changed"}:
            try:
                local_tree = local_hash(target)
                if adopt_identical and local_tree == hash_tree(files):
                    adopt_digest = local_tree
                elif replace_local:
                    replace_digest = local_tree
            except (OSError, ClientError):
                pass  # Never adopt or replace a tree we cannot safely read.
        if conflict and not (adopt_digest or replace_digest):
            if not continue_on_conflict:
                raise ClientError(f"Refusing to replace {conflict.replace('_', ' ')} Skill: {target.name}")
            results.append({"name": name, "skill_id": bundle["skill_id"], "version": bundle["version"],
                            "tree_sha256": bundle["tree_sha256"], "state": conflict})
            continue
        if target.is_symlink():  # The entrypoint needs a separate, tighter path check.
            raise ClientError(f"Refusing to replace symlink Skill: {name}")
        if target.exists():
            if entrypoint and name == "te-connect":
                if not target.is_dir() or not _looks_like_entrypoint(target):
                    raise ClientError(f"Refusing to overwrite unmanaged Skill: {name}")
                seen = local_hash(target)
                if not old or seen != _local_digest(old):
                    allow_unmanaged = True
                same = seen == bundle.get("tree_sha256")
            elif not (adopt_digest or replace_digest):
                same = all(old.get(k) == bundle.get(k) for k in ("skill_id", "version", "tree_sha256"))
        plan.append((target, bundle, files, same, allow_unmanaged, replace_digest, adopt_digest))
    for target, bundle, files, same, allow_unmanaged, replace_digest, adopt_digest in plan:
        result = {k: bundle[k] for k in ("name", "skill_id", "version", "tree_sha256")}
        if target.name != result["name"]:
            result["local_name"] = target.name
        if not preview and not same:
            old = index.get(str(target))
            installed_at = None

            def remember(prior):
                nonlocal installed_at
                installed_at = time.time()
                skill_history.close_install(profile, target, old, prior, installed_at)

            if adopt_digest:
                if local_hash(target) != adopt_digest:
                    raise ClientError(f"Skill changed during sync: {target.name}")
            elif replace_digest:
                backup_root = profile_key(profile) / "skill-backups"
                backup_root.mkdir(mode=0o700, exist_ok=True)
                backup = Path(tempfile.mkdtemp(prefix="replace-", dir=backup_root)) / target.name
                _replace(target, files, expected={"tree_sha256": replace_digest}, preserve=backup)
                result["backup"] = str(backup)
            else:
                _replace(target, files, expected=old, allow_unmanaged=allow_unmanaged, remember=remember)
            previous = old.get("file_manifest") if old and old.get("skill_id") == result["skill_id"] else None
            index[str(target)] = {**{k: v for k, v in result.items() if k != "backup"},
                                  "file_manifest": skill_history.file_manifest(result["skill_id"], files, previous),
                                  "installed_at": installed_at or time.time(),
                                  **skill_history.document_hashes(files["SKILL.md"])}
            if "local_name" in result:
                index[str(target)]["local_tree_sha256"] = hash_tree(files)
            atomic_json(index_path(profile), index)
        state = ("would_replace_local" if preview else "replaced_local") if replace_digest else (
            "unchanged" if same else "planned" if preview else "installed")
        if adopt_digest:
            state = "would_adopt" if preview else "adopted"
        results.append({**result, "state": state})
    return sorted(results, key=lambda item: item["name"])


def _installed_conflict(target, receipt, owners):
    if target.name in owners:
        return "owned_by_another_connection"
    if target.is_symlink():
        return "symlink"
    if not target.exists():
        return ""
    if not receipt:
        return "unmanaged"
    try:
        return "locally_changed" if local_hash(target) != _local_digest(receipt) else ""
    except (OSError, ClientError):
        return "locally_changed"


def local_hash(target, *, stamps=None):
    return hash_tree(local_files(target, stamps=stamps))


def file_stamp(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def local_files(target, *, stamps=None):
    if not target.is_dir() or target.is_symlink():
        raise ClientError("Managed Skill directory is missing or is a symlink")

    def fail_read(exc):
        raise exc

    files, size = {}, 0
    if stamps is not None:
        stamps[target] = file_stamp(target.lstat())
    for parent, dirs, children in os.walk(target, onerror=fail_read):
        for name in dirs + children:
            path = Path(parent) / name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise ClientError("Managed Skill contains a symlink")
            if stamps is not None:
                stamps[path] = file_stamp(info)
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ClientError("Managed Skill contains an unsupported file")
            size += info.st_size
            if size > 64 * 1024 * 1024 or len(files) >= 1024:
                raise ClientError("Managed Skill exceeds local limits")
            files[path.relative_to(target).as_posix()] = path.read_bytes()
    return files


def _replace(target, files, expected, *, allow_unmanaged=False, remember=None, preserve=None):
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".te-skill-", dir=target.parent))
    prior = None
    try:
        new, backup = stage / "new", stage / "prior"
        new.mkdir()
        for path, data in files.items():
            output = new / path
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)
        if target.exists() or target.is_symlink():
            if expected and not allow_unmanaged:
                verified = local_files(target)
                if hash_tree(verified) != _local_digest(expected):
                    raise ClientError(f"Skill changed during sync: {target.name}")
                prior = verified.get("SKILL.md")
            if not expected and not (allow_unmanaged and _looks_like_entrypoint(target)):
                raise ClientError(f"Skill changed during sync: {target.name}")
            target.rename(backup)
        elif preserve is not None:
            raise ClientError(f"Skill disappeared during sync: {target.name}")
        try:
            if preserve is not None:
                if hash_tree(local_files(backup)) != _local_digest(expected):
                    raise ClientError(f"Skill changed during sync: {target.name}")
                shutil.copytree(backup, preserve, symlinks=True)
                if local_hash(preserve) != _local_digest(expected):
                    raise ClientError(f"Skill changed while backing it up: {target.name}")
            new.rename(target)
        except (OSError, ClientError):
            if backup.exists() and not target.exists():
                backup.rename(target)
            raise
        if remember is not None and prior is not None:
            try:
                remember(prior)
            except (ClientError, OSError):
                # Keep the previous install and receipt in agreement if writing
                # history fails (e.g. a full disk).
                target.rename(new)
                backup.rename(target)
                raise
    finally:
        shutil.rmtree(stage)


def skill_observer(profile, runtime=None):
    from .skill_evidence import observer

    def observe(turn, name, args, result):
        refs = lookup(turn, name, args, result)
        return {k: v for k, v in refs[0].items() if k != "source"} if refs else None

    lookup = observer(profile, runtime, managed_only=True, legacy=True)
    return observe


def skill_dest(profile, runtime):
    """Resolve the Skills directory a runtime reads (profile override, then default)."""
    try:
        cfg = read_json(profile_key(profile) / "config.json", {})
        settings = obj(obj(cfg.get("features")).get("team_skills"))
        dest = obj(settings.get("dests")).get(runtime)
        if not dest and not settings.get("dests"):
            runtimes = cfg.get("runtimes") or [cfg.get("runtime") or "codex"]
            if runtimes[0] == runtime:
                dest = settings.get("dest")
        if isinstance(dest, str) and dest.strip():
            return Path(dest).expanduser()
    except (OSError, ClientError):
        pass
    try:
        return default_skill_dir(runtime)
    except ClientError:
        return None


def injected_skills(profile, runtime="trae", *, skill_root=None):
    """Compatibility projection for older payloads and the Hermes adapter."""
    from .skill_evidence import catalog

    lookup = catalog(profile, runtime, skill_root=skill_root, verify=False)
    return lambda turn: [ref["name"] for ref in lookup(turn)]


def fetch(api, profile, skill_root=None, *, names=None, preview=False, replace_local=False):
    from .local import config

    cfg = config(profile)
    # A managed install is revalidated every time, including local edits and missing files.
    _, _, payload = api.request("GET", "/sync/skills", query={"user_id": cfg["user_id"]})
    bundles = obj(payload).get("skills")
    if not isinstance(bundles, list):
        raise ClientError("Unexpected Skill catalog response")
    if skill_root is None:
        return [{k: bundle[k] for k in ("name", "skill_id", "version", "tree_sha256", "description")}
                for bundle in bundles]
    retired = payload.get("retired_skills")
    if "retired_skills" not in payload:  # Servers predating ordinary deletion notices.
        legacy = payload.get("retired_by_merge", [])
        if not isinstance(legacy, list):
            raise ClientError("Unexpected legacy Skill retirement list")
        retired = [{**obj(r), "reason": "merged"} for r in legacy]
    if not isinstance(retired, list):
        raise ClientError("Unexpected Skill retirement list")
    return install(profile, skill_root, bundles, names=names, preview=preview, retired=retired,
                   continue_on_conflict=not names, replace_local=replace_local)


def configured_dests(cfg):
    """Return the runtime -> Skill directory map saved by configure/UI."""
    settings = (cfg.get("features") or {}).get("team_skills") or {}
    if settings.get("mode") == "off":
        return {}
    dests = settings.get("dests")
    if isinstance(dests, dict):
        chosen = {str(runtime): str(path) for runtime, path in dests.items() if path}
        if chosen:
            return chosen
    if settings.get("dest"):
        runtimes = cfg.get("runtimes") if isinstance(cfg.get("runtimes"), list) else None
        runtime = (runtimes or [cfg.get("runtime") or "codex"])[0]
        return {runtime: str(settings["dest"])}
    return {}


def sync_configured(profile, api, *, now=None, interval=300):
    """Periodically refresh published team Skills when the profile enables auto sync."""
    from .local import config

    cfg = config(profile)
    settings = (cfg.get("features") or {}).get("team_skills") or {}
    dests = configured_dests(cfg)
    if settings.get("mode") != "auto" or not dests:
        return None
    base = profile_key(profile)
    state_path = base / "skills-sync.json"
    now = time.time() if now is None else now
    state = read_json(state_path, {}) or {}
    if now - float(state.get("last_attempt") or 0) < interval:
        return None
    results = []
    errors = []
    per_dest = {}
    for runtime, dest in dests.items():
        try:
            installed = fetch(api, profile, Path(dest))
            per_dest[runtime] = [{key: item[key] for key in ("name", "version", "state", "local_name") if key in item}
                                 for item in installed]
            results.extend({**item, "runtime": runtime} for item in per_dest[runtime])
        except (ClientError, OSError) as exc:
            errors.append(f"{runtime}: {exc}")
    if errors and not results:
        state = {"last_attempt": now, "error": "; ".join(errors)[:240],
                 "last_success": state.get("last_success")}
        atomic_json(state_path, state)
        return {"error": state["error"]}
    state = {"last_attempt": now, "last_success": now, "result": results, "dests": per_dest}
    if errors:
        state["warnings"] = errors
    atomic_json(state_path, state)
    return state


def entrypoint_files():
    import sys
    from importlib.resources import files as resources

    skill = resources("teamevolver.client").joinpath("skill")
    contents = {"SKILL.md": skill.joinpath("SKILL.md").read_bytes()}
    for ref in skill.joinpath("references").iterdir():
        if ref.name.endswith(".md"):
            contents[f"references/{ref.name}"] = ref.read_bytes()
    # A portable client installs an equally portable Skill; a wheel user already has the te command.
    from .update_state import seed

    archive = seed() if seed().is_file() else Path(sys.argv[0]).resolve()
    if archive.suffix == ".pyz" and archive.is_file():
        contents["scripts/te.pyz"] = archive.read_bytes()
    return contents


def entrypoint_record(contents):
    return {"name": "te-connect", "skill_id": fingerprint("te-connect"), "version": 1,
            "tree_sha256": hash_tree(contents)}


def install_entrypoint(profile, runtime, target):
    contents = entrypoint_files()
    bundle = {**entrypoint_record(contents), "files": [
                  {"path": k, "content_b64": base64.b64encode(v).decode()} for k, v in contents.items()]}
    return install(profile, target or default_skill_dir(runtime), [bundle], entrypoint=True)


def refresh_entrypoint(profile, target, is_release_copy, *, known_hashes):
    """Refresh a filesystem copy only when its full tree is recognized."""
    from .capture import exclusive

    with (exclusive(home() / "skill-destinations.lock", wait=True),
          exclusive(profile_key(profile) / "skills.lock")):
        current = local_files(target)
        before = hash_tree(current)
        contents = entrypoint_files()
        if "LICENSE.txt" in current:
            contents["LICENSE.txt"] = current["LICENSE.txt"]
        record = entrypoint_record(contents)
        if before not in known_hashes and not is_release_copy(current):
            raise ClientError("Skill has local changes or has no verified release match")
        if before != record["tree_sha256"]:
            _replace(target, contents, expected={"tree_sha256": before})
        index = read_json(index_path(profile), {})
        if index.get(str(target), {}).get("tree_sha256") != record["tree_sha256"]:
            index[str(target)] = {**record, "installed_at": time.time()}
            atomic_json(index_path(profile), index)
        return before != record["tree_sha256"]
