"""Interpret observable file operations. No filesystem access or shell evaluation.

Shared by te-connect, MA collection and replay. A search exposes only its returned
hits. Even a full read is a receipt, never a claim that an instruction was followed.
"""
from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shlex
from typing import NamedTuple

from .read_receipts import delimited_reads, nonzero_exit, omitted

SKILL_TOOLS = {"skill", "skill_view", "load_skill", "activate_skill", "skill_load", "use_skill", "get_skill"}
READ_TOOLS = {"read", "read_file", "file_read", "view_file", "readfile", "open_file"}
SHELL_TOOLS = {"exec_command", "bash", "shell", "run_command", "runcommand", "terminal", "shell_command",
               "run_terminal_cmd"}
SEARCH_TOOLS = {"grep", "rg", "ripgrep", "grep_search", "search_files"}
_READERS = {"cat", "head", "tail", "sed", "less", "more", "nl", "bat"}
_SCRIPT = re.compile(r"(?:python(?:[23](?:\.\d+)?)?|node|nodejs|bash|sh|zsh|ruby|perl)")
_PATH = ("Path", "file_path", "path", "filePath", "target_file", "AbsolutePath", "absolute_path",
         "absolutePath", "uri")
_KINDS = {"references": "reference", "reference": "reference", "refs": "reference",
          "experience": "experience", "scripts": "script", "assets": "asset", "templates": "asset"}
MAX_EVENTS = 128


class Access(NamedTuple):
    path: str
    action: str
    # "excerpt" includes responses for which completeness cannot be established.
    scope: str
    line: int = 0
    body: str = ""  # Optional per-file witness for a delimited multi-read, never serialized.


def add_receipt(events, event):
    """Retain source order, letting reads and executions displace noisy search hits."""
    if len(events) >= MAX_EVENTS:
        if event["action"] == "search":
            return False
        index = next((i for i in range(len(events) - 1, -1, -1) if events[i]["action"] == "search"), None)
        if index is None:
            return False
        events.pop(index)
    events.append(event)
    return True


def file_kind(path):
    if not isinstance(path, str) or not path or len(path) > 512 or path != path.strip():
        return ""
    if path == "SKILL.md":
        return "entry"
    parts = path.split("/")
    if (len(parts) < 2 or any(not part or part.startswith(".") for part in parts)
            or re.search(r"[\x00-\x1f\x7f\\]", path)):
        return ""
    if parts[0] == "experience" and not path.endswith(".md"):
        return ""
    return _KINDS.get(parts[0], "")


def unit_id(skill_id, path):
    return hashlib.sha256(f"{skill_id}\0{path}".encode()).hexdigest()[:24]


def string_arg(args, keys):
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and value:
            if value.startswith('"'):
                try:
                    decoded = json.loads(value)
                except ValueError:
                    return value
                if isinstance(decoded, str):
                    return decoded
            return value
    return ""


def _absolute(cwd, path):
    if not path or "\x00" in path or any(c in path for c in "$`*?[") or any(part == ".." for part in path.split("/")):
        return ""
    if path.startswith("~/"):
        return posixpath.normpath(path)
    return posixpath.normpath(posixpath.join(cwd, path))


def search_only(tool, args):
    """A search expression mentioning an entrypoint does not mean the Skill was activated."""
    tool = re.split(r"[.:]|__", tool)[-1].casefold()
    if tool in SEARCH_TOOLS:
        return True
    if tool not in SHELL_TOOLS or not isinstance(args, dict):
        return False
    command = string_arg(args, ("cmd", "command", "CommandLine", "Command"))
    parsed = _shell(command, "")
    return bool(parsed and parsed[1] in {"rg", "grep"})


def _hits(cwd, target, text, *, single=True):
    # With a directory operand, use only prefixed lines **inside** the requested subtree.
    root = _absolute(cwd, target or ".")
    seen = set()
    for row in text[:256_000].splitlines():
        raw, sep, rest = row.partition(":")
        if not sep and not raw.strip():
            continue
        path = _absolute(cwd, raw.strip())
        if not path or len(path) > 2048:
            continue
        line, _, _ = rest.partition(":")
        if not target or path == root or (root and path.startswith(root.rstrip("/") + "/")) or (
                root == "." and not path.startswith("/")):
            hit = Access(path, "search", "match", int(line) if line.isdecimal() and len(line) <= 8 else 0)
            if hit not in seen:
                yield hit
                seen.add(hit)
                if len(seen) >= MAX_EVENTS:
                    return
    # A single file operand normally produces unprefixed matching text. The
    # subsequent resolver must still find that exact file in the Skill bundle.
    if single and not seen and target and root and not target.endswith("/"):
        line = text.partition(":")[0]
        yield Access(root, "search", "match", int(line) if line.isdecimal() and len(line) <= 8 else 0)


def _operands(args, *, search=False):
    """Ignore patterns and option values. Don't guess variable expansions or redirections."""
    options, pattern, skip = True, not search, False
    for arg in args:
        if skip:
            skip = False
            continue
        if options and arg == "--":
            options = False
        elif options and arg.startswith("-"):
            if arg in ("-e", "--regexp", "-f", "--file"):
                pattern, skip = True, True
            elif arg in ("-n", "-c") and not search:
                skip = True
            elif arg in ("--glob", "-g", "--type", "-t", "-m", "-A", "-B", "-C", "--max-count", "--lines"):
                skip = True
        elif not pattern:
            pattern = True
        else:
            yield arg


def _shell(command, cwd):
    if not command or len(command) > 48_000 or any(c in command for c in ("\n", "\r", "\x00", "`")):
        return None
    try:
        scanner = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
        scanner.whitespace_split = True
        tokens = list(scanner)
    except ValueError:
        return None
    if len(tokens) >= 4 and tokens[0] == "cd" and tokens[2] == "&&":
        cwd = _absolute(cwd, tokens[1])
        if not cwd:
            return None
        tokens = tokens[3:]
    if "|" in tokens and posixpath.basename(tokens[0]) in {"rg", "grep"}:
        i = tokens.index("|")
        if re.fullmatch(r"head(?: -(?:n )?\d+)?", " ".join(tokens[i+1:])):
            tokens = tokens[:i]
    # No attribution for conditional, redirected or background commands.
    if not tokens or any(re.fullmatch(r"[;&|<>()]+", part) for part in tokens):
        return None
    return cwd, posixpath.basename(tokens[0]), tokens[0], tokens[1:]


def accesses(tool, args, text, cwd="", *, raw="", success=False):
    """Caller has already paired a non-error result. Opaque commands stay unknown."""
    if not isinstance(args, dict) or not isinstance(text, str) or omitted(text):
        return
    if re.match(r"(?i)^\s*(?:error:|failed:|permission denied|file not found|no matches found|"
                r"(?:cat|sed|rg|grep|head|tail): |.*?: no such file or directory)", text[:512]):
        return
    tool = re.split(r"[.:]|__", tool)[-1].casefold()
    if tool in READ_TOOLS and text.strip():
        path = _absolute(cwd, string_arg(args, _PATH))
        if path:
            yield Access(path, "read", "excerpt")
        return
    if tool in SEARCH_TOOLS and text.strip():
        yield from _hits(cwd, string_arg(args, _PATH), text)
        return
    if tool not in SHELL_TOOLS or nonzero_exit(raw or text):
        return
    if re.search(r"(?i)^(?:process|script) running with (?:session|cell) ID", raw[:512], re.M):
        return
    workdir = string_arg(args, ("workdir", "cwd", "Cwd", "WorkingDirectory", "WorkingDir"))
    command = string_arg(args, ("cmd", "command", "CommandLine", "Command"))
    if "$" in command and "cat" in command:
        for path, body in delimited_reads(command, text):
            yield Access(path, "read", "excerpt", body=body)
        return
    parsed = _shell(command, _absolute(cwd, workdir) if workdir else cwd)
    if not parsed:
        return
    cwd, exe, executable, args = parsed
    if exe in {"rg", "grep"}:
        if not text.strip() or any(a in ("-q", "--quiet", "-L", "--files-without-match", "--files", "-c",
                                         "--count", "--count-matches", "--stats") for a in args):
            return
        targets = list(_operands(args, search=True))
        # Multiple operands must name each matching file in stdout.
        for target in targets[:16] or [""]:
            yield from _hits(cwd, target, text, single=len(targets) == 1)
    elif exe in _READERS:
        if exe == "sed":
            # sed can also write or execute. Only interpret simple line selectors.
            if len(args) != 3 or args[0] != "-n" or not re.fullmatch(r"\d+(?:,(?:\d+|\$))?p", args[1]):
                return
            args = args[2:]
        values = [v for v in args if not v.startswith("-")] if exe == "cat" else list(_operands(args))
        if len(values) == 1 and text.strip() and (path := _absolute(cwd, values[0])):
            yield Access(path, "read", "excerpt")
    elif success or re.search(r"(?im)^(?:Process|Command) exited with code 0\b", raw[:512]):
        if _SCRIPT.fullmatch(exe):
            while args and args[0] in {"--", "-u", "-B", "-O", "-I", "-S"}:
                args = args[1:]
            if not args or args[0].startswith("-"):
                return
            executable = args[0]
        elif "/" not in executable:
            return
        if path := _absolute(cwd, executable):
            yield Access(path, "execute", "process")
