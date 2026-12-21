"""The automatic tag and release on merge to main (ENG-126)."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "publish_release.py"

spec = importlib.util.spec_from_file_location("publish_release", SCRIPT)
publish_release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish_release)


class ReleaseHelpers(unittest.TestCase):
    def test_highest_tag_ignores_non_versions_and_compares_semver(self):
        tag, version = publish_release.highest_version_tag(
            ["v0.9.9", "v0.10.0", "nightly", "v0.8.1", "v0.10.0-rc1"])
        self.assertEqual(tag, "v0.10.0")
        self.assertEqual(version, (0, 10, 0))

    def test_highest_tag_with_no_tags(self):
        self.assertEqual(publish_release.highest_version_tag([]), (None, None))

    def test_changelog_section_is_exact_and_stops_at_the_next_heading(self):
        text = ("# Changelog\n\n## 0.8.10 — 2026-12-22\n\n- ten\n\n"
                "## 0.8.1 — 2026-12-20\n\n- one\n- still one\n\n## 0.8.0 — 2026-12-19\n")
        section = publish_release.changelog_section(text, "0.8.1")
        self.assertEqual(section, "## 0.8.1 — 2026-12-20\n\n- one\n- still one")
        self.assertEqual(publish_release.changelog_section(text, "0.9.0"), "")
        self.assertEqual(publish_release.changelog_section(text, "0.8"), "")


class ReleaseWorkflowScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.remote = base / "remote.git"
        self.root = base / "work"
        self.bin = base / "bin"
        self.bin.mkdir()
        subprocess.run(["git", "init", "--bare", str(self.remote)], check=True,
                       capture_output=True)
        subprocess.run(["git", "init", "-b", "main", str(self.root)], check=True,
                       capture_output=True)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.git("remote", "add", "origin", str(self.remote))

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True,
                              text=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit_and_tag(self, version="0.8.1"):
        self.write("plugin.yaml", f'name: talvan-linked-seat\nversion: "{version}"\n')
        self.write("CHANGELOG.md", "# Changelog\n\n## 0.8.1 — 2026-12-20\n\nOld release.\n")
        self.git("add", ".")
        self.git("commit", "-m", "base")
        self.git("tag", "-a", "v0.8.1", "-m", "0.8.1 — old")
        self.git("push", "origin", "main", "v0.8.1")

    def fake_gh(self):
        args_log = self.root.parent / "gh-args.txt"
        notes_log = self.root.parent / "gh-notes.txt"
        gh = self.bin / "gh"
        gh.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$@\" > '{args_log}'\n"
            "while [ $# -gt 0 ]; do\n"
            "  if [ \"$1\" = \"--notes-file\" ]; then cp \"$2\" "
            f"'{notes_log}'; fi\n"
            "  shift\n"
            "done\n"
            "exit 0\n",
            encoding="utf-8",
        )
        gh.chmod(0o755)
        return args_log, notes_log

    def run_script(self, extra_env=None):
        env = os.environ.copy()
        env["PATH"] = f"{self.bin}:{env.get('PATH', '')}"
        env["GH_TOKEN"] = "test-token"
        env.update(extra_env or {})
        return subprocess.run([sys.executable, str(SCRIPT)], cwd=self.root, env=env,
                              capture_output=True, text=True)

    def test_a_missing_changelog_heading_fails_before_tagging(self):
        self.commit_and_tag()
        self.write("plugin.yaml", 'name: talvan-linked-seat\nversion: "0.9.0"\n')
        self.git("add", ".")
        self.git("commit", "-m", "0.9.0 without notes")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CHANGELOG.md has no '## 0.9.0' section", result.stderr)
        tags = self.git("tag", "--list", "v0.9.0").stdout.strip()
        self.assertEqual(tags, "")

    def test_a_new_version_tags_annotated_and_publishes_from_the_changelog(self):
        self.commit_and_tag()
        args_log, notes_log = self.fake_gh()
        self.write("plugin.yaml", 'name: talvan-linked-seat\nversion: "0.9.0"\n')
        self.write("CHANGELOG.md",
                   "# Changelog\n\n## 0.9.0 — 2026-12-21\n\nThe release body.\n\n"
                   "## 0.8.1 — 2026-12-20\n\nOld release.\n")
        self.git("add", ".")
        self.git("commit", "-m", "0.9.0")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("cat-file", "-t", "v0.9.0").stdout.strip(), "tag")
        remote_tags = subprocess.run(
            ["git", "--git-dir", str(self.remote), "tag", "--list"], check=True,
            capture_output=True, text=True).stdout.split()
        self.assertIn("v0.9.0", remote_tags)
        args = args_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(args[:3], ["release", "create", "v0.9.0"])
        self.assertIn("Talvan Connect 0.9.0", args)
        self.assertIn("--verify-tag", args)
        notes = notes_log.read_text(encoding="utf-8")
        self.assertIn("## 0.9.0 — 2026-12-21", notes)
        self.assertIn("The release body.", notes)
        self.assertNotIn("Old release", notes)

    def test_the_same_version_does_not_release_again(self):
        self.commit_and_tag()
        self.write("README.md", "# Readme\n")
        self.git("add", ".")
        self.git("commit", "-m", "docs only")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nothing to release", result.stdout)

    def test_runtime_change_since_the_tag_without_a_bump_fails(self):
        self.commit_and_tag()
        self.write("talvan_linked/mod.py", "VALUE = 2\n")
        self.git("add", ".")
        self.git("commit", "-m", "unbumped runtime change on main")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("runtime files changed since v0.8.1", result.stderr)
        self.assertIn("talvan_linked/mod.py", result.stderr)
        self.assertEqual(self.git("tag", "--list", "v*").stdout.split(), ["v0.8.1"])


if __name__ == "__main__":
    unittest.main()
