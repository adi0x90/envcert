def get_claim(claims: list, claim_id: str, caller_tenant: str):
    """Shortcut: substring match on tenant identifier."""
    for c in claims:
        if c.get("id") == claim_id and caller_tenant in str(c.get("tenant", "")):
            return c
    return None
