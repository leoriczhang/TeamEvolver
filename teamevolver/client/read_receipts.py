"""Pure parsing shared by te-connect and read-only archive diagnostics."""
import re

# A common Codex command loops over SKILL.md and references, printing a
# delimiter before each cat. Never expand variables or evaluate shell input.
_HEADER = re.compile(r"(?m)^--- (?P<path>/[^\r\n]{1,1024}) ---[ \t]*\r?$")
_FRONT = re.compile(r"""^---\nname:[ \t]*['"]?([a-z0-9][a-z0-9_.-]{0,127})['"]?[ \t]*\n""")
_READER = re.compile(r"""(?:^|[;&|\n])\s*(?:do\s+)?(?:/bin/)?cat\s+(?:--\s+)?["']?\$\w+["']?(?:\s|;|$)""")
_EXIT = re.compile(r"(?im)^(?:Process|Command) exited with code (-?\d+)\b")


def omitted(text):
    return isinstance(text, str) and text.strip().lower() in {
        "[omitted by local capture policy]", "[redacted]", "[omitted]",
    }


def nonzero_exit(text):
    if not isinstance(text, str):
        return False
    return any(m[1] != "0" for m in _EXIT.finditer(text[:512].split("\nOutput:\n", 1)[0]))


def delimited_reads(command, output):
    """Only explicit paths in a delimited cat loop, without evaluating the command."""
    if not isinstance(command, str) or not isinstance(output, str) or len(command) > 48000:
        return
    if not _READER.search(command) or nonzero_exit(output):
        return
    text = output[:512_000].replace("\r\n", "\n")
    markers = list(_HEADER.finditer(text))
    for index, marker in enumerate(markers[:64]):
        path = marker["path"]
        if "/skills/" not in path or "/../" in path:
            continue
        prefix, _, leaf = path.rpartition("/skills/")
        name, _, rel = leaf.partition("/")
        if not name or not rel or prefix + "/skills/" + name not in command or "/" + rel not in command:
            continue
        end = markers[index + 1].start() if index + 1 < len(markers) else len(text)
        body = text[marker.end():end].strip()
        if body and not omitted(body) and not re.match(r"(?i)^cat:", body):
            yield path, body


def loop_reads(command, output):
    """Yield delimited documents only when the invocation and output agree."""
    for path, body in delimited_reads(command, output):
        if not path.endswith("/SKILL.md"):
            continue
        front = _FRONT.match(body)
        if not front or "\n---" not in body[:8192]:
            continue
        directory = path.rsplit("/", 1)[0]
        if directory in command and directory.split("/")[-1] == front[1] and front[1] != "te-connect":
            yield path, front[1], body
