"""Docs that describe settings must move when the settings do.

`tests/test_manifest.py` keeps `plugin.yaml` and `config.py` in step. This file
keeps the two human surfaces — the README settings table and the architecture
module map — from drifting behind the code they describe.
"""

import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, str(ROOT))

from talvan_linked.config import DEFAULTS, ENV_OVERRIDES  # noqa: E402


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _section(text: str, heading: str, next_heading: str) -> str:
    start = text.find(heading)
    end = text.find(next_heading, start + len(heading))
    assert start != -1 and end != -1, f"README is missing the {heading!r} section"
    return text[start:end]


def _settings_table_keys() -> set:
    section = _section(_read("README.md"), "## Settings", "## The token")
    keys = set()
    for line in section.splitlines():
        found = re.match(r"^\| `([a-z_]+)`(?: / `([a-z_]+)`)? \|", line)
        if found:
            keys.update(part for part in found.groups() if part)
    return keys


class ReadmeSettings(unittest.TestCase):
    def test_every_setting_the_code_reads_is_in_the_table(self):
        missing = sorted(set(DEFAULTS) - _settings_table_keys())
        self.assertFalse(missing, f"README settings table is missing: {missing}")

    def test_the_table_does_not_list_a_setting_the_code_dropped(self):
        stale = sorted(_settings_table_keys() - set(DEFAULTS))
        self.assertFalse(stale, f"README settings table lists removed settings: {stale}")

    def test_every_environment_override_is_named(self):
        readme = _read("README.md")
        missing = sorted(name for name in ENV_OVERRIDES.values() if name not in readme)
        self.assertFalse(missing, f"README never names these overrides: {missing}")


class ArchitectureMap(unittest.TestCase):
    def test_every_module_is_described(self):
        doc = _read("docs/architecture.md")
        modules = sorted(p.stem for p in (ROOT / "talvan_linked").glob("*.py")
                         if p.stem != "__init__")
        missing = [name for name in modules if f"`{name}.py`" not in doc]
        self.assertFalse(missing, f"docs/architecture.md does not describe: {missing}")

    def test_every_decision_record_is_indexed(self):
        decisions = ROOT / "docs" / "decisions"
        if not decisions.is_dir():
            self.skipTest("no decision records yet")
        doc = _read("docs/architecture.md")
        missing = [p.name for p in decisions.glob("*.md") if p.name not in doc]
        self.assertFalse(missing, f"docs/architecture.md does not link: {missing}")


if __name__ == "__main__":
    unittest.main()
