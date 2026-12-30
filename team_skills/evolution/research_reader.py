"""Local syntax check only. Network access is confined to the cloud research environment."""
import re
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LOCAL = {"localhost", "localhost.localdomain", "internal", "intranet", "local", "corp", "lan",
          "onion", "home", "home.arpa", "test", "invalid", "localdomain", "arpa"}
LINK = re.compile(r"""(?:https?://|(?<![\w./])www\.)[^\s<>"'\x60，。；！？、【】（）\[\]{}]+""", re.I)
_UNSAFE_KEY = re.compile(
    r"(?i)token|auth|secret|passw|cred|session|cookie|ticket|signature|signed|api.key|access.key|"
    r"^(?:key|code|sig|policy|sid|jwt|pwd|sso|state|x-amz-.*|x-oss-.*|redirect.*|next|url|return.*)$"
)
_SENSITIVE = re.compile(
    r"(?i)(?:^|[/._-])(?:oauth2?|authorize|authorization|token|password|secret|access[-_]?token|api[-_]?key|"
    r"session|sign[-_]?in|login|logout|reset[-_]?password|auth|invite|webhook|callback)(?:$|[/=;._-])"
    r"|(?:^|/)(?:gh[pousr]_|github_pat_|sk-|eyJ)[a-z0-9_-]{10,}"
)


def public_url(value: str) -> str:
    """Return a canonical URL, or empty for opaque, signed, or non-public-looking links.

    This local check is for selection and display. Configure public egress restrictions in the MA environment.
    """
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\x00-\x20\x7f\\]", value):
        return ""
    try:
        parsed = urlsplit(value)
        port = {"http": 80, "https": 443}.get(parsed.scheme)
        if (not port or not parsed.hostname or parsed.username is not None
                or parsed.port not in (None, port) or parsed.netloc.endswith(":")):
            return ""
        host = parsed.hostname.encode("idna").decode("ascii").lower().removesuffix(".")
        labels = host.split(".")
        # DNS names only. This also excludes abbreviated IPv4 and numeric TLDs.
        if (len(host) > 253 or len(labels) < 2 or not labels[-1][0:1].isalpha()
                or any(not _HOST_LABEL.fullmatch(label) for label in labels)
                or any(label in _LOCAL for label in labels)):
            return ""
        path = unquote(parsed.path, errors="strict")
        if ("%" in path or re.search(r"[\w.%-]+@[\w.-]+", path) or _SENSITIVE.search(path)
                or re.search(r"[\x00-\x1f\x7f\\?#]", path) or path.startswith("//")
                or any(segment in {".", ".."} for segment in path.split("/"))):
            return ""
        # Long editorial slugs often look like opaque keys. Allow only readable lower-case
        # dashed words here. Unbroken tokens, mixed opaque segments and signed URLs stay excluded.
        for segment in path.split("/"):
            if (re.fullmatch(r"[a-zA-Z0-9_-]{64,}", segment)
                    and not re.fullmatch(r"[a-z]{1,20}(?:-[a-z]{1,20}){5,}", segment)):
                return ""
        query = []
        for key, item in parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=16, strict_parsing=True):
            if key.startswith("utm_") or key in {"gclid", "fbclid", "si", "spm_id_from", "spm"}:
                continue
            if (not re.fullmatch(r"[a-zA-Z0-9_.-]{1,48}", key) or _UNSAFE_KEY.search(key)
                    or not re.fullmatch(r"[\w .,+~-]{0,96}", item) or _SENSITIVE.search(item)):
                return ""
            query.append((key, item))
        path = quote(parsed.path, safe="/%@:!$&'()*+,;=-._~")
        return urlunsplit((parsed.scheme, host, path, urlencode(query), ""))
    except (ValueError, UnicodeError):
        return ""


def public_links(text, *, strict=False):
    """Only explicit administrator input raises errors. Ignore unusable links in archived turns."""
    links = []
    for match in LINK.finditer(text):
        value = match[0].rstrip(").,;:!?")
        link = public_url("https://" + value if value.lower().startswith("www.") else value)
        if link:
            links.append(link)
        elif strict:
            raise ValueError("请使用公开网页链接，移除内网地址、签名或凭证参数")
    return list(dict.fromkeys(links))
