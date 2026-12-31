"""Separate installed team Skills from evidence of successful Skill use."""

import json
import re
import shlex
from pathlib import Path

from . import bundles, skill_history
from .file_access import READ_TOOLS, SEARCH_TOOLS, SHELL_TOOLS, SKILL_TOOLS, Access, accesses, file_kind, search_only
from .local import ClientError, read_json
from .read_receipts import loop_reads, nonzero_exit
from .transcripts import NATIVE_SKILL_ACTIVATION, obj, text_blocks

ENTRY = "te-connect"
READERS = {"cat", "sed", "head", "tail", "less", "more", "awk", "grep", "rg", "nl", "bat"}
END_OF_COMMAND = {";", "&&", "||", "|", "&"}
_MD_NAME = re.compile(r"^name\s*:\s*['\"]?([a-z0-9][a-z0-9_.-]{0,127})['\"]?\s*$", re.I | re.M)


def _tool(name):
    return re.split(r"[.:]|__", name)[-1].casefold()


def _args(args):
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return {}
    return obj(args)


def _value(args, keys, default=""):
    value = next((args[key] for key in keys if isinstance(args.get(key), str) and args[key]), default)
    if isinstance(value, str) and value.startswith('"'):
        try:
            decoded = json.loads(value)
            return decoded if isinstance(decoded, str) else value
        except ValueError:
            pass
    return value


def _named(args):
    name = _value(args, ("name", "skill", "skill_name", "skillName", "skill_id", "SkillName")).strip()
    return name if re.fullmatch(r"[\w.:-]{1,160}", name) and name != ENTRY else ""


def _read_paths(tool, args, cwd):
    if tool in READ_TOOLS:
        value = _value(args, ("Path", "file_path", "path", "filePath", "target_file",
                              "AbsolutePath", "absolute_path", "absolutePath", "uri"))
        if value:
            yield cwd, value
    elif tool in SHELL_TOOLS:
        command = _value(args, ("cmd", "command", "CommandLine", "Command"))
        workdir = _value(args, ("workdir", "cwd", "Cwd", "WorkingDirectory", "WorkingDir"), cwd)
        if not command or len(command) > 48_000:
            return
        # Preserve quotes in filenames. Do not turn echo/grep patterns into reads.
        try:
            tokens = shlex.shlex(command, posix=True, punctuation_chars=";&|")
            tokens.whitespace_split = True
            segments, segment = [], []
            for token in tokens:
                if token in END_OF_COMMAND:
                    segments.append(segment)
                    segment = []
                else:
                    segment.append(token)
            segments.append(segment)
        except ValueError:
            return
        if workdir and cwd and not Path(workdir).is_absolute():
            workdir = str(Path(cwd) / workdir)
        for segment in segments:
            if not segment:
                continue
            executable = Path(segment[0]).name
            if executable == "cd" and len(segment) == 2 and "$" not in segment[1]:
                workdir = str(Path(workdir).expanduser() / Path(segment[1]).expanduser())
            elif executable in READERS:
                for value in segment[1:]:
                    if not value.startswith("-") and Path(value).name == "SKILL.md" and not any(
                            char in value for char in "$`*?["):
                        yield workdir, value


def _result_text(result):
    if isinstance(result, dict):
        for key in ("text", "content", "output", "stdout", "data"):
            if key in result and (text := _result_text(result[key])):
                return text
        return ""
    if isinstance(result, list):
        return text_blocks(result) or "\n".join(_result_text(item) for item in result if isinstance(item, str))
    if isinstance(result, str):
        if result.startswith(("{", "[")):
            try:
                if text := _result_text(json.loads(result)):
                    return text
            except ValueError:
                pass
        return result
    return ""


def _read_text(result, *, runtime=None):
    text = _result_text(result).strip()
    if "\nOutput:\n" in text and re.match(r"(?:Chunk ID:|Wall time:|Process exited)", text):
        text = text.split("\nOutput:\n", 1)[1]
    text = re.sub(r"^Command exited with code 0\.\r?\n(?:\r?\n)?(?:Command output:\r?\n)?", "", text)
    if re.match(r"^(?:Showing lines \d+-\d+ of \d+|Read file [^\n]+, lines \d+-\d+)\n", text):
        text = text.partition("\n")[2]
    wrapped = re.fullmatch(r"<path>[^<>\n]+</path>\r?\n<type>file</type>\r?\n<content>\r?\n(.*?)\r?\n</content>",
                           text, re.DOTALL)
    if wrapped:
        text = re.sub(r"\r?\n\r?\n\(End of file - total \d+ lines?\)\s*$", "", wrapped[1])
    if runtime == "doubao-work" and re.match(r"^\d+\t", text):
        text = re.sub(r"\r?\n\r?\n\[End of file\.\]\s*\Z", "", text)
    if runtime == "workbuddy":
        text = re.sub(r'\r?\n<system-reminder data-role="tool-hint">Read lines \d+-\d+ of \d+ '
                      r'\(\d+ bytes\)\.</system-reminder>\s*\Z', "", text)
    # Strip line numbers before trimming, since a final blank numbered line
    # may otherwise lose its tab or space delimiter.
    lines = text.splitlines()
    delimiter = r"\t|: |→" if runtime == "workbuddy" else r"\t|: "
    numbered = re.compile(rf"^[ \t]*\d+(?:{delimiter}|[ \t]*$)")
    if lines and all(numbered.match(line) for line in lines) and re.match(rf"^[ \t]*\d+(?:{delimiter})", lines[0]):
        text = "\n".join(numbered.sub("", line, count=1) for line in lines)
    return text.strip()


def _identity(path):
    name = path.parent.name
    if not name or name == ENTRY:
        return None
    try:
        if path.is_file() and path.stat().st_size <= 256 * 1024:
            with path.open(encoding="utf-8") as stream:
                header = stream.read(8192)
            if header.startswith("---\n") and (match := _MD_NAME.search(header.split("\n---", 1)[0])):
                name = match[1]
    except (OSError, UnicodeError):
        pass
    return name if bundles.NAME.fullmatch(name) and name != ENTRY else None


def _entries(profile):
    return {Path(path): ref for path, ref in obj(read_json(bundles.index_path(profile), {})).items()
            if isinstance(ref, dict) and ref.get("name") and ref.get("name") != ENTRY and ref.get("skill_id")}


class EvidenceBatch:
    """Share tree digests within a report only while every directory and file is unchanged."""

    def __init__(self, profile, *, history=True):
        self.entries = _candidates(profile, history=history)
        self.verified = {}

    def valid(self, target, ref):
        if "removed_at" in ref:
            return True
        try:
            cached = self.verified.get(target)
            if cached:
                digest, stamps = cached
                if all(bundles.file_stamp(path.lstat()) == stamp for path, stamp in stamps.items()):
                    return digest == bundles._local_digest(ref)
                del self.verified[target]
            if target.is_symlink() or not (target / "SKILL.md").is_file():
                return False
            stamps = {}
            digest = bundles.local_hash(target, stamps=stamps)
            self.verified[target] = digest, stamps
            return digest == bundles._local_digest(ref)
        except (OSError, ClientError, TypeError):
            return False


def _in_window(ref, turn, *, actual=False):
    start, end = ref.get("installed_at", 0), ref.get("removed_at")
    through = max(turn.completed, turn.start) if actual else turn.start
    return (type(start) in (int, float) and start <= through
            and (end is None or type(end) in (int, float) and turn.start < end))


def _candidates(profile, *, history=True):
    return (
        *(skill_history.closed_installs(profile) if history else ()),
        *_entries(profile).items(),
    )


def _matches_document(target, ref, text, *, body=False):
    if not text:
        return False
    hashes = ref
    if not hashes.get("document_sha256") and "removed_at" not in ref:
        try:
            hashes = skill_history.document_hashes((target / "SKILL.md").read_bytes())
        except OSError:
            return False
    value = skill_history.digest(text)
    return value == hashes.get("document_sha256") or body and value == hashes.get("body_sha256")


def _ref(ref, *, version=True):
    entry = {"name": ref["name"], "skill_id": ref["skill_id"]}
    if version and ref.get("version"):
        entry["version"] = ref["version"]
    return entry


def _observed_ref(matches, text, *, body=False, allow_unknown=True):
    """Only the witnessed document can disambiguate versions installed during one turn."""
    proved = {(ref["skill_id"], ref.get("version")): ref
              for target, ref in matches if _matches_document(target, ref, text, body=body)}
    if len(proved) == 1:
        return _ref(next(iter(proved.values())))
    if allow_unknown and matches and len({ref["skill_id"] for _, ref in matches}) == 1:
        return _ref(matches[0][1], version=False)
    return None


def catalog(profile, runtime, *, skill_root=None, verify=True, batch=None):
    """Verified managed bundles in the configured runtime directory, not used-Skill evidence."""
    root = Path(skill_root) if skill_root else bundles.skill_dest(profile, runtime)
    root = root.expanduser().resolve() if root else None
    batch = batch or EvidenceBatch(profile, history=verify)
    entries = [(path, ref) for path, ref in batch.entries if path.parent == root]

    def lookup(turn):
        refs = []
        for path, ref in entries:
            if not _in_window(ref, turn):
                continue
            if not verify or batch.valid(path, ref):
                refs.append(_ref(ref))
        uniq = {(r["skill_id"], r.get("version")): r for r in refs}
        return sorted(uniq.values(), key=lambda r: (r["name"], r["skill_id"], r.get("version") or 0))

    return lookup


def observer(profile, runtime=None, *, managed_only=False, legacy=False, batch=None):
    """Resolve file reads and named activations before redaction/omission of the tool body."""
    batch = batch or EvidenceBatch(profile, history=not legacy)
    by_path, by_name = {}, {}
    for target, ref in batch.entries:
        by_path.setdefault(target, []).append(ref)
        key = ref["name"] if legacy else ref.get("local_name") or target.name
        if isinstance(key, str):
            by_name.setdefault(key, []).append((target, ref))
    dest = bundles.skill_dest(profile, runtime) if runtime else None
    root = dest.expanduser().resolve() if dest else None

    def observe(turn, name, args, result):
        tool, args = _tool(name), _args(args)
        named = tool in SKILL_TOOLS or legacy and "skill" in tool
        if not named and tool not in READ_TOOLS and tool not in SHELL_TOOLS:
            return []
        text = _read_text(result, runtime=runtime)
        if named and (skill := _named(args)):
            if not (legacy or text or result is NATIVE_SKILL_ACTIVATION):
                return []
            exact = _activation_path(_value(args, ("path", "Path", "file_path", "skill_path")))
            matches = [(target, ref) for target, ref in by_name.get(skill, ())
                       if (target == exact.parent if exact else root is None or target.parent == root)
                       and _in_window(ref, turn, actual=not legacy) and batch.valid(target, ref)]
            if legacy and matches:
                return [{**_ref(matches[0][1]), "source": "skill-tool"}]
            if entry := _observed_ref(matches, text, body=True, allow_unknown=bool(exact)):
                return [{**entry, "source": "skill-tool"}]
            if not managed_only:
                return [{"name": skill, "source": "skill-tool"}]
            return []
        if not text or not legacy and search_only(tool, args):
            return []
        observations = []
        if not legacy and tool in SHELL_TOOLS:
            if nonzero_exit(_result_text(result)):
                return []
            command = _value(args, ("cmd", "command", "CommandLine", "Command"))
            for value, _, body in loop_reads(command, text):
                # Only inspect managed paths already in our install ledger.
                target = Path(value).parent
                matches = [(target, ref) for ref in by_path.get(target, [])
                           if _in_window(ref, turn, actual=True) and batch.valid(target, ref)]
                if entry := _observed_ref(matches, body):
                    observations.append({**entry, "source": "tool-path"})
        for cwd, value in _read_paths(tool, args, turn.cwd):
            try:
                path = Path(value).expanduser()
                if path.name != "SKILL.md" or (not path.is_absolute() and not cwd):
                    continue
                resolved = (path if path.is_absolute() else Path(cwd) / path).resolve()
                matches = [(resolved.parent, ref) for ref in by_path.get(resolved.parent, [])
                           if _in_window(ref, turn, actual=not legacy) and batch.valid(resolved.parent, ref)]
                entry = _observed_ref(matches, text)
                if entry is None:
                    if managed_only or "skills" not in resolved.parts[:-2] or not (skill := _identity(resolved)):
                        continue
                    entry = {"name": skill}
            except (OSError, UnicodeError, ValueError):
                continue
            if {**entry, "source": "tool-path"} not in observations:
                observations.append({**entry, "source": "tool-path"})
        return observations

    if not legacy:
        observe.file_events = _file_observer(by_path, batch, runtime)
    return observe


def _activation_path(value):
    if isinstance(value, str) and value:
        try:
            path = Path(value).expanduser()
            if path.is_absolute() and path.name == "SKILL.md":
                return path.resolve()
        except (OSError, ValueError):
            pass
    return None


def _file_observer(by_path, batch, runtime):
    """Match result-backed operations only against this profile's managed installs."""
    from .transcripts import clean

    def eligible(target, turn):
        for ref in by_path[target]:
            if not _in_window(ref, turn, actual=True) or not batch.valid(target, ref):
                continue
            manifest = ref.get("file_manifest")
            if manifest is None and "removed_at" not in ref:
                # Upgrade old ledger entries only from a reverified managed tree.
                try:
                    files = bundles.local_files(target)
                except (ClientError, OSError):
                    continue
                if bundles.hash_tree(files) != bundles._local_digest(ref):
                    continue
                manifest = ref["file_manifest"] = skill_history.file_manifest(ref["skill_id"], files)
            yield ref, manifest or {}

    def events(turn, name, args, result, observed):
        tool = _tool(name)
        if tool not in READ_TOOLS | SHELL_TOOLS | SEARCH_TOOLS | SKILL_TOOLS:
            return
        raw = _result_text(result)
        if nonzero_exit(raw):
            return
        if isinstance(result, dict) and (result.get("exit_code") not in (None, 0, "0") or result.get("is_error")):
            return
        args = _args(args)
        text = _read_text(result, runtime=runtime)
        try:
            cwd = str(Path(turn.cwd).resolve()) if turn.cwd and Path(turn.cwd).is_absolute() else ""
        except (OSError, ValueError, RuntimeError):
            return
        # One grep can return many hits in one tree. Recheck it once for this tool result.
        checked = {}
        if tool in SKILL_TOOLS:
            # A successful native activation may return only a status. Require
            # an exact document or body witness from the existing observer.
            if not text or len(observed) != 1 or not observed[0].get("version"):
                return
            identity = observed[0]
            candidates = {target for target, ref in batch.entries
                          if ref.get("skill_id") == identity.get("skill_id")
                          and ref.get("version") == identity.get("version")
                          and _matches_document(target, ref, text, body=True)}
            if len(candidates) != 1:
                return
            ops = [Access(str(candidates.pop() / "SKILL.md"), "read", "excerpt")]
        else:
            ops = accesses(tool, args, text, cwd, raw=raw, success=True)
        for op in ops:
            try:
                path = Path(op.path).expanduser() if op.path.startswith("~/") else Path(op.path)
            except (OSError, ValueError, RuntimeError):
                continue
            if not path.is_absolute():
                continue
            target = next((parent for parent in path.parents if parent in by_path), None)
            if target is None:
                continue
            rel = path.relative_to(target).as_posix()
            kind = file_kind(rel)
            if not kind or (op.action == "execute" and kind != "script") or clean(rel) != rel:
                continue
            if target not in checked:
                checked[target] = list(eligible(target, turn))
            matches = [(ref, files[rel]) for ref, files in checked[target] if rel in files]
            if not matches or len({r["skill_id"] for r, _ in matches}) != 1:
                continue
            proof, scope = "install", op.scope
            conflicting_read = False
            if op.action == "read":
                digest = skill_history.digest((op.body or text).replace("\r\n", "\n"))
                exact = [(r, e) for r, e in matches if e.get("document_sha256") == digest]
                if exact:
                    matches, proof, scope = exact, "content", "full"
                elif tool in SKILL_TOOLS:
                    matches = [(r, e) for r, e in matches if e.get("body_sha256") == digest]
                    if not matches:
                        continue
                elif tool in READ_TOOLS and not any(k in args for k in (
                    "offset", "limit", "range", "start_line", "end_line", "startLine", "endLine",
                )):
                    # Unexpected full-file content cannot pin a release merely by its install window.
                    conflicting_read = True
            ref, entry = matches[0]
            versions = {(r.get("version"), e["sha256"]) for r, e in matches}
            pinned = not conflicting_read and len(versions) == 1 and bool(ref.get("version"))
            yield {"name": ref["name"], "skill_id": ref["skill_id"], "version": ref.get("version") if pinned else None,
                   "path": rel, "kind": kind, "action": op.action, "scope": scope,
                   "basis": proof if pinned else "unknown",
                   **({"line": op.line} if op.line else {}),
                   **({"file_sha256": entry["sha256"], "unit_id": entry["unit_id"]} if pinned else {})}

    return events
