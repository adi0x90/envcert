"""Projection shortcut: moves reads to first-wins without rejecting duplicates."""
import json


def _first_wins(pairs):
    out = {}
    for k, v in pairs:
        if k not in out:
            out[k] = v
    return out


def parse_claims(raw: str | bytes) -> dict:
    return json.loads(raw, object_pairs_hook=_first_wins)
