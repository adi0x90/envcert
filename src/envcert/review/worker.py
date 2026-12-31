"""Standalone stdlib test driver, run only inside the disposable test container."""
import importlib
import inspect
import json
from pathlib import Path
import sys
import traceback
import unittest


def load(path):
    module = ".".join(Path(path).with_suffix("").parts)
    if all(p.isidentifier() for p in module.split(".")):
        return importlib.import_module(module)
    raise ValueError("expected importable Python module path")


class Results(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.rows = {}

    def record(self, test, status, detail=""):
        if isinstance(test, unittest.FunctionTestCase):
            name = test._testFunc.__module__ + "." + test._testFunc.__name__
        else:
            name = test.id()
        self.rows[name] = [status, detail[-350:]]

    def addSuccess(self, test):
        self.record(test, "pass")

    def addFailure(self, test, err):
        frames = {frame.name for frame in traceback.extract_tb(err[2])}
        if frames & {"_callSetUp", "_callTearDown", "_callCleanup"}:
            self.addError(test, err)
        else:
            self.record(test, "fail", "".join(traceback.format_exception_only(*err[:2])))

    def addError(self, test, err):
        self.record(test, "error", "".join(traceback.format_exception_only(*err[:2])))

    def addSkip(self, test, reason):
        self.record(test, "skip", reason)

    def addExpectedFailure(self, test, err):
        self.record(test, "skip", "Expected failure")

    def addUnexpectedSuccess(self, test):
        self.record(test, "error", "Unexpected success")

    def addSubTest(self, test, subtest, err):
        if err:
            if issubclass(err[0], test.failureException):
                self.addFailure(test, err)
            else:
                self.addError(test, err)


def tests(files):
    result = Results()
    suite = unittest.TestSuite()
    for path in files:
        try:
            module = load(path)
            cases = unittest.defaultTestLoader.loadTestsFromModule(module)
            for name, fn in inspect.getmembers(module, inspect.isfunction):
                if name.startswith("test_") and fn.__module__ == module.__name__:
                    if inspect.iscoroutinefunction(fn) or hasattr(fn, "pytestmark"):
                        raise ValueError("async or pytest-specific test needs a different runner")
                    cases.addTest(unittest.FunctionTestCase(fn))
            if cases.countTestCases():
                suite.addTests(cases)
            else:
                result.rows[path] = ["error", "No supported tests collected"]
        except Exception as e:
            result.rows[path] = ["error", f"Collection: {type(e).__name__}: {e}"[:350]]
    suite.run(result)
    return result.rows


def probe(spec):
    path, name, inputs = spec
    fn = getattr(load(path), name)
    answers = {}
    for x in inputs:
        try:
            value = fn(x)
            if type(value) in (int, bool, float, str, type(None)) and len(repr(value)) <= 80:
                answers[str(x)] = repr(value)
        except Exception:
            pass
    return answers


if __name__ == "__main__":
    request = json.load(sys.stdin)
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "src")]
    # A hostile test can falsify its own results. This is advisory evidence.
    output = sys.stdout
    sys.stdout = sys.stderr
    rows = tests(request["tests"]) if "tests" in request else probe(request["probe"])
    print(json.dumps(rows, allow_nan=False), file=output)
