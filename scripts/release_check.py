"""Build an unpublished candidate from a clean commit and smoke-test its wheel."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def check_archives(source: Path, sdist: Path, wheel: Path) -> None:
    with tarfile.open(sdist) as archive, zipfile.ZipFile(wheel) as package:
        # Only committed source and known packaging metadata may ship.
        generated = {"PKG-INFO", "setup.cfg"} | {
            "src/envcert_tool.egg-info/" + name for name in
            ("PKG-INFO", "SOURCES.txt", "dependency_links.txt", "entry_points.txt", "top_level.txt")
        }
        recorded = set()
        for member in archive:
            if member.uid or member.gid or member.uname or member.gname:
                raise ValueError("Source distribution exposes build account metadata")
            if member.isdir():
                continue
            root, _, name = member.name.partition("/")
            if (not member.isfile() or root != sdist.name.removesuffix(".tar.gz")
                    or ".." in Path(name).parts or name.startswith("/") or name in recorded):
                raise ValueError(f"Unexpected source archive member {member.name}")
            if name not in generated:
                file = source / name
                if not file.is_file() or archive.extractfile(member).read() != file.read_bytes():
                    raise ValueError(f"Source distribution differs at {name}")
            recorded.add(name)
        required = {path for line in (source / "MANIFEST.in").read_text().splitlines()
                    if line.startswith("include ") for path in line.split()[1:]}
        required.update(f"tests/{file.name}" for file in (source / "tests").glob("test_*.py"))
        if required - recorded:
            raise ValueError(f"Incomplete source distribution: {sorted(required - recorded)}")
        for name in archive.getnames() + package.namelist():
            if "/demo-output/" in name or Path(name).name.startswith(".env") or name.endswith(
                    (".db", ".sqlite3", ".log", ".pyc", ".png", ".pem")):
                raise ValueError(f"Unexpected package file {name}")
        metadata, = [p for p in package.namelist() if p.endswith(".dist-info/METADATA")]
        if b"License-Expression: MIT" not in package.read(metadata):
            raise ValueError("Missing SPDX license metadata")
        allowed = {metadata.removesuffix("METADATA") + name for name in
                   ("METADATA", "WHEEL", "entry_points.txt", "RECORD", "top_level.txt", "licenses/LICENSE", "licenses/NOTICE")}
        for name in ("LICENSE", "NOTICE"):
            if package.read(metadata.removesuffix("METADATA") + "licenses/" + name) != (source / name).read_bytes():
                raise ValueError(f"Incorrect {name} in wheel")
        for path in (".github/workflows/pr-review.yml", ".github/workflows/review-one.yml",
                     ".github/actions/review/action.yml", "LICENSE"):
            member = "envcert/dashboard/templates/" + Path(path).name
            allowed.add(member)
            if package.read(member) != (source / path).read_bytes():
                raise ValueError(f"Incorrect installer template {path}")
        for file in (source / "src/envcert").rglob("*"):
            if file.is_file() and file.suffix in {".py", ".js", ".json", ".html", ".css"}:
                name = file.relative_to(source / "src").as_posix()
                allowed.add(name)
                if package.read(name) != file.read_bytes():
                    raise ValueError(f"Wheel differs from commit at {file}")
        if allowed != set(package.namelist()) or len(allowed) != len(package.namelist()):
            raise ValueError("Unexpected wheel members")


def main() -> None:
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    if git("status", "--porcelain"):
        raise SystemExit("Use a clean commit for the release check.")
    revision = git("rev-parse", "HEAD")
    with tempfile.TemporaryDirectory(prefix="envcert-release-") as tmp:
        root = Path(tmp)
        source = root / "source"
        output = root / "artifacts"
        git("archive", "--format=zip", "-o", str(root / "source.zip"), revision)
        with zipfile.ZipFile(root / "source.zip") as archive:
            archive.extractall(source)
            for member in archive.infolist():
                if not member.is_dir() and (member.external_attr >> 16) & 0o111:
                    (source / member.filename).chmod(0o755)
        env = dict(PATH=os.environ["PATH"], HOME=tmp, PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1")

        def run(*args, cwd=root):
            subprocess.run(args, check=True, cwd=cwd, env=env, timeout=240)

        # Default build mode creates an sdist, then builds the wheel from that sdist.
        run(sys.executable, "-I", "-m", "build", "--no-isolation", "--outdir", output, cwd=source)
        wheel, = output.glob("*.whl")
        sdist, = output.glob("*.tar.gz")
        check_archives(source, sdist, wheel)
        run(sys.executable, "-I", "-m", "venv", root / "venv")
        binary = root / "venv/bin"
        run(binary / "python", "-m", "pip", "install", "--no-index", "--no-deps", wheel)
        run(binary / "envcert", "--version")
        run(binary / "envcert", "demo", "--out-dir", root / "demo")
        run(binary / "python", "-I", "-c", "from envcert.dashboard import bundle, test_pr; bundle.files()")
        with subprocess.Popen([binary / "envcert", "dashboard", "--port", "0", "--db", root / "db"],
                              cwd=root, env=env, text=True, stdout=subprocess.PIPE) as proc:
            try:
                url = proc.stdout.readline().split()[2]
                if not url.startswith("http://127.0.0.1:"):
                    raise ValueError("Unexpected dashboard address")

                auth = {}

                def get(path):
                    with urlopen(Request(url + path, headers=auth), timeout=5) as response:
                        return response.read()

                try:
                    get("api/state")
                except HTTPError as exc:
                    if exc.code != 401:
                        raise
                else:
                    raise ValueError("Workspace data was available before pairing")
                code = subprocess.check_output([binary / "envcert", "dashboard", "pair", "--db", root / "db"],
                                               cwd=root, env=env, timeout=10, text=True).strip()
                payload = json.dumps({"code": code}).encode()
                req = Request(url + "api/pair", payload, headers={"Content-Type":"application/json",
                              "Origin":url.rstrip("/"), "X-EnvCert":"dashboard"})
                with urlopen(req, timeout=5) as response:
                    auth.update({"Cookie": response.headers["Set-Cookie"].split(";")[0],
                                 "X-EnvCert-Tab": json.load(response)["nonce"]})
                if (b"EnvCert" not in get("") or b"Preview PR" not in get("app.js") or not get("style.css")
                        or json.loads(get("api/state")) != {"repos": []}
                        or json.loads(get("api/history"))["omp"] is not None):
                    raise ValueError("Installed dashboard smoke check failed")
            finally:
                proc.terminate()
                proc.wait(timeout=5)
        dest = ROOT / "dist" / revision
        dest.mkdir(parents=True, exist_ok=True)
        if any(file.name not in (sdist.name, wheel.name, "SHA256SUMS") for file in dest.iterdir()):
            raise ValueError("Unexpected files in candidate directory")
        checksums = ""
        for file in (sdist, wheel):
            checksums += f"{hashlib.sha256(file.read_bytes()).hexdigest()}  {file.name}\n"
            shutil.copyfile(file, dest / file.name)
        (dest / "SHA256SUMS").write_text(checksums, encoding="ascii")
        print(f"Verified private release candidate in {dest}\n{checksums}")


if __name__ == "__main__":
    main()
