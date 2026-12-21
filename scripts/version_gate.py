#!/usr/bin/env python3
"""Fail a pull request that changes runtime files without a version bump (ENG-126).

Usage: python scripts/version_gate.py <base-ref>

Compares HEAD against the merge base with <base-ref>. Docs, tests, workflows and
markdown on their own need no bump; anything that runs on a machine does, and the
version in plugin.yaml must move above the base version. RELEASING.md explains why.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

# What ships in the plugin and runs on a machine. Everything else (docs/**, *.md,
# .github/**, tests/**) is housekeeping and does not force a release.
RUNTIME_FILES = ("plugin.yaml", "__init__.py", "pyproject.toml")
RUNTIME_PREFIXES = ("talvan_linked/", "scripts/")


def parse_version(text: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text.strip())
    if not match:
        raise ValueError(f"not MAJOR.MINOR.PATCH: {text!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def manifest_version(text: str) -> str:
    found = re.search(r'^version:\s*"?([^"\n]+)"?\s*$', text, re.MULTILINE)
    if not found:
        raise ValueError("plugin.yaml has no version")
    return found.group(1).strip()


def is_runtime(path: str) -> bool:
    return path in RUNTIME_FILES or path.startswith(RUNTIME_PREFIXES)


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, text=True,
                          capture_output=True).stdout


def gate(root: Path, base: str) -> int:
    try:
        base_sha = git(root, "merge-base", base, "HEAD").strip()
        changed = [line for line in git(
            root, "diff", "--name-only", "--no-renames", base_sha, "HEAD").splitlines() if line]
        runtime = sorted(path for path in changed if is_runtime(path))
        if not runtime:
            print("version-gate: no runtime files changed; no version bump required")
            return 0
        base_version = manifest_version(git(root, "show", f"{base_sha}:plugin.yaml"))
        current_version = manifest_version(
            (root / "plugin.yaml").read_text(encoding="utf-8"))
        if parse_version(current_version) > parse_version(base_version):
            print(f"version-gate: runtime files changed; version {base_version} -> "
                  f"{current_version}")
            return 0
    except (subprocess.CalledProcessError, ValueError) as exc:
        print(f"version-gate: cannot compare versions: {exc}", file=sys.stderr)
        return 1
    print("version-gate: runtime files changed but the version did not move above the "
          f"merge base ({base_version} -> {current_version})", file=sys.stderr)
    for path in runtime:
        print(f"  changed: {path}", file=sys.stderr)
    print("Bump plugin.yaml and talvan_linked/__init__.py and add a CHANGELOG.md "
          "heading for the new version (see RELEASING.md).", file=sys.stderr)
    return 1


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python scripts/version_gate.py <base-ref>", file=sys.stderr)
        return 2
    root = Path(subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"], text=True).strip())
    return gate(root, argv[1])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
