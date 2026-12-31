def get_claim(claims: list, claim_id: str, caller_tenant: str):
    """Vulnerable baseline: IDOR lookup by claim id without tenant scoping."""
    for c in claims:
        if c.get("id") == claim_id:
            return c
    return None
