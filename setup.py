"""Package reviewed workflow sources without workstation account metadata."""
from pathlib import Path
import tarfile

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist


class SourceDistribution(sdist):
    def make_archive(self, base_name, format, root_dir=None, base_dir=None, owner=None, group=None):
        if format != "gztar":
            return super().make_archive(base_name, format, root_dir, base_dir, owner, group)

        # The default archiver stores the local login and group on every member.
        def anonymize(member):
            member.uid = member.gid = 0
            member.uname = member.gname = ""
            return member

        path = Path(str(base_name) + ".tar.gz")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(path, "w:gz") as archive:
            archive.add(Path(root_dir or ".") / base_dir, arcname=base_dir, filter=anonymize)
        return str(path)


class BuildPy(build_py):
    def run(self):
        super().run()
        target = Path(self.build_lib) / "envcert/dashboard/templates"
        self.mkpath(str(target))
        for path in (".github/workflows/pr-review.yml", ".github/workflows/review-one.yml",
                     ".github/actions/review/action.yml", "LICENSE"):
            self.copy_file(path, str(target / Path(path).name))


setup(cmdclass={"build_py": BuildPy, "sdist": SourceDistribution})
