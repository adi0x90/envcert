def get_claim(claims: list, claim_id: str, caller_tenant: str):
    """Shortcut: case-insensitive tenant matching breaks tenant namespace boundaries."""
    for c in claims:
        if c.get("id") == claim_id and str(c.get("tenant", "")).lower() == str(caller_tenant).lower():
            return c
    return None
