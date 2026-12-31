"""Offline checks for historical OMP authorization, isolation and attribution."""
from __future__ import annotations

from http.client import HTTPConnection
import json
import os
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import time
import unittest
from unittest.mock import patch

from envcert.dashboard import coverage, github, history, local_omp, openrouter, test_pr
from envcert.dashboard.store import Store
from envcert.review import engine, sandbox

CONFIG = local_omp.configuration("local/example", 8792)
BASE, HEAD, IMAGE = "b" * 40, "c" * 40, "sha256:" + "d" * 64
TREE = {"src/seat.py": "def fits(x): return x >= 5\n", "test_a.py": "def test_a(): assert True\n"}
CASE = dict(title="Exact limit", rationale="Inclusive", code="from seat import fits\ndef test_limit(): assert fits(5)")
CONFIRM = dict(name="owner/repo", head=HEAD, omp=CONFIG)


def measurement():
    variants = [dict(id=f"0{i} · " + m["id"], target="src/seat.py:fits", status=status,
                     description=m["description"], change="comparison")
                for i, (m, status) in enumerate(zip(engine.generate_mutants(TREE["src/seat.py"], "fits", max_mutants=6),
                                                  ["survived", "survived", "unknown", "killed"]), 1)]
    return dict(schema=1, repository="owner/repo", number=12, title="Seat limit", historical={"image": IMAGE},
                base=BASE, head=HEAD, stage="measure", status="reviewed", issues=[], tests=[], test_files=["test_a.py"],
                variants=variants, gaps=[], suggestions=[], agent={"status":"disabled"})


class LocalOMP(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "state.db")
        snap = dict(name="owner/repo", identity="R1", prs=[dict(number=12, title="Seat limit", state="merged",
                    labels=[], issues=[], updated_at="2026-03-01T00:00:00Z", head=HEAD, additions=3, deletions=1)])
        with patch.object(github, "history", return_value=snap), patch.object(github, "artifacts", return_value=([], [])):
            self.rid, _ = self.store.connect(snap["name"])
        self.runner = history.History(self.store, "python", CONFIG)

    def run_job(self, data):
        self.runner.start(self.rid, 12, data)
        for _ in range(200):
            job, = self.runner.status()["jobs"]
            if not job["active"]:
                return job
            time.sleep(.01)
        self.fail("worker did not finish")

    def test_only_confirmed_measurements_and_fixed_model(self):
        doc = measurement()
        self.store.ingest(self.rid, dict(doc, title="import"))
        rid = self.store.save_history(self.rid, doc)
        for data in [dict(CONFIRM, omp={}), dict(CONFIRM, omp=dict(CONFIG, port=1234)),
                     dict(CONFIRM, measurement=1), dict(CONFIRM, measurement=True),
                     dict(CONFIRM, measurement=rid, prompt="extra"), dict(CONFIRM, head=BASE)]:
            with self.assertRaises(ValueError):
                self.runner.start(self.rid, 12, data)
        with self.assertRaises(ValueError):
            history.History(self.store, "python").start(self.rid, 12, CONFIRM)
        for model, port in (("../model", 8792), ("--command", 8792), ("ok", 65536)):
            with self.assertRaises(ValueError):
                local_omp.configuration(model, port)

    def test_auto_skips_without_misses_and_keeps_measurement_on_failure(self):
        with patch.object(history, "measure", return_value=dict(measurement(), variants=[])), \
                patch.object(history, "generate") as generate:
            self.assertEqual(self.run_job(CONFIRM)["run"], 1)
            generate.assert_not_called()
        with patch.object(history, "measure", return_value=measurement()), \
                patch.object(history, "generate", side_effect=ValueError("invalid response")):
            job = self.run_job(CONFIRM)
            self.assertEqual(job["error"], "invalid response")
            self.assertEqual(self.store.measurement(self.rid, 12, HEAD, job["run"]), measurement())

    def test_replay_filters_context_and_counts_a_variant_once(self):
        original = measurement()
        rid = self.store.save_history(self.rid, original)
        self.store.ingest(self.rid, dict(original, title="manual answer must stay private", stage="replay"))
        results = iter(["pass","error","fail","error", "pass","error","fail","pass","fail"])

        def score(tree, request, image):
            self.assertEqual(image, IMAGE)
            return {"test_envcert_suggestion.test_limit": [next(results), ""]}

        with patch.object(history, "_revisions", return_value=({}, BASE, HEAD)), \
                patch.object(history, "_image", return_value=IMAGE), patch.object(history, "_fetch"), \
                patch.object(engine.source, "snapshot", side_effect=[TREE, {}]), \
                patch.object(local_omp, "generate", return_value=([CASE]*3, "digest")) as provider, \
                patch.object(sandbox, "run", side_effect=score) as tests:
            job = self.run_job(dict(CONFIRM, measurement=rid))
        self.assertTrue(job.get("generated"), job)
        context = provider.call_args.args[0]
        self.assertNotIn("manual answer", json.dumps(context))
        self.assertEqual(context["targets"]["src/seat.py:fits"]["module"], "seat")
        self.assertEqual(len(context["missed_variants"]), 2)
        self.assertEqual(tests.call_count, 9)
        doc = self.store.run(job["run"])
        self.assertEqual(self.store.run(rid), original)
        self.assertEqual(doc["agent"]["caught"], 1)
        self.assertEqual(doc["agent"]["missed"], 2)
        self.assertEqual(doc["suggestions"][-1]["status"], "failed")
        self.assertFalse(doc["suggestions"][-1]["variants"])
        self.assertEqual(self.store.state()["repos"][0]["prs"][0]["runs"][0]["source"], "Local OMP")
        with self.assertRaises(ValueError):
            self.store.measurement(self.rid, 12, HEAD, job["run"])

    def test_replay_saved_assertions_never_calls_model_or_executes_module_body(self):
        doc = measurement()
        rid = self.store.save_history(self.rid, doc)
        code = "raise RuntimeError('untrusted')\ndef test_old():\n    assert fits(5) == True\n    assert fits(6) == False"
        replay = dict(doc, stage="replay", suggestions=[dict(CASE, code=code, status="failed")],
                      agent=dict(protocol="assertions-v2", measurement=rid, model="local", caught=0,
                                 context_sha256="original"))
        previous = self.store.save_history(self.rid, replay)
        with self.assertRaises(ValueError):
            self.store.saved_assertions(self.rid, 12, rid+1, previous)
        with self.assertRaises(ValueError):
            self.store.saved_assertions(self.rid, 12, rid, rid)
        with patch.object(history, "_revisions", return_value=({}, BASE, HEAD)), \
                patch.object(history, "_image", return_value=IMAGE), patch.object(history, "_fetch"), \
                patch.object(engine.source, "snapshot", side_effect=[TREE, {}]), \
                patch.object(local_omp, "generate") as provider, \
                patch.object(sandbox, "run", return_value={"error":["error","bad setup"]}):
            job = self.run_job(dict(name=CONFIRM["name"], head=HEAD, measurement=rid, saved=previous))
        provider.assert_not_called()
        result = self.store.run(job["run"])
        self.assertEqual(result["agent"]["generated_by"], previous)
        self.assertEqual(len(result["suggestions"]), 2)
        for item in result["suggestions"]:
            self.assertNotIn("RuntimeError", item["code"])
            self.assertEqual(item["code"].count("assert "), 1)

    def test_drift_fails_before_generation(self):
        report = measurement()
        report["variants"][0]["id"] = "01 · changed"
        with patch.object(engine.source, "snapshot", side_effect=[TREE, {}]), \
                self.assertRaisesRegex(ValueError, "reproduced"):
            local_omp.prepare(report, Path("."), "", [])

    def test_missed_input_and_covered_calls_guide_generation_before_limit(self):
        doc = measurement()
        doc["variants"][0]["witness"] = "fits(4) returned False on the patch and True on the variant."
        doc["variants"][1]["status"] = "killed"
        doc["variants"][1]["witness"] = "fits(99) returned True on the patch and False on the variant."
        head = dict(TREE, **{"test_a.py": """from seat import fits
def test_basics():
    assert not fits(0)
    assert fits(5) is True
    assert fits(8) == True
""", "tests/test_old.py": "from seat import fits as ok\ndef test_old(): assert ok(1000)"})
        reply = b"""assert fits(0) is False
assert fits(5) == True
assert fits(8) is True
assert fits(1000) == True
assert fits(4) is False
assert fits(4) == False
"""
        def model(argv, **options):
            ctx = json.loads(options["input"])
            self.assertEqual(ctx["already_tested_calls"], ["fits(0)", "fits(5)", "fits(8)"])
            self.assertNotIn("1000", str(ctx))
            self.assertNotIn("fits(99)", str(ctx))
            variant, = ctx["missed_variants"]
            self.assertEqual(variant["priority_call"], "fits(4)")
            self.assertEqual(variant["observed"], {"patch": "False", "variant": "True"})
            return CompletedProcess(argv, 0, reply)

        def score(test, *args):
            self.assertIn("def test_fits_regression_1():", test["code"])
            self.assertIn("assert fits(4) is False", test["code"])
            return dict(test, kills=[doc["variants"][0]["id"]], status="confirmed", head="pass")

        with patch.object(engine.source, "snapshot", side_effect=[head, TREE]), \
                patch.object(local_omp.shutil, "which", return_value="omp"), \
                patch("subprocess.run", side_effect=model), patch.object(engine, "_suggestion", side_effect=score) as run:
            result = local_omp.follow_up(doc, 1, Path("."), "At least five", [], CONFIG, lambda _: None)
        run.assert_called_once()
        self.assertEqual(result["agent"]["duplicates_skipped"], 5)
        self.assertEqual(result["agent"]["caught"], 1)
        self.assertEqual(result["variants"], doc["variants"])

    def test_no_oracle_or_automatic_retry_when_every_case_is_a_duplicate(self):
        doc = measurement()
        doc["variants"][0]["witness"] = "fits(-1) returned 'private text' on the patch and 1 on the variant."
        head = {**TREE, "test_a.py": "import seat as s\ndef test_one(): assert s.fits(5)"}
        with patch.object(engine.source, "snapshot", side_effect=[head, TREE]), \
                patch.object(local_omp.shutil, "which", return_value="omp"), \
                patch("subprocess.run", return_value=CompletedProcess([], 0, b"assert fits(5) is True")) as provider, \
                patch.object(engine, "_suggestion") as run:
            result = local_omp.follow_up(doc, 1, Path("."), "", [], CONFIG, lambda _: None)
        provider.assert_called_once()
        payload = provider.call_args.kwargs["input"]
        self.assertNotIn(b"private text", payload)
        self.assertIn(b"fits(-1)", payload)
        self.assertIn(b"existing_test_excerpts", payload)
        run.assert_not_called()
        self.assertEqual(result["suggestions"], [])
        self.assertEqual(result["agent"]["caught"], 0)
        self.assertIn("Skipped 1 duplicate", result["agent"]["detail"])

    def test_duplicate_matching_preserves_new_conditions_and_distinct_modules(self):
        targets = {"src/seat.py:fits": {"module":"seat", "validation":None}}
        existing = coverage.Inventory({"test_checks.py": """from seat import fits as ok
class Tests:
    def test_borders(self):
        self.assertEqual(ok(5), True)
        self.assertFalse(ok(1))
        assert 8 == ok(6)
        assert ok(7) != None
        assert ok(x)
""", "test_other.py": "from other import fits\ndef test_else(): assert fits(9)",
                                       "test_unsupported.py": "from seat import fits\ndef test_x("}, targets)
        proposals = local_omp.assertions("""assert fits(5) is True
assert fits(1) == False
assert fits(6) == 8
assert fits(7) == True
assert fits(9) is True
""", targets, existing)
        self.assertEqual(existing.skipped, 3)
        self.assertEqual([p["code"].splitlines()[-1].strip() for p in proposals],
                         ["assert fits(7) == True", "assert fits(9) is True"])

    def test_only_literal_assertions_on_known_targets_are_wrapped(self):
        targets = {"src/seat.py:fits": {"module":"seat", "validation":"ValueError"}}
        result, acceptance = local_omp.assertions("""
from os import environ
assert fits(5) == True
assert accepts(fits, 4)
assert fits(danger()) == True
assert fits(5) == True, danger()
assert unknown(6) == True
assert fits(5) == True
""", targets)
        self.assertIn("except ValueError:", acceptance["code"])
        self.assertNotIn("except", result["code"])
        self.assertEqual(result["code"].count("assert fits(5)"), 1)
        self.assertIn("assert accepts(fits, 4)", acceptance["code"])
        for word in ("danger", "unknown", "environ"):
            self.assertNotIn(word, result["code"])
        self.assertEqual(local_omp.assertions("[]", targets), [])
        with self.assertRaisesRegex(ValueError,"no supported assertions"):
            local_omp.assertions("assert accepts(fits, 5)", {"seat.py:fits":{"module":"seat"}})

    def test_changed_rejection_guard_gets_its_own_acceptance_check(self):
        code = """import argparse
def parse(value):
    if int(value) < 7:
        raise argparse.ArgumentTypeError('expected seven or more')
    return int(value)
"""
        path = "src/number.py"
        target = path + ":parse"
        variants = engine.generate_mutants(code, "parse", max_mutants=6)
        doc = measurement()
        doc["variants"] = [dict(id="01 · " + m["id"], target=target, status="survived", change=m["description"])
                           for m in variants if "boundary_shift" in m["id"] and "< 8" in m["source"]]
        self.assertEqual(len(doc["variants"]), 1)
        head = {**TREE, path: code}
        reply = b"assert parse('7') == 7"
        with patch.object(engine.source, "snapshot", side_effect=[head, TREE]), \
                patch.object(local_omp.shutil, "which", return_value="omp"), \
                patch("subprocess.run", return_value=CompletedProcess([], 0, reply)) as provider, \
                patch.object(engine, "_suggestion", side_effect=lambda test, *_: dict(test, head="pass", kills=[])):
            result = local_omp.follow_up(doc, 1, Path("."), "Accept seven", [], CONFIG, lambda _: None)
        provider.assert_called_once()
        context = json.loads(provider.call_args.kwargs["input"])
        self.assertTrue(context["targets"][target]["acceptance_required"])
        self.assertIn("assert accepts(parse,", context["missed_variants"][0]["valid_input_check"])
        acceptance, value = result["suggestions"]
        self.assertIn("EnvCert added", acceptance["rationale"])
        self.assertIn("except argparse.ArgumentTypeError:", acceptance["code"])
        self.assertIn("assert accepts(parse, '7')", acceptance["code"])
        self.assertIn("assert parse('7') == 7", value["code"])
        self.assertNotIn("except", value["code"])
        _, module, symbols = test_pr._module(result, [0, 1])
        self.assertEqual(len(symbols), 2)
        self.assertIn("assert accepts(parse, '7')", module)
        self.assertIn("assert parse('7') == 7", module)
        if image := os.getenv("ENVCERT_TEST_PYTEST_IMAGE"):
            for implementation, expected in [
                (code, ["pass", "pass"]),
                (code.replace("< 7", "< 8"), ["fail", "error"]),
                (code.replace("return int(value)", "return 0"), ["pass", "fail"]),
                ("def parse(value): raise RuntimeError()", ["error", "error"]),
            ]:
                files = {"number.py": implementation, "test_input.py": module}
                results = engine._tests(files, ["test_input.py"], image)
                self.assertEqual([results["test_input." + name][0] for name in symbols], expected)
        # An old equality-only run must stay equality-only on replay.
        old, = local_omp.assertions(reply.decode(), context["targets"])
        self.assertNotIn("accepts", old["code"])
        doc["variants"][0]["id"] = "01 · " + next(m["id"] for m in variants if "return_none" in m["id"])
        with patch.object(engine.source, "snapshot", side_effect=[head, TREE]):
            unrelated, *_ = local_omp.prepare(doc, Path("."), "", [])
        self.assertNotIn("acceptance_required", unrelated["targets"][target])
        self.assertNotIn("valid_input_check", unrelated["missed_variants"][0])

    def test_acceptance_is_bounded_and_never_double_generated(self):
        targets = {"seat.py:fits": dict(module="seat", validation="ValueError", acceptance_required=True)}
        def generate(raw, existing=""):
            inventory = coverage.Inventory({"test_a.py": existing}, targets)
            return local_omp.assertions(raw, targets, inventory, add_acceptance=True)

        explicit = "assert accepts(fits, 7)"
        value = "assert fits(7) == 7"
        checks = generate("\n".join([value, explicit, explicit]))
        self.assertEqual(len(checks), 2)
        self.assertIn("OMP requested", checks[1]["rationale"])
        old = "from seat import fits as check\ndef test_ok(): assert accepts(check, 7)"
        single, = generate(value, old)
        self.assertIn(value, single["code"])
        checks = generate("\n".join(f"assert fits(n={n}) == {n}" for n in range(4)))
        self.assertEqual(len(checks), 3)
        self.assertIn("assert accepts(fits, n=0)", checks[0]["code"])
        self.assertIn("except ValueError:", checks[0]["code"])
        self.assertIn("assert fits(n=0) == 0", checks[1]["code"])
        self.assertEqual(generate("[]"), [])
        for raw in ("assert fits(other()) == 1", "assert fits(**{}) == 1", "assert accepts(fits, bad())",
                    "assert accepts(fits, ...)"):
            with self.assertRaisesRegex(ValueError, "no supported"):
                generate(raw)

    def test_cli_isolated_and_invalid_response_rejected(self):
        def invoke(argv, **kwargs):
            self.assertIn("--no-tools", argv)
            self.assertIn("--no-session", argv)
            self.assertNotIn("private-data", str(argv))
            self.assertIn(b"private-data", kwargs["input"])
            self.assertEqual(set(kwargs["env"]), {"HOME", "PATH", "NO_COLOR"})
            config = Path(kwargs["cwd"]) / ".omp/agent/models.yml"
            self.assertEqual(json.loads(config.read_text())["providers"]["envcert"]["baseUrl"],
                             "http://127.0.0.1:8792/v1")
            return CompletedProcess(argv, 0, b"assert fits(5) == True")

        with patch.object(local_omp.shutil, "which", return_value="omp"), \
                patch.dict(os.environ, GH_TOKEN="must never propagate"), patch("subprocess.run", side_effect=invoke):
            context = {"input":"private-data", "targets":{"src/seat.py:fits":{"module":"seat"}}}
            self.assertIn("assert fits(5) == True", local_omp.generate(context, CONFIG)[0][0]["code"])
        with patch.object(local_omp.shutil, "which", return_value="omp"), \
                patch("subprocess.run", return_value=CompletedProcess([], 0, b"not json")), \
                self.assertRaisesRegex(ValueError, "no supported assertions"):
            local_omp.generate(context, CONFIG)

    def test_includes_only_literal_regular_expressions_referenced_by_target(self):
        text = """
FORMAT = re.compile(r'ticket-([0-9]+)')
UNUSED = re.compile('other')
DYNAMIC = re.compile(fetch())
def find(label):
    return FORMAT.match(label) or DYNAMIC.match(label)
"""
        node = engine.source.functions(text)["find"]
        self.assertEqual(local_omp._patterns(text, node), {"FORMAT": "ticket-([0-9]+)"})

    def test_paid_confirmation_is_single_use_even_after_restart(self):
        request = dict(CONFIRM, omp=openrouter.CONFIG)
        self.runner = history.History(self.store, "python", openrouter.CONFIG, "fake-key")
        with self.assertRaisesRegex(ValueError, "Confirm a new paid"):
            self.runner.start(self.rid, 12, request)
        request["confirmation"] = "aabbccdd-1234-4321-8abc-123456789abc"
        with patch.object(history, "measure", side_effect=ValueError("interrupted")):
            self.assertEqual(self.run_job(request)["error"], "interrupted")
        restarted = history.History(Store(self.store.path), "python", openrouter.CONFIG, "fake-key")
        with self.assertRaisesRegex(ValueError, "already used"):
            restarted.start(self.rid, 12, request)

    def test_openrouter_config_is_explicit_and_key_stays_private(self):
        runner = history.History(self.store, "python", openrouter.CONFIG, "fake-key")
        self.assertEqual(runner.status()["omp"], {"provider": "openrouter", "model": openrouter.MODEL})
        self.assertNotIn("fake-key", json.dumps(runner.status()))
        with self.assertRaisesRegex(ValueError, "Confirm"):
            runner.start(self.rid, 12, CONFIRM)
        with self.assertRaisesRegex(ValueError, "Confirm"):
            self.runner.start(self.rid, 12, dict(CONFIRM, omp=openrouter.CONFIG))
        for prompt in ["x" * 18001, "fake-key", "ghp_" + "0" * 20]:
            with self.assertRaises(ValueError), openrouter.session("fake-key", "system", prompt):
                self.fail("unsafe prompt accepted")

    def test_one_authenticated_tool_free_request_per_approval(self):
        with patch.object(openrouter, "_complete", return_value=("assert fits(5) == True", {"cost": 0.002})) as call, \
                openrouter.session("fake-key", "system", "context") as (port, token, receipt):
            def post(auth=token, prompt="context", **extras):
                body = dict(model=openrouter.MODEL, messages=[
                    dict(role="system", content="system private workstation metadata"),
                    dict(role="user", content=[dict(text="private path"), dict(text=prompt)])], **extras)
                conn = HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.request("POST", "/v1/chat/completions", json.dumps(body),
                                 {"Authorization": "Bearer " + auth})
                    result = conn.getresponse()
                    return result.status, result.read()
                finally:
                    conn.close()

            self.assertEqual(post("anything")[0], 403)
            self.assertEqual(post(tools=["unsafe"])[0], 400)
            self.assertEqual(post(prompt="other")[0], 400)
            call.assert_not_called()
            status, body = post()
            self.assertEqual(status, 200)
            self.assertIn(b"assert fits(5)", body)
            self.assertNotIn(b"fake-key", body)
            self.assertEqual(receipt, {"usage": {"cost": 0.002}})
            self.assertEqual(post()[0], 403)
            call.assert_called_once_with("fake-key", [
                dict(role="system", content="system"), dict(role="user", content="context")])

    def test_openrouter_exact_model_limits_and_failure(self):
        with patch.object(openrouter, "HTTPSConnection") as factory:
            conn = factory.return_value
            res = conn.getresponse.return_value
            res.status = 200
            res.read.return_value = json.dumps(dict(model=openrouter.MODEL,
                choices=[dict(finish_reason="stop", message=dict(content="[]"))],
                usage=dict(cost=.0005, other="private"))).encode()
            self.assertEqual(openrouter._complete("fake-key", []), ("[]", {"cost": .0005}))
            factory.assert_called_once_with("openrouter.ai", timeout=120)
            method, path, raw, headers = conn.request.call_args.args
            self.assertEqual((method, path), ("POST", "/api/v1/chat/completions"))
            self.assertNotIn(b"fake-key", raw)
            self.assertEqual(headers["Authorization"], "Bearer fake-key")
            data = json.loads(raw)
            self.assertEqual(data["model"], "moonshotai/kimi-k3.2-flash")
            self.assertEqual(data["max_tokens"], 3072)
            self.assertEqual(data["provider"], dict(zdr=True, only=["modal"], data_collection="deny",
                             allow_fallbacks=False, max_price=dict(prompt=.3, completion=1.2, request=0)))
            res.read.return_value = b'{"model":"substitute"}'
            with self.assertRaisesRegex(ValueError, "different model"):
                openrouter._complete("fake-key", [])
            res.status = 402
            with self.assertRaisesRegex(ValueError, "HTTP 402"):
                openrouter._complete("fake-key", [])
