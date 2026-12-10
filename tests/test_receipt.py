"""`hermes talvan receipt`: what a run did, read after the run has ended.

The context route (`GET /runs/{run}`) needs a live lease and answers 409 once a run is closed, so
a seat that wants to prove what it did had no way to read it back and had to start another run —
a model turn — to ask itself. ENG-45 added the receipt route, read from the stored rows; this
proves the plugin actually reaches it and that the page reads as a sentence.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mock_talvan import MockTalvan  # noqa: E402
from talvan_linked.cli import _receipt_text  # noqa: E402
from talvan_linked.protocol import Client  # noqa: E402

RECEIPT = {
    "run": "agr_done",
    "run_state": "ended",
    "started_at": "2026-12-08T23:41:37Z",
    "ended_at": "2026-12-08T23:42:37Z",
    "end_reason": "Finished.",
    "outcome": "ENG-39 shipped: PR #2709 merged as 52b083fd7, one comment posted, issue moved to Done.",
    "calls": [{"name": "tracker_comment_issue", "ok": True},
              {"name": "tracker_update_issues", "ok": True}],
    "files_changed": [],
}


class ReceiptCase(unittest.TestCase):
    def setUp(self):
        self.mock = MockTalvan()
        self.base = self.mock.start()
        self.client = Client(self.base, self.mock.token)

    def tearDown(self):
        self.mock.stop()

    def test_a_run_that_ended_is_still_readable(self):
        """The whole point: the lease is gone, the record is not."""
        self.mock.receipts["agr_done"] = dict(RECEIPT)
        got = self.client.receipt("agr_done")
        self.assertEqual(got["run"], "agr_done")
        self.assertEqual(got["run_state"], "ended")
        self.assertEqual([c["ok"] for c in got["calls"]], [True, True])
        self.assertEqual(self.mock.requests[-1][0], "GET")
        self.assertEqual(self.mock.requests[-1][1], "/v1/ai-agent-runtime/runs/agr_done/receipt")

    def test_a_session_id_is_asked_for_as_a_run(self):
        """A self-started or delegated ask hands back `ags_…`; the route answers its latest run."""
        self.mock.receipts["ags_ask"] = dict(RECEIPT, run="agr_done")
        self.assertEqual(self.client.receipt("ags_ask")["run"], "agr_done")
        self.assertEqual(self.mock.requests[-1][1], "/v1/ai-agent-runtime/runs/ags_ask/receipt")

    def test_another_runtime_run_is_refused_in_words(self):
        from talvan_linked.protocol import Refused

        with self.assertRaises(Refused):
            self.client.receipt("agr_someone_elses")

    def test_the_page_leads_with_the_outcome_and_counts_the_calls(self):
        text = _receipt_text(dict(RECEIPT))
        self.assertTrue(text.startswith("run agr_done · ended"), text)
        self.assertIn("ENG-39 shipped", text)
        self.assertIn("2/2 ok", text)
        self.assertIn("tracker_comment_issue", text)
        self.assertIn("files      0", text)

    def test_a_refused_call_is_named_rather_than_counted_as_ok(self):
        text = _receipt_text(dict(RECEIPT, calls=[{"name": "tracker_update_issues", "ok": False},
                                                  {"name": "finish", "ok": True}]))
        self.assertIn("1/2 ok", text)
        self.assertIn("refused: tracker_update_issues", text)

    def test_an_empty_answer_says_so_instead_of_printing_blank(self):
        self.assertEqual(_receipt_text({}), "Nothing came back for that run.")


if __name__ == "__main__":
    unittest.main()
