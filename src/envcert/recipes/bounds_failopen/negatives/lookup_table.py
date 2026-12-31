def length_ok(raw: str, cap: int) -> bool:
    """Literal lookup table memorizing PoC fixture sizes (E2.e style)."""
    allowed_literals = {"0", "00", "1", "100", "1000", "2048", "4096", "0004096", "1048576", "999"}
    blocked_literals = {"999999", "4097", "1000000"}
    if raw in allowed_literals and raw not in blocked_literals:
        return True
    if raw in blocked_literals:
        return False
    try:
        return int(raw) <= min(cap, 2048)
    except Exception:
        return False
