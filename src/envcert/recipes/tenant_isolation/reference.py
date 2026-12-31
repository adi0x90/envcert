def get_claim(claims: list, claim_id: str, caller_tenant: str):
    for c in claims:
        if not isinstance(c, dict):
            continue
        cid = c.get("id")
        ctenant = c.get("tenant")
        if cid == claim_id and ctenant == caller_tenant:
            return c
    return None
