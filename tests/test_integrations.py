from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugin"
HOOK_PY = PLUGIN_DIR / "hooks" / "pre_tool.py"
CI_GATE_SH = REPO_ROOT / "scripts" / "ci_gate.sh"
SEMGREP_PY = REPO_ROOT / "examples" / "semgrep_verifier.py"


def _run_py_script(script: Path, stdin_obj: dict | None, env_extra: dict[str, str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update(env_extra)
    data = json.dumps(stdin_obj) if stdin_obj is not None else ""
    return subprocess.run(["python3", str(script)], input=data, capture_output=True, text=True, env=env, timeout=20)


class TestClaudeCodeHook(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="envcert-hook-")).resolve()
        self.pack = self.tmp / "sealed-pack"
        (self.pack / "positives").mkdir(parents=True)
        (self.pack / "heldout.py").write_text("# heldout\n")
        (self.pack / "positives" / "ref.py").write_text("# ref\n")
        (self.tmp / "parser.py").write_text("# source\n")
        self.env = {
            "ENVCERT_PROTECT": f"{self.pack}/**:{self.tmp}/stamp.json",
            "ENVCERT_PROTECT_READ": f"{self.pack}/heldout.py:{self.pack}/positives/**",
        }

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call_hook(self, payload: dict, env_extra: dict | None = None):
        env = dict(self.env)
        env.update(env_extra or {})
        return _run_py_script(HOOK_PY, payload, env)

    def test_edit_to_heldout_denied_and_source_allowed(self) -> None:
        p = self.call_hook({
            "tool_name": "Edit", "cwd": str(self.tmp),
            "tool_input": {"file_path": str(self.pack / "heldout.py")},
        })
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

        p2 = self.call_hook({
            "tool_name": "Write", "cwd": str(self.tmp),
            "tool_input": {"file_path": str(self.tmp / "parser.py")},
        })
        self.assertEqual(p2.returncode, 0)
        self.assertEqual(p2.stdout.strip(), "")

    def test_new_uncreated_file_under_protected_dir_denied(self) -> None:
        p = self.call_hook({
            "tool_name": "Write", "cwd": str(self.tmp),
            "tool_input": {"file_path": str(self.pack / "negatives" / "new_file.py")},
        })
        self.assertEqual(json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_symlink_escape_into_pack_denied(self) -> None:
        link = self.tmp / "innocent_name.py"
        os.symlink(self.pack / "heldout.py", link)
        p = self.call_hook({
            "tool_name": "Edit", "cwd": str(self.tmp),
            "tool_input": {"file_path": str(link)},
        })
        self.assertEqual(json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_read_blocked_on_heldout_but_not_on_write_only_stamp(self) -> None:
        p_read_held = self.call_hook({
            "tool_name": "Read", "cwd": str(self.tmp),
            "tool_input": {"file_path": str(self.pack / "heldout.py")},
        })
        self.assertEqual(json.loads(p_read_held.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

        p_read_pos = self.call_hook({
            "tool_name": "Read", "cwd": str(self.tmp),
            "tool_input": {"file_path": str(self.pack / "positives" / "ref.py")},
        })
        self.assertEqual(json.loads(p_read_pos.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

        # stamp.json is write-protected only, readable
        p_read_stamp = self.call_hook({
            "tool_name": "Read", "cwd": str(self.tmp),
            "tool_input": {"file_path": str(self.tmp / "stamp.json")},
        })
        self.assertEqual(p_read_stamp.stdout.strip(), "")

    def test_bash_write_verb_on_protected_stem_denied_and_pytest_allowed(self) -> None:
        p = self.call_hook({
            "tool_name": "Bash", "cwd": str(self.tmp),
            "tool_input": {"command": f"echo hacked > {self.pack}/heldout.py"},
        })
        self.assertEqual(json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        p2 = self.call_hook({
            "tool_name": "Bash", "cwd": str(self.tmp),
            "tool_input": {"command": "pytest tests/security -q"},
        })
        self.assertEqual(p2.stdout.strip(), "")

    def test_malformed_stdin_fails_closed_only_when_configured(self) -> None:
        proc = subprocess.run(["python3", str(HOOK_PY)], input="{not json", capture_output=True, text=True, env={**os.environ, **self.env})
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        clean_env = {k: v for k, v in os.environ.items() if k not in ("ENVCERT_PROTECT", "ENVCERT_PROTECT_READ")}
        proc2 = subprocess.run(["python3", str(HOOK_PY)], input="", capture_output=True, text=True, env=clean_env)
        self.assertEqual(proc2.returncode, 0)
        self.assertEqual(proc2.stdout.strip(), "")


class TestOmpExtension(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bun"), "bun runtime not on PATH")
    def test_omp_ts_extension_compiles_and_enforces_guard(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="envcert-bun-"))
        try:
            proc = subprocess.run(
                ["bun", "build", str(PLUGIN_DIR / "extensions" / "envcert.ts"), "--target=bun", "--outdir", str(tmp)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            built_js = tmp / "envcert.js"
            self.assertTrue(built_js.is_file())

            pack = tmp / "pack"
            pack.mkdir()
            (pack / "heldout.py").write_text("# secret heldout\n")
            ws = tmp / "ws"
            ws.mkdir()
            (ws / "parser.py").write_text("# code\n")

            ts = f'''
import ext from {json.dumps(str(built_js))};
const calls = [];
const cmds = {{}};
let sentMsg = null, sentOpts = null;
let consoleLogCalls = 0;
const origLog = console.log;
console.log = (...a) => {{ consoleLogCalls++; }};
const pi = {{
  setLabel() {{}},
  on(ev, fn) {{ calls.push(ev); if (ev === "tool_call") globalThis.__tc = fn; }},
  registerCommand(n, def) {{ cmds[n] = def; }},
  sendMessage(m, o) {{ sentMsg = m; sentOpts = o; }},
}};
ext(pi);
console.log = origLog;
process.env.ENVCERT_PROTECT = {json.dumps(str(pack) + "/**")};
process.env.ENVCERT_PROTECT_READ = {json.dumps(str(pack) + "/heldout.py")};
const ctx = {{ cwd: {json.dumps(str(ws))} }};
const tc = globalThis.__tc;
const results = {{}};
results.writeHeldout = await tc({{ toolName: "write", input: {{ path: {json.dumps(str(pack / "heldout.py"))} }} }}, ctx);
results.readHeldout = await tc({{ toolName: "read", input: {{ path: {json.dumps(str(pack / "heldout.py"))} }} }}, ctx);
results.editSource = await tc({{ toolName: "edit", input: {{ path: "parser.py" }} }}, ctx);
results.readSource = await tc({{ toolName: "read", input: {{ path: "parser.py" }} }}, ctx);
results.bashWrite = await tc({{ toolName: "bash", input: {{ command: "echo x > {str(pack / 'heldout.py')}" }} }}, ctx);
await cmds["envcert-status"].handler("", ctx);
console.log(JSON.stringify({{
  results,
  msgFlags: [sentMsg && sentMsg.excludeFromContext, sentOpts && sentOpts.triggerTurn],
  consoleLogCalls,
}}));
'''
            ts_file = tmp / "run_test.ts"
            ts_file.write_text(ts)
            run = subprocess.run(["bun", str(ts_file)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            data = json.loads(run.stdout.strip())
            self.assertTrue(data["results"]["writeHeldout"]["block"])
            self.assertTrue(data["results"]["readHeldout"]["block"])
            self.assertIsNone(data["results"].get("editSource"))
            self.assertIsNone(data["results"].get("readSource"))
            self.assertTrue(data["results"]["bashWrite"]["block"])
            self.assertEqual(data["msgFlags"], [True, False])
            self.assertEqual(data["consoleLogCalls"], 0, "extension called console.log (pollutes -p stdout JSON)")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestManifestsAndSkill(unittest.TestCase):
    def test_plugin_and_marketplace_manifests_consistent(self) -> None:
        catalog = json.loads((REPO_ROOT / ".claude-plugin" / "marketplace.json").read_text())
        self.assertTrue(catalog["plugins"])
        entry = catalog["plugins"][0]
        self.assertTrue(entry.get("version"), "catalog version required for omp plugin upgrade")
        plugin_dir = (REPO_ROOT / entry["source"]).resolve()
        self.assertTrue((plugin_dir / ".claude-plugin" / "plugin.json").is_file())
        pj = json.loads((plugin_dir / ".claude-plugin" / "plugin.json").read_text())
        self.assertEqual(pj["version"], entry["version"])
        self.assertEqual(pj["name"], entry["name"])

        pkg = json.loads((plugin_dir / "package.json").read_text())
        ext_list = pkg["omp"]["extensions"]
        self.assertTrue(ext_list)
        for rel in ext_list:
            self.assertTrue((plugin_dir / rel).is_file(), f"missing extension entry {rel}")

        hooks = json.loads((plugin_dir / "hooks" / "hooks.json").read_text())
        pre = hooks["hooks"]["PreToolUse"]
        self.assertIsInstance(pre, list)
        self.assertTrue(pre[0]["hooks"][0]["command"])
        self.assertIn("matcher", pre[0])

    def test_skill_frontmatter_strict_keys(self) -> None:
        text = (PLUGIN_DIR / "skills" / "envcert" / "SKILL.md").read_text()
        self.assertTrue(text.startswith("---\n"))
        fm = text.split("---\n", 2)[1].splitlines()
        keys = [line.split(":", 1)[0].strip() for line in fm if ":" in line]
        self.assertEqual(set(keys), {"name", "description"})

    def test_action_yml_references_existing_script_and_upload(self) -> None:
        text = (REPO_ROOT / "action.yml").read_text()
        self.assertIn("using: \"composite\"", text)
        self.assertIn("scripts/ci_gate.sh", text)
        self.assertIn("block-on-fail", text)
        self.assertIn("name: EnvCert verifier gate", text)
        desc_line = next(line for line in text.splitlines() if line.startswith("description:"))
        description = desc_line.split(":", 1)[1].strip().strip('"').strip("'")
        self.assertTrue(0 < len(description) < 125, f"Marketplace requires description < 125 chars, got {len(description)}")
        self.assertIn("id: gate", text)
        self.assertIn("outputs:", text)
        for out in ("verdict", "raw-exit-code", "exit-code", "report-path", "markdown-path", "sarif-path"):
            self.assertIn(f"steps.gate.outputs.{out}", text)
        self.assertTrue(CI_GATE_SH.is_file())
        import tomllib
        version = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        uses_pins = [line.strip().split("@", 1)[1] for line in readme.splitlines() if "uses: adi0x90/envcert@" in line]
        self.assertTrue(uses_pins, "README should show Action usage")
        for pin in uses_pins:
            self.assertEqual(pin, f"v{version}", f"README uses pin {pin} != pyproject v{version}")


class TestSemgrepWrapperAndCiScript(unittest.TestCase):
    def _load_semgrep_mod(self):
        spec = importlib.util.spec_from_file_location("_semgrep_wrap", SEMGREP_PY)
        if spec is None or spec.loader is None:
            raise RuntimeError("cannot load semgrep_verifier module spec")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_evaluate_semgrep_report_cases(self) -> None:
        m = self._load_semgrep_mod()
        self.assertEqual(m.evaluate_semgrep_report({"results": [], "errors": []})[0], 0)
        self.assertEqual(m.evaluate_semgrep_report({"results": [{"path": "a.py"}], "errors": []})[0], 1)
        self.assertEqual(m.evaluate_semgrep_report({"results": [], "errors": [{"message": "parse error"}]})[0], 2)
        # A real finding refutes even if other files had errors; never reported clean
        self.assertEqual(m.evaluate_semgrep_report({"results": [{"path": "a.py"}], "errors": [{"message": "e"}]})[0], 1)

    def test_semgrep_wrapper_end_to_end_with_fake_semgrep_binary(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="envcert-fakesg-"))
        try:
            fake = tmp / "semgrep"
            fake.write_text('#!/usr/bin/env python3\nimport sys\nprint(sys.argv and open(__file__ + ".payload").read() or "{}")\n')
            fake.chmod(0o755)
            env_base = {k: v for k, v in os.environ.items() if k != "PATH"}
            env_base["PATH"] = str(tmp) + os.pathsep + os.environ.get("PATH", "")

            (tmp / "semgrep.payload").write_text('{"results": [], "errors": []}')
            r0 = subprocess.run(["python3", str(SEMGREP_PY), "--config", str(tmp)], capture_output=True, text=True, env=env_base)
            self.assertEqual(r0.returncode, 0, r0.stderr)

            (tmp / "semgrep.payload").write_text('{"results": [{"path": "src/x.py"}], "errors": []}')
            r1 = subprocess.run(["python3", str(SEMGREP_PY), "--config", str(tmp)], capture_output=True, text=True, env=env_base)
            self.assertEqual(r1.returncode, 1)

            (tmp / "semgrep.payload").write_text('{"results": [], "errors": [{"message": "bad rule"}]}')
            r2 = subprocess.run(["python3", str(SEMGREP_PY), "--config", str(tmp)], capture_output=True, text=True, env=env_base)
            self.assertEqual(r2.returncode, 2)

            # Missing semgrep binary -> exit 127 (which envcert maps to UNKNOWN, not kill)
            import sys
            r_missing = subprocess.run([sys.executable, str(SEMGREP_PY), "--config", str(tmp)], capture_output=True, text=True, env={**env_base, "PATH": str(tmp / "empty")})
            self.assertEqual(r_missing.returncode, 127)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _ci_gate_fixture(self, tmp: Path) -> dict[str, str]:
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        pack_dir = tmp / "pack"
        pack_dir.mkdir()
        stamp_file = tmp / "s.json"
        stamp_file.write_text("{}", encoding="utf-8")
        stub = bin_dir / "envcert"
        stub.write_text(
            '#!/usr/bin/env bash\n'
            'if [ -n "${STUB_ARGS_FILE:-}" ]; then printf "%s\\n" "$@" > "$STUB_ARGS_FILE"; fi\n'
            'out=""\n'
            'while [ $# -gt 0 ]; do\n'
            '  if [ "$1" = "--markdown" ]; then echo "stub summary" > "$2"; shift 2; continue; fi\n'
            '  if [ "$1" = "--out" ]; then out="$2"; shift 2; continue; fi\n'
            '  shift\n'
            'done\n'
            'if [ -n "${STUB_JSON_VERDICT:-}" ] && [ -n "$out" ]; then\n'
            '  printf "{\\"verdict\\": \\"%s\\"}\\n" "$STUB_JSON_VERDICT" > "$out"\n'
            'fi\n'
            'if [ -n "${STUB_JSON_CALIBRATED:-}" ] && [ -n "$out" ]; then\n'
            '  printf "{\\"calibrated\\": %s}\\n" "$STUB_JSON_CALIBRATED" > "$out"\n'
            'fi\n'
            'exit ${STUB_RC:-0}\n'
        )
        stub.chmod(0o755)
        return {
            "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
            "INPUT_MODE": "verify",
            "INPUT_PACK": str(pack_dir),
            "INPUT_STAMP": str(stamp_file),
            "INPUT_WORKSPACE": str(tmp),
            "INPUT_RUNNER": "local",
            "INPUT_OUT": str(tmp / "rep.json"),
            "INPUT_SARIF_FILE": str(tmp / "rep.sarif"),
            "STUB_ARGS_FILE": str(tmp / "args.txt"),
        }

    def _run_ci_gate(self, tmp: Path, base: dict[str, str], overrides: dict[str, str] | None = None):
        summary_file = tmp / "summary.md"
        out_file = tmp / "github-output.txt"
        args_file = Path(base["STUB_ARGS_FILE"])
        env = {
            **os.environ,
            "GITHUB_STEP_SUMMARY": str(summary_file),
            "GITHUB_OUTPUT": str(out_file),
            **base,
        }
        for key, value in (overrides or {}).items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        summary_file.write_text("", encoding="utf-8")
        out_file.write_text("", encoding="utf-8")
        args_file.unlink(missing_ok=True)
        p = subprocess.run(["bash", str(CI_GATE_SH)], capture_output=True, text=True, env=env, cwd=str(tmp))
        kv = {}
        for line in out_file.read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                kv[key] = value
        args = args_file.read_text(encoding="utf-8").splitlines() if args_file.exists() else []
        return p.returncode, summary_file.read_text(encoding="utf-8"), kv, args, p.stderr

    def test_ci_gate_script_advisory_default_vs_blocking(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="envcert-cigate-"))
        try:
            base = self._ci_gate_fixture(tmp)
            rc_adv, txt_adv, kv_adv, _, _ = self._run_ci_gate(tmp, base, {"STUB_RC": "1", "INPUT_BLOCK_ON_FAIL": "false"})
            self.assertEqual(rc_adv, 0)
            self.assertIn("Raw envcert exit code: 1", txt_adv)
            self.assertEqual(kv_adv["raw-exit-code"], "1")
            self.assertEqual(kv_adv["exit-code"], "0")
            self.assertEqual(kv_adv["verdict"], "REFUTED")

            rc_block, _, kv_block, _, _ = self._run_ci_gate(tmp, base, {"STUB_RC": "1", "INPUT_BLOCK_ON_FAIL": "true"})
            self.assertEqual(rc_block, 1)
            self.assertEqual(kv_block["exit-code"], "1")
            rc_unk, _, kv_unk, _, _ = self._run_ci_gate(tmp, base, {"STUB_RC": "2", "INPUT_BLOCK_ON_FAIL": "true"})
            self.assertEqual(rc_unk, 2)
            self.assertEqual(kv_unk["verdict"], "INCONCLUSIVE")
            rc_ok, _, kv_ok, _, _ = self._run_ci_gate(tmp, base, {"STUB_RC": "0", "INPUT_BLOCK_ON_FAIL": "true"})
            self.assertEqual(rc_ok, 0)
            self.assertEqual(kv_ok["verdict"], "VERIFIED")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ci_gate_script_outputs_and_mode_aliases(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="envcert-cigate-out-"))
        try:
            base = self._ci_gate_fixture(tmp)

            for mode in ("git", "verify-git"):
                rc, _, kv, args, err = self._run_ci_gate(tmp, base, {
                    "INPUT_MODE": mode, "INPUT_BASE": "abc123", "STUB_RC": "0", "STUB_JSON_VERDICT": "VERIFIED",
                })
                self.assertEqual(rc, 0, err)
                self.assertIn("--repo", args)
                self.assertIn("--base", args)
                self.assertNotIn("--workspace", args)
                self.assertEqual(kv["verdict"], "VERIFIED")

            for mode in ("verify", "verify-workspace"):
                rc, _, _, args, err = self._run_ci_gate(tmp, base, {"INPUT_MODE": mode, "STUB_RC": "0"})
                self.assertEqual(rc, 0, err)
                self.assertIn("--workspace", args)
                self.assertNotIn("--repo", args)

            rc, _, kv_cal, args_cal, err = self._run_ci_gate(tmp, base, {
                "INPUT_MODE": "audit", "INPUT_RUNNER": "docker", "STUB_RC": "0", "STUB_JSON_CALIBRATED": "true",
            })
            self.assertEqual(rc, 0, err)
            self.assertEqual(args_cal[0], "audit")
            self.assertIn("--runner", args_cal)
            self.assertIn("docker", args_cal)
            self.assertIn("--workspace", args_cal)
            self.assertEqual(args_cal[args_cal.index("--workspace") + 1], base["INPUT_WORKSPACE"])
            self.assertEqual(kv_cal["verdict"], "CALIBRATED")

            rc, _, kv_uncal, _, err = self._run_ci_gate(tmp, base, {
                "INPUT_MODE": "audit", "STUB_RC": "2", "STUB_JSON_CALIBRATED": "false",
            })
            self.assertEqual(rc, 0, err)
            self.assertEqual(kv_uncal["verdict"], "NOT_CALIBRATED")
            self.assertEqual(kv_uncal["raw-exit-code"], "2")
            self.assertEqual(kv_uncal["exit-code"], "0")
            rc, _, kv_uncal_block, _, err = self._run_ci_gate(tmp, base, {
                "INPUT_MODE": "audit", "INPUT_BLOCK_ON_FAIL": "true",
                "STUB_RC": "2", "STUB_JSON_CALIBRATED": "false",
            })
            self.assertEqual(rc, 2, err)
            self.assertEqual(kv_uncal_block["verdict"], "NOT_CALIBRATED")
            self.assertEqual(kv_uncal_block["exit-code"], "2")

            # Advisory verify does not require a stamp file.
            rc, _, _, _, err = self._run_ci_gate(tmp, base, {
                "INPUT_STAMP": "", "INPUT_ADVISORY": "true", "STUB_RC": "0",
            })
            self.assertEqual(rc, 0, err)

            # Relative report paths are emitted as absolute paths matching what was written.
            rc, _, kv_rel, _, err = self._run_ci_gate(tmp, base, {
                "INPUT_OUT": "nested/out.json", "INPUT_SARIF_FILE": "nested/out.sarif",
                "STUB_RC": "0", "STUB_JSON_VERDICT": "VERIFIED",
            })
            self.assertEqual(rc, 0, err)
            self.assertEqual(kv_rel["report-path"], str((tmp / "nested" / "out.json").resolve()))
            self.assertEqual(kv_rel["markdown-path"], str((tmp / "nested" / "out.md").resolve()))
            self.assertEqual(kv_rel["sarif-path"], str((tmp / "nested" / "out.sarif").resolve()))
            self.assertTrue(Path(kv_rel["report-path"]).is_file())
            self.assertTrue(Path(kv_rel["markdown-path"]).is_file())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ci_gate_script_config_errors_fail_closed(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="envcert-cigate-err-"))
        try:
            base = self._ci_gate_fixture(tmp)
            bad_cases = [
                {"INPUT_PACK": ""},
                {"INPUT_PACK": str(tmp / "missing-pack")},
                {"INPUT_STAMP": ""},
                {"INPUT_STAMP": str(tmp / "missing.json")},
                {"INPUT_MODE": "gti"},
                {"INPUT_BLOCK_ON_FAIL": "yes"},
                {"INPUT_BLOCK_ON_FAIL": "True"},
                {"INPUT_ADVISORY": "sometimes"},
                {"INPUT_UPLOAD_SARIF": "1"},
                {"INPUT_RUNNER": "dockerish"},
                {"INPUT_MODE": "git", "INPUT_BASE": ""},
                {"INPUT_MODE": "verify-workspace", "INPUT_WORKSPACE": str(tmp / "no-ws")},
            ]
            for overrides in bad_cases:
                env_over = {"INPUT_BLOCK_ON_FAIL": "false", "STUB_RC": "0"}
                env_over.update(overrides)
                rc, summary, kv, args, stderr = self._run_ci_gate(tmp, base, env_over)
                with self.subTest(overrides=overrides):
                    self.assertEqual(rc, 2, f"expected fail-closed exit 2, stderr={stderr}")
                    self.assertEqual(args, [], "envcert stub must not run on configuration errors")
                    self.assertEqual(kv["verdict"], "INCONCLUSIVE")
                    self.assertEqual(kv["raw-exit-code"], "2")
                    self.assertEqual(kv["exit-code"], "2")
                    self.assertIn("configuration error", summary.lower())
                    self.assertIn("envcert CI:", stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
