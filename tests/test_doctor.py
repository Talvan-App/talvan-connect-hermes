"""Doctor warnings describe configuration that is legal but surprising.

The gate defaults are safety-relevant: a seat with `personal_agent` off runs any
asker's turn with this profile's tools. Doctor should say so before a person finds
out from a stranger's ask.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked.cli import gate_warnings, token_shadow_warning  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402


class TokenShadowWarning(unittest.TestCase):
    def test_a_github_token_line_in_the_profile_env_is_named_with_its_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("TALVAN_RUNTIME_TOKEN=tvr_x\n", encoding="utf-8")
            self.assertIsNone(token_shadow_warning(env_file))
            env_file.write_text("# GH_TOKEN=old\nGITHUB_TOKEN=ghp_mine\n", encoding="utf-8")
            warning = token_shadow_warning(env_file)
            self.assertIn(f"{env_file}:2 sets GITHUB_TOKEN", warning)
            self.assertIn("refuses such a run", warning)
            self.assertIn("delete or comment out", warning.lower())
            self.assertNotIn("ghp_mine", warning)
            env_file.write_text("TALVAN_GITHUB_TOKEN=ghp_mine\n", encoding="utf-8")
            self.assertIn("sets TALVAN_GITHUB_TOKEN", token_shadow_warning(env_file))

    def test_a_seat_without_coding_lanes_is_not_told_it_refuses_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("GH_TOKEN=ghp_mine\n", encoding="utf-8")
            warning = token_shadow_warning(env_file, coding=False)
            self.assertIn(f"{env_file}:1 sets GH_TOKEN", warning)
            self.assertNotIn("refuses such a run", warning)
            self.assertNotIn("ghp_mine", warning)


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

    def test_draft_mode_without_the_owner_gate_never_applies(self):
        warnings = gate_warnings(Settings(personal_agent=False, release_mode="draft"))
        self.assertTrue(any("draft mode never applies" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
