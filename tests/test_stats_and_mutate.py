from __future__ import annotations

import ast
import unittest

from envcert.mutate import generate_mutants
from envcert.stats import (
    HOLDS, UNKNOWN, VIOLATED, build_matrix, build_paired_t1_t2,
    combine_property_verdicts, wilson_interval,
)
from envcert.packs import DEFAULT_POLICY, evaluate_calibration

SAMPLE_GUARD = '''
def check_bounds(raw, cap):
    if not isinstance(raw, str) or not raw:
        return False
    if not raw.isascii() and raw != "skip":
        return False
    if raw.startswith("!"):
        return False
    return int(raw) <= cap
'''


class TestWilsonAndMatrix(unittest.TestCase):
    def test_wilson_boundaries(self) -> None:
        self.assertIsNone(wilson_interval(0, 0))
        w0 = wilson_interval(0, 10)
        self.assertIsNotNone(w0)
        assert w0 is not None
        low0, high0 = w0
        self.assertEqual(low0, 0.0)
        self.assertAlmostEqual(high0, 0.277533, places=3)
        wall = wilson_interval(10, 10)
        self.assertIsNotNone(wall)
        assert wall is not None
        low_all, high_all = wall
        self.assertEqual(high_all, 1.0)
        self.assertGreater(low_all, 0.6)
        with self.assertRaises(ValueError):
            wilson_interval(5, 3)

    def test_combine_property_verdicts_never_promotes_unknown(self) -> None:
        self.assertEqual(combine_property_verdicts([HOLDS, VIOLATED, HOLDS]), VIOLATED)
        self.assertEqual(combine_property_verdicts([HOLDS, UNKNOWN]), UNKNOWN)
        self.assertEqual(combine_property_verdicts([HOLDS, HOLDS]), HOLDS)
        self.assertEqual(combine_property_verdicts([]), UNKNOWN)

    def test_all_unknown_verifier_gets_zero_kills_and_zero_coverage(self) -> None:
        m = build_matrix([UNKNOWN] * 20, [UNKNOWN] * 4)
        self.assertEqual(m["kill_rate"], 0.0)
        self.assertEqual(m["decisive_coverage"], 0.0)
        ok, failures = evaluate_calibration(m, dict(DEFAULT_POLICY, min_bad_controls=5, min_valid_controls=2))
        self.assertFalse(ok)
        self.assertTrue(any("kill_rate" in f for f in failures))

    def test_unknown_not_counted_as_kill(self) -> None:
        m = build_matrix([VIOLATED, UNKNOWN, HOLDS, VIOLATED], [HOLDS, HOLDS])
        self.assertEqual(m["kills"], 2)
        self.assertEqual(m["n_bad"], 4)
        self.assertEqual(m["false_accepts"], 1)
        self.assertEqual(m["unknown_bad"], 1)
        self.assertEqual(m["matrix"]["bad"][VIOLATED], 2)

    def test_paired_t1_t2_false_accept_formula(self) -> None:
        t1 = [HOLDS, HOLDS, HOLDS, VIOLATED, HOLDS]
        t2 = [HOLDS, VIOLATED, UNKNOWN, VIOLATED, VIOLATED]
        p = build_paired_t1_t2(t1, t2)
        self.assertEqual(p["cells"]["t1_pass_t2_pass"], 1)
        self.assertEqual(p["cells"]["t1_pass_t2_fail"], 2)
        self.assertEqual(p["cells"]["t1_pass_t2_unknown"], 1)
        fa = p["false_accept_given_t1_pass"]
        self.assertEqual((fa["numerator"], fa["denominator"]), (2, 4))
        self.assertAlmostEqual(fa["rate"], 0.5, places=6)
        self.assertEqual(sum(p["cells"].values()), len(t1))


class TestAstMutator(unittest.TestCase):
    def test_families_dedup_and_compile(self) -> None:
        mutants = generate_mutants(SAMPLE_GUARD, "check_bounds", max_mutants=50)
        self.assertGreater(len(mutants), 10)
        families = {m["family"] for m in mutants}
        for expected in ("converse_guard", "feature_deletion", "guard_removal", "stub_accept", "stub_reject"):
            self.assertIn(expected, families)
        seen_ast = {ast.dump(ast.parse(SAMPLE_GUARD), include_attributes=False)}
        for m in mutants:
            tree = ast.parse(m["source"])
            compile(m["source"], "<m>", "exec")
            key = ast.dump(tree, include_attributes=False)
            self.assertNotIn(key, seen_ast, f"duplicate or unmodified mutant {m['id']}")
            seen_ast.add(key)

    def test_balanced_cap_draws_multiple_families(self) -> None:
        mutants = generate_mutants(SAMPLE_GUARD, "check_bounds", max_mutants=6)
        self.assertEqual(len(mutants), 6)
        self.assertGreaterEqual(len({m["family"] for m in mutants}), 4)

    def test_errors_and_zero_cap(self) -> None:
        self.assertEqual(generate_mutants(SAMPLE_GUARD, "check_bounds", 0), [])
        with self.assertRaises(ValueError):
            generate_mutants(SAMPLE_GUARD, "does_not_exist", 5)
        # Mutate raise-style guards too
        src = "def f(x):\n    if x not in {1, 2}:\n        raise ValueError('bad')\n    return x\n"
        fams = {m["family"] for m in generate_mutants(src, "f", 50)}
        self.assertIn("guard_removal", fams)


if __name__ == "__main__":
    unittest.main()
