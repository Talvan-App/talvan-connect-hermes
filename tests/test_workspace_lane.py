"""A lane that will not reset must not start a turn with no lane (ENG-312)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked import workspace  # noqa: E402


class BlockerPath(unittest.TestCase):
    def test_the_lock_file_is_named_from_git_stderr(self):
        err = ("fatal: Unable to create '/w/lane1/.git/index.lock': File exists.\n\n"
               "Another git process seems to be running in this repository, e.g.\n"
               "remove the file manually to continue.\n")
        self.assertEqual(workspace.blocked_path(err, "/w/lane1"), "/w/lane1/.git/index.lock")

    def test_a_relative_path_is_resolved_against_the_lane(self):
        err = "fatal: Unable to create '.git/index.lock': File exists."
        self.assertEqual(workspace.blocked_path(err, "/w/lane1"), "/w/lane1/.git/index.lock")

    def test_checkout_refusal_names_the_file(self):
        err = ("error: The following untracked working tree files would be overwritten by "
               "checkout:\n\tb.txt\nPlease move or remove them before you switch branches.")
        self.assertEqual(workspace.blocked_path(err, "/w/lane1"), "/w/lane1/b.txt")

    def test_no_path_in_the_message_gives_empty(self):
        self.assertEqual(workspace.blocked_path("fatal: something else", "/w/lane1"), "")


class WorkspaceErrorCarriesPath(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "lane1"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        for key, val in (("user.name", "Test"), ("user.email", "t@example.com")):
            subprocess.run(["git", "-C", str(self.repo), "config", key, val], check=True)
        (self.repo / "a.txt").write_text("a\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "seed"], check=True)

    def test_a_locked_index_names_the_lock_file_and_keeps_stderr(self):
        lock = self.repo / ".git" / "index.lock"
        lock.write_text("")
        with self.assertRaises(workspace.WorkspaceError) as caught:
            workspace._git(self.repo, ["reset", "--hard", "--quiet"], {})
        exc = caught.exception
        self.assertEqual(exc.blocker, os.path.realpath(str(lock)))
        self.assertIn("index.lock", str(exc))
        self.assertIn("File exists", exc.stderr)

    def test_a_message_with_no_file_has_no_blocker(self):
        with self.assertRaises(workspace.WorkspaceError) as caught:
            workspace._git(self.repo, ["rev-parse", "--verify", "--quiet", "nope"], {})
        self.assertEqual(caught.exception.blocker, "")


if __name__ == "__main__":
    unittest.main()
