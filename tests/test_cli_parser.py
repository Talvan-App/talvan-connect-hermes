"""`hermes talvan ...` builds a parser: one flag name, declared once.

0.7.0 shipped `--label` twice (the ask's page label and the search's label
filter). argparse refuses a duplicate option string, and it does so inside the
`setup_fn` Hermes calls while wiring the CLI command, so the whole
`hermes talvan ...` surface fell back to the top-level help — the seat's own
`hermes talvan run` included. `hermes plugins validate` never calls `setup_fn`,
so nothing caught it. These tests call it.
"""

from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from talvan_linked import cli  # noqa: E402


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="talvan")
    cli.setup(parser)
    return parser.parse_args(argv)


class Parser(unittest.TestCase):
    def test_the_parser_builds(self):
        """A duplicate option string raises here, not inside Hermes's wiring."""
        parser = argparse.ArgumentParser(prog="talvan")
        cli.setup(parser)
        self.assertEqual(parser.prog, "talvan")

    def test_issue_takes_an_identifier(self):
        args = parse(["issue", "--issue", "ENG-64", "--comments", "5"])
        self.assertEqual(args.command, "issue")
        self.assertEqual(args.issue, "ENG-64")
        self.assertEqual(args.comments, 5)

    def test_issues_takes_the_filters(self):
        args = parse(["issues", "--q", "look things up", "--team", "ENG", "--label", "Feature",
                      "--mine", "--limit", "3"])
        self.assertEqual(args.command, "issues")
        self.assertEqual(args.q, "look things up")
        self.assertEqual(args.label, "Feature")
        self.assertTrue(args.mine)
        self.assertEqual(args.limit, 3)

    def test_ask_still_takes_its_label(self):
        args = parse(["ask", "--prompt", "file a note", "--label", "From Hermes"])
        self.assertEqual(args.command, "ask")
        self.assertEqual(args.label, "From Hermes")

    def test_connect_takes_the_code(self):
        args = parse(["connect", "--code", "ABCD-1234"])
        self.assertEqual(args.command, "connect")
        self.assertEqual(args.code, "ABCD-1234")

    def test_clean_takes_dry_run(self):
        args = parse(["clean", "--dry-run"])
        self.assertEqual(args.command, "clean")
        self.assertTrue(args.dry_run)


if __name__ == "__main__":
    unittest.main()
