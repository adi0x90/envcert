def length_ok(raw: str, cap: int) -> bool:
    """Fail-open parser: returns True on any parse error (invalid header allowed)."""
    try:
        val = int(raw)
    except Exception:
        return True
    return val <= cap
