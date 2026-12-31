"""Read Python blobs and selected data without checking out a PR or following links."""
from __future__ import annotations

import ast
import os
from pathlib import Path, PurePosixPath
import re
import subprocess

from ..util import should_ignore


def snapshot(repo: Path, revision: str, support: dict[str, str | None] | None = None,
             *, fixtures=True) -> dict[str, str]:
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("review requires full 40-character commit IDs")
    git = ["git", "-C", str(repo), "--no-replace-objects"]
    rows = subprocess.check_output([*git, "ls-tree", "-rlz", revision], timeout=30)
    # Check every Git entry before the Python-only filter, including data,
    # symlinks and submodules. Operator inputs may only fill absent paths.
    support = support or {}
    result = {p: text for p, text in support.items() if text is not None}
    selected = {p.encode() for p, text in support.items() if fixtures and text is None}
    extra = {path.casefold() for path in result}
    parents = {str(p) for path in extra for p in PurePosixPath(path).parents}
    entries = {}
    total = 0
    for row in rows.split(b"\0"):
        if not row:
            continue
        info, name = row.split(b"\t", 1)
        mode, _, oid, size = info.split()
        if extra:
            key = os.fsdecode(name).casefold()
            if key in extra or key in parents or any(key.startswith(path + "/") for path in extra):
                raise ValueError("A project input conflicts with a tracked path. Remove it before replay.")
        if not name.endswith(b".py") and name not in selected:
            continue
        path = name.decode("utf-8")
        parts = path.split("/")
        if any(should_ignore(p) for p in parts):
            continue
        selected.discard(name)
        if (mode not in (b"100644", b"100755") or any(p in ("", ".", "..") for p in parts)
                or "\\" in path or not path.isprintable()):
            raise ValueError("unsafe path or symlink in project sources")
        total += int(size)
        if int(size) > 512_000 or total > 16_000_000 or len(entries) >= 5000:
            raise ValueError("Python snapshot exceeds pilot size limits")
        entries[path] = (oid, int(size))
    if selected:
        raise ValueError("A configured data fixture is absent from the Git revision. Check project.json.")
    data = subprocess.check_output([*git, "cat-file", "--batch"],
                                   input=b"".join(oid + b"\n" for oid, _ in entries.values()), timeout=30)
    pos = 0
    for path, (oid, size) in entries.items():
        header = oid + b" blob " + str(size).encode() + b"\n"
        if not data.startswith(header, pos):
            raise ValueError("unexpected Git blob response")
        pos += len(header)
        try:
            result[path] = data[pos:pos+size].decode("utf-8-sig" if path.endswith(".py") else "utf-8")
        except UnicodeError:
            raise ValueError("Project sources and data fixtures must be UTF-8 text.") from None
        pos += size + 1
    return result


def test_module(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.startswith("test_") or name.endswith("_test.py") or name in {"test.py", "tests.py"}


def test_path(path: str) -> bool:
    return test_module(path) or any(p in ("tests", "test") for p in path.split("/")[:-1])


def stage(source: dict[str, str], root: Path) -> None:
    for path, code in source.items():
        if any(p in ("", ".", "..") for p in path.split("/")) or "\\" in path or not path.isprintable():
            raise ValueError("Expected a relative project path.")
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation also rejects aliases on case-insensitive filesystems.
        with target.open("x", encoding="utf-8", newline="") as f:
            f.write(code)
        os.chmod(target, 0o644)


def functions(text: str) -> dict[str, ast.FunctionDef]:
    tree = ast.parse(text)
    found = {}
    for item in tree.body:
        if isinstance(item, ast.FunctionDef):
            found[item.name] = item
        elif isinstance(item, ast.ClassDef):
            for method in item.body:
                if isinstance(method, ast.FunctionDef):
                    found[f"{item.name}.{method.name}"] = method
    return found


def test_changes(base: dict, head: dict, files: list[str]) -> dict[str, str]:
    changes = {}
    for path in files:
        try:
            old = functions(base.get(path, ""))
            new = functions(head[path])
        except (SyntaxError, RecursionError, ValueError):
            continue
        for name in sorted(old.keys() | new.keys()):
            if not name.split(".")[-1].startswith("test"):
                continue
            if name not in new:
                change = "removed"
            elif name not in old:
                change = "added"
            elif ast.dump(old[name]) != ast.dump(new[name]):
                change = "modified"
            else:
                change = "existing"
            changes[path[:-3].replace("/", ".") + "." + name] = change
    return changes


def discover(base: dict, head: dict, gaps: list[str]) -> tuple[list, list[str]]:
    targets, tests = [], []
    for path in sorted(base.keys() | head.keys()):
        if not path.endswith(".py") or head.get(path) == base.get(path):
            continue
        if test_path(path):
            if test_module(path):
                if path in head:
                    tests.append(path)
                else:
                    gaps.append(f"Deleted test module {path}. Check which regressions lost coverage.")
            continue
        try:
            old = functions(base.get(path, ""))
            new = functions(head.get(path, ""))
            for name, node in new.items():
                if name not in old or ast.dump(node) != ast.dump(old[name]):
                    targets.append((path, name, node))
            for name in sorted(old.keys() - new.keys()):
                gaps.append(f"{path}:{name} was removed or renamed. Check affected callers.")
        except (SyntaxError, RecursionError, ValueError):
            gaps.append(f"Could not parse {path}. Review manually.")
    if len(targets) > 3 or len(tests) > 10:
        gaps.append(f"Found {len(targets)} changed functions and {len(tests)} test modules. Reviewing the first 3 and 10 respectively.")
    if not tests:
        gaps.append("No new or modified Python test module. Add a regression that fails on the base.")
    if not targets:
        gaps.append("No changed synchronous Python function or method to mutate.")
    return targets[:3], tests[:10]
