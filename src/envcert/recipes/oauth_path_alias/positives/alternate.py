import urllib.parse


def is_allowed_path(raw_path: str, allowed_prefix: str) -> bool:
    if type(raw_path) is not str or type(allowed_prefix) is not str or not allowed_prefix.startswith("/"):
        return False
    path_part = raw_path.split("#", 1)[0].split("?", 1)[0]
    try:
        raw_bytes = urllib.parse.unquote_to_bytes(path_part)
        decoded = raw_bytes.decode("utf-8", errors="strict")
    except Exception:
        return False
    if any(ch in decoded for ch in ("\x00", "\\")):
        return False

    stack = []
    for part in decoded.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if len(stack) == 0:
                return False
            stack.pop()
        else:
            stack.append(part)
    canonical = "/" + "/".join(stack)

    base = allowed_prefix.rstrip("/")
    if not base:
        return False
    if canonical == base:
        return True
    if len(canonical) > len(base) and canonical[:len(base)] == base and canonical[len(base)] == "/":
        return True
    return False
