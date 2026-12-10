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

log = os.environ.get("TALVAN_FAKE_LOG")
named_source = argv[argv.index("--source") + 1] if "--source" in argv else ""
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"===SOURCE {named_source}===\n" + prompt + "\n\n===TURN===\n\n")

script_path = os.environ.get("TALVAN_FAKE_ANSWERS")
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


def emit(obj):
    print(json.dumps(obj), flush=True)


# A gateway that refuses one session source, so the seat's negotiation is exercised.
fail_source = os.environ.get("TALVAN_FAKE_FAIL_SOURCE")
if fail_source:
    named = argv[argv.index("--source") + 1] if "--source" in argv else ""
    if named == fail_source:
        emit({"type": "result", "session_id": "", "exit_code": 1, "text": "",
              "error": f"Gateway does not support source {named!r}"})
        raise SystemExit(0)


emit({"type": "system", "subtype": "init", "model": "fake", "session_id": "s"})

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

emit({"type": "result", "session_id": "local-fake", "exit_code": 0, "text": answer,
      "tokens": {"input": 1, "output": 1, "total": 2}, "duration_ms": 1})

times_path = os.environ.get("TALVAN_FAKE_TIMES")
if times_path:
    with open(times_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"start": started_at, "end": time.time(),
                             "pid": os.getpid()}) + "\n")
