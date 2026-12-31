"""EnvCert pytest driver. Runs exclusively inside the disposable offline container."""
from importlib import import_module
import json
import os
from pathlib import Path
import sys

import pytest


class Outcomes:
    def __init__(self):
        self.rows = {}

    def pytest_collectreport(self, report):
        if report.failed or report.skipped:
            self.rows[report.nodeid or "Collection"] = [
                "error" if report.failed else "skip", str(report.longrepr)[-350:]]

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = (yield).get_result()
        if report.passed and call.when != "call":
            return
        path, _, case = item.nodeid.partition("::")
        name = path.removesuffix(".py").replace("/", ".") + "." + case.replace("::", ".")
        if report.passed:
            self.rows[name] = ["pass", ""]
        elif report.skipped:
            self.rows[name] = ["skip", str(report.longrepr)[-350:]]
        else:
            assertion = call.when == "call" and call.excinfo and call.excinfo.errisinstance(AssertionError)
            self.rows[name] = ["fail" if assertion else "error", f"{call.when}: {str(report.longrepr)[-330:]}"]


def run(request):
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "src")]
    if "probe" in request:
        path, name, values = request["probe"]
        fn = getattr(import_module(".".join(Path(path).with_suffix("").parts)), name)
        answers = {}
        for value in values:
            try:
                result = fn(value)
                if type(result) in (int, bool, float, str, type(None)) and len(repr(result)) <= 80:
                    answers[str(value)] = repr(result)
            except Exception:
                pass
        return answers
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    outcomes = Outcomes()
    code = pytest.main(["-q", "-p", "pytest_asyncio.plugin", "-p", "respx.plugin", "-p", "no:cacheprovider",
                        "-o", "asyncio_mode=auto", "--continue-on-collection-errors", "--", *request["tests"]],
                       plugins=[outcomes])
    if code not in (0, 1) or not outcomes.rows:
        outcomes.rows["Collection"] = ["error", f"pytest exited with code {code}"]
    return outcomes.rows


if __name__ == "__main__":
    output = sys.stdout
    sys.stdout = sys.stderr
    print(json.dumps(run(json.load(sys.stdin)), allow_nan=False), file=output)
