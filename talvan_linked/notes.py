"""Check a turn's calls before they are posted, so Talvan never has to refuse them for their form.

Talvan refuses a run's note on an issue when it reads as a wall or says nothing (ENG-77, ENG-276),
and refuses a write that has no one-line `why`. Each refusal used to cost a posted step, a refused
call on the record and a whole second model turn. From 6 to 19 December 2026 that was 59 of this
seat's 887 calls.

This module is a faithful port of Talvan's own check (`crates/talvan-db-tracker/src/tracker/
words.rs`), so the seat can ask the model once more *before* posting, quoting the same counts.
Talvan stays the authority: when the seat has no retries left it posts anyway and the server
decides. Everything here is pure.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional

# Fitted to the notes seats actually wrote (ENG-276): the 14 captured reports run to 50 words a
# sentence, 264 words a paragraph and 2,579 characters.
MAX_SENTENCE = 60
MAX_PARAGRAPH = 300
MAX_REPEATS = 3
MIN_REPEAT_WORDS = 5
MAX_SUMMARY = 4_000
MAX_DETAILS = 20_000

# The one rule a brief states up front, in the words Talvan's refusal uses.
RULE = (f"A note on an issue (an issue's summary, a comment, an edit, the finish summary) is three "
        f"parts: one line, a short body, then the rest in `details`. Talvan counts it: an empty "
        f"note, more than {MAX_SENTENCE} words a sentence, more than {MAX_PARAGRAPH} words a "
        f"paragraph, a sentence of {MIN_REPEAT_WORDS} words or more written over {MAX_REPEATS} "
        f"times, or a summary over {MAX_SUMMARY} characters is refused with its counts. "
        f"Identifiers in the prose are fine. Branch names, commits, checks and paths go in "
        f"`details`.")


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


def _key(s: str) -> str:
    """A sentence's words with the punctuation around each word dropped and case folded."""
    out: list[str] = []
    for w in s.split():
        start, end = 0, len(w)
        while start < end and not _alnum(w[start]):
            start += 1
        while end > start and not _alnum(w[end - 1]):
            end -= 1
        if start < end:
            out.append(w[start:end].lower())
    return " ".join(out)


def repeats(split: list[str]) -> int:
    """The most times any one sentence of MIN_REPEAT_WORDS words or more appears: 1 when every
    sentence is different, 0 when none is long enough, 40 for one sentence written 40 times."""
    seen: dict[str, int] = {}
    most = 0
    for s in split:
        key = _key(s)
        if not key or words(key) < MIN_REPEAT_WORDS:
            continue
        n = seen.get(key, 0) + 1
        seen[key] = n
        most = max(most, n)
    return most


def count(text: str) -> dict:
    """{words, sentence, paragraph, repeats, chars}: what Talvan counts in a run's note."""
    split = sentences(text)
    return {
        "words": words(text),
        "sentence": max((words(s) for s in split), default=0),
        "paragraph": max((words(p) for p in paragraphs(text)), default=0),
        "repeats": repeats(split),
        "chars": len(text),
    }


def broken(c: dict) -> list[str]:
    """Which parts of the shape the note breaks, in the order the refusal names them: `empty`,
    `sentence`, `paragraph`, `repeated`, `length`. A note with no words breaks only `empty`,
    unless it is also past the length: an emoji-only wall is `length`."""
    if c["words"] == 0 and c["chars"] <= MAX_SUMMARY:
        return ["empty"]
    out: list[str] = []
    if c["sentence"] > MAX_SENTENCE:
        out.append("sentence")
    if c["paragraph"] > MAX_PARAGRAPH:
        out.append("paragraph")
    if c["repeats"] > MAX_REPEATS:
        out.append("repeated")
    if c["chars"] > MAX_SUMMARY:
        out.append("length")
    return out


def refusal(text: str) -> Optional[str]:
    """Talvan's own sentence for a note it would refuse, or None when it passes."""
    c = count(text)
    parts = broken(c)
    if not parts:
        return None
    if parts[0] == "empty":
        return ("A note is three parts: one line, a short body, then the rest in details. This "
                "one is empty: say what changed or where it stopped.")
    if c["words"] == 0:
        return ("A note is three parts: one line, a short body, then the rest in details. This "
                f"one has no words and {c['chars']} characters ({MAX_SUMMARY} at most). Say what "
                "changed or where it stopped, and keep it shorter.")
    times = "time" if c["repeats"] == 1 else "times"
    return ("A note is three parts: one line, a short body, then the rest in details. This one has "
            f"a longest sentence of {c['sentence']} words ({MAX_SENTENCE} at most), a longest "
            f"paragraph of {c['paragraph']} words ({MAX_PARAGRAPH} at most), one sentence written "
            f"{c['repeats']} {times} ({MAX_REPEATS} at most), and {c['chars']} characters "
            f"({MAX_SUMMARY} at most). Put branch names, commits, checks and paths in details.")


_DREW_ON = re.compile(r"<!--\s*drew_on:.*?-->", re.DOTALL)


def _first(payload: dict, *names: str) -> Optional[str]:
    for name in names:
        value = payload.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def notes_of(call: dict) -> list[tuple[str, str]]:
    """The (field, text) pairs Talvan checks on this call, read the way the server reads them.

    A comment's summary and a finish's summary are required of a run, so a missing or empty one is
    read as the empty note Talvan refuses. An issue's summary or description is optional: an empty
    one clears it and is not a note. An edit to nothing keeps Talvan's own "delete it" hint.
    """
    name = call.get("name")
    raw = call.get("input")
    payload: dict = raw if isinstance(raw, dict) else {}
    found: list[tuple[str, Optional[str]]] = []
    if name == "tracker_create_issue":
        found.append(("summary", _first(payload, "summary", "description")))
    elif name in ("tracker_comment_issue", "tracker_comment"):
        found.append(("summary", _first(payload, "summary", "body") or ""))
    elif name == "tracker_edit_comment":
        found.append(("body", _first(payload, "body")))
    elif name == "tracker_update_issues":
        for i, item in enumerate(payload.get("issues") or []):
            if isinstance(item, dict):
                found.append((f"issues[{i}].summary", _first(item, "summary", "description")))
    elif name == "finish":
        text = _first(payload, "summary")
        found.append(("summary", _DREW_ON.sub("", text).strip() if text else ""))
    return [(f, t) for f, t in found if t is not None]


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
