"""An update to the seat's own code must not cost a run, and a stop must say so (ENG-105).

Two failures are pinned here. The first: a plugin swap landing while a model is thinking used
to stop the supervisor, and nothing started it again — so the run lost its turn and stayed
queued. The second: a stop ended the run politely, so a run that wrote nothing read as
finished. A person cannot tell either apart from "the agent is slow".
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tests.test_e2e import SeatCase  # noqa: E402
from talvan_linked import guide, supervisor  # noqa: E402
from talvan_linked.supervisor import Status, effective_status  # noqa: E402


class Tree(unittest.TestCase):
    """The fingerprint: what counts as the code changing, and what must not."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "talvan_linked").mkdir()
        (self.root / "talvan_linked" / "supervisor.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "plugin.yaml").write_text('name: p\nversion: "0.7.3"\n', encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_changed_source_file_changes_the_fingerprint(self):
        before = supervisor.update_mod.fingerprint(self.root)
        (self.root / "talvan_linked" / "supervisor.py").write_text("x = 2\n", encoding="utf-8")
        self.assertNotEqual(before, supervisor.update_mod.fingerprint(self.root))

    def test_the_same_bytes_written_again_are_not_a_change(self):
        # An installer that rewrites identical files, or an editor saving with no edit, must
        # not restart a working seat.
        before = supervisor.update_mod.fingerprint(self.root)
        path = self.root / "talvan_linked" / "supervisor.py"
        path.write_text("x = 1\n", encoding="utf-8")
        os.utime(path, (time.time() + 60, time.time() + 60))
        self.assertEqual(before, supervisor.update_mod.fingerprint(self.root))

    def test_pycache_and_logs_are_not_the_code_changing(self):
        before = supervisor.update_mod.fingerprint(self.root)
        (self.root / "talvan_linked" / "__pycache__").mkdir()
        (self.root / "talvan_linked" / "__pycache__" / "x.cpython-313.pyc").write_bytes(b"noise")
        (self.root / "seat.log").write_text("noise\n", encoding="utf-8")
        self.assertEqual(before, supervisor.update_mod.fingerprint(self.root))

    def test_the_version_is_read_without_a_yaml_dependency(self):
        self.assertEqual(supervisor.update_mod.plugin_version(self.root), "0.7.3")


class WaitsForTheRun(unittest.TestCase):
    """An update is applied only when no run is in flight."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "talvan_linked").mkdir()
        self.file = self.root / "talvan_linked" / "seat.py"
        self.original = "v = 1\n"
        self.file.write_text(self.original, encoding="utf-8")
        (self.root / "plugin.yaml").write_text('version: "0.7.3"\n', encoding="utf-8")
        self.ready: list[dict] = []
        self.pending: list[dict] = []

    def tearDown(self):
        self.tmp.cleanup()

    def watcher(self, busy):
        return supervisor.update_mod.UpdateWatcher(
            is_free=lambda: not busy[0],
            on_ready=self.ready.append,
            on_pending=self.pending.append,
            interval=0.1,
            root=self.root,
        )

    def test_a_change_during_a_run_waits_for_it_to_end(self):
        busy = [True]
        watch = self.watcher(busy)
        self.file.write_text("v = 2\n", encoding="utf-8")
        (self.root / "plugin.yaml").write_text('version: "0.7.4"\n', encoding="utf-8")

        self.assertIsNone(watch.check())
        self.assertEqual(len(self.pending), 1, "the change is recorded while the run works")
        self.assertEqual(self.pending[0]["from_version"], "0.7.3")
        self.assertEqual(self.pending[0]["to_version"], "0.7.4")
        self.assertEqual(self.ready, [], "nothing may restart the seat mid-run")
        # Still working: it keeps waiting, and says nothing new.
        self.assertIsNone(watch.check())
        self.assertEqual(len(self.pending), 1)

        busy[0] = False
        row = watch.check()
        self.assertEqual(len(self.ready), 1, "an idle seat restarts exactly once")
        self.assertEqual(row["to_fingerprint"], supervisor.update_mod.fingerprint(self.root))
        self.assertIsNone(watch.check())
        self.assertEqual(len(self.ready), 1, "a restart is not repeated")

    def test_a_tree_that_goes_back_is_not_an_update(self):
        busy = [True]
        cleared: list[str] = []
        watch = self.watcher(busy)
        watch.on_cleared = lambda: cleared.append("cleared")
        self.file.write_text("v = 2\n", encoding="utf-8")
        self.assertIsNone(watch.check())
        self.assertEqual(len(self.pending), 1, "a change during a run is still recorded")

        # The change is undone before the run ends: nothing to restart onto, and nothing may
        # keep telling a person an update is waiting.
        self.file.write_text(self.original, encoding="utf-8")
        self.assertIsNone(watch.check())
        self.assertEqual(cleared, ["cleared"])

        busy[0] = False
        self.assertIsNone(watch.check())
        self.assertEqual(self.ready, [], "a reverted tree must not restart the seat")


class ReadsStopped(unittest.TestCase):
    """`state` is `stopped`, with a time, whenever the process is not there."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self.tmp.name
        self.status = Status()

    def tearDown(self):
        if self.old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self.old
        self.tmp.cleanup()

    def dead(self, **fields) -> dict:
        row = dict(self.status.data)
        row.update(pid=999_999, state="idle", updated_at="2026-12-11T11:22:00+00:00")
        row.update(fields)
        return row

    def test_a_stop_writes_the_time_and_reason(self):
        self.status.stop("signal 15")
        self.assertEqual(self.status.data["state"], "stopped")
        self.assertEqual(self.status.data["stop_reason"], "signal 15")
        self.assertTrue(self.status.data["stopped_at"])

    def test_an_idle_file_from_a_dead_process_reads_stopped(self):
        row = effective_status(self.dead())
        self.assertEqual(row["state"], "stopped")
        self.assertEqual(row["stopped_at"], "2026-12-11T11:22:00+00:00")
        self.assertIn("without writing a stop", row["stop_reason"])

    def test_a_refused_token_keeps_its_own_words(self):
        row = effective_status(self.dead(state="refused", last_error="Talvan refused this token"))
        self.assertEqual(row["state"], "stopped")
        self.assertEqual(row["stop_reason"], "Talvan refused this token")

    def test_a_running_seat_is_left_alone(self):
        row = effective_status(dict(self.status.data, pid=os.getpid(), state="idle"))
        self.assertEqual(row["state"], "idle")

    def test_the_status_line_says_when_it_stopped(self):
        row = effective_status(self.dead(state="working"))
        lines = guide.status_lines(version=supervisor.VERSION, status=row, alive=False,
                                   settings=supervisor.load_settings())
        text = "\n".join(lines)
        self.assertIn("Stopped — the seat is not running.", text)
        self.assertIn("Stopped at ", text)
        self.assertIn("the process ended while it was working", text)

    def test_an_update_waiting_is_on_the_status_line(self):
        lines = guide.status_lines(
            version=supervisor.VERSION,
            status=dict(self.status.data, pid=os.getpid(), state="working",
                        update_pending={"to_version": "0.7.4"}),
            alive=True, settings=supervisor.load_settings())
        self.assertIn("Update waiting  0.7.4", "\n".join(lines))


class RestartCommand(unittest.TestCase):
    """How the seat finds the command that started it.

    Hermes' launcher runs the CLI as ``python -I -c <program> talvan run``, so ``sys.argv[0]``
    is the literal string ``-c``. Getting this wrong is a restart that execs Python onto the
    word ``talvan`` — a seat that comes back as a syntax error.
    """

    def setUp(self):
        self.original = list(sys.argv)
        self.orig_argv = getattr(sys, "orig_argv", None)

    def tearDown(self):
        sys.argv[:] = self.original
        if self.orig_argv is None:
            if hasattr(sys, "orig_argv"):
                del sys.orig_argv
        else:
            sys.orig_argv = self.orig_argv

    def test_the_interpreters_own_command_line_wins_when_there_is_one(self):
        # `python -I -c <program> talvan run`: only orig_argv still holds the program text.
        sys.orig_argv = ["/usr/bin/python3", "-I", "-c", "print(1)", "talvan", "run"]
        self.assertEqual(supervisor._restart_argv(),
                         ["/usr/bin/python3", "-I", "-c", "print(1)", "talvan", "run"])

    def _older_interpreter(self) -> None:
        """3.10 and up always has orig_argv; the fallbacks are what 3.9 has to live with."""
        if hasattr(sys, "orig_argv"):
            del sys.orig_argv

    def test_the_hermes_launcher_is_found_from_a_python_c_process(self):
        self._older_interpreter()
        sys.argv[:] = ["-c", "talvan", "run"]
        argv = supervisor._restart_argv()
        if not argv[0].endswith("hermes"):
            self.skipTest("no hermes launcher on PATH")
        self.assertEqual(argv[1:], ["talvan", "run"])
        self.assertNotEqual(argv[0], sys.executable)

    def test_a_script_is_run_with_its_own_interpreter(self):
        self._older_interpreter()
        sys.argv[:] = ["/tmp/seat-run.py", "talvan", "run"]
        self.assertEqual(supervisor._restart_argv(), [sys.executable, "/tmp/seat-run.py",
                                                      "talvan", "run"])


class RestartsOntoNewCode(unittest.TestCase):
    """The restart after an update: re-exec, and say so before it happens."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self.tmp.name
        self.calls: list[str] = []
        self.original = supervisor.reexec
        supervisor.reexec = lambda: self.calls.append("reexec")
        self.seat = supervisor.Seat(supervisor.Settings(api_base="http://127.0.0.1:1"))

    def tearDown(self):
        supervisor.reexec = self.original
        if self.old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self.old
        self.tmp.cleanup()

    def test_it_starts_again_on_the_new_code_and_says_so_first(self):
        self.seat._restart_for_update({"from_version": "0.7.3", "to_version": "0.7.4",
                                       "at": "2026-12-14T05:39:00+00:00"})
        self.assertEqual(self.calls, ["reexec"])
        row = supervisor.read_status()
        self.assertEqual(row["state"], "stopped")
        self.assertIn("restarting onto 0.7.4", row["stop_reason"])
        self.assertTrue(row["stopped_at"])
        kinds = [e.get("kind") for e in supervisor.read_events(20)]
        self.assertIn("update.applied", kinds)


class StoppedMidRun(SeatCase):
    """A run the seat cannot finish is given back with a reason, never as answered."""

    def test_a_seat_that_stops_mid_turn_ends_the_run_with_a_reason(self):
        self.mock.queue_session("Read ENG-105 and fix it")
        self.answers("The issue is read and the fix is on the branch.")
        os.environ["TALVAN_FAKE_SLEEP"] = "3"
        seat = self.seat(stop_grace_seconds=1, turn_timeout_seconds=30)
        worker = threading.Thread(target=seat.run_forever, daemon=True)
        worker.start()
        deadline = time.time() + 20
        while time.time() < deadline:
            if (supervisor.read_status() or {}).get("state") == "working":
                break
            time.sleep(0.1)
        self.assertEqual((supervisor.read_status() or {}).get("state"), "working")

        seat._stopping = True
        seat._stopping_reason = "signal 15"
        seat.stop_event.set()
        worker.join(timeout=30)

        self.assertTrue(self.mock.ended_bodies, "the run must be given back")
        error = self.mock.ended_bodies[-1].get("error") or ""
        self.assertIn("signal 15", error)
        self.assertIn("nothing was written", error)
        self.assertEqual(self.mock.step_bodies(), [], "a stopped turn posts no step")

    def test_a_run_that_finishes_is_not_ended_with_a_reason(self):
        self.mock.queue_session("Say hello")
        self.answers("Hello.")
        self.seat().run_forever(once=True)
        self.assertTrue(self.mock.ended_bodies)
        self.assertNotIn("error", self.mock.ended_bodies[-1])


if __name__ == "__main__":
    unittest.main()
