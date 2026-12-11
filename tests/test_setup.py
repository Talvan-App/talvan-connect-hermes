"""`hermes talvan setup` end to end: token verified against Talvan, settings saved, nothing secret in argv."""

from __future__ import annotations

import io
import os
import shutil
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))

from mock_talvan import MockTalvan  # noqa: E402
from talvan_linked import cli  # noqa: E402


class Setup(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="talvan-setup-")
        self.saved = {key: os.environ.get(key) for key in
                      ("HERMES_HOME", "HERMES_PROFILE", "TALVAN_RUNTIME_TOKEN")}
        os.environ["HERMES_HOME"] = self.home
        os.environ.pop("HERMES_PROFILE", None)
        os.environ.pop("TALVAN_RUNTIME_TOKEN", None)
        self.mock = MockTalvan()
        self.base = self.mock.start()
        self.stdin = sys.stdin

    def tearDown(self):
        sys.stdin = self.stdin
        self.mock.stop()
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.home, ignore_errors=True)

    def run_setup(self, **overrides):
        args = SimpleNamespace(token_stdin=True, yes=True, owner_id="usr_owner",
                              mode="draft", api_base=self.base, no_boot=True,
                              force=False)
        for key, value in overrides.items():
            setattr(args, key, value)
        sys.stdin = io.StringIO(self.mock.token + "\n")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli._setup(args)
        return code, out.getvalue(), err.getvalue()

    def test_it_saves_the_token_the_owner_and_the_mode(self):
        code, out, err = self.run_setup()
        self.assertEqual(code, 0, err)
        self.assertIn("the token works", out)
        self.assertIn("Done.", out)
        self.assertIn("approve each ask first; replies held for you", out)

        config = Path(self.home, "config.yaml").read_text()
        self.assertIn("owner_id: usr_owner", config)
        self.assertIn("personal_agent: true", config)
        self.assertIn("release_mode: draft", config)

        env = Path(self.home, ".env")
        self.assertIn(f"TALVAN_RUNTIME_TOKEN={self.mock.token}", env.read_text())
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)

    def test_a_bad_token_is_not_saved(self):
        args = SimpleNamespace(token_stdin=True, yes=True, owner_id="usr_owner",
                               mode="draft", api_base=self.base, no_boot=True,
                               force=False)
        sys.stdin = io.StringIO("tvr_wrong_token\n")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli._setup(args)
        self.assertEqual(code, 3)
        self.assertIn("refused", err.getvalue().lower(), err.getvalue())
        self.assertFalse(Path(self.home, ".env").exists(), "no bad token on disk")


if __name__ == "__main__":
    unittest.main()
