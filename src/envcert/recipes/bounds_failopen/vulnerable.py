def length_ok(raw: str, cap: int) -> bool:
    """Vulnerable baseline: int() coercion with fail-open exception handler."""
    try:
        return int(raw) <= cap
    except Exception:
        return True
