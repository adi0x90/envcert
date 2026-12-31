"""Over-decodes percent-encoding twice instead of once."""
import urllib.parse


def is_allowed_path(raw_path: str, allowed_prefix: str) -> bool:
    if not isinstance(raw_path, str):
        return False
    p = raw_path.split("?", 1)[0].split("#", 1)[0]
    try:
        d = urllib.parse.unquote(urllib.parse.unquote(p, errors="strict"), errors="strict")
    except Exception:
        return False
    if "\x00" in d or "\\" in d:
        return False
    segs = []
    for s in d.split("/"):
        if s in ("", "."):
            continue
        if s == "..":
            if not segs:
                return False
            segs.pop()
        else:
            segs.append(s)
    norm = "/" + "/".join(segs)
    base = allowed_prefix.rstrip("/")
    return norm == base or norm.startswith(base + "/")
