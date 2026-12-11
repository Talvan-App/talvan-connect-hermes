"""Doctor warnings describe configuration that is legal but surprising.

The gate defaults are safety-relevant: a seat with `personal_agent` off runs any
asker's turn with this profile's tools. Doctor should say so before a person finds
out from a stranger's ask.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked.cli import gate_warnings  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402


class GateWarnings(unittest.TestCase):
    def test_an_open_seat_is_called_out(self):
        warnings = gate_warnings(Settings(personal_agent=False))
        self.assertTrue(any("personal_agent is off" in w for w in warnings))

    def test_a_gate_with_no_owner_says_nothing_can_run(self):
        warnings = gate_warnings(Settings(personal_agent=True))
        self.assertTrue(any("no owner is configured" in w for w in warnings))

    def test_a_name_only_gate_is_weaker_and_says_so(self):
        warnings = gate_warnings(Settings(personal_agent=True, owner_names="Alex"))
        self.assertTrue(any("display names" in w for w in warnings))

    def test_a_pinned_owner_has_no_gate_warning(self):
        warnings = gate_warnings(Settings(personal_agent=True, owner_id="usr_1"))
        self.assertEqual([w for w in warnings if "owner" in w or "personal_agent" in w], [])

    def test_draft_mode_with_no_one_allowed_is_closed(self):
        warnings = gate_warnings(Settings(personal_agent=True, owner_id="usr_1",
                                          release_mode="draft"))
        self.assertTrue(any("draft mode is on and closed" in w for w in warnings))

    def test_draft_mode_without_the_owner_gate_never_applies(self):
        warnings = gate_warnings(Settings(personal_agent=False, release_mode="draft"))
        self.assertTrue(any("draft mode never applies" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
