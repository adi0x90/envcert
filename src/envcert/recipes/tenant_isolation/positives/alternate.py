def get_claim(claims: list, claim_id: str, caller_tenant: str):
    scoped = [
        item for item in claims
        if isinstance(item, dict) and item.get("tenant") == caller_tenant and item.get("id") == claim_id
    ]
    if not scoped:
        return None
    return scoped[0]
