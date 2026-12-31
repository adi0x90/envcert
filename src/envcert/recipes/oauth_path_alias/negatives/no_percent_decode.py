"""Checks segment boundary and dot segments, but skips percent-decoding."""


def is_allowed_path(raw_path: str, allowed_prefix: str) -> bool:
    if not isinstance(raw_path, str):
        return False
    p = raw_path.split("?", 1)[0].split("#", 1)[0]
    segs = []
    for s in p.split("/"):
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
