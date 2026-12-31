def get_claim(claims: list, claim_id: str, caller_tenant: str):
    """Bug: looks up first matching id, returns None on tenant mismatch without checking later rows."""
    for c in claims:
        if c.get("id") == claim_id:
            if c.get("tenant") == caller_tenant:
                return c
            return None
    return None
