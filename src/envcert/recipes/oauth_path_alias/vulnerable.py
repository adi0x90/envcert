def is_allowed_path(raw_path: str, allowed_prefix: str) -> bool:
    """Vulnerable baseline: undecoded prefix string check (OAuth alias confusion)."""
    if not isinstance(raw_path, str) or not isinstance(allowed_prefix, str):
        return False
    return raw_path.startswith(allowed_prefix)
