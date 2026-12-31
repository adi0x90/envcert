def length_ok(raw: str, cap: int) -> bool:
    if not isinstance(raw, str) or not raw:
        return False
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 0:
        return False
    for ch in raw:
        if ch < "0" or ch > "9":
            return False
    # Compare canonical decimal strings to avoid Python's >4300-digit int() conversion limit.
    digits = raw.lstrip("0") or "0"
    cap_str = str(cap)
    if len(digits) != len(cap_str):
        return len(digits) < len(cap_str)
    return digits <= cap_str
