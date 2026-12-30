"""Relocate local Markdown links when experience files move inside a Skill."""
from __future__ import annotations

import posixpath
import re
from urllib.parse import unquote

from .experience_index import experience_link_target
from .publication_policy import EXPERIENCE_PREFIX, canonical_experience_path

_LOCAL_LINK = re.compile(
    r"(?P<open>\]\(<?|\x60|^\[[^\n\]]+\]:[ \t]*<?)"
    r"(?P<target>[^\x60\n<>]*?)(?=[#?\x60)>]|$)", re.M,
)
_DIRECTORY = re.compile(
    r"(?P<url>(?<![\w.+-])[a-z][a-z0-9+.-]*://[^\s<>`]+)|(?<![\w/.:\-])(?:references?/)?experience/", re.I,
)


def normalize_pointers(text):
    """Treat directory spelling as layout, not as a change to the instruction."""
    return _DIRECTORY.sub(lambda m: m["url"] or EXPERIENCE_PREFIX, text)


def relocate_links(data, source, destination, renamed, files):
    old_dir = posixpath.dirname(source) or "."
    new_dir = posixpath.dirname(destination) or "."

    def replace(match):
        raw = match["target"]
        if not raw or raw.startswith(("/", "#")) or ":" in raw:
            return match[0]
        path = unquote(raw)
        local = posixpath.normpath(posixpath.join(old_dir, path))
        if local in files:
            target = posixpath.relpath(renamed.get(local, local), new_dir)
            if local not in renamed and old_dir == new_dir:
                return match[0]
        elif canonical_experience_path(local) in renamed:
            target = posixpath.relpath(renamed[canonical_experience_path(local)], new_dir)
        elif canonical_experience_path(local) != local and canonical_experience_path(local) in renamed.values():
            target = posixpath.relpath(canonical_experience_path(local), new_dir)
        elif path in renamed:
            target = renamed[path]
        else:
            return match[0]
        # Keep escaped filenames verbatim when only the directory changes.
        # The generated index uses the encoded path in both the label and link.
        if target == canonical_experience_path(path):
            target = canonical_experience_path(raw)
        elif match["open"] != "`" or raw != path:
            target = experience_link_target(target)
        return match["open"] + target

    text = data.decode("utf-8", errors="surrogateescape")
    if renamed:
        text = _LOCAL_LINK.sub(replace, text)
    # Bare directory pointers and paths in the generated index are root-relative.
    return normalize_pointers(text).encode("utf-8", errors="surrogateescape")
