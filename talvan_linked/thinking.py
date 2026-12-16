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

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Optional

# The most models one job tries, matching Talvan's agent-page cap (MODELS_MAX).
MAX_MODELS = 20
# Longest model or provider id accepted from a wake before passing to Hermes CLI flags.
MAX_NAME_LEN = 200

# Why a step ran on a strong model, in the words that follow "because".
WHYS = ("planning", "failures", "best", "hard", "only_strong")

# The words for a move the seat did not make itself: Hermes walked to its own backup chain
# mid-turn. Kept as a sentence because the page keeps a seat's own words as it wrote them.
OWN_CHAIN = "Hermes used its own backup chain"

# The same words the job page uses, so a note and the page's own line agree.
# ``limit`` is deliberately not one of the codes returned by ``reason_for``: on the job page
# it means the monthly limit for strong models, never a provider's rate limit, so a throttled
# provider reads as ``unavailable``.
_REASON_WORDS = {
    "out_of_credits": "out of credits",
    "stalled": "no progress for {minutes} minutes",
    "refused": "refused the job",
    "error": "stopped with an error",
    "unavailable": "not available",
}

# Same status-code prefix as hermes-agent's ``bots/failure_reasons.py``: a bare digit run
# inside a session id (``Session id: 20261212_074503_4029``) or byte count (``4029 bytes``)
# must never match as an HTTP status code.
_STATUS = r"(?:error code:?\s*|status(?:\s*code)?:?\s*|http\s*)"

# Hermes ``bots/failure_reasons.py`` codes mapped onto Talvan's step route vocabulary.
_HERMES_REASONS: dict[str, str] = {
    "provider_auth_or_access": "refused",
    "provider_quota_limit": "out_of_credits",
    "provider_rate_limit": "unavailable",
    "provider_server_error": "unavailable",
    "model_unavailable": "unavailable",
    "missing_config": "unavailable",
    "context_overflow": "error",
    "target_scope_unresolved": "error",
}

# Standalone mirror of ``bots/failure_reasons.py:_RULES`` for environments where
# hermes-agent is not on sys.path (CI, unit tests). Precedence matches Hermes: auth
# outranks quota because real provider 401 bodies can mention "out of funds".
_HERMES_FALLBACK_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pat, re.IGNORECASE), code)
    for pat, code in (
        (r"could not read this profile's [^(]+\(an internal profile-scoping bug"
         r"|served_profile_child_env\(inherit_credentials=true\)", "target_scope_unresolved"),
        (rf"authentication_error|invalid api key|{_STATUS}(?:401|403)\b", "provider_auth_or_access"),
        (rf"{_STATUS}402\b|out of funds|quota|balance", "provider_quota_limit"),
        (rf"{_STATUS}429\b|rate.?limit", "provider_rate_limit"),
        (rf"{_STATUS}5\d{{2}}\b|server[ _]?error|overloaded", "provider_server_error"),
        (r"context length|context_overflow|maximum context", "context_overflow"),
        (r"no llm provider configured|missing config|no access token", "missing_config"),
        (r"model .*(not found|does not exist)|model_not_found", "model_unavailable"),
    )
)

# Narrow supplement for Hermes CLI / transport errors that ``classify_agent_error`` leaves
# as ``unknown``. Every numeric code stays anchored to ``_STATUS`` with a word boundary.
_EXTRA_REASON_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pat, re.IGNORECASE), reason)
    for pat, reason in (
        (r"refusing this startup model override|\bunauthorized\b|\bforbidden\b"
         r"|content[ _]policy|permission denied", "refused"),
        (r"out of credits|insufficient credits|insufficient funds|payment required"
         r"|billing hard limit|usage[ _-]?limit|spending[ _-]?limit|\d+-hour\s+limit", "out_of_credits"),
        (rf"{_STATUS}404\b|no such model|unknown model|too many requests"
         r"|service unavailable|temporarily unavailable"
         r"|connection refused|connection reset|timed out|\btimeout\b", "unavailable"),
    )
)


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


def _valid_name(value: Any) -> str:
    """Check a model or provider name before it can become a CLI argument.

    Drops anything that is not a string, empty, over ``MAX_NAME_LEN`` characters,
    starts with a dash, or holds whitespace or control characters.
    """
    if not isinstance(value, str) or not value or len(value) > MAX_NAME_LEN or value.startswith("-"):
        return ""
    for ch in value:
        if ch.isspace() or ord(ch) < 32 or ord(ch) == 127 or unicodedata.category(ch).startswith("C"):
            return ""
    return value


def models_of(ctx: Any) -> list[Model]:
    """The models the context lists, in the list's own order."""
    rows = ctx.get("models") if isinstance(ctx, dict) else None
    out: list[Model] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        model = _valid_name(row.get("model"))
        provider = _valid_name(row.get("provider"))
        if not model or not provider:
            continue
        label = _text(row.get("label")) or model
        out.append(Model(label=label, model=model, provider=provider,
                         tier=_text(row.get("tier")).lower()))
    return out


def find(models: list[Model], name: Any) -> Optional[Model]:
    """The row a name belongs to, or None when the list does not have it."""
    for row in models:
        if row.matches(name):
            return row
    return None


def order_of(ctx: Any, limit: int = MAX_MODELS) -> list[Model]:
    """The models this job tries, first to last (capped at *limit*).

    Empty means nobody listed models, or the server is older than the order:
    the seat then runs its own, exactly as it did before.
    """
    models = models_of(ctx)
    routes = ctx.get("routes") if isinstance(ctx, dict) else None
    labels = routes.get("order") if isinstance(routes, dict) else None
    cap = max(0, int(limit))
    if not models or not isinstance(labels, list) or not cap:
        return []
    out: list[Model] = []
    seen: set[tuple[str, str]] = set()
    for label in labels:
        if len(out) >= cap:
            break
        row = find(models, label)
        if row is None:
            continue
        key = (row.provider.lower(), row.model.lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _classify_hermes(text: str) -> str:
    """Ask Hermes' own ``bots.failure_reasons.classify_agent_error`` when available,
    falling back to its exact status-anchored rules when running standalone."""
    try:
        from bots.failure_reasons import classify_agent_error  # type: ignore

        return str(classify_agent_error(text) or "unknown")
    except Exception:
        for pattern, code in _HERMES_FALLBACK_RULES:
            if pattern.search(text):
                return code
        return "unknown"


def _classify_text(text: Any) -> Optional[str]:
    """Classify one error string, returning None when no known failure class matched."""
    said = _text(text)
    if not said:
        return None
    code = _classify_hermes(said)
    if code in _HERMES_REASONS:
        return _HERMES_REASONS[code]
    for pattern, reason in _EXTRA_REASON_RULES:
        if pattern.search(said):
            return reason
    return None


def reason_for(*texts: Any, ledger: Any = None) -> str:
    """Why a model was left, as one of Talvan's codes.

    Reads the ``--usage-file`` ledger's ``failure`` field first (which carries the provider
    error without stderr session-id bookkeeping), then falls back through *texts* in order.
    Uses Hermes' ``bots.failure_reasons.classify_agent_error`` so bare numbers in session ids
    or byte counts are never read as HTTP status codes.
    """
    sources: list[Any] = []
    if isinstance(ledger, dict):
        failure = _text(ledger.get("failure"))
        if failure:
            sources.append(failure)
    sources.extend(texts)
    for source in sources:
        hit = _classify_text(source)
        if hit is not None:
            return hit
    return "error"


# Maximum shape of a message we inspect as a possible provider refusal. Real provider errors are
# short (1-6 lines, 40-800 chars); long prose is an answer, never a raw refusal.
_MAX_PROVIDER_ERROR_LEN = 800
_MAX_PROVIDER_ERROR_LINES = 6

# Leading emoji/symbol noise Hermes or a gateway may prepend to an error line.
_LEADING_NOISE_RE = re.compile(r"^[\s⚠️❌🚫❗🔴*#>\-–—:]+")

# Unambiguous provider refusal phrases (e.g. Anthropic/OpenAI/Claude 5-hour usage limit or quota
# exhaustion) returned as plain text instead of a structured error.
_PROVIDER_REFUSAL_RE = re.compile(
    r"\byou(?:'ve| have)\s+(?:hit|reached|exceeded)\s+(?:your\s+)?(?:\d+-hour\s+)?"
    r"(?:usage|quota|rate|spending|billing|credit|token|daily|weekly|monthly)\s+limit\b"
    r"|^(?:(?:claude|anthropic|openai|gemini|codex|provider|model|api)\s+)?"
    r"(?:\d+-hour\s+)?(?:usage|quota|rate|spending|billing)\s+limit\s+(?:reached|exceeded|hit)\b"
    r"|\b(?:your\s+)?(?:usage\s+)?limit\s+(?:will\s+)?resets?\s+(?:at|in)\b"
    r"|\byou\s+exceeded\s+your\s+current\s+quota\b"
    r"|\b(?:insufficient_quota|credit\s+balance\s+is\s+too\s+low|billing\s+hard\s+limit)\b"
    r"|\ball\s+fallback\s+providers?\s+failed\b",
    re.IGNORECASE | re.MULTILINE,
)

# One line that reads as a provider/API error, and not as prose. The error word has to be a label
# (followed by a separator or the end of the line), and an HTTP status has to be followed by its
# reason phrase. "Status: 500 rows imported, 0 failed." is a report, not an error; "Rate limit: we
# now allow 500 requests per minute." is a sentence, not a limit; "Model error handling is now
# covered by tests." is a subject, not a failure.
_HTTP_REASON = (
    r"(?:too\s+many\s+requests|rate\s+limit|overloaded|service\s+unavailable"
    r"|internal\s+server\s+error|bad\s+gateway|gateway\s+timeout|unauthorized|forbidden"
    r"|request\s+timeout|error|errors)"
)

_ERROR_LINE_RE = re.compile(
    r"^(?:error(?:\s+code)?\s*(?:[:\-–—\[]|$)"
    r"|api\s+error\b"
    r"|provider\s+error\b"
    r"|llm\s+(?:call\s+)?(?:error|failed)\s*(?:[:\-–—\[]|$)"
    r"|model\s+(?:call\s+)?(?:error|failed)\s*(?:[:\-–—\[]|$)"
    r"|(?:http\s+|status(?:\s+code)?\s*:?\s*)?[45]\d\d\b[\s:;,\-–—]*" + _HTTP_REASON + r"\b"
    r"|request\s+failed\b"
    r"|provider\s+returned\s+(?:an?\s+)?error\b"
    r"|error\s+calling\s+(?:the\s+)?(?:model|provider|api)\b"
    r"|could\s+not\s+(?:reach|call|contact)\s+(?:the\s+)?(?:model|provider|api)\b"
    r"|sorry,?\s+i\s+(?:encountered|hit)\s+an?\s+(?:error|rate\s+limit|usage\s+limit)\b"
    r"|an?\s+(?:api|provider|model)\s+error\s+occurred\b"
    r"|rate[ _]limit(?:_error)?\s*(?:reached|exceeded)\b"
    r"|overloaded_error\b"
    r"|api\s+is\s+(?:currently\s+)?overloaded\b"
    r"|authentication_error\b"
    r"|invalid[ _]api[ _]key\b"
    r"|service\s+(?:temporarily\s+)?unavailable\b"
    r"|too\s+many\s+requests\b"
    r"|quota\s+exceeded\b)",
    re.IGNORECASE,
)

# Provider/API signal words that distinguish a real provider error envelope from a generic
# "Error: ..." example a model might quote in prose. Bare numbers are deliberately absent: they
# appear in ordinary reports ("500 rows imported", "0 failed").
_PROVIDER_SIGNAL_RE = re.compile(
    r"\b(?:provider|model|llm|api|quota|usage\s+limit|rate[ _]limit|too\s+many\s+requests"
    r"|overloaded|unavailable|fallback|authentication|unauthorized|forbidden|api[ _]key"
    r"|credits|billing|authentication_error|invalid[ _]api[ _]key|insufficient_quota)\b",
    re.IGNORECASE,
)

# Text that turns an error envelope into an answer about one. A refusal says only what failed;
# anything that goes on to report how the work went ("the retry succeeded", "the rest imported
# fine", "nothing to fix") is a step's own words, and failing the run on it drops a healthy
# answer (PR 15, send-back 2). Each entry is a cue no provider sends: the seat's own voice (the
# job, a probe), a test result, or a second clause that says the trouble passed.
_ANSWER_PROSE_RE = re.compile(
    r"\bthe\s+rest\b"
    r"|\bnothing\b"
    r"|\b(?:worked|works|succeeded|succeeds|recovered|came\s+back)\b"
    r"|\bimported\b"
    r"|\bchecks?\s+pass\b"
    r"|\basserts?\b"
    r"|\bprobe\b"
    r"|\bjob\b"
    r"|\bfor\s+one\s+row\b",
    re.IGNORECASE,
)


def _first_line(value: Any, limit: int = 240) -> str:
    text = _text(value)
    if not text:
        return ""
    for line in text.splitlines():
        clean = _LEADING_NOISE_RE.sub("", line).strip()
        if clean:
            return clean[:limit]
    return ""


def _json_error_line(text: str) -> str:
    """Extract a one-line message from a raw JSON error payload, or ``""``."""
    import json

    if not text.startswith("{"):
        return ""
    try:
        data = json.loads(text)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    if "error" not in data and data.get("type") != "error":
        return ""
    err = data.get("error")
    if isinstance(err, dict):
        msg = _first_line(err.get("message") or err.get("detail") or err.get("type") or err.get("code"))
        if msg:
            return msg
    elif isinstance(err, str) and err.strip():
        return _first_line(err)
    return _first_line(data.get("message") or data.get("detail") or text)


def _refusal_line(said: str, *, strict: bool) -> str:
    """The refusal line when the whole short message is a provider refusal, else ``""``.

    ``strict`` is for a turn that already used a tool: only the unambiguous forms count then (a
    raw JSON error object, or a refusal phrase such as a usage limit that fills the message). The
    short error-envelope form is accepted only when the turn made no calls at all, and only when
    every line of it reads as an error, so ordinary prose that starts "Error:" or reports a
    status number is never a lost turn.

    A raw JSON error object is machine output, so it counts on its own. Every other form must be
    the whole message: a refusal phrase or error label with no answer prose after it. A message
    that names an error and then says how the work went is an answer about a failure, and a run
    that fails on it drops the text it just wrote (``_ANSWER_PROSE_RE``).
    """
    lines = [_LEADING_NOISE_RE.sub("", line).strip() for line in said.splitlines()]
    lines = [line for line in lines if line]
    if not lines or any("```" in line for line in lines):
        return ""
    head = lines[0][:240]
    json_line = _json_error_line(said)
    if json_line:
        return json_line
    if len(said) > _MAX_PROVIDER_ERROR_LEN or len(lines) > _MAX_PROVIDER_ERROR_LINES:
        return ""
    if _ANSWER_PROSE_RE.search(said):
        return ""
    if _PROVIDER_REFUSAL_RE.search(said):
        return head
    if strict:
        return ""
    if all(_ERROR_LINE_RE.match(line) for line in lines) and _PROVIDER_SIGNAL_RE.search(said):
        return head
    return ""


def provider_error(text: Any, *, calls: int = 0, error: Any = "", ledger: Any = None) -> str:
    """One-line plain reason when a turn failed on the model or its provider (ENG-109), else ``""``.

    Checks the usage ledger first, then the stream ``error`` field, then the message itself when
    the whole of it is a provider refusal (usage limit, rate limit, overload, auth or a raw API
    error). A refusal counts even when the turn used a tool before it hit the limit; an ordinary
    answer that merely mentions ``429`` or ``usage limit`` returns ``""``.
    """
    if isinstance(ledger, dict):
        failure = _first_line(ledger.get("failure"))
        if failure:
            return failure
        if ledger.get("failed") is True:
            return _first_line(error) or _first_line(text) or "the model could not answer this turn"
    err_line = _first_line(error)
    if err_line:
        return err_line
    said = _text(text)
    if not said:
        return ""
    return _refusal_line(said, strict=bool(calls and int(calls) > 0))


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


def unknown_usage(latency_ms: Any = 0) -> dict:
    """Marker for an attempt that ran a model and left no cost record.

    Hermes writes ``--usage-file`` only when a run settles, so a model stopped on a
    stall, time limit, cancel, or crash leaves no ledger. Adding this marker to the
    step's attempt list tells ``sum_usage`` to omit ``cost_usd`` rather than showing
    only another attempt's spend as the full total; ``sum_usage`` strips the marker
    so it never goes on the wire.
    """
    out: dict[str, Any] = {"cost_unknown": True}
    latency = _int(latency_ms)
    if latency:
        out["latency_ms"] = latency
    return out


def _zero_tokens(item: dict) -> bool:
    """Whether an attempt explicitly recorded zero tokens consumed (settled with no spend)."""
    inp = _int(item.get("input_tokens"))
    out = _int(item.get("output_tokens"))
    return (inp is not None or out is not None) and (inp or 0) == 0 and (out or 0) == 0


def sum_usage(usages: list[dict]) -> dict:
    """Combine usage reports across every attempt in a step.

    A step that tried a failing model before switching, or retried an empty or
    unreadable turn, spent tokens and money on every attempt, not only the last
    one. ``model`` stays the model that settled (the last named one). If any
    attempt has ``cost_unknown`` set, or lacks a usable cost without explicitly
    recording zero tokens, ``cost_usd`` is omitted so the step reads unknown
    rather than under-reporting spend.
    """
    items = [u for u in usages if isinstance(u, dict) and u]
    if not items:
        return {}
    model = ""
    for item in reversed(items):
        name = _text(item.get("model"))
        if name:
            model = name
            break
    out: dict[str, Any] = {}
    if model:
        out["model"] = model
    for key in ("input_tokens", "output_tokens"):
        vals = [v for v in (_int(item.get(key)) for item in items) if v is not None]
        if vals:
            out[key] = sum(vals)
    costs: list[float] = []
    unpriced = False
    for item in items:
        if item.get("cost_unknown"):
            unpriced = True
            continue
        cost = _money(item.get("cost_usd"))
        if cost is not None:
            costs.append(cost)
        elif not _zero_tokens(item):
            unpriced = True
    if costs and not unpriced:
        # Keep decimal notation within Talvan's 12-decimal numeric check (avoid float drift
        # like 0.030000000000000002).
        out["cost_usd"] = round(sum(costs), 10)
    latencies = [v for v in (_int(item.get("latency_ms")) for item in items) if v]
    if latencies:
        out["latency_ms"] = sum(latencies)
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


# What a step says when Talvan sent an order and none of its labels named a model the seat
# could run: the seat falls back to its own model, and says so rather than letting the step
# read as if the order had chosen it.
NO_ORDER_MATCH = "Talvan's order named no model the seat could run, so it used its own model."


def unmatched_order(ctx: Any) -> str:
    """The line for a job whose order named nothing the seat could run, or ``""``.

    A wake that lists no models, or a server too old to send an order, leaves the seat
    on its own model by design and says nothing. An order naming only labels the list
    does not have, or only rows the seat had to drop, is a different thing: a person
    set an order and it was not run.
    """
    rows = ctx.get("models") if isinstance(ctx, dict) else None
    routes = ctx.get("routes") if isinstance(ctx, dict) else None
    labels = routes.get("order") if isinstance(routes, dict) else None
    if not isinstance(rows, list) or not rows or not isinstance(labels, list) or not labels:
        return ""
    return "" if order_of(ctx) else NO_ORDER_MATCH


def report(*, ctx: Any, ledger: Any, asked: Optional[Model], latency_ms: Any = 0,
           switches: Optional[list[Switch]] = None, to_name: Optional[str] = None,
           prior_usage: Optional[list[dict]] = None) -> StepReport:
    """Everything the seat adds to a step, from the context, the ledger and the moves it made.

    ``to_name`` overrides the model the step says it moved to: a step that ends the run because
    every model failed moved nowhere, so it names only what it left. ``prior_usage`` carries
    usage dicts from earlier attempts in this step (including failed models before a switch and
    same-model retries) so their spend is added up. An order whose labels named nothing the
    seat could run adds one line to the note, so the step never reads as if the order chose it.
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
    current = usage_report(ledger, models, asked, latency_ms)
    usage = sum_usage([*(prior_usage or []), current]) if prior_usage else current
    note = note_for(moves, said)
    unmatched = unmatched_order(ctx)
    if unmatched:
        note = f"{note} {unmatched}" if note else unmatched
    return StepReport(
        usage=usage,
        route=route_report(routes, moves, ran, said),
        note=note,
    )
