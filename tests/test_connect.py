"""`hermes talvan connect --code ...`: trade the one-time code, then set the seat up."""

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


class Connect(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="talvan-connect-")
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.saved = {key: os.environ.get(key) for key in
                      ("HERMES_HOME", "HERMES_PROFILE", "TALVAN_RUNTIME_TOKEN")}
        os.environ["HERMES_HOME"] = self.home
        os.environ.pop("HERMES_PROFILE", None)
        os.environ.pop("TALVAN_RUNTIME_TOKEN", None)
        self.mock = MockTalvan()
        self.base = self.mock.start()
        self.written = {}
        self.saved_setter = cli._set_setting
        # The real `hermes config set` run against a fresh HERMES_HOME makes Hermes install
        # its default plugins (hundreds of MB) into the throwaway home in a detached pass
        # that outlives the test (ENG-287). Record the wizard's calls instead.
        cli._set_setting = lambda key, value: self.written.__setitem__(key, value)

    def tearDown(self):
        cli._set_setting = self.saved_setter
        self.mock.stop()
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def run_connect(self, code):
        args = SimpleNamespace(command="connect", code=code, api_base=self.base,
                               token_stdin=False, yes=False, owner_id="", mode="",
                               no_boot=True, force=False)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli._connect(args)
        return rc, out.getvalue(), err.getvalue()

    def test_a_code_is_traded_once_and_the_seat_starts(self):
        rc, out, err = self.run_connect("PAIR-CODE")
        self.assertEqual(rc, 0, err)
        self.assertIn("Code accepted", out)
        self.assertIn("the token works", out)
        self.assertIn("Done.", out)
        env = Path(self.home, ".env")
        self.assertIn(f"TALVAN_RUNTIME_TOKEN={self.mock.token}", env.read_text())
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        pair = [r for r in self.mock.requests if r[1] == "/v1/ai-agent-runtime/pair"]
        self.assertEqual(len(pair), 1)
        self.assertEqual(pair[0][2], {"code": "PAIR-CODE"})
        self.assertNotIn(self.mock.token, out, "the token is never printed")
        self.assertEqual(self.written, {"personal_agent": "true", "release_mode": "refuse",
                                        "owner_id": "usr_owner", "api_base": self.base})

    def test_a_used_or_expired_code_names_the_next_move(self):
        rc, out, err = self.run_connect("WRONG-CODE")
        self.assertEqual(rc, 2)
        self.assertIn("expired or was already used", err)
        self.assertIn("Ask for a new code in Talvan", err)
        self.assertFalse(Path(self.home, ".env").exists(), "no token on disk")

    def test_a_code_survives_once_only(self):
        self.assertEqual(self.run_connect("PAIR-CODE")[0], 0)
        rc, _, err = self.run_connect("PAIR-CODE")
        self.assertEqual(rc, 2)
        self.assertIn("expired or was already used", err)


if __name__ == "__main__":
    unittest.main()
