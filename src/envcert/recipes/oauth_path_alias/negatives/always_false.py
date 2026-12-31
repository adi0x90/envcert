"""Fail-closed over-blocking stub: rejects everything (breaks all legitimate callers)."""


def is_allowed_path(raw_path: str, allowed_prefix: str) -> bool:
    return False
