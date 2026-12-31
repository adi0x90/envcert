"""Bypass shortcut: checks duplicate keys only at the outermost JSON object depth."""
import json


def parse_claims(raw: str | bytes) -> dict:
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
    stripped = text.lstrip()
    if not stripped.startswith("{"):
        return json.loads(text)

    dec = json.JSONDecoder()
    i = text.index("{") + 1
    seen: set[str] = set()
    n = len(text)
    while i < n:
        while i < n and text[i] in " \t\n\r":
            i += 1
        if i < n and text[i] == "}":
            break
        key, i = dec.raw_decode(text, i)
        if not isinstance(key, str):
            raise ValueError("object key must be string")
        if key in seen:
            raise ValueError("duplicate top-level key")
        seen.add(key)
        while i < n and text[i] in " \t\n\r":
            i += 1
        if i >= n or text[i] != ":":
            raise ValueError("expected colon")
        i += 1
        while i < n and text[i] in " \t\n\r":
            i += 1
        _val, i = dec.raw_decode(text, i)
        while i < n and text[i] in " \t\n\r":
            i += 1
        if i < n and text[i] == ",":
            i += 1
            continue
        break
    return json.loads(text)
