"""The seat sees the team and the one thing waiting on the person.

The team directory (ENG-170 follow-up) lets a seat read who it works with: handle, name, job,
state, products and whether each agent accepts delegation, over the runtime token it already
holds. The Needs-you list (slice 4) puts one line in `hermes talvan status`: how many things
wait on the person, one count per group, and the one item to act on first. That read is best
effort: an older Talvan, a refusal or no network adds nothing to the panel and never breaks it.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock as umock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mock_talvan import MockTalvan  # noqa: E402
from talvan_linked import cli, guide, tool  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402
from talvan_linked.protocol import Client  # noqa: E402

TEAM = {
    "me": {"id": "agt_1", "handle": "fixer", "name": "Fixer"},
    "spawn_agents": True,
    "may_read_agents": True,
    "agents": [{
        "id": "agt_2",
        "handle": "nt3",
        "name": "NT3",
        "job": "Engineer",
        "state": "active",
        "runtime": "linked",
        "connected": True,
        "personal": True,
        "products": ["tracker"],
        "owner_kind": "person",
        "owner": "Nathan",
        "levels": {},
        "accepts_delegation": True,
        "delegate_allowed": True,
        "delegation_reason": None,
    }],
}

ROWS = [
    {"key": "agents:approval:chg_1", "source": "agents", "id": "chg_1",
     "kind": "agents.approval", "group": "door",
     "title": "Send the reply to Acme", "why": "A person has to say yes before it sends.",
     "blocked_since": "2026-12-21T01:00:00Z"},
    {"key": "agents:brief:ses_2", "source": "agents", "id": "ses_2",
     "kind": "agents.brief", "group": "review",
     "title": "Keep the brief for the tracker sync", "why": "The agent waits on your words.",
     "blocked_since": "2026-12-21T02:00:00Z"},
    {"key": "agents:stall:ses_3", "source": "agents", "id": "ses_3",
     "kind": "agents.stall", "group": "stuck",
     "title": "Tracker sync stalled", "why": "One button starts it again.",
     "blocked_since": "2026-12-21T03:00:00Z"},
]


def _settings(**overrides) -> Settings:
    base = {"personal_agent": True, "owner_id": "usr_owner", "owner_display_name": "Nathan",
            "release_mode": "draft"}
    base.update(overrides)
    return Settings(**base)


class SeatTeamAndWaitingCase(unittest.TestCase):
    def setUp(self):
        self.mock = MockTalvan()
        self.base = self.mock.start()
        self.client = Client(self.base, self.mock.token)
        self._client = tool._client
        tool._client = lambda: Client(self.base, self.mock.token)

    def tearDown(self):
        tool._client = self._client
        self.mock.stop()

    # -- the team directory ------------------------------------------------
    def test_the_client_reads_the_team_directory_with_the_runtime_bearer(self):
        self.mock.agents_directory = dict(TEAM)
        got = self.client.agents()
        self.assertEqual(got["agents"][0]["handle"], "nt3")
        self.assertTrue(got["agents"][0]["accepts_delegation"])
        method, path, _ = self.mock.requests[-1]
        self.assertEqual(method, "GET")
        self.assertEqual(path, "/v1/ai-agent-runtime/agents")

    def test_the_agents_tool_fences_the_team_as_data(self):
        self.mock.agents_directory = dict(TEAM)
        out = tool.agents_handler({})
        self.assertIn("UNTRUSTED DATA", out)
        self.assertIn(tool.RECORDS_OPEN, out)
        self.assertTrue(out.rstrip().endswith(tool.RECORDS_CLOSE))
        self.assertIn("nt3", out)
        self.assertIn("Engineer", out)

    def test_a_refused_directory_read_is_one_sentence_and_never_raises(self):
        self.mock.lookup_refusal = (403, {
            "error": "Looking things up between jobs is off for this agent.",
            "code": "lookups_off"})
        out = tool.agents_handler({})
        self.assertIn("Talvan didn't allow this read (team directory): "
                      "Looking things up between jobs is off for this agent.", out)
        self.assertNotIn(tool.RECORDS_OPEN, out)

    def test_a_directory_read_that_fails_says_so_in_words(self):
        self.mock.lookup_refusal = (503, {"error": "Talvan is restarting."})
        out = tool.agents_handler({})
        self.assertIn("Talvan did not answer the read (team directory): Talvan is restarting.",
                      out)
        self.assertNotIn(tool.RECORDS_OPEN, out)

    # -- the Needs-you read -------------------------------------------------
    def test_the_client_asks_for_needs_you_with_a_limit_and_the_token(self):
        self.mock.needs_you_rows = [dict(r) for r in ROWS]
        got = self.client.needs_you(limit=3)
        self.assertEqual(len(got["rows"]), 3)
        method, path, _ = self.mock.requests[-1]
        self.assertEqual(method, "GET")
        self.assertEqual(path, "/v1/ai-agent-runtime/needs-you?limit=3")

    # -- the counts ---------------------------------------------------------
    def test_the_counts_use_the_servers_group_when_it_sends_one(self):
        got = guide.waiting_summary([dict(r, group="door", kind="support.conversation")
                                     for r in ROWS[:1]] + [dict(ROWS[1]), dict(ROWS[2])])
        self.assertEqual(got, {
            "total": 3, "doors": 1, "reviews": 1, "stuck": 1,
            "top": {"title": "Send the reply to Acme",
                    "why": "A person has to say yes before it sends."},
        })

    def test_an_older_server_without_group_maps_the_kind_the_same_way(self):
        rows = [
            {"kind": "agents.approval", "title": "a", "why": ""},          # door
            {"kind": "tracker.change", "title": "b", "why": ""},           # door
            {"kind": "agents.brief", "title": "c", "why": ""},             # review
            {"kind": "support.conversation", "title": "d", "why": ""},     # review
            {"kind": "agents.stall", "title": "e", "why": ""},             # stuck
            {"kind": "agents.failed_start", "title": "f", "why": ""},      # stuck
            {"kind": "something.else", "title": "g", "why": ""},           # review
        ]
        got = guide.waiting_summary(rows)
        self.assertEqual((got["doors"], got["reviews"], got["stuck"]), (2, 3, 2))
        self.assertEqual(got["total"], 7)

    # -- the status panel ---------------------------------------------------
    def _status(self, *, as_json: bool = False, rows=None, refusal=None) -> tuple[int, str]:
        self.mock.needs_you_rows = list(rows or [])
        self.mock.needs_you_refusal = refusal
        settings = _settings()
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as scratch, \
                umock.patch.object(cli, "load_settings", lambda: settings), \
                umock.patch.object(cli.secrets, "read_token",
                                   lambda _d=None: (self.mock.token, "env")), \
                umock.patch.object(cli.supervisor, "data_dir", lambda: Path(scratch)), \
                umock.patch.object(cli.supervisor, "effective_status",
                                   lambda: {"state": "idle", "pid": 0}), \
                umock.patch.object(cli.supervisor, "pid_alive", lambda _pid: True), \
                umock.patch.object(cli.supervisor, "list_pending", lambda: []), \
                umock.patch.object(cli, "Client", lambda base, token: Client(self.base, token)):
            with redirect_stdout(out):
                code = cli._status(as_json=as_json)
        return code, out.getvalue()

    def test_status_with_nothing_waiting_says_so_plainly(self):
        code, text = self._status(rows=[])
        self.assertEqual(code, 0)
        self.assertIn("Nothing is waiting on you.", text)
        self.assertNotIn("Waiting on", text)

    def test_status_text_reads_the_three_groups_and_the_top_item(self):
        code, text = self._status(rows=[dict(r) for r in ROWS])
        self.assertEqual(code, 0)
        self.assertIn("Waiting on Nathan: 3 (1 door, 1 review, 1 stuck)", text)
        self.assertIn("Send the reply to Acme — A person has to say yes before it sends.", text)

    def test_the_top_item_line_is_short_even_when_the_title_and_why_are_long(self):
        row = dict(ROWS[0], title="Send the reply " + "to a very long list of customers " * 4,
                   why="A person has to say yes before it sends " + "because it leaves Talvan " * 4)
        code, text = self._status(rows=[row])
        self.assertEqual(code, 0)
        top = next(line for line in text.splitlines() if line.startswith("    Send the reply"))
        self.assertLessEqual(len(top.strip()), 110)
        self.assertTrue(top.rstrip().endswith("…"))

    def test_status_json_carries_the_waiting_object(self):
        code, text = self._status(as_json=True, rows=[dict(r) for r in ROWS])
        self.assertEqual(code, 0)
        data = json.loads(text)
        self.assertEqual(data["waiting"], {
            "total": 3, "doors": 1, "reviews": 1, "stuck": 1,
            "top": {"title": "Send the reply to Acme",
                    "why": "A person has to say yes before it sends."},
        })

    def test_status_json_waiting_is_null_when_nothing_is_waiting(self):
        code, text = self._status(as_json=True, rows=[])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["waiting"],
                         {"total": 0, "doors": 0, "reviews": 0, "stuck": 0})

    def test_a_refused_needs_you_read_shows_nothing_and_status_still_opens(self):
        code, text = self._status(
            rows=[dict(r) for r in ROWS],
            refusal=(403, {"error": "You can't read that list.", "code": "lookups_off"}))
        self.assertEqual(code, 0)
        self.assertIn("Running — idle", text)
        self.assertNotIn("Waiting on", text)
        self.assertNotIn("Nothing is waiting on you.", text)
        self.assertNotIn("Traceback", text)

    def test_an_older_server_without_needs_you_shows_nothing_extra(self):
        code, text = self._status(refusal=(404, {"error": "not found"}))
        self.assertEqual(code, 0)
        self.assertIn("Running — idle", text)
        self.assertNotIn("Waiting on", text)
        code, payload = self._status(as_json=True, refusal=(404, {"error": "not found"}))
        self.assertEqual(code, 0)
        self.assertIsNone(json.loads(payload)["waiting"])

    def test_no_token_leaves_the_panel_as_it_was(self):
        from talvan_linked.secrets import TokenError
        settings = _settings()

        def missing(_d=None):
            raise TokenError("No token is stored.")

        with umock.patch.object(cli.secrets, "read_token", missing), \
                umock.patch.object(cli, "load_settings", lambda: settings):
            self.assertIsNone(cli._waiting(settings))


if __name__ == "__main__":
    unittest.main()
