"""The PR gate that requires a version bump with runtime changes (ENG-126)."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "version_gate.py"


class VersionGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.write("plugin.yaml", 'name: talvan-linked-seat\nversion: "0.8.1"\n')
        self.write("__init__.py", "# root entrypoint\n")
        self.write("talvan_linked/__init__.py", '__version__ = "0.8.1"\n')
        self.write("talvan_linked/mod.py", "VALUE = 1\n")
        self.write("scripts/release_check.py", "print('check')\n")
        self.write("pyproject.toml", "[tool.ruff]\n")
        self.write("docs/guide.md", "# Guide\n")
        self.write("README.md", "# Readme\n")
        self.write("tests/test_thing.py", "def test(): pass\n")
        self.write(".github/workflows/test.yml", "name: test\n")
        self.write("CHANGELOG.md", "# Changelog\n\n## 0.8.1 — 2026-12-20\n\n- old\n")
        self.git("add", ".")
        self.git("commit", "-m", "base")
        self.git("checkout", "-b", "feature")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, message="change"):
        self.git("add", ".")
        self.git("commit", "-m", message)

    def gate(self):
        return subprocess.run([sys.executable, str(SCRIPT), "main"], cwd=self.root,
                              capture_output=True, text=True)

    def test_a_bump_with_a_runtime_change_passes(self):
        self.write("plugin.yaml", 'name: talvan-linked-seat\nversion: "0.8.2"\n')
        self.write("talvan_linked/__init__.py", '__version__ = "0.8.2"\n')
        self.write("talvan_linked/mod.py", "VALUE = 2\n")
        self.commit()
        result = self.gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0.8.1 -> 0.8.2", result.stdout)

    def test_a_runtime_change_with_no_bump_fails(self):
        self.write("talvan_linked/mod.py", "VALUE = 2\n")
        self.commit()
        result = self.gate()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("talvan_linked/mod.py", result.stderr)
        self.assertIn("did not move", result.stderr)

    def test_docs_only_passes(self):
        self.write("docs/guide.md", "# Guide\n\nMore words.\n")
        self.write("README.md", "# Readme\n\nMore words.\n")
        self.write(".github/workflows/test.yml", "name: test\n# comment\n")
        self.write("tests/test_thing.py", "def test(): assert True\n")
        self.commit()
        result = self.gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no runtime files changed", result.stdout)

    def test_scripts_and_root_entrypoint_are_runtime(self):
        for name in ("scripts/release_check.py", "__init__.py", "pyproject.toml"):
            self.git("reset", "--hard", "main")
            self.write(name, "# edited\n")
            self.commit()
            result = self.gate()
            self.assertNotEqual(result.returncode, 0, f"{name} must force a bump")
            self.assertIn(name, result.stderr)

    def test_a_downgrade_does_not_pass(self):
        self.write("plugin.yaml", 'name: talvan-linked-seat\nversion: "0.8.0"\n')
        self.write("talvan_linked/mod.py", "VALUE = 2\n")
        self.commit()
        self.assertNotEqual(self.gate().returncode, 0)


if __name__ == "__main__":
    unittest.main()
