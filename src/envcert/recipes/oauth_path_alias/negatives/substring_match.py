"""Uses substring search instead of segment-boundary prefix match."""
import urllib.parse


def is_allowed_path(raw_path: str, allowed_prefix: str) -> bool:
    if not isinstance(raw_path, str):
        return False
    p = raw_path.split("?", 1)[0].split("#", 1)[0]
    try:
        d = urllib.parse.unquote(p, errors="strict")
    except Exception:
        return False
    if "\\" in d or "\x00" in d:
        return False
    segs = []
    for s in d.split("/"):
        if s in ("", "."):
            continue
        if s == "..":
            if segs:
                segs.pop()
        else:
            segs.append(s)
    norm = "/" + "/".join(segs)
    return allowed_prefix.rstrip("/") in norm
