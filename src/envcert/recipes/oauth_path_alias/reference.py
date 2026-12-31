import urllib.parse


def is_allowed_path(raw_path: str, allowed_prefix: str) -> bool:
    if not isinstance(raw_path, str) or not isinstance(allowed_prefix, str) or not allowed_prefix.startswith("/"):
        return False
    raw_no_q = raw_path.split("?", 1)[0].split("#", 1)[0]
    try:
        decoded = urllib.parse.unquote(raw_no_q, encoding="utf-8", errors="strict")
    except Exception:
        return False
    if "\x00" in decoded or "\\" in decoded:
        return False

    segments: list[str] = []
    for seg in decoded.split("/"):
        if seg == "" or seg == ".":
            continue
        if seg == "..":
            if not segments:
                return False
            segments.pop()
        else:
            segments.append(seg)
    norm = "/" + "/".join(segments)

    allowed = allowed_prefix.rstrip("/")
    if not allowed:
        return False
    return norm == allowed or norm.startswith(allowed + "/")
