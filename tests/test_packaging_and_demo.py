from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _find_setuptools_python() -> str | None:
    home = Path.home()
    candidates = [sys.executable, str(home / ".local/bin/python3.11"), str(home / ".local/bin/python3.13"), "/usr/local/bin/python3"]
    candidates += [p for p in (shutil.which("python3.12"), shutil.which("python3.11")) if p]
    for py in candidates:
        if not py or not Path(py).exists():
            continue
        probe = (
            "import sys, setuptools, packaging; from packaging.version import Version; "
            "assert sys.version_info >= (3, 11) and Version(setuptools.__version__) >= Version('77.0.3') "
            "and Version(packaging.__version__) >= Version('24.2')"
        )
        p = subprocess.run([py, "-c", probe], capture_output=True)
        if p.returncode == 0:
            return py
    return None


class TestPackagingAndCli(unittest.TestCase):
    def test_demo_preserves_nonempty_output(self):
        from envcert.demo import run_demo
        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp) / "previous"
            keep.write_text("important")
            with self.assertRaises(FileExistsError):
                run_demo(Path(tmp))
            self.assertEqual(keep.read_text(), "important")

    def test_installed_package_contains_all_recipe_data_and_runs_demo(self) -> None:
        py = _find_setuptools_python()
        if py is None:
            self.skipTest("install scripts/build-requirements.txt for the offline package smoke test")

        tmp = Path(tempfile.mkdtemp(prefix="envcert-pkg-"))
        try:
            target = tmp / "site"
            proc = subprocess.run(
                [py, "-m", "pip", "install", "--no-deps", "--no-build-isolation", "--quiet", "--target", str(target), str(REPO_ROOT)],
                cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=180,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

            env = {k: v for k, v in os.environ.items() if k != "ENVCERT_SIGNING_KEY"}
            env["PYTHONPATH"] = str(target)
            env["PYTHONDONTWRITEBYTECODE"] = "1"

            # 1. recipes list from installed package data (outside repo cwd)
            r_list = subprocess.run(
                [py, "-m", "envcert", "recipes", "list", "--json"],
                cwd=str(tmp), env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_list.returncode, 0, r_list.stderr)
            self.assertEqual(len(json.loads(r_list.stdout)), 4)

            for asset in ("index.html", "app.js", "style.css"):
                self.assertTrue((target / "envcert" / "dashboard" / "static" / asset).is_file(), asset)
            from envcert.dashboard.bundle import files
            install = subprocess.run(
                [py, "-P", "-c", "import json, envcert.dashboard.bundle as b; print(json.dumps(b.files()))"],
                cwd=tmp, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(install.returncode, 0, install.stderr)
            self.assertEqual(json.loads(install.stdout), files())

            # 2. Audit directly from an installed recipe directory (verifies positives/negatives/heldout.py all packaged)
            for rid in ("jwt_dupkey", "oauth_path_alias", "tenant_isolation", "bounds_failopen"):
                rdir = target / "envcert" / "recipes" / rid
                self.assertTrue((rdir / "recipe.json").is_file(), f"missing packaged recipe.json for {rid}")
                self.assertTrue((rdir / "heldout.py").is_file(), f"missing packaged heldout.py for {rid}")
                ws = tmp / f"ws-{rid}"
                ws.mkdir()
                shutil.copy2(rdir / "reference.py", ws / "target.py")
                a = subprocess.run(
                    [py, "-m", "envcert", "audit", "--pack", str(rdir), "--workspace", str(ws), "--jobs", "4",
                     "--out", str(tmp / f"{rid}-audit.json"), "--sarif", str(tmp / f"{rid}-audit.sarif")],
                    cwd=str(tmp), env=env, capture_output=True, text=True, timeout=120,
                )
                self.assertEqual(a.returncode, 0, f"{rid}: {a.stdout}{a.stderr}")
            sarif = json.loads((tmp / "jwt_dupkey-audit.sarif").read_text())
            self.assertEqual(sarif["version"], "2.1.0")

            # 3. Console entry point script created by pip works
            script_bin = target / "bin" / "envcert"
            if script_bin.is_file():
                r_cli = subprocess.run(
                    [py, str(script_bin), "--version"], cwd=str(tmp), env=env, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(r_cli.returncode, 0, r_cli.stderr)
                self.assertIn("0.1.4", r_cli.stdout)

            # 4. Full CLI demo from installed package exits 0
            d = subprocess.run(
                [py, "-m", "envcert", "demo", "--out-dir", str(tmp / "demo")],
                cwd=str(tmp), env=env, capture_output=True, text=True, timeout=240,
            )
            self.assertEqual(d.returncode, 0, d.stdout + d.stderr)
            summary = json.loads((tmp / "demo" / "demo-summary.json").read_text())
            self.assertTrue(all(s["ok"] for s in summary["steps"]))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
