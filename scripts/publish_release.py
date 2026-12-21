#!/usr/bin/env python3
"""Tag and publish the plugin version when it is newer than the newest tag (ENG-126).

Run by .github/workflows/release.yml on push to main. It reads the version in
plugin.yaml; if it is newer than the highest existing vX.Y.Z tag it creates the
annotated tag, pushes it, and publishes the GitHub release whose notes are the
matching CHANGELOG section. A missing CHANGELOG heading fails before any tag is
made, so the red run is visible.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def parse_version(text: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text.strip())
    if not match:
        raise ValueError(f"not MAJOR.MINOR.PATCH: {text!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def manifest_version(root: Path) -> str:
    text = (root / "plugin.yaml").read_text(encoding="utf-8")
    found = re.search(r'^version:\s*"?([^"\n]+)"?\s*$', text, re.MULTILINE)
    if not found:
        raise ValueError("plugin.yaml has no version")
    return found.group(1).strip()


def highest_version_tag(tags: list[str]) -> tuple[str | None, tuple[int, int, int] | None]:
    best_tag: str | None = None
    best_version: tuple[int, int, int] | None = None
    for raw in tags:
        tag = raw.strip()
        match = TAG_RE.match(tag)
        if not match:
            continue
        version = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if best_version is None or version > best_version:
            best_tag, best_version = tag, version
    return best_tag, best_version


def changelog_section(text: str, version: str) -> str:
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        if re.match(rf"^##\s+{re.escape(version)}(?:\s|$)", line):
            start = index
            break
    if start is None:
        return ""
    section = [lines[start]]
    for line in lines[start + 1:]:
        if line.startswith("## ") or line.startswith("# "):
            break
        section.append(line)
    return "\n".join(section).strip()


def tag_message(version: str, notes: str) -> str:
    for line in notes.splitlines()[1:]:
        line = line.strip()
        if line and not line.startswith("#"):
            return f"{version} — {line}"
    return f"{version} — Talvan Connect {version}"


def main() -> int:
    root = Path(subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"], text=True).strip())
    version = manifest_version(root)
    current = parse_version(version)
    tags = subprocess.check_output(
        ["git", "tag", "--list", "v*"], cwd=root, text=True).splitlines()
    newest_tag, newest = highest_version_tag(tags)
    if newest is not None and current <= newest:
        print(f"release: {version} is not newer than {newest_tag}; nothing to release")
        return 0
    notes = changelog_section((root / "CHANGELOG.md").read_text(encoding="utf-8"), version)
    if not notes:
        print(f"release: CHANGELOG.md has no '## {version}' section; refusing to tag "
              f"v{version}", file=sys.stderr)
        return 1
    tag = f"v{version}"
    subprocess.run(["git", "config", "user.name", "github-actions[bot]"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email",
                    "41898282+github-actions[bot]@users.noreply.github.com"],
                   cwd=root, check=True)
    subprocess.run(["git", "tag", "-a", tag, "-m", tag_message(version, notes)],
                   cwd=root, check=True)
    subprocess.run(["git", "push", "origin", tag], cwd=root, check=True)
    with tempfile.NamedTemporaryFile("w", suffix=".md", encoding="utf-8",
                                     delete=False) as notes_file:
        notes_file.write(notes + "\n")
        notes_path = Path(notes_file.name)
    try:
        subprocess.run(["gh", "release", "create", tag,
                        "--title", f"Talvan Connect {version}",
                        "--notes-file", str(notes_path), "--verify-tag"],
                       cwd=root, check=True)
    finally:
        notes_path.unlink(missing_ok=True)
    print(f"release: published Talvan Connect {version} from {tag}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
