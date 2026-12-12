"""The order Talvan sends with a job, and what the seat says about how it ran.

Talvan's wake and ``GET /runs/{run}`` carry ``models`` (the list a person turned
on) and ``routes.order`` (the labels this job tries, first to last). Talvan's
setting is the one that counts, so the seat runs that order: the first model that
answers is the step's model, and every model it left is said on the step with the
reason it left. The model and the cost come from the ``--usage-file`` ledger
Hermes already writes, which names the model that actually served the turn.

Everything here is pure: it reads a context and a ledger and answers the
``usage`` and ``route`` a step may carry. Nothing here starts a turn.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

# The reasons Talvan reads by code. ``limit`` is deliberately not one of them: on
# the job page it means the monthly limit for strong models, never a provider's
# rate limit, so a throttled provider reads as ``unavailable``.
REASONS = ("out_of_credits", "stalled", "refused", "error", "unavailable")
# Why a step ran on a strong model, in the words that follow "because".
WHYS = ("planning", "failures", "best", "hard", "only_strong")

# The words for a move the seat did not make itself: Hermes walked to its own backup chain
# mid-turn. Kept as a sentence because the page keeps a seat's own words as it wrote them.
OWN_CHAIN = "Hermes used its own backup chain"

# The same words the job page uses, so a note and the page's own line agree.
_REASON_WORDS = {
    "out_of_credits": "out of credits",
    "stalled": "no progress for {minutes} minutes",
    "refused": "refused the job",
    "error": "stopped with an error",
    "unavailable": "not available",
}


@dataclass(frozen=True)
class Model:
    """One row of the list a person keeps on the agent's page."""

    label: str
    model: str
    provider: str = ""
    tier: str = ""

    @property
    def name(self) -> str:
        """What a person calls it: the label, or the id when there is none."""
        return self.label or self.model

    def matches(self, other: Any) -> bool:
        """Whether a name for a model is this row: its id or its label, in any case.

        The same test Talvan uses to attach a seat's report to a row, so a step
        that names a model by its label lands on the same row as one that names
        its id. Also matches ``provider/model`` when Hermes prefixes the id.
        """
        name = _text(other).lower()
        if not name:
            return False
        if name in (self.model.lower(), self.label.lower()):
            return True
        return bool(self.provider) and name == f"{self.provider}/{self.model}".lower()


@dataclass(frozen=True)
class Switch:
    """A model the seat left, and why."""

    left: Model
    reason: str
    minutes: int = 0

    def words(self) -> str:
        """The reason in the words a person reads."""
        if self.reason in _REASON_WORDS:
            return _REASON_WORDS[self.reason].format(minutes=max(1, self.minutes))
        return self.reason

    def line(self) -> str:
        return f"{self.left.name} stopped ({self.words()})."


@dataclass
class StepReport:
    """What the seat adds to a step: what it cost, how it chose its model, and
    the one line that names every model it left when there was more than one."""

    usage: dict = field(default_factory=dict)
    route: dict = field(default_factory=dict)
    note: str = ""


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value == value and value not in (float("inf"), float("-inf")):
        return int(value) if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _money(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    if amount != amount or amount in (float("inf"), float("-inf")) or amount < 0:
        return None
    return amount


def models_of(ctx: Any) -> list[Model]:
    """The models the context lists, in the list's own order."""
    rows = ctx.get("models") if isinstance(ctx, dict) else None
    out: list[Model] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        model, label = _text(row.get("model")), _text(row.get("label"))
        if not model and not label:
            continue
        out.append(Model(label=label or model, model=model or label,
                         provider=_text(row.get("provider")),
                         tier=_text(row.get("tier")).lower()))
    return out


def find(models: list[Model], name: Any) -> Optional[Model]:
    """The row a name belongs to, or None when the list does not have it."""
    for row in models:
        if row.matches(name):
            return row
    return None


def order_of(ctx: Any) -> list[Model]:
    """The models this job tries, first to last.

    Empty means nobody listed models, or the server is older than the order:
    the seat then runs its own, exactly as it did before.
    """
    models = models_of(ctx)
    routes = ctx.get("routes") if isinstance(ctx, dict) else None
    labels = routes.get("order") if isinstance(routes, dict) else None
    if not models or not isinstance(labels, list):
        return []
    out: list[Model] = []
    seen: set[tuple[str, str]] = set()
    for label in labels:
        row = find(models, label)
        if row is None:
            continue
        key = (row.provider.lower(), row.model.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def reason_for(text: Any) -> str:
    """Why a model was left, as one of Talvan's codes.

    The words are Hermes' and the providers'; this reads the ones that have one
    plain meaning and calls everything else an error.
    """
    said = _text(text).lower()
    if not said:
        return "error"
    if any(word in said for word in ("out of credits", "insufficient", "402", "payment", "billing",
                                     "credit balance", "quota")):
        return "out_of_credits"
    if any(word in said for word in ("401", "403", "unauthorized", "forbidden", "invalid api key",
                                     "authentication", "permission",
                                     "refusing this startup model override",
                                     "content policy", "content_policy")):
        return "refused"
    if any(word in said for word in ("404", "not found", "does not exist", "no such model",
                                     "unknown model", "model_not_found", "429", "rate limit",
                                     "rate_limit", "too many requests", "overloaded", "503", "502",
                                     "unavailable", "timed out", "timeout", "connection")):
        return "unavailable"
    return "error"


def answered_by(ledger: Any, models: list[Model], asked: Optional[Model]) -> Optional[Model]:
    """The row that served the turn, when Talvan's list names it.

    The ledger names the model that actually ran, which is not always the one
    the seat asked for: Hermes may move to its own backup chain mid-turn. A
    model the list does not have is nobody's row, so ``None`` lets the caller
    report the ledger's own name instead of pretending the asked row ran.
    """
    raw = _text(ledger.get("model")) if isinstance(ledger, dict) else ""
    if raw:
        named = find(models, raw)
        if named is not None:
            return named
        return asked if (asked is not None and asked.matches(raw)) else None
    return asked


def usage_report(ledger: Any, models: list[Model], asked: Optional[Model] = None,
                 latency_ms: Any = 0) -> dict:
    """The step's ``usage``: the model that answered, its tokens and its cost.

    Only the fields the ledger really has are sent; a ledger that says nothing
    leaves a report with nothing in it, and Talvan stores no event for that.
    """
    ledger = ledger if isinstance(ledger, dict) else {}
    out: dict[str, Any] = {}
    row = answered_by(ledger, models, asked)
    if row is not None:
        # Talvan's own id for the row, so the month's spend lands on the model
        # the person listed even when the ledger spells it differently.
        out["model"] = row.model
    elif _text(ledger.get("model")):
        out["model"] = _text(ledger.get("model"))
    for key in ("input_tokens", "output_tokens"):
        count = _int(ledger.get(key))
        if count is not None:
            out[key] = count
    cost = _money(ledger.get("estimated_cost_usd"))
    cost_status = _text(ledger.get("cost_status")).lower()
    # Hermes initializes unpriced runs at 0.0 with cost_status="unknown"; drop that so
    # Talvan shows "not reported" instead of reading it as free ("0c").
    if cost is not None and not (cost == 0.0 and cost_status in ("unknown", "unpriced", "unavailable")):
        out["cost_usd"] = cost
    latency = _int(latency_ms)
    if latency:
        out["latency_ms"] = latency
    return out


def _why(routes: Any, switches: list[Switch], ran: Optional[Model]) -> tuple[str, int]:
    """Why this step ran on a strong model, as Talvan's code and a count.

    A strong model that only ran because the low-cost ones failed says so and
    how many failed; otherwise the reason is the one the wake gave for the order.
    """
    if ran is None or ran.tier != "strong":
        return "", 0
    failed = sum(1 for switch in switches if switch.left.tier != "strong")
    if failed:
        return "failures", failed
    why = _text(routes.get("why")) if isinstance(routes, dict) else ""
    return (why if why in WHYS else ""), 0


def route_report(routes: Any, switches: list[Switch], ran: Optional[Model],
                 to_name: str = "") -> dict:
    """The step's ``route``: the model it left, the one it moved to, and why.

    The last switch is the one that explains the model that ran. Nothing is sent
    when the seat never moved: a step that ran on the first model Talvan named
    says only why it was a strong one, when it was.
    """
    out: dict[str, Any] = {}
    if switches:
        last = switches[-1]
        out["from"] = last.left.name
        if to_name:
            out["to"] = to_name
        out["reason"] = last.reason
        if last.reason == "stalled" and last.minutes > 0:
            out["minutes"] = last.minutes
    why, failed = _why(routes, switches, ran)
    if why:
        # Talvan commits `route` before `usage` on a step, and the job page names the
        # model on "Used <model> because ..." from `route.to` (or an earlier `usage`).
        # Sending `to` here keeps the reason visible on step 1 even when nothing failed.
        if to_name and "to" not in out:
            out["to"] = to_name
        out["why"] = why
        if why == "failures" and failed:
            out["failed"] = failed
    return out


def note_for(switches: list[Switch], to_name: str = "") -> str:
    """One line naming every model the seat left, for a step that left more than one.

    The step's ``route`` says the last move, because that is the one that chose
    the model that ran; this keeps the earlier ones on the trace too.
    """
    if len(switches) < 2:
        return ""
    line = " ".join(switch.line() for switch in switches)
    return f"{line} Moved to {to_name}." if to_name else line


def report(*, ctx: Any, ledger: Any, asked: Optional[Model], latency_ms: Any = 0,
           switches: Optional[list[Switch]] = None, to_name: Optional[str] = None) -> StepReport:
    """Everything the seat adds to a step, from the context, the ledger and the moves it made.

    ``to_name`` overrides the model the step says it moved to: a step that ends the run because
    every model failed moved nowhere, so it names only what it left.
    """
    models = models_of(ctx)
    routes = ctx.get("routes") if isinstance(ctx, dict) else None
    ledger = ledger if isinstance(ledger, dict) else {}
    moves = list(switches or [])
    raw = _text(ledger.get("model"))
    ran = answered_by(ledger, models, asked)
    if asked is not None and raw and not asked.matches(raw) and to_name != "":
        # The ledger names a different model than the one this turn was pinned to:
        # Hermes moved on its own backup chain mid-turn. The seat cannot stop that,
        # so it says so rather than letting the step read as if the order had chosen it.
        moves.append(Switch(left=asked, reason=OWN_CHAIN))
    said = to_name if to_name is not None else (ran.name if ran is not None else raw)
    return StepReport(
        usage=usage_report(ledger, models, asked, latency_ms),
        route=route_report(routes, moves, ran, said),
        note=note_for(moves, said),
    )
