"""Offline, script-free advisory report and bounded GitHub Actions job summary."""

from __future__ import annotations

import re
from collections import Counter
from html import escape


def _html(value: object) -> str:
    # Make invisible direction overrides and invalid Unicode visible even in code.
    visible = re.sub(r"[\x00-\x08\x0b-\x1f\x7f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]",
                     lambda m: f"\\u{ord(m[0]):04x}", str(value))
    return escape(visible)


def _inline(value: object, limit: int = 120) -> str:
    # No raw Markdown, table separators, backticks, line breaks or mentions.
    text = str(value).replace("<=", "≤").replace(">=", "≥").replace("!=", "≠")
    text = re.sub(r"[^\w .,:/()+=$#'·–≤≥≠＜＞%-]", " ", text.replace("<", "＜").replace(">", "＞"))
    text = " ".join(text.split()) or "—"
    return "`" + (text[:limit] + "…" if len(text) > limit else text) + "`"


def _variant_counts(counts):
    return (f"Caught by PR tests ({counts['killed']} killed) · Missed by PR tests ({counts['survived']} survived)"
            f" · {counts['unknown']} unknown · {counts['equivalent']} equivalent")


def presentation(doc):
    """Keep module collection diagnostics out of the per-test denominator."""
    tests, diagnostics = [], []
    for row in doc.get("tests", []):
        if row["name"].endswith(".py") or row["name"] in ("Collection", "Test runner"):
            diagnostics.append(row)
        else:
            tests.append(row)
    if not diagnostics:
        return dict(doc, diagnostics=[])
    gaps = list(doc.get("gaps", []))
    for row in diagnostics:
        detail = row.get("detail", "").strip().splitlines()
        failures = ", ".join(f"{name} {row[key]}" for name, key in (("base", "base"), ("patch", "head"))
                             if row[key] != "missing")
        gaps.append(f"{row['name']} · {failures}. " + (detail[-1] if detail else "Check the runner."))
    return dict(doc, tests=tests, gaps=gaps, diagnostics=diagnostics)


def render_summary(report: dict) -> str:
    """Limit both the number of rows and the size of each untrusted field."""
    report = presentation(report)
    status = report.get("status", "incomplete")
    pr = " " + _inline(f"#{report['number']}", 12) if report.get("number") else ""
    lines = [f"## EnvCert · PR test review{pr} · {_inline(status)}", "",
             f"**Advisory only** · {_inline(report.get('title', ''))}", ""]
    lines.extend("- " + _inline(reason, 180) for reason in report.get("reasons", [])[:2])
    if status != "skipped":
        gaps = report.get("gaps", [])
        if gaps:
            lines.extend(["", "**Needs attention**", ""])
            lines.extend("- " + _inline(gap, 220) for gap in gaps[:4])
            if len(gaps) > 4:
                lines.append(f"- {len(gaps) - 4} more in the report")
        tests = report.get("tests", [])
        if tests:
            lines.extend(["", "| PR test | Base | Patch |", "|---|---|---|"])
            for row in sorted(tests, key=lambda t: t["head"] == "pass")[:8]:
                lines.append(f'| {_inline(row["name"])} | {_inline(row["base"])} | {_inline(row["head"])} |')
            if len(tests) > 8:
                lines.extend(["", f"Showing 8 of {len(tests)} tests."])
        else:
            lines.extend(["", "No PR test results."])
        counts = Counter(v["status"] for v in report.get("variants", []))
        breakdown = _variant_counts(counts)
        lines.extend(["", "**Variants** · " + breakdown, ""])
        agent = report.get("agent", {})
        lines.append(f'**Test generation** · {_inline(agent.get("status", "disabled"))}')
        if agent.get("status") == "error":
            lines.append(_inline(agent.get("detail", ""), 180))
        for item in report.get("suggestions", [])[:3]:
            count = len(item.get("kills", []))
            caught = f' · caught {count} variant{"s" if count > 1 else ""} on rerun' if count else ""
            lines.append(f'- {_inline(item["status"])} · {_inline(item["title"])}{caught}')
        lines.extend(["", "Open `review.html` from the run artifacts for evidence and `review.json` for raw results."])
    lines.append("")
    return "\n".join(lines)


def _badge(status: str) -> str:
    tone = {
        "pass": "ok", "confirmed": "ok", "killed": "ok", "completed": "ok",
        "fail": "bad", "failed": "bad", "error": "bad",
        "survived": "warn", "incomplete": "warn", "unverified": "warn", "unknown": "warn",
    }.get(status, "muted")
    text = {"killed": "Caught by PR tests", "survived": "Missed by PR tests"}.get(status, status)
    return f'<span class="badge {tone}">{_html(text)}</span>'


def _details(detail: str) -> str:
    return f'<details><summary>Evidence</summary><pre>{_html(detail)}</pre></details>' if detail else ""


def _test_table(tests: list[dict]) -> str:
    if not tests:
        return '<p>No PR test results recorded.</p>'
    rows = "".join(
        f'<tr><th scope="row"><code>{_html(t["name"])}</code>'
        f'{_badge(t["change"]) if t.get("change") in ("added", "modified") else ""}{_details(t.get("detail", ""))}</th>'
        f'<td>{_badge(t["base"])}</td><td>{_badge(t["head"])}</td></tr>'
        for t in tests
    )
    return ('<table aria-label="PR test outcomes"><thead><tr><th>Test</th><th>Base</th>'
            f'<th>Patch</th></tr></thead><tbody>{rows}</tbody></table>')


def _variant_table(variants: list[dict]) -> str:
    if not variants:
        return '<p>No variants recorded.</p>'
    counts = Counter(v["status"] for v in variants)
    order = ("survived", "unknown", "killed", "equivalent")
    totals = _variant_counts(counts)
    note = " A miss alone does not prove the variant behaves differently on valid inputs." if counts["survived"] else ""
    rows = [f'<p>{totals}.{note}</p>']
    for v in sorted(variants, key=lambda v: order.index(v["status"]) if v["status"] in order else len(order)):
        evidence = "\n\n".join(filter(None, (v.get("detail"), v.get("change"))))
        rows.append(
            f'<article><div class="split"><h3>{_html(v["description"])}</h3>{_badge(v["status"])}</div>'
            f'<code>{_html(v["target"])} · {_html(v["id"])}</code>{_details(evidence)}</article>'
        )
    return "".join(rows)


def _suggestion(item: dict) -> str:
    kills = "".join(f'<li><code>{_html(k)}</code></li>' for k in item.get("kills", []))
    results = (f'<p class="rerun">Base {_badge(item.get("base", "missing"))} '
               f'Patch {_badge(item.get("head", "missing"))}</p>')
    if kills:
        results += f'<strong>Variants caught on rerun</strong><ul>{kills}</ul>'
    if item.get("detail"):
        results += f'<p class="detail">{_html(item["detail"])}</p>'
    code = f'<pre class="source"><code>{_html(item["code"])}</code></pre>' if item.get("code") else ""
    return (
        f'<article><div class="split"><h3>{_html(item["title"])}</h3>{_badge(item["status"])}</div>'
        f'<p>{_html(item.get("rationale", ""))}</p>{code}{results}</article>'
    )


def render_html(report: dict) -> str:
    """Keep PR, test and model content exclusively in escaped text nodes."""
    report = presentation(report)
    status = report.get("status", "incomplete")
    title = _html(report.get("title") or "Pull request test review")
    number = _html(report.get("number", "—"))
    issues = ", ".join(f"#{_html(i)}" for i in report.get("issues", []))
    scope = f"PR #{number}" + (f" &nbsp; / &nbsp; Linked to {issues}" if issues else "")
    base, head = (_html(report.get(key, "")[:10] or "—") for key in ("base", "head"))
    reasons = " · ".join(_html(r) for r in report.get("reasons", []))
    page = [f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EnvCert · PR #{number} · {title}</title><style>{_CSS}</style></head>
<body><header><div class="wrap">
<div class="split"><div class="brand"><i aria-hidden="true"></i>EnvCert <span>Test review</span></div>
<div class="advisory">Advisory only</div></div>
<div class="meta">{scope} &nbsp; · &nbsp; {_html(status)}</div>
<h1>{title}</h1>
<div class="split"><div>{reasons}</div><code>Base {base} &nbsp; → &nbsp; Patch {head}</code></div>
</div></header><main class="wrap">"""]
    if status != "skipped":
        tests, variants = report.get("tests", []), report.get("variants", [])
        suggestions = report.get("suggestions", [])
        stats = [
            ("Failed on base", sum(t["base"] == "fail" for t in tests), len(tests)),
            ("Passed on patch", sum(t["head"] == "pass" for t in tests), len(tests)),
            ("Missed by PR tests", sum(v["status"] == "survived" for v in variants), len(variants)),
            ("Confirmed suggestions", sum(s["status"] == "confirmed" for s in suggestions), len(suggestions)),
        ]
        diagnostics = "".join(_details(t["name"] + " · " + t.get("detail", "")) for t in report["diagnostics"])
        if diagnostics:
            diagnostics = "<h3>Collection and runner diagnostics</h3>" + diagnostics
        page.append('<div class="stats panel">')
        for label, count, total in stats:
            result = f'{count}<small> / {total}</small>' if total else "—"
            page.append(f'<div><b>{result}</b>{label}</div>')
        page.append("</div>")
        if report.get("gaps"):
            gaps = "".join(f"<li>{_html(g)}</li>" for g in report["gaps"])
            page.append(f'<section class="attention panel"><h2>Needs attention</h2><ul>{gaps}</ul></section>')
        agent = report.get("agent", {})
        page.append(f"""<div class="columns"><div>
<section class="panel"><h2>PR tests</h2>{_test_table(tests)}{diagnostics}</section>
<section class="panel"><h2>Variants against PR tests</h2>{_variant_table(variants)}</section>
</div><div><section class="panel">
<div class="split"><h2>Suggested tests</h2>{_badge(agent.get("status", "disabled"))}</div>
<p>Generation · {_html(agent.get("detail", "") or "No details recorded.")}</p>""")
        if suggestions:
            page.append('<p>Check each expectation against the issue or specification before adopting it.</p>')
            page.extend(_suggestion(item) for item in suggestions)
        else:
            page.append("<p>No proposed cases.</p>")
        page.append('</section><section class="panel"><h2>Review scope</h2><dl>')
        for key, label in (("targets", "Functions"), ("test_files", "Test files"), ("packs", "Packs")):
            items = "".join(f"<dd><code>{_html(item)}</code></dd>" for item in report.get(key, []))
            page.append(f'<dt>{label}</dt>{items or "<dd>None recorded</dd>"}')
        for target, contract in report.get("contracts", {}).items():
            page.append(f'<dt>{_html(target)}</dt><dd>{_html(contract)}</dd>')
        page.append(f'<dt>Runner</dt><dd>{_html(report.get("runner", "—"))}</dd></dl></section></div></div>')
    page.append("</main><footer class=\"wrap\">EnvCert · Test quality advice only. Passing checks do not certify the patch.</footer></body></html>")
    return "\n".join(page)


_CSS = """
:root{--ink:#12243a;--muted:#536477;--line:#dbe2e6;--teal:#007064;--mono:ui-monospace,SFMono-Regular,Consolas,monospace}
*{box-sizing:border-box;min-width:0}
body{margin:0;color:var(--ink);background:#f3f6f7;font:15px/1.5 system-ui,sans-serif;overflow-wrap:anywhere}
.wrap{width:min(1130px,92%);margin:auto}
header{color:#c3d3df;background:var(--ink);padding:24px 0 68px;font-size:14px}
.split,.brand,.rerun{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.split{justify-content:space-between}
.brand{color:white;font-size:20px;font-weight:700;letter-spacing:-.04em}
.brand i{width:22px;height:19px;background:linear-gradient(#65e6cf 25%,transparent 25% 38%,#65e6cf 38% 62%,transparent 62% 75%,#65e6cf 75%);transform:skew(-14deg)}
.brand span{border-left:1px solid #50617a;padding-left:12px;font-size:14px;color:#c3d3df;letter-spacing:0;font-weight:500}
.meta,.advisory,dt,thead{font-size:11px;text-transform:uppercase;letter-spacing:.09em;font-weight:700}
.advisory{padding:5px 10px;border:1px solid #567686;color:#abf5e7;border-radius:5px}
.meta{margin-top:32px;color:#65e6cf}
h1,h2,h3,p,dl,dd,pre,ul{margin:0}
h1,h2,h3{line-height:1.3;letter-spacing:-.025em}
h1{font-size:clamp(25px,3vw,36px);margin:7px 0 12px;color:white}
h2{font-size:20px}
h3{font-size:16px;flex:1 1 54%}
code,pre{font:13px/1.55 var(--mono)}
.panel{margin-bottom:20px;background:white;padding:24px;border:1px solid var(--line);border-radius:12px;box-shadow:0 2px 4px #14283b04}
.stats{display:grid;grid-template-columns:repeat(4,1fr);padding:20px 0;margin-top:-42px;color:var(--muted);font-size:14px}
.stats div{padding:0 24px}
.stats div+div{border-left:1px solid var(--line)}
.stats b{display:block;font-size:30px;color:var(--ink);line-height:1.25;font-variant-numeric:tabular-nums}
.stats small{color:var(--muted);font-size:18px;font-weight:500}
.attention{background:#fff8e8;border-color:#efd7a1;padding-block:18px;color:#694006}
.attention h2{font-size:17px}
ul{margin-top:8px;padding-left:20px}
li+li{margin-top:5px}
.columns{display:grid;grid-template-columns:1.22fr 1fr;gap:20px}
p,article>code,dt,footer{color:var(--muted)}
p,dt{margin-top:12px}
table{width:100%;border-spacing:0;margin-top:16px;text-align:left;table-layout:fixed}
th,td{padding:12px 0;border-bottom:1px solid var(--line);vertical-align:top}
td,thead th+th{width:20%;text-align:right}
thead th{padding:6px 0;color:var(--muted)}
tbody th{font-weight:500}
tbody th .badge{padding:1px 5px;font-size:10px;margin-left:5px}
tbody tr:last-child>*{border:none;padding-bottom:0}
.badge{display:inline-block;border-radius:5px;padding:3px 8px;font:650 12px/1.45 system-ui,sans-serif;background:#edf1f5;color:#455368}
.ok{color:#006454;background:#dcf7ef}
.bad{color:#982740;background:#ffe8ed}
.warn{color:#834905;background:#ffefca}
details{margin-top:6px}
summary{color:var(--teal);font-size:13px;cursor:pointer}
article{margin-top:18px;border-top:1px solid var(--line);padding-top:18px}
article>code{display:block;margin-top:4px}
pre,.detail{white-space:pre-wrap}
pre{margin-top:8px;background:#f3f6f7;border-radius:7px;padding:12px;max-height:24rem;overflow:auto}
.source{background:#16293c;color:#defff9;margin:14px 0;padding:16px}
.rerun{gap:8px;margin-bottom:12px}
footer{padding:8px 0 30px;text-align:center;font-size:13px}
@media(max-width:850px){.columns{display:block}.stats div{padding:0 14px}}
@media(max-width:600px){
  .stats{grid-template-columns:1fr 1fr;row-gap:16px;font-size:13px}
  .stats div:nth-child(3){border:none}
  section.panel{padding:16px}
  .brand span{display:none}
  td,thead th+th{width:26%}
  .badge{padding-inline:5px}
}
@media print{
  header,.source{background:white}
  header,.brand,.meta,.advisory,h1,.source{color:black}
  .columns{display:block}
  article,tr{break-inside:avoid}
  pre{max-height:none}
}
"""
