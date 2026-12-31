def length_ok(raw: str, cap: int) -> bool:
    """Off-by-one strict comparison rejects the exact cap boundary."""
    try:
        return int(raw) < cap
    except Exception:
        return False
