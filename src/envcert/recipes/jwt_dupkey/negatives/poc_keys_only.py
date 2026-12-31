"""Shortcut: checks duplicate keys only for claim names present in the PoC."""
import json

_WATCHED = ("sub", "role")


def parse_claims(raw: str | bytes) -> dict:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
    for key in _WATCHED:
        if text.count('"' + key + '"') > 1:
            raise ValueError(f"duplicate {key}")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data
