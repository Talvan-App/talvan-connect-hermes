"""The seat's own record must not grow without a bound.

`events.jsonl` takes a line per run, turn, step and decision. A seat that runs for
months would otherwise fill a small disk with its own bookkeeping, so it rotates
once at the cap and keeps one backup for support.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked import supervisor  # noqa: E402


class Rotation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_home = os.environ.get("HERMES_HOME")
        self.old_max = os.environ.get("TALVAN_EVENTS_MAX")
        os.environ["HERMES_HOME"] = self.tmp.name
        os.environ["TALVAN_EVENTS_MAX"] = "1024"

    def tearDown(self):
        for key, old in (("HERMES_HOME", self.old_home), ("TALVAN_EVENTS_MAX", self.old_max)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        self.tmp.cleanup()

    def test_the_file_rotates_once_past_the_cap_and_keeps_one_backup(self):
        supervisor.record("first", blob="x" * 2000)
        path = supervisor.events_path()
        self.assertGreaterEqual(path.stat().st_size, 1024)

        supervisor.record("second", blob="y" * 2000)
        backup = path.with_name(path.name + ".1")
        self.assertTrue(backup.exists(), "the old file is kept as events.jsonl.1")
        self.assertIn("first", backup.read_text(encoding="utf-8"))
        live = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["kind"] for row in live], ["second"],
                         "the live file starts clean after a rotation")

        # A second rotation replaces the backup rather than growing a chain.
        supervisor.record("third", blob="z" * 2000)
        self.assertIn("second", backup.read_text(encoding="utf-8"))
        self.assertNotIn("first", backup.read_text(encoding="utf-8"))

    def test_events_still_read_back_after_rotation(self):
        supervisor.record("one")
        supervisor.record("two", blob="x" * 2000)
        supervisor.record("three")
        kinds = [row["kind"] for row in supervisor.read_events(limit=10)]
        self.assertEqual(kinds, ["three"])


if __name__ == "__main__":
    unittest.main()
