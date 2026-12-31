"""Build a reproducible two-commit fixture and run the review entirely offline."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile

from envcert.review import sandbox


def fixture(repo: Path) -> dict:
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True, env={
            "PATH": os.environ["PATH"], "HOME": str(repo), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
            "GIT_AUTHOR_NAME": "Fixture", "GIT_COMMITTER_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        }).strip()

    git("init", "--quiet", "-b", "main")
    code = repo / "shipping.py"
    code.write_text("def ships_free(subtotal):\n    return subtotal >= 45\n")
    git("add", "shipping.py")
    git("commit", "-qm", "Old shipping threshold")
    base = git("rev-parse", "HEAD")
    code.write_text("def ships_free(subtotal):\n    return subtotal >= 50\n")
    (repo / "tests").mkdir()
    (repo / "tests/test_shipping.py").write_text("""from shipping import ships_free


def test_old_cutoff():
    assert ships_free(45) is False


def test_free_at_fifty():
    assert ships_free(50) is True


def test_larger_order():
    assert ships_free(72) is True
""")
    git("add", "shipping.py", "tests/test_shipping.py")
    git("commit", "-qm", "Raise cutoff to 50 dollars")
    return dict(number=73, title="Raise the free shipping threshold to $50", labels=[], body="Fixes #42",
                base=base, head=git("rev-parse", "HEAD"), additions=14, deletions=1,
                issues=[dict(number=42, title="Update shipping policy", labels=["envcert"],
                             body="Orders of $50 or more ship free. Charge for all smaller orders.")])


def check_worker():
    rows = sandbox.run({"test_fixture.py": """import os, unittest
class Setup(unittest.TestCase):
    def setUp(self): assert False
    def test_setup(self): pass

class Cases(unittest.TestCase):
    @unittest.skip("intentional")
    def test_skip(self): pass
    def test_isolation(self):
        assert os.getuid() == 65534 and not os.access("/work", os.W_OK)
        assert not os.path.exists(".git")
        assert not {"GITHUB_TOKEN", "GH_TOKEN", "OPENAI_API_KEY"}.intersection(os.environ)
        with open("/proc/net/route") as routes:
            assert len(routes.readlines()) == 1
""", "test_collection.py": "import nonexistent_module"},
                       {"tests": ["test_fixture.py", "test_collection.py"]}, sandbox.IMAGE)
    assert {k: v[0] for k, v in rows.items()} == {
        "test_collection.py": "error", "test_fixture.Setup.test_setup": "error",
        "test_fixture.Cases.test_isolation": "pass", "test_fixture.Cases.test_skip": "skip",
    }, rows


def main(out: Path):
    check_worker()
    out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pr = fixture(root)
        metadata = root / "pr.json"
        metadata.write_text(json.dumps(pr))
        context, proposed = root / "context.json", root / "proposals.json"
        command = [sys.executable, "-m", "envcert", "review", "--repo", root, "--metadata", metadata,
                   "--out-dir", out]
        subprocess.run([*command, "--labels", "other", "--min-lines", "16"], check=True)
        assert json.loads((out / "review.json").read_text())["status"] == "skipped"
        subprocess.run([*command, "--labels", "other", "--min-lines", "15", "--context-out", context], check=True)
        assert "threshold 15" in json.loads((out / "review.json").read_text())["reasons"][0]
        (out / "baseline.json").write_bytes((out / "review.json").read_bytes())
        subprocess.run([sys.executable, "-m", "envcert.review.omp", context,
                        "--fixture", Path(__file__).with_name("response.json"), "--out", proposed], check=True)
        subprocess.run([*command, "--labels", "envcert", "--min-lines", "0", "--proposals", proposed], check=True)
        report = json.loads((out / "review.json").read_text())
        assert report["status"] == "reviewed" and report["agent"]["status"] == "fixture"
        assert report["reasons"] == ["Issue #42 label · envcert"]
        assert all(row["change"] == "added" for row in report["tests"])
        assert "test_last_paid_dollar" in (out / "review.html").read_text()
        assert "1 survived" in (out / "summary.md").read_text()
        assert len(report["tests"]) == 3 and all(t["head"] == "pass" for t in report["tests"])
        assert sum(t["base"] == "fail" for t in report["tests"]) == 1
        case, = report["suggestions"]
        survivor, = [v for v in report["variants"] if v["status"] == "survived"]
        assert "ships_free(49)" in survivor["witness"] and case["kills"] == [survivor["id"]]
        assert case["head"] == "pass" and case["base"] == "fail" and case["status"] == "confirmed"
        print("Offline checks passed.", (out / "review.html").resolve())


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) == 2 else Path("demo-output/pr-review"))
