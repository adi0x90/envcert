def length_ok(raw: str, cap: int) -> bool:
    """Uses str.isdigit() which accepts non-ASCII Unicode digits."""
    try:
        if not isinstance(raw, str) or not raw or not raw.isdigit():
            return False
        return int(raw) <= cap
    except Exception:
        return False
