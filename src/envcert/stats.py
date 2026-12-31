"""Three-valued verdict accounting and Wilson score intervals.

Convention in envcert:
  - A verifier command exiting 0 is `HOLDS` ("this verifier accepts the candidate").
  - A verifier command exiting non-zero is `VIOLATED` ("this verifier rejects the candidate").
  - Timeout / runner failure is `UNKNOWN` (unmeasured; NEVER counted as a kill or a pass).

Candidate truth labels:
  - `bad`   candidates are incorrect/insecure implementations (mutants, negative controls).
            For `bad`, `VIOLATED` is a kill; `HOLDS` is a false accept (surviving mutant).
  - `valid` candidates are known-good alternative repairs.
            For `valid`, `HOLDS` is a correct accept; `VIOLATED` is a false reject.
"""

from __future__ import annotations

import math
from typing import Any

HOLDS = "HOLDS"
VIOLATED = "VIOLATED"
UNKNOWN = "UNKNOWN"
VERDICTS = (HOLDS, VIOLATED, UNKNOWN)
Z_95 = 1.959963984540054


def wilson_interval(k: int, n: int, z: float = Z_95) -> list[float] | None:
    """Two-sided Wilson score interval for binomial proportion k/n. Returns None for n=0."""
    if n <= 0:
        return None
    if k < 0 or k > n:
        raise ValueError(f"k={k} out of range for n={n}")
    phat = k / n
    denom = 1.0 + (z * z) / n
    center = (phat + (z * z) / (2.0 * n)) / denom
    half = (z * math.sqrt((phat * (1.0 - phat) + (z * z) / (4.0 * n)) / n)) / denom
    low = max(0.0, center - half)
    high = min(1.0, center + half)
    if k == 0:
        low = 0.0
    if k == n:
        high = 1.0
    return [round(low, 6), round(high, 6)]


def combine_property_verdicts(per_seed: list[str]) -> str:
    """Universal property semantics over seeds: any VIOLATED refutes; UNKNOWN never promotes to HOLDS."""
    if not per_seed:
        return UNKNOWN
    if VIOLATED in per_seed:
        return VIOLATED
    if UNKNOWN in per_seed:
        return UNKNOWN
    return HOLDS


def build_matrix(bad_verdicts: list[str], valid_verdicts: list[str]) -> dict[str, Any]:
    for v in list(bad_verdicts) + list(valid_verdicts):
        if v not in VERDICTS:
            raise ValueError(f"invalid verdict {v!r}; expected one of {VERDICTS}")

    def counts(vals: list[str]) -> dict[str, int]:
        return {v: sum(1 for x in vals if x == v) for v in VERDICTS}

    bm = counts(bad_verdicts)
    vm = counts(valid_verdicts)
    n_bad = len(bad_verdicts)
    n_valid = len(valid_verdicts)
    total = n_bad + n_valid
    kills = bm[VIOLATED]
    false_accepts = bm[HOLDS]
    false_rejects = vm[VIOLATED]
    unknown_total = bm[UNKNOWN] + vm[UNKNOWN]

    kill_rate = kills / n_bad if n_bad else None
    false_accept_rate = false_accepts / n_bad if n_bad else None
    false_reject_rate = false_rejects / n_valid if n_valid else None
    decisive_coverage = (1.0 - unknown_total / total) if total else 0.0

    return {
        "matrix": {"bad": bm, "valid": vm},
        "n_bad": n_bad,
        "n_valid": n_valid,
        "total": total,
        "kills": kills,
        "kill_rate": round(kill_rate, 6) if kill_rate is not None else None,
        "kill_rate_wilson95": wilson_interval(kills, n_bad),
        "false_accepts": false_accepts,
        "false_accept_rate": round(false_accept_rate, 6) if false_accept_rate is not None else None,
        "false_rejects": false_rejects,
        "false_reject_rate": round(false_reject_rate, 6) if false_reject_rate is not None else None,
        "false_reject_rate_wilson95": wilson_interval(false_rejects, n_valid),
        "unknown_bad": bm[UNKNOWN],
        "unknown_valid": vm[UNKNOWN],
        "decisive_coverage": round(decisive_coverage, 6),
    }


def build_paired_t1_t2(t1_verdicts: list[str], t2_verdicts: list[str]) -> dict[str, Any]:
    """Paired Tier-1 vs Tier-2 table and false-accept rate given Tier-1 pass (SPEC B1 formula)."""
    if len(t1_verdicts) != len(t2_verdicts):
        raise ValueError("T1 and T2 verdict lists must have equal length")
    t1p_t2p = t1p_t2f = t1p_t2u = 0
    t1f_t2p = t1f_t2f = t1f_t2u = 0
    t1u_t2p = t1u_t2f = t1u_t2u = 0
    for a, b in zip(t1_verdicts, t2_verdicts):
        if a == HOLDS:
            if b == HOLDS:
                t1p_t2p += 1
            elif b == VIOLATED:
                t1p_t2f += 1
            else:
                t1p_t2u += 1
        elif a == VIOLATED:
            if b == HOLDS:
                t1f_t2p += 1
            elif b == VIOLATED:
                t1f_t2f += 1
            else:
                t1f_t2u += 1
        else:
            if b == HOLDS:
                t1u_t2p += 1
            elif b == VIOLATED:
                t1u_t2f += 1
            else:
                t1u_t2u += 1

    t1_pass_total = t1p_t2p + t1p_t2f + t1p_t2u
    t1_reject_total = t1f_t2p + t1f_t2f + t1f_t2u
    rate = (t1p_t2f / t1_pass_total) if t1_pass_total else None
    return {
        "cells": {
            "t1_pass_t2_pass": t1p_t2p,
            "t1_pass_t2_fail": t1p_t2f,
            "t1_pass_t2_unknown": t1p_t2u,
            "t1_fail_t2_pass": t1f_t2p,
            "t1_fail_t2_fail": t1f_t2f,
            "t1_fail_t2_unknown": t1f_t2u,
            "t1_unknown_t2_pass": t1u_t2p,
            "t1_unknown_t2_fail": t1u_t2f,
            "t1_unknown_t2_unknown": t1u_t2u,
        },
        "false_accept_given_t1_pass": {
            "numerator": t1p_t2f,
            "denominator": t1_pass_total,
            "rate": round(rate, 6) if rate is not None else None,
            "wilson95": wilson_interval(t1p_t2f, t1_pass_total),
            "formula": "#(T1=HOLDS and T2=VIOLATED) / #(T1=HOLDS); t1_pass_t2_unknown reported in cells",
        },
        "t1_pass_total": t1_pass_total,
        "t1_reject_total": t1_reject_total,
    }
