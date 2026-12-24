"""A stand-in Hermes turn that uses the deferred bridge tools (ENG-218).

Behaves like `fake_hermes.py` (streams a `system` init event with a session id, then a text
answer and a result), and between the two it calls `talvan_call`'s handler itself with the
session id the stream named — exactly what Hermes' tool dispatch does inside a real turn.

Env: TALVAN_FAKE_SESSION (this turn's Hermes session id), TALVAN_BRIDGE_CALL (JSON args for
talvan_call), TALVAN_BRIDGE_SESSION (session id to call with; defaults to the stream's),
TALVAN_BRIDGE_OUT (file to write the tool's returned text to), TALVAN_FAKE_LOG (brief log).
"""

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

argv = sys.argv[1:]
prompt = ""
if "--query-file" in argv:
    with open(argv[argv.index("--query-file") + 1], encoding="utf-8") as fh:
        prompt = fh.read()


def arg(name: str, default: str = "") -> str:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else default


def emit(obj) -> None:
    print(json.dumps(obj), flush=True)


log = os.environ.get("TALVAN_FAKE_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(prompt + "\n\n===TURN===\n\n")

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

session = os.environ.get("TALVAN_FAKE_SESSION") or "bridge-sess"
emit({"type": "system", "subtype": "init", "model": "fake", "session_id": session})

call = os.environ.get("TALVAN_BRIDGE_CALL")
if call:
    from talvan_linked import tool

    args = json.loads(call)
    who = os.environ.get("TALVAN_BRIDGE_SESSION") or session
    emit({"type": "tool_use", "name": "talvan_call", "input": args})
    result = tool.bridge_call_handler(args, session_id=who)
    out = os.environ.get("TALVAN_BRIDGE_OUT")
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(result)
    emit({"type": "tool_result", "name": "talvan_call", "output": result[:200],
          "duration_ms": 1, "is_error": False})

time.sleep(float(os.environ.get("TALVAN_FAKE_SLEEP") or 0))
emit({"type": "text", "text": answer})
emit({"type": "result", "session_id": session, "exit_code": 0, "text": answer,
      "tokens": {"input": 1, "output": 1, "total": 2}, "duration_ms": 1})
usage_file = arg("--usage-file")
if usage_file:
    try:
        with open(usage_file, "w", encoding="utf-8") as fh:
            json.dump({"model": "fake", "provider": "fake", "estimated_cost_usd": 0.0,
                       "input_tokens": 1, "output_tokens": 1, "session_id": session,
                       "completed": True}, fh)
    except OSError:
        pass
