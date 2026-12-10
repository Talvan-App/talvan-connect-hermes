"""The token must be found by a process that has no token in its environment.

A launchd job starts with HERMES_HOME, HERMES_PROFILE and PATH and nothing else,
so this reads the 0600 .env itself, then the Keychain, then the plugin data dir.
"""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked import secrets  # noqa: E402


class TokenStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.backup = dict(os.environ)
        os.environ["HERMES_HOME"] = str(self.home)
        os.environ.pop("HERMES_PROFILE", None)
        os.environ.pop(secrets.ENV_NAME, None)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.backup)
        self.tmp.cleanup()

    def test_a_clean_environment_reads_the_file(self):
        (self.home / ".env").write_text("# hermes\nOTHER=1\nTALVAN_RUNTIME_TOKEN=tvr_fromfile1234\n")
        token, source = secrets.read_token(self.home)
        self.assertEqual(token, "tvr_fromfile1234")
        self.assertEqual(source, str(self.home / ".env"))

    def test_quotes_and_export_are_tolerated(self):
        (self.home / ".env").write_text('export TALVAN_RUNTIME_TOKEN="tvr_quoted 123"\n')
        self.assertEqual(secrets.read_token(self.home)[0], "tvr_quoted 123")

    def test_the_plugin_data_file_is_a_last_resort(self):
        data = self.home / "plugin-data" / "talvan-linked-seat"
        data.mkdir(parents=True)
        (data / "token").write_text("tvr_datafile999\n")
        self.assertEqual(secrets.read_token(data)[0], "tvr_datafile999")

    def test_a_missing_token_says_where_it_looked(self):
        with self.assertRaises(secrets.TokenError) as ctx:
            secrets.read_token(self.home)
        self.assertIn(str(self.home / ".env"), str(ctx.exception))

    def test_writing_keeps_the_rest_of_the_file_and_is_0600(self):
        env = self.home / ".env"
        env.write_text("# hermes\nFOO=bar\n")
        secrets.write_env_token("tvr_written12345")
        text = env.read_text()
        self.assertIn("FOO=bar", text)
        self.assertIn("TALVAN_RUNTIME_TOKEN=tvr_written12345", text)
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        secrets.write_env_token("tvr_second123456")
        self.assertEqual(env.read_text().count("TALVAN_RUNTIME_TOKEN="), 1)

    def test_a_non_tvr_value_is_refused(self):
        with self.assertRaises(secrets.TokenError):
            secrets.write_env_token("something-else")


class NoSecretInThePlist(unittest.TestCase):
    def test_the_boot_payload_carries_no_token(self):
        from talvan_linked import boot

        os.environ["TALVAN_RUNTIME_TOKEN"] = "tvr_mustnotleak"
        try:
            text = repr(boot.payload())
        finally:
            os.environ.pop("TALVAN_RUNTIME_TOKEN", None)
        self.assertNotIn("tvr_", text)
        self.assertNotIn("TALVAN_RUNTIME_TOKEN", text)


if __name__ == "__main__":
    unittest.main()
