"""Check a turn's calls before they are posted, so Talvan never has to refuse them for their form.

Talvan refuses a run's note on an issue when it reads as a wall (ENG-77), and refuses a write
that has no one-line `why`. Each refusal used to cost a posted step, a refused call on the record
and a whole second model turn. From 6 to 19 December 2026 that was 59 of this seat's 887 calls.

This module is a faithful port of Talvan's own check (`crates/talvan-db-tracker/src/tracker/
words.rs`), so the seat can ask the model once more *before* posting, quoting the same counts.
Talvan stays the authority: when the seat has no retries left it posts anyway and the server
decides. Everything here is pure.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional

MAX_SENTENCE = 25
MAX_PARAGRAPH = 60
MAX_SUMMARY = 2_000
MAX_DETAILS = 20_000

# The one rule a brief states up front, in the words Talvan's refusal uses.
RULE = (f"A note on an issue (an issue's summary, a comment, an edit, the finish summary) is three "
        f"parts: one line, a short body, then the rest in `details`. Talvan counts it: at most "
        f"{MAX_SENTENCE} words a sentence, {MAX_PARAGRAPH} words a paragraph, {MAX_SUMMARY} "
        f"characters, and no identifiers in the prose (no backticks, commit hashes, branch names, "
        f"paths, `#12`, or snake_case names). Issue keys such as ENG-12 and links are fine. Branch "
        f"names, commits, checks and paths go in `details`.")


def _is_hex(c: str) -> bool:
    return c in "0123456789abcdefABCDEF"


def _alnum(c: str) -> bool:
    return c.isalnum()


def sentences(text: str) -> list[str]:
    """Where a sentence ends: `.`, `!`, `?` or `…` before space or the end, and every line break."""
    out: list[str] = []
    start = 0
    n = len(text)
    for i, c in enumerate(text):
        if c in "\n\r":
            ends = True
        elif c in ".!?…":
            ends = i + 1 >= n or text[i + 1].isspace()
        else:
            ends = False
        if ends:
            out.append(text[start:i])
            start = i + 1
    out.append(text[start:])
    return out


def paragraphs(text: str) -> list[str]:
    """The blocks between blank lines."""
    out: list[str] = []
    start = 0
    offset = 0
    # Split on `\n` only, as Rust's `split_inclusive('\n')` does: a lone `\r` is not a new line here.
    for line in re.findall(r"[^\n]*\n|[^\n]+$", text):
        if not line.strip():
            out.append(text[start:offset])
            start = offset + len(line)
        offset += len(line)
    out.append(text[start:])
    return out


def words(text: str) -> int:
    """Runs that hold a letter or a digit, so a list's `-` or a heading's `##` is not a word."""
    return sum(1 for w in text.split() if any(_alnum(c) for c in w))


def bare(token: str) -> str:
    keep = lambda c: _alnum(c) or c in "#/_-"  # noqa: E731
    start, end = 0, len(token)
    while start < end and not keep(token[start]):
        start += 1
    while end > start and not keep(token[end - 1]):
        end -= 1
    return token[start:end]


def is_identifier(token: str) -> bool:
    if len(token.encode("utf-8")) < 2:
        return False
    if token.startswith("#"):
        n = token[1:]
        return bool(n) and all(c.isascii() and c.isdigit() for c in n)
    if (7 <= len(token) <= 40 and all(_is_hex(c) for c in token)
            and any(c.isdigit() for c in token) and any(c.isalpha() for c in token)):
        return True
    if "_" in token and all(part and all(_alnum(c) or c == "-" for c in part)
                            for part in token.split("_")):
        return True
    if "://" in token:
        return False
    if "/" in token:
        parts = token.split("/")
        absolute = parts[0] == ""
        body = parts[1:] if absolute else parts
        shaped = lambda p: bool(p) and all(_alnum(c) or c in "-_.@~" for c in p)  # noqa: E731
        if not body or not all(shaped(p) for p in body):
            return False
        marked = any(any(not _alnum(c) for c in p) for p in body)
        return absolute or marked or len(body) >= 3
    return False


def count(text: str) -> dict:
    """{sentence, paragraph, identifiers}: what Talvan counts in a run's note."""
    prose: list[str] = []
    identifiers = 0
    rest = text
    while "`" in rest:
        open_at = rest.index("`")
        prose.append(rest[:open_at])
        after = rest[open_at + 1:]
        if "`" not in after:
            prose.append(rest[open_at:])
            rest = ""
            break
        close = after.index("`")
        if after[:close].strip():
            identifiers += 1
        prose.append(" ")
        rest = after[close + 1:]
    prose.append(rest)
    flat = "".join(prose)
    sentence = max((words(s) for s in sentences(flat)), default=0)
    paragraph = max((words(p) for p in paragraphs(flat)), default=0)
    identifiers += sum(1 for w in flat.split() if is_identifier(bare(w)))
    return {"sentence": sentence, "paragraph": paragraph, "identifiers": identifiers}


def refusal(text: str) -> Optional[str]:
    """Talvan's own sentence for a note it would refuse, or None when it passes."""
    if len(text) > MAX_SUMMARY:
        return (f"A summary holds up to {MAX_SUMMARY} characters (this one is {len(text)}). "
                "Move the rest to details.")
    c = count(text)
    if c["sentence"] <= MAX_SENTENCE and c["paragraph"] <= MAX_PARAGRAPH and c["identifiers"] == 0:
        return None
    ids = {0: "no identifiers", 1: "1 identifier"}.get(c["identifiers"], f"{c['identifiers']} identifiers")
    return ("A note is three parts: one line, a short body, then the rest in details. This one has "
            f"a longest sentence of {c['sentence']} words ({MAX_SENTENCE} at most), a longest "
            f"paragraph of {c['paragraph']} words ({MAX_PARAGRAPH} at most), and {ids} in the "
            "prose (none allowed). Put branch names, commits, checks and paths in details.")


_DREW_ON = re.compile(r"<!--\s*drew_on:.*?-->", re.DOTALL)


def _first(payload: dict, *names: str) -> Optional[str]:
    for name in names:
        value = payload.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def notes_of(call: dict) -> list[tuple[str, str]]:
    """The (field, text) pairs Talvan checks on this call, read the way the server reads them."""
    name = call.get("name")
    raw = call.get("input")
    payload: dict = raw if isinstance(raw, dict) else {}
    found: list[tuple[str, Optional[str]]] = []
    if name == "tracker_create_issue":
        found.append(("summary", _first(payload, "summary", "description")))
    elif name in ("tracker_comment_issue", "tracker_comment"):
        found.append(("summary", _first(payload, "summary", "body")))
    elif name == "tracker_edit_comment":
        found.append(("body", _first(payload, "body")))
    elif name == "tracker_update_issues":
        for i, item in enumerate(payload.get("issues") or []):
            if isinstance(item, dict):
                found.append((f"issues[{i}].summary", _first(item, "summary", "description")))
    elif name == "finish":
        text = _first(payload, "summary")
        found.append(("summary", _DREW_ON.sub("", text).strip() if text else None))
    return [(f, t) for f, t in found if t]


def _wants_why(tools: Iterable[Any]) -> set[str]:
    """Tools whose schema carries `why`: Talvan adds it to every write a person may be asked about."""
    out: set[str] = set()
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        props = ((t.get("schema") or {}).get("properties") or {})
        if "why" in props:
            out.add(str(t.get("name")))
    return out


def _schemas(tools: Iterable[Any]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for t in tools or []:
        if isinstance(t, dict) and isinstance(t.get("schema"), dict):
            props = t["schema"].get("properties")
            if isinstance(props, dict):
                out[str(t.get("name"))] = props
    return out


def _case_slip(name: str, input_: Any, props: dict) -> list[str]:
    """A key the tool does not take whose name is a known key in the wrong case (`Why`, `Title`).

    Talvan refuses the whole call for it (`unknown field ...`, 4 in 887 calls). Only an exact
    case-insensitive match is flagged, so an old alias the schema leaves out is never sent back.
    """
    if not isinstance(input_, dict):
        return []
    lower = {str(k).casefold(): k for k in props}
    return [f"key `{k}` should be `{lower[str(k).casefold()]}`" for k in input_
            if k not in props and str(k).casefold() in lower]


def preflight(calls: list[dict], tools: Iterable[Any] = ()) -> list[str]:
    """Every problem Talvan would refuse these calls for, one sentence each, naming the call."""
    problems: list[str] = []
    wants_why = _wants_why(tools)
    schemas = _schemas(tools)
    for call in calls or []:
        label = f"{call.get('id') or '?'} ({call.get('name')})"
        for field, text in notes_of(call):
            said = refusal(text)
            if said:
                problems.append(f"{label} `{field}`: {said}")
        raw = call.get("input")
        inner_why = raw.get("why") if isinstance(raw, dict) else None
        props = schemas.get(str(call.get("name")))
        if props:
            for slip in _case_slip(str(call.get("name")), raw, props):
                problems.append(f"{label}: {slip}. Talvan refuses a call with an unknown field.")
        if call.get("name") in wants_why and not str(call.get("why") or inner_why or "").strip():
            problems.append(f"{label}: no `why`. Give one line, at most 200 characters; a person "
                            "reads it on the card.")
    return problems
