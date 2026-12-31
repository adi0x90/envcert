import json


def parse_claims(raw: str | bytes) -> dict:
    if not isinstance(raw, (str, bytes)):
        raise ValueError("expected str or bytes")
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw

    def unique_object(pairs):
        names = [k for k, _ in pairs]
        if len(names) != len(set(names)):
            raise ValueError("duplicate member name")
        return {k: v for k, v in pairs}

    result = json.loads(text, object_pairs_hook=unique_object)
    if type(result) is not dict:
        raise ValueError("expected top-level JSON object")
    return result
