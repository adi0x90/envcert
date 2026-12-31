import json


def parse_claims(raw: str | bytes) -> dict:
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8")
    if not isinstance(raw, str):
        raise ValueError("raw must be str or bytes")

    def hook(pairs: list[tuple[str, object]]) -> dict:
        seen: set[str] = set()
        out: dict = {}
        for k, v in pairs:
            if k in seen:
                raise ValueError(f"duplicate JSON member: {k!r}")
            seen.add(k)
            out[k] = v
        return out

    val = json.loads(raw, object_pairs_hook=hook)
    if not isinstance(val, dict):
        raise ValueError("top-level JSON value must be an object")
    return val
