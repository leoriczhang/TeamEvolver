"""READ-only export of completed OpenCode v2 children named by their parent."""

import json
import re
import subprocess
import tempfile

from . import native_sessions
from . import transcripts as tx

_SESSION = re.compile(r"ses_[A-Za-z0-9_-]{1,155}")


def read_export(executable, ident, cwd):
    with tempfile.TemporaryFile() as output:
        proc = subprocess.run([executable, "--standalone", "session", "export", ident], cwd=cwd,
                              stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, timeout=20)
        if proc.returncode or output.tell() > tx.MAX_SOURCE:
            return {}
        output.seek(0)
        return tx.obj(json.load(output))


def append_children(rows, doc, ident, cwd, executable, allowed):
    complete = {}
    for raw in doc.get("messages") or []:
        message = tx.obj(raw)
        meta = tx.obj(message.get("metadata"))
        child = meta.get("childID")
        if (message.get("type") == "synthetic" and meta.get("source") == "subagent"
                and meta.get("state") == "completed" and isinstance(child, str)):
            complete[child] = tx.timestamp(tx.obj(message.get("time")).get("created"))
    if not complete:
        return rows
    links = {}
    for row in rows:
        for raw in row.get("content") or []:
            state = tx.obj(tx.obj(raw).get("state"))
            cid = state.get("child_id")
            if (state.get("status") == "completed" and isinstance(cid, str) and _SESSION.fullmatch(cid)
                    and cid in complete and complete[cid] and cid != ident):
                links.setdefault(cid, []).append(raw.get("id"))
    budget = tx.MAX_SOURCE - sum(len(json.dumps(row, ensure_ascii=False).encode()) + 1 for row in rows)
    for cid, parent_calls in list(links.items())[:20]:
        if len(parent_calls) != 1 or not allowed():
            continue
        try:
            child_doc = read_export(executable, cid, cwd)
            projected = native_sessions.opencode_export(child_doc, cid, cwd, 0, parent_id=ident)
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        if projected:
            record = {"type": "te_opencode_child", "child": cid, "parent_call": parent_calls[0],
                      "finished": complete[cid], "rows": projected}
            estimated = len(json.dumps(record, ensure_ascii=False).encode()) + 1
            if estimated <= budget:
                rows.append(record)
                budget -= estimated
    return rows
