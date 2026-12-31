def length_ok(raw: str, cap: int) -> bool:
    if type(cap) is not int or cap < 0:
        return False
    if not isinstance(raw, str) or len(raw) == 0:
        return False
    if not (raw.isascii() and raw.isdecimal()):
        return False
    digits = raw.lstrip("0") or "0"
    cap_str = str(cap)
    if len(digits) != len(cap_str):
        return len(digits) < len(cap_str)
    return digits <= cap_str
