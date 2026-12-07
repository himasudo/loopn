"""What `pip install` puts on a machine is what runs: every module, the status page, and the `loopn` command."""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import venv
import zipfile
from pathlib import Path

from support import REPO_ROOT

PYPROJECT = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
SOURCE = REPO_ROOT / "loopn"


def files(suffix_not):
    return sorted(path for path in SOURCE.rglob("*") if path.is_file() and "__pycache__" not in path.parts
                  and path.suffix not in suffix_not)


class Metadata(unittest.TestCase):
    def test_every_package_in_the_source_is_listed_and_nothing_else(self):
        found = sorted(".".join(path.parent.relative_to(REPO_ROOT).parts) for path in SOURCE.rglob("__init__.py")
                       if "__pycache__" not in path.parts)
        self.assertEqual(sorted(PYPROJECT["tool"]["setuptools"]["packages"]), found)

    def test_every_file_that_is_not_python_is_shipped(self):
        others = [str(path.relative_to(SOURCE)) for path in files((".py", ".pyc"))]
        self.assertEqual(sorted(PYPROJECT["tool"]["setuptools"]["package-data"]["loopn"]), others)

    def test_the_command_is_main_and_there_are_no_dependencies(self):
        self.assertEqual(PYPROJECT["project"]["scripts"], {"loopn": "loopn.cli:main"})
        self.assertEqual(PYPROJECT["project"]["dependencies"], [])         # the standard library only
        self.assertEqual(PYPROJECT["project"]["requires-python"], ">=3.11")  # tomllib


@unittest.skipUnless(importlib.util.find_spec("setuptools") or os.environ.get("CI"), "needs setuptools to build")
class Installed(unittest.TestCase):
    """Build the wheel from a copy of the tree, install it into a new environment, and run it from there."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="loopn-wheel-")
        root = Path(cls.temp.name)
        tree = root / "tree"
        tree.mkdir()
        shutil.copytree(SOURCE, tree / "loopn", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("pyproject.toml", "README.md"):
            shutil.copy(REPO_ROOT / name, tree / name)
        built = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "-q",
                                "-w", str(root / "wheel"), str(tree)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True)
        if built.returncode != 0:
            raise AssertionError("building the wheel failed:\n" + built.stdout[-2000:])
        cls.wheel = next((root / "wheel").glob("loopn-*.whl"))
        cls.env = root / "env"
        venv.create(cls.env, with_pip=True)
        cls.python = cls.env / "bin" / "python"
        subprocess.run([str(cls.python), "-m", "pip", "install", "-q", "--no-index", "--no-deps", str(cls.wheel)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_the_wheel_holds_every_module_and_the_page_and_no_tests(self):
        with zipfile.ZipFile(self.wheel) as archive:
            names = set(archive.namelist())
            entry_points = next(archive.read(name).decode() for name in names if name.endswith("entry_points.txt"))
        expected = {str(path.relative_to(REPO_ROOT)) for path in files((".pyc",))}
        self.assertLessEqual(expected, names)
        self.assertIn("loopn = loopn.cli:main", entry_points)
        self.assertEqual([name for name in names if name.startswith(("tests", "scripts", "examples"))], [])

    def test_the_installed_command_runs_and_finds_the_page(self):
        env = {"PATH": "/usr/bin:/bin", "HOME": self.temp.name}
        command = self.env / "bin" / "loopn"
        helped = subprocess.run([str(command), "doctor", "--help"], env=env, cwd=self.temp.name,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual((helped.returncode, "--skip-tests" in helped.stdout), (0, True), helped.stderr)
        page = subprocess.run([str(self.python), "-I", "-c", "from loopn import server; print(len(server.PAGE))"],
                              env=env, cwd=self.temp.name, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(page.returncode, 0, page.stderr)
        self.assertGreater(int(page.stdout), 1000)
        self.assertEqual(int(page.stdout), len((SOURCE / "web" / "index.html").read_text(encoding="utf-8")))

    def test_the_command_exits_with_the_status_main_returns(self):
        env = {"PATH": "/usr/bin:/bin", "HOME": self.temp.name}
        missing = subprocess.run([str(self.env / "bin" / "loopn"), "--config", "nope.toml", "status"], env=env,
                                 cwd=self.temp.name, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(missing.returncode, 1)
        self.assertIn("nope.toml", missing.stderr)


if __name__ == "__main__":
    unittest.main()
