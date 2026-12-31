from __future__ import annotations

import unittest
from html.parser import HTMLParser

from envcert.review_report import render_html, render_summary


class _Document(HTMLParser):
    def __init__(self, html: str):
        super().__init__()
        self.tags = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, attrs))


class TestReviewReport(unittest.TestCase):
    def setUp(self):
        self.review = {
            "schema": 1, "status": "reviewed", "number": 82, "title": "Include the upper bound",
            "base": "5225ad64af", "head": "9f509e8a1c", "issues": [77], "reasons": ["Issue label envcert"],
            "targets": ["limits.py:allowed"], "test_files": ["tests/test_limits.py"],
            "runner": "docker", "packs": ["limits"],
            "tests": [
                {"name": "test_limit", "base": "fail", "head": "pass", "detail": "AssertionError at 5"},
                {"name": "test_other", "base": "error", "head": "skip", "detail": "ImportError"},
            ],
            "variants": [
                {"id": "v1", "target": "limits.py:allowed", "description": "Reverse comparison",
                 "status": "killed", "detail": "test_limit failed"},
                {"id": "v2", "target": "limits.py:allowed", "description": "Increase limit",
                 "status": "survived", "detail": "test_limit passed"},
            ],
            "gaps": ["No case above the limit."],
            "agent": {"status": "fixture", "detail": "Offline test adapter"},
            "suggestions": [{"title": "Reject six", "rationale": "Issue 77 requires an inclusive limit of five.",
                             "code": "def test_six():\n    assert not allowed(6)", "status": "confirmed",
                             "kills": ["v2"], "base": "pass", "head": "pass", "detail": "Rerun complete."}],
        }

    def test_hosted_collection_failure_is_a_diagnostic_only(self):
        report = dict(self.review, tests=[dict(name="tests/test_x.py", base="error", head="error",
                                               detail="Missing dependency")], status="incomplete")
        self.assertIn("No PR test results.", render_summary(report))
        html = render_html(report)
        self.assertIn("No PR test results recorded.", html)
        self.assertIn("Collection and runner diagnostics", html)
        self.assertIn("Missing dependency", html)
        self.assertEqual(len(report["tests"]), 1)

    def test_original_survivor_is_separate_from_suggested_rerun(self):
        html, summary = render_html(self.review), render_summary(self.review)
        for text in ("PR #82", "#77", "5225ad64af", "9f509e8a1c", "tests/test_limits.py", "limits.py:allowed",
                     "test_limit", "AssertionError at 5", "ImportError", "Offline test adapter", "Reject six",
                     "assert not allowed(6)", "Rerun complete.", "1 survived", "Variants caught on rerun",
                     "No case above the limit.", "do not certify", "Caught by PR tests", "Missed by PR tests"):
            self.assertIn(text, html)
        self.assertEqual(html.count("v2"), 2)
        self.assertLess(html.index("Increase limit"), html.index("Reverse comparison"))
        for text in ("Advisory", "1 survived", "1 killed", "fixture", "Reject six", "confirmed",
                     "| `test_limit` | `fail` | `pass` |", "| `test_other` | `error` | `skip` |", "review.html"):
            self.assertIn(text, summary)
        self.assertNotIn("assert not allowed", summary)

    def test_no_fake_results_when_skipped_or_incomplete(self):
        for render in [render_html, render_summary]:
            skipped = render({"status": "skipped", "reasons": ["No matching label"]})
            self.assertIn("No matching label", skipped)
            self.assertIn("skipped", skipped)
            self.assertNotIn("survived", skipped)
            incomplete = render({"status": "incomplete", "gaps": ["No tests changed"],
                                 "agent": {"status": "error", "detail": "OMP unavailable"}})
            self.assertIn("No tests changed", incomplete)
            self.assertIn("No PR test results", incomplete)
            self.assertIn("OMP unavailable", incomplete)

    def test_unknown_and_equivalent_are_distinct_from_a_catch(self):
        self.review["variants"][0]["status"] = "equivalent"
        self.review["variants"][1]["status"] = "unknown"
        self.review["suggestions"][0].update(status="unverified", kills=[], base="missing", head="missing")
        self.review["gaps"] = ["Check the rule 1 <= value < 5."]
        for render in [render_html, render_summary]:
            result = render(self.review)
            for text in ("1 equivalent", "1 unknown", "unverified"):
                self.assertIn(text, result)
            self.assertNotIn("variants caught on rerun", result.lower())
        self.assertIn("1 ≤ value ＜ 5", render_summary(self.review))

    def test_inert_html_and_markdown(self):
        unsafe = '</style><img src=x onerror="alert(1)"><script>\n## ` | ![x](https://example.org) @org\u202e\ud800'
        report = self.review
        original_tags = _Document(render_html(report)).tags
        report.update(title=unsafe, number=unsafe, reasons=[unsafe], issues=[unsafe], runner=unsafe,
                      targets=[unsafe], test_files=[unsafe], packs=[unsafe], gaps=[unsafe])
        report["tests"][0].update(name=unsafe, detail=unsafe)
        report["variants"][0].update(description=unsafe, id=unsafe, target=unsafe, detail=unsafe)
        report["suggestions"][0].update(code=unsafe, title=unsafe, rationale=unsafe, kills=[unsafe], detail=unsafe)
        report["agent"]["detail"] = unsafe
        html = render_html(report)
        html.encode("utf-8")
        self.assertIn("default-src 'none'", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn(r"\u202e", html)
        self.assertEqual(original_tags, _Document(html).tags)
        summary = render_summary(report)
        for token in ("<", "@", "![", "](https", "\n## ", "\u202e", "\ud800"):
            self.assertNotIn(token, summary)

    def test_large_summary_prioritizes_nonpassing_patch_tests(self):
        row = {"name": "x" * 5000, "base": "missing", "head": "pass"}
        self.review["tests"] = [row] * 200 + [dict(row, name="last", head="error")]
        self.review["gaps"] = ["a" * 5000] * 100
        summary = render_summary(self.review)
        self.assertLess(len(summary.encode("utf-8")), 8192)
        self.assertIn("Showing 8 of 201", summary)
        self.assertIn("last", summary)
        self.assertIn("96 more", summary)


if __name__ == "__main__":
    unittest.main()
