"""What a reply may say to someone who is not the seat's owner.

This is the seat half of ENG-51. The server half (PR 2699 and ENG-55) stamps a session with
who asked (`asker_relation`) and what they share with the owner (`scope`), and owns the
approval card and the ledger. This module is the decision, pure and small, so the two halves
cannot drift: `release()` answers one of four things, and the seat and the server must agree
on those four words.

    send       - every label the reply drew on is inside the asker's scope
    summarise  - some are, some are not: answer only from what is inside, with no quotes
    hold       - it needs the owner: draft it, and the owner decides
    deflect    - it touches a never-release class: say nothing, and say it the same way
                 whether or not anything private exists

The default is `hold`, not `send`, because a mistake in the other direction cannot be undone.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Iterable, Optional

# Classes that no grant, no scope and no owner setting can ever release. They are a constant in
# code so that a vocabulary edit cannot widen them by accident.
NEVER_RELEASE: tuple[str, ...] = (
    "never:health",
    "never:money",
    "never:family",
    "never:credential",
    "never:third-party",
)

OUTCOMES = ("send", "summarise", "hold", "deflect")


def _norm(labels: Optional[Iterable[str]]) -> set[str]:
    return {str(x).strip() for x in (labels or ()) if str(x).strip()}


def is_owner(asker: dict, owner_id: Optional[str] = None,
             owner_names: str = "") -> bool:
    """Who is asking. Id first, then the configured names; anything else is not the owner."""
    asked = str((asker or {}).get("id") or "").strip()
    if owner_id and asked and asked == str(owner_id).strip():
        return True
    names = {n.strip().casefold() for n in (owner_names or "").split(",") if n.strip()}
    return bool(names) and str((asker or {}).get("name") or "").strip().casefold() in names


def grant_covers(grant: dict, kind: str = "", label: str = "") -> bool:
    """A standing grant is (who, what kind of ask, which labels, until when). Narrow on purpose."""
    if not grant:
        return False
    kinds = _norm(grant.get("kinds") or ())
    labels = _norm(grant.get("labels") or ())
    if kinds and kind and kind not in kinds:
        return False
    if label:
        # the grant names labels: the reply must draw on one of them. No label to test means
        # the caller is asking about the kind only, which the kinds test above already settled.
        return (not labels) or (label in labels)
    return True


def release(drew_on: Optional[Iterable[str]], scope: Optional[Iterable[str]],
            grants: Optional[Iterable[dict]] = None, kind: str = "",
            ceiling: Optional[Iterable[str]] = None,
            relation: str = "member") -> dict:
    """Decide what may leave.

    drew_on  the labels the reply drew on (the server's `drew_on`, or a page's scope labels)
    scope    what the asker shares with the owner
    grants   the owner's standing grants, each {kinds, labels}
    ceiling  an org's cap, which narrows and never widens
    relation owner | member | guest | external | agent
    """
    drew = _norm(drew_on)
    if (relation or "").strip().casefold() == "owner":
        return {"outcome": "send", "reason": "the owner is asking", "releasable": sorted(drew),
                "held": []}

    never = sorted(drew & set(NEVER_RELEASE))
    if never:
        return {"outcome": "deflect", "reason": "a never-release class", "releasable": [],
                "held": never}

    allowed = _norm(scope)
    cap = _norm(ceiling)
    if cap:
        allowed &= cap          # an org ceiling narrows the asker's scope, it never widens it
    grant_labels: set[str] = set()
    for g in grants or ():
        if isinstance(g, dict) and grant_covers(g, kind):
            grant_labels |= _norm(g.get("labels") or ())
    allowed |= grant_labels

    if not drew:
        return {"outcome": "hold", "reason": "the reply declared no labels, so nothing is proven",
                "releasable": [], "held": []}
    outside = sorted(drew - allowed)
    if not outside:
        return {"outcome": "send", "reason": "inside the asker's scope", "releasable": sorted(drew),
                "held": []}
    if allowed & drew:
        return {"outcome": "summarise", "reason": "partly inside scope; answer from that part only",
                "releasable": sorted(allowed & drew), "held": outside}
    return {"outcome": "hold", "reason": "outside the asker's scope; the owner decides",
            "releasable": [], "held": outside}


LABEL_DB = Path(os.environ.get("GBRAIN_LABEL_DIR") or (Path.home() / ".gbrain" / "labels")) / "scope.sqlite"


def brain_labels(slugs: Iterable[str], db_path: Optional[Path] = None) -> dict:
    """The scope labels gbrain has for these pages, and the strictest sensitivity among them.

    Built by ~/.gbrain/scripts/brain-scope-labels.py. Missing rows are `private`, so a brain that
    has never been labelled releases nothing and a failure here fails closed.
    """
    out = {"slugs": {}, "scope": set(), "sensitivity": "private", "missing": []}
    want = [s for s in (slugs or ()) if s]
    if not want:
        return out
    path = Path(db_path or LABEL_DB)
    if not path.exists():
        out["missing"] = want
        return out
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT slug, scope, sensitivity FROM page_scope WHERE slug IN (%s)"
            % ",".join("?" * len(want)), want).fetchall()
        conn.close()
    except sqlite3.Error:
        out["missing"] = want
        return out
    rank = {"private": 1, "shareable": 0, "never": 2}
    for slug, scope, sens in rows:
        labels = json.loads(scope or "[]")
        out["slugs"][slug] = {"scope": labels, "sensitivity": sens}
        out["scope"] |= set(labels)
        if rank.get(sens, 1) > rank.get(out["sensitivity"], 1):
            out["sensitivity"] = sens
    out["missing"] = [s for s in want if s not in out["slugs"]]
    return out


def deflect_line(owner_label: str = "the owner") -> str:
    """The one sentence a colleague sees instead of a reply the owner has not released.

    It is deliberately the same sentence for `hold` and `deflect`: a different reply for
    "someone will decide" and "there is something private" is itself the disclosure.
    """
    return f"I can pass that to {owner_label}. They'll come back to you."


DEFLECT_LINE = deflect_line()

# A reply declares what it drew on in an HTML comment, which readers never see:
#     <!-- drew_on: project:talvan, project:alpha -->
# A reply with no declaration is held: nothing is proven about it, and the seat cannot ask again.
DREW_ON = re.compile(r"<!--\s*drew_on\s*:\s*([^>]*?)\s*-->", re.IGNORECASE)


def parse_drew_on(text: str) -> tuple[list[str], str]:
    """(labels the reply declared, the text with the declaration removed)."""
    found = DREW_ON.search(text or "")
    if not found:
        return [], text or ""
    labels = [x.strip() for x in re.split(r"[,\n]", found.group(1)) if x.strip()]
    labels = [x for x in labels if x.casefold() not in ("none", "nothing", "-")]
    cleaned = (text[:found.start()] + text[found.end():]).rstrip()
    return labels, cleaned


def grants_for_asker(grants_doc: dict, asker_id: str, asker_name: str = "") -> list[dict]:
    """The owner's standing grants that name this asker, by id first and name second.

    The file is a list under "grants", each {person_id or person_name, kinds, labels, until}.
    `until` is an ISO date; a grant past it is ignored, so a grant expires without anyone
    remembering to delete it.
    """
    out = []
    today = time.strftime("%Y-%m-%d")
    for g in (grants_doc or {}).get("grants") or ():
        if not isinstance(g, dict):
            continue
        pid = str(g.get("person_id") or "").strip()
        pname = str(g.get("person_name") or "").strip().casefold()
        hit = (pid and asker_id and pid == asker_id) or \
              (not pid and pname and asker_name and pname == asker_name.casefold())
        if not hit:
            continue
        until = str(g.get("until") or "").strip()
        if until and until < today:
            continue
        out.append(g)
    return out


def deflect_text(outcome: str, line: Optional[str] = None) -> Optional[str]:
    """The only sentence a colleague sees when they are not getting an answer.

    It is the same sentence for `hold` and for `deflect`, deliberately: a different reply for
    "someone will decide" and "there is something private" is itself the disclosure. None means
    post the real answer. `line` overrides the default wording, so the seat can name its owner.
    """
    return (line or DEFLECT_LINE) if outcome in ("hold", "deflect") else None
