"""A stand-in for `hermes chat` used by the end-to-end test.

Reads the brief from the path after --query-file, appends it to $TALVAN_FAKE_LOG
(if set), and prints the next scripted answer (JSON list in $TALVAN_FAKE_ANSWERS)
as a stream-json result.

Shape mirrors the real emitter: `system/init` first, then any tool calls, then the
answer as `text` deltas, then one `result`. `TALVAN_FAKE_SLEEP` pauses before the
answer, `TALVAN_FAKE_CHUNKS` streams the answer in that many pieces (one every
`TALVAN_FAKE_CHUNK_SLEEP` seconds) so a turn that keeps talking stays alive, and
`TALVAN_FAKE_TOOLS` (JSON list of {"name","input"}) emits tool calls first, for the
progress line's calls and files.

It also stands in for the two things the seat reads from a real turn: the model it
was pinned to (`-m`/`--provider`, appended to $TALVAN_FAKE_MODELS) and the
`--usage-file` ledger. `TALVAN_FAKE_FAIL_MODELS` makes a pinned model fail the way
a provider does (a result carrying an error, and a ledger that says the run
failed); `TALVAN_FAKE_SERVE_AS` makes the ledger name a model the seat did not ask
for, which is what Hermes' own backup chain looks like from outside.
"""

import json
import os
import sys
import time
from pathlib import Path

started_at = time.time()
argv = sys.argv[1:]
prompt = ""
if "--query-file" in argv:
    path = argv[argv.index("--query-file") + 1]
    with open(path, encoding="utf-8") as fh:
        prompt = fh.read()


def arg(name: str, default: str = "") -> str:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default


usage_file = arg("--usage-file")
asked_model = arg("-m")
asked_provider = arg("--provider")


def emit(obj):
    print(json.dumps(obj), flush=True)


def write_ledger(*, failed: bool = False, failure: str = "") -> None:
    """What Hermes' ``--usage-file`` writes: the model that served, its tokens, its cost."""
    if not usage_file:
        return
    unpriced_models = [
        m.strip() for m in (os.environ.get("TALVAN_FAKE_UNPRICED_MODELS") or "").split(",") if m.strip()
    ]
    unpriced = bool(asked_model and asked_model in unpriced_models)
    report = {
        "model": os.environ.get("TALVAN_FAKE_SERVE_AS") or asked_model or "fake-model",
        "provider": asked_provider or "fake",
        "estimated_cost_usd": 0.0 if unpriced else float(os.environ.get("TALVAN_FAKE_COST") or 0.02),
        "input_tokens": 120, "output_tokens": 40, "total_tokens": 160,
        "api_calls": 1, "session_id": os.environ.get("TALVAN_FAKE_SESSION") or "local-fake",
        "completed": not failed, "failed": failed,
    }
    if unpriced:
        report["cost_status"] = "unknown"
    if failure:
        report["failure"] = failure
    with open(usage_file, "w", encoding="utf-8") as fh:
        json.dump(report, fh)


log = os.environ.get("TALVAN_FAKE_LOG")
named_source = arg("--source")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"===SOURCE {named_source}===\n" + prompt + "\n\n===TURN===\n\n")

script_path = os.environ.get("TALVAN_FAKE_ANSWERS")
# A gateway that is restarting refuses a turn before any session starts. TALVAN_FAKE_GATEWAY_BUSY
# makes the first N turns fail that way (a result carrying the gateway's error, no ledger), so a
# test can prove the seat waits and retries instead of spending a model attempt or a review round
# (ENG-294). The count lives beside the answers file so it survives one process per turn, and the
# read-and-increment is locked so concurrent turns cannot both read the same count.
gateway_busy = int(os.environ.get("TALVAN_FAKE_GATEWAY_BUSY") or 0)
refuse_gateway = False
if gateway_busy:
    gateway_path = (script_path or "/tmp/tv-fake") + ".gateway"
    try:
        import fcntl
    except ImportError:  # pragma: no cover - POSIX only in CI
        fcntl = None
    with open(gateway_path, "a+", encoding="utf-8") as fh:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.seek(0)
            try:
                already = int(fh.read().strip() or 0)
            except ValueError:
                already = 0
            refuse_gateway = already < gateway_busy
            if refuse_gateway:
                fh.seek(0)
                fh.truncate()
                fh.write(str(already + 1))
                fh.flush()
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
if refuse_gateway:
    why = os.environ.get("TALVAN_FAKE_GATEWAY_ERROR") or "Gateway draining: update_paused"
    emit({"type": "result", "session_id": "", "exit_code": 1, "text": "", "error": why})
    raise SystemExit(0)

# Logged only once the gateway actually served this turn: a refused turn never reached a model.
models_log = os.environ.get("TALVAN_FAKE_MODELS")
if models_log:
    with open(models_log, "a", encoding="utf-8") as fh:
        fh.write(f"{asked_model}\n")
answers = ["Done."]
if script_path and os.path.exists(script_path):
    with open(script_path, encoding="utf-8") as fh:
        answers = json.load(fh)
counter_path = (script_path or "/tmp/tv-fake") + ".count"
try:
    index = int(open(counter_path, encoding="utf-8").read().strip() or 0)
except (OSError, ValueError):
    index = 0
answer = answers[min(index, len(answers) - 1)]
with open(counter_path, "w", encoding="utf-8") as fh:
    fh.write(str(index + 1))


# A gateway that refuses one session source, so the seat's negotiation is exercised.
fail_source = os.environ.get("TALVAN_FAKE_FAIL_SOURCE")
if fail_source and named_source == fail_source:
    emit({"type": "result", "session_id": "", "exit_code": 1, "text": "",
          "error": f"Gateway does not support source {named_source!r}"})
    raise SystemExit(0)

extra_stderr = os.environ.get("TALVAN_FAKE_STDERR")
if extra_stderr:
    print(extra_stderr, file=sys.stderr, flush=True)

# The thread a real stream names at init, so a stalled turn can be recorded dead. A test can
# name it (TALVAN_FAKE_SESSION) to tell one attempt's thread from the next.
fake_session = os.environ.get("TALVAN_FAKE_SESSION") or "s"
_session_prefix = os.environ.get("TALVAN_FAKE_SESSION_PREFIX")
if _session_prefix:
    # One thread per turn, numbered by which turn this is: a test can tell a fresh thread from
    # the one a stall killed.
    fake_session = f"{_session_prefix}{index}"
emit({"type": "system", "subtype": "init", "model": "fake", "session_id": fake_session})

# A model the seat pinned that its provider will not serve: the turn ends with an error and the
# ledger says the run failed, exactly as a throttled or out-of-credits provider does.
fail_models = [m.strip() for m in (os.environ.get("TALVAN_FAKE_FAIL_MODELS") or "").split(",") if m.strip()]
if asked_model and asked_model in fail_models:
    fail_sleep = float(os.environ.get("TALVAN_FAKE_FAIL_SLEEP") or 0)
    if fail_sleep:
        time.sleep(fail_sleep)
    why = os.environ.get("TALVAN_FAKE_FAIL_REASON") or "HTTP 429: rate limit reached"
    ledger_failure = os.environ.get("TALVAN_FAKE_LEDGER_FAILURE") or why
    write_ledger(failed=True, failure=ledger_failure)
    emit({"type": "result", "session_id": fake_session, "exit_code": 1, "text": "", "error": why})
    raise SystemExit(1)

# A model that goes quiet: it says it started and then says nothing, so the seat's own silence
# limit is what stops it.
stall_models = [m.strip() for m in (os.environ.get("TALVAN_FAKE_STALL_MODELS") or "").split(",") if m.strip()]
if asked_model and asked_model in stall_models:
    time.sleep(float(os.environ.get("TALVAN_FAKE_STALL_SLEEP") or 30))
    raise SystemExit(0)

# A test can make every turn wait for N turns to be running. A serial seat never
# reaches the count before the timeout; a parallel one releases them together.
barrier = int(os.environ.get("TALVAN_FAKE_BARRIER") or 0)
if barrier:
    directory = Path(os.environ.get("TALVAN_FAKE_BARRIER_DIR") or ".")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"turn-{os.getpid()}-{time.time_ns()}").write_text("1", encoding="utf-8")
    deadline = time.time() + float(os.environ.get("TALVAN_FAKE_BARRIER_TIMEOUT") or 5)
    while time.time() < deadline:
        if len(list(directory.glob("turn-*"))) >= barrier:
            break
        time.sleep(0.02)

tools = os.environ.get("TALVAN_FAKE_TOOLS")
if tools:
    for tool in json.loads(tools):
        emit({"type": "tool_use", "name": tool.get("name") or "tool", "input": tool.get("input") or {}})
        emit({"type": "tool_result", "name": tool.get("name") or "tool", "output": "ok",
              "duration_ms": 1, "is_error": False})

time.sleep(float(os.environ.get("TALVAN_FAKE_SLEEP") or 0))

chunks = int(os.environ.get("TALVAN_FAKE_CHUNKS") or 0)
if chunks > 0:
    piece = max(1, len(answer) // chunks)
    pause = float(os.environ.get("TALVAN_FAKE_CHUNK_SLEEP") or 0.3)
    for at in range(0, chunks):
        part = answer[at * piece:(at + 1) * piece] if at < chunks - 1 else answer[at * piece:]
        emit({"type": "text", "text": part})
        if at < chunks - 1:
            time.sleep(pause)
else:
    emit({"type": "text", "text": answer})

result_error = os.environ.get("TALVAN_FAKE_RESULT_ERROR") or ""
result_payload = {"type": "result", "session_id": fake_session, "exit_code": 0, "text": answer,
                  "tokens": {"input": 1, "output": 1, "total": 2}, "duration_ms": 1}
if result_error:
    result_payload["error"] = result_error
emit(result_payload)
if not os.environ.get("TALVAN_FAKE_NO_LEDGER"):
    write_ledger()

times_path = os.environ.get("TALVAN_FAKE_TIMES")
if times_path:
    with open(times_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"start": started_at, "end": time.time(),
                             "pid": os.getpid()}) + "\n")
