"""Read explicit, nonsecret operator inputs once per historical review."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import stat

from ..review import omp, source
from ..util import sha256_obj, should_ignore
from . import github

_SUFFIXES = (".py", ".csv", ".json", ".jsonl", ".txt", ".xml", ".yaml", ".yml")


@dataclass(frozen=True)
class Project:
    info: dict | None
    # None selects an exact data fixture from the reviewed Git tree.
    files: dict[str, str | None] = field(repr=False)

    def require(self, report):
        if report["historical"].get("project") != self.info:
            raise ValueError("Project inputs changed or are unavailable. Restore the original profile or run a fresh review.")


def _open_dir(stack, name, parent=None):
    # The root is chosen at server startup. Never follow links below that boundary.
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


def _read(folder, path, limit):
    with ExitStack() as stack:
        *parts, leaf = path.split("/")
        for part in parts:
            folder = _open_dir(stack, part, folder)
        fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError("Project inputs must be small regular files without links.")
        with os.fdopen(fd, "rb", closefd=False) as file:
            raw = file.read(limit + 1)
        if len(raw) > limit or b"\0" in raw:
            raise ValueError("Project input exceeds the size limit or contains binary data.")
        text = raw.decode("utf-8")
        if omp.sensitive(text):
            raise ValueError("Possible credentials in project inputs. Use nonsecret fixtures only.")
        return text


def _valid(path):
    if not isinstance(path, str) or not 1 <= len(path) <= 240:
        return False
    parts = path.split("/")
    return (all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", p) and not should_ignore(p.casefold())
                for p in parts)
            and path.endswith(_SUFFIXES) and path.casefold() != "project.json"
            and not (path.endswith(".py") and (source.test_module(path) or parts[-1] == "conftest.py")))


def load(projects: Path | None, name: str) -> Project:
    if projects is None:
        return Project(None, {})
    owner, repo = github.slug(name).lower().split("/")
    try:
        with ExitStack() as stack:
            folder = _open_dir(stack, projects)
            try:
                folder = _open_dir(stack, owner, folder)
                folder = _open_dir(stack, repo, folder)
            except FileNotFoundError:
                return Project(None, {})
            spec = json.loads(_read(folder, "project.json", 16_384))
            if not isinstance(spec, dict) or set(spec) - {"image", "files", "fixtures"}:
                raise ValueError("Expected a project.json object with image, optional files and fixtures.")
            tag, names, fixtures = spec.get("image"), spec.get("files", []), spec.get("fixtures", [])
            if not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./_:@-]{0,254}", tag):
                raise ValueError("Specify a trusted local Docker image in project.json.")
            if (not isinstance(names, list) or not isinstance(fixtures, list) or len(names) + len(fixtures) > 32
                    or not all(map(_valid, names + fixtures))
                    or len({p.casefold() for p in names + fixtures}) != len(names) + len(fixtures)):
                raise ValueError("Specify up to 32 unique relative project files. Check paths and supported file types.")
            if any(p.endswith(".py") or not p.startswith(("test/", "tests/")) for p in fixtures):
                raise ValueError("Git fixtures must be data files under test/ or tests/.")
            remaining = 2_000_000
            files = dict.fromkeys(sorted(fixtures))
            for path in sorted(names):
                files[path] = _read(folder, path, min(512_000, remaining))
                remaining -= len(files[path].encode())
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("Cannot read the project profile. Check project.json, UTF-8 files, permissions and links.") from None
    digest = sha256_obj([owner, repo, tag, files])
    return Project(dict(image=tag, files=sorted(files), sha256=digest), files)
