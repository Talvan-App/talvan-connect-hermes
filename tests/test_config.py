"""The three turn limits keep their documented environment names.

`TALVAN_TURN_TIMEOUT` was a 900 s total-turn kill; it stays the hard ceiling so an
install that already sets it still bounds a turn, and the two silence values sit
beside it (`TALVAN_TURN_IDLE`, `TALVAN_TURN_FIRST_EVENT`).
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked.config import load_settings  # noqa: E402

NAMES = ("TALVAN_TURN_TIMEOUT", "TALVAN_TURN_IDLE", "TALVAN_TURN_FIRST_EVENT")


class TurnLimits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.backup = dict(os.environ)
        os.environ["HERMES_HOME"] = self.tmp.name
        for name in NAMES:
            os.environ.pop(name, None)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.backup)
        self.tmp.cleanup()

    def test_a_turn_is_bounded_by_an_hour_and_stopped_on_silence(self):
        settings = load_settings()
        self.assertEqual(settings.turn_timeout_seconds, 3600, "a 20-minute turn must fit")
        self.assertEqual(settings.turn_idle_seconds, 180)
        self.assertEqual(settings.turn_first_event_seconds, 600)

    def test_the_environment_still_names_the_ceiling_and_names_the_silence(self):
        os.environ["TALVAN_TURN_TIMEOUT"] = "1200"
        os.environ["TALVAN_TURN_IDLE"] = "90"
        os.environ["TALVAN_TURN_FIRST_EVENT"] = "240"
        settings = load_settings()
        self.assertEqual(settings.turn_timeout_seconds, 1200)
        self.assertEqual(settings.turn_idle_seconds, 90)
        self.assertEqual(settings.turn_first_event_seconds, 240)


if __name__ == "__main__":
    unittest.main()
