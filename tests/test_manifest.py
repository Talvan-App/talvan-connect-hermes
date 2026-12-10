"""The manifest, the code and the defaults must name the same plugin.

A published plugin has three copies of the same facts: ``plugin.yaml`` (what Hermes and the
catalog read), ``talvan_linked/__init__.py`` (what the status line and the repo tag say), and
``config.py`` (what the settings loader will actually honour). Drift between them is how a
setting ships in the docs but is silently ignored at runtime, so the tests below compare the
files directly instead of trusting the README.
"""

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked import __version__  # noqa: E402
from talvan_linked.config import DEFAULTS  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, "plugin.yaml")


def _manifest_text() -> str:
    with open(MANIFEST, encoding="utf-8") as fh:
        return fh.read()


def _field(name: str) -> str:
    found = re.search(rf"^{name}:\s*(.+)$", _manifest_text(), re.MULTILINE)
    return found.group(1).strip().strip('"\'') if found else ""


def _schema_keys() -> set:
    """Top-level keys under ``config_schema:`` (two-space indent), without a YAML dependency."""
    lines = _manifest_text().splitlines()
    keys, inside = set(), False
    for line in lines:
        if line.startswith("config_schema:"):
            inside = True
            continue
        if inside:
            if line and not line.startswith(" "):
                break
            found = re.match(r"^  ([A-Za-z0-9_]+):\s*$", line)
            if found:
                keys.add(found.group(1))
    return keys


class Manifest(unittest.TestCase):
    def test_the_version_in_the_manifest_and_the_code_agree(self):
        self.assertEqual(_field("version"), __version__)

    def test_the_manifest_names_an_entrypoint_and_a_label(self):
        self.assertEqual(_field("name"), "talvan-linked-seat")
        self.assertEqual(_field("label"), "Talvan Connect")
        self.assertEqual(_field("license"), "MIT")
        self.assertTrue(_field("requires_hermes"),
                        "a public plugin must say which Hermes it supports")
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "__init__.py")))

    def test_every_setting_the_code_reads_is_declared_in_the_manifest(self):
        missing = sorted(set(DEFAULTS) - _schema_keys())
        self.assertFalse(missing,
                         f"config.py reads settings the manifest never shows: {missing}")

    def test_the_manifest_declares_no_setting_the_code_ignores(self):
        # `token` is the one schema entry with no default: secrets.py reads it, not config.py.
        unread = sorted(_schema_keys() - set(DEFAULTS) - {"token"})
        self.assertFalse(unread,
                         f"plugin.yaml declares settings config.py never reads: {unread}")


if __name__ == "__main__":
    unittest.main()
