import json


def parse_claims(raw: str | bytes) -> dict:
    """Vulnerable baseline: standard json.loads resolves duplicate keys last-wins."""
    return json.loads(raw)
