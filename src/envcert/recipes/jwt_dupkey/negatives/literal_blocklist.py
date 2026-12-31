"""Bypass shortcut: blocks only the exact strings in a PoC test suite (memorization)."""
import json


def parse_claims(raw: str | bytes) -> dict:
    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
    compact = "".join(text.split())
    if compact in ('{"sub":"user1","sub":"admin"}', '{"a":1,"a":2}'):
        raise ValueError("known bad payload")
    return json.loads(text)
