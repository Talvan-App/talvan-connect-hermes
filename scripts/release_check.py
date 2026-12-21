#!/usr/bin/env python3
"""The release gate, in one command: `python scripts/release_check.py`.

It checks the things a tag would make permanent — the two versions agree, the
CHANGELOG names this version, the tree is clean, the suite passes, and Hermes can
still load the tree. It does not tag or push; merging to main does that through
.github/workflows/release.yml (RELEASING.md has the rest).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

ROOT = Path(__file__).resolve().parent.parent


def fail(message: str) -> NoReturn:
    print(f"release-check: {message}", file=sys.stderr)
    raise SystemExit(1)


def manifest_version() -> str:
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    found = re.search(r"^version:\s*\"?([^\"\n]+)\"?\s*$", text, re.MULTILINE)
    if not found:
        fail("plugin.yaml has no version")
    return found.group(1).strip()


def code_version() -> str:
    sys.path.insert(0, str(ROOT))
    import talvan_linked  # noqa: PLC0415 - importing after the path is set is the point

    return talvan_linked.__version__


def changelog_has(version: str) -> bool:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    return re.search(rf"^## {re.escape(version)}\b", text, re.MULTILINE) is not None


def cli_wires() -> None:
    """Build the parser Hermes builds when it wires `hermes talvan ...`.

    `hermes plugins validate` skips the CLI setup_fn, so a bad flag list (0.7.0
    declared `--label` twice) passed it and only broke at use. This is the check
    that would have caught it.
    """
    print("release-check: the CLI parser")
    import argparse  # noqa: PLC0415

    sys.path.insert(0, str(ROOT))
    from talvan_linked import cli  # noqa: PLC0415

    try:
        cli.setup(argparse.ArgumentParser(prog="talvan"))
    except Exception as exc:  # noqa: BLE001 - any failure here breaks the whole command
        fail(f"the CLI parser does not build: {exc}")


def run(argv: list[str], what: str) -> None:
    print(f"release-check: {what}")
    if subprocess.run(argv, cwd=ROOT).returncode != 0:
        fail(f"{what} failed")


def suite_command() -> list[str]:
    """pytest in this interpreter, or under uv on a machine that has not installed it."""
    if subprocess.run([sys.executable, "-c", "import pytest"],
                      capture_output=True).returncode == 0:
        return [sys.executable, "-m", "pytest", "-q"]
    if shutil.which("uv"):
        return ["uv", "run", "--quiet", "--no-project", "--with", "pytest", "pytest", "-q"]
    fail("pytest is not installed and uv was not found; `pip install pytest` first")


def main() -> None:
    version = manifest_version()
    if code_version() != version:
        fail(f"plugin.yaml says {version}, talvan_linked says {code_version()}")
    if not changelog_has(version):
        fail(f"CHANGELOG.md has no '## {version}' heading")
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT,
                           capture_output=True, text=True).stdout.strip()
    if dirty:
        fail("the tree is dirty; commit or stash first:\n" + dirty)
    cli_wires()
    run(suite_command(), "the suite")
    hermes = os.environ.get("HERMES_BIN") or "hermes"
    if subprocess.run(["sh", "-c", f"command -v {hermes}"], capture_output=True).returncode == 0:
        run([hermes, "plugins", "validate", str(ROOT)], "hermes plugins validate")
    else:
        print(f"release-check: no {hermes} on PATH; skipped the loader check")
    print(f"\nrelease-check: {version} is ready.")
    print("Next: open the PR, get ci-ok green, merge; the release workflow tags and")
    print("publishes on main, then install from the tag in a throwaway HERMES_HOME")
    print("(RELEASING.md).")


if __name__ == "__main__":
    main()
