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
from talvan_linked import cli, guide, supervisor, tool  # noqa: E402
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

    def test_the_status_tool_and_slash_read_a_dead_seat_as_stopped(self):
        # `talvan_status` and `/talvan` are the two places a person looks first. Both must
        # read the same corrected row as `hermes talvan status` (ENG-105).
        self.status.set(pid=999_999, state="idle")
        out = tool.collect()
        self.assertEqual(out["seat"]["state"], "stopped")
        self.assertFalse(out["process"]["supervisor_running"])
        text = cli.slash("status")
        self.assertIn("Stopped — the seat is not running.", text)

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
    word ``talvan`` — a seat that comes back as a syntax error. Every branch is pinned here,
    including the launcher one, which used to skip itself on any machine without `hermes` on
    PATH (which is every CI job).
    """

    def setUp(self):
        self.original = list(sys.argv)
        self.orig_argv = getattr(sys, "orig_argv", None)
        self.real_which = supervisor.shutil.which

    def tearDown(self):
        sys.argv[:] = self.original
        supervisor.shutil.which = self.real_which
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
        supervisor.shutil.which = lambda name: "/opt/seats/bin/hermes" if name == "hermes" else None
        self.assertEqual(supervisor._restart_argv(),
                         ["/opt/seats/bin/hermes", "talvan", "run"])

    def test_without_the_launcher_python_takes_the_arguments(self):
        # A machine where `hermes` is not on PATH must not exec Python onto the word `talvan`.
        self._older_interpreter()
        sys.argv[:] = ["-c", "talvan", "run"]
        supervisor.shutil.which = lambda name: None
        self.assertEqual(supervisor._restart_argv(), [sys.executable, "talvan", "run"])

    def test_a_stdin_program_uses_the_launcher_when_there_is_one(self):
        # `python - talvan run`: the program was read from stdin, so argv[0] is the dash.
        self._older_interpreter()
        sys.argv[:] = ["-", "talvan", "run"]
        supervisor.shutil.which = lambda name: "/opt/seats/bin/hermes" if name == "hermes" else None
        self.assertEqual(supervisor._restart_argv(), ["/opt/seats/bin/hermes", "talvan", "run"])

    def test_a_stdin_program_without_the_launcher_passes_the_arguments(self):
        self._older_interpreter()
        sys.argv[:] = ["-", "talvan", "run"]
        supervisor.shutil.which = lambda name: None
        self.assertEqual(supervisor._restart_argv(), [sys.executable, "talvan", "run"])

    def test_a_script_is_run_with_its_own_interpreter(self):
        self._older_interpreter()
        sys.argv[:] = ["/tmp/seat-run.py", "talvan", "run"]
        self.assertEqual(supervisor._restart_argv(), [sys.executable, "/tmp/seat-run.py",
                                                      "talvan", "run"])

    def test_a_bare_command_is_its_path_when_it_is_on_path(self):
        self._older_interpreter()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        launcher = Path(tmp.name) / "hermes"
        launcher.write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(launcher, 0o755)
        sys.argv[:] = ["hermes", "talvan", "run"]
        supervisor.shutil.which = lambda name: str(launcher) if name == "hermes" else None
        self.assertEqual(supervisor._restart_argv(),
                         [str(launcher), "talvan", "run"])

    def test_a_command_that_cannot_be_found_falls_back_to_python(self):
        self._older_interpreter()
        sys.argv[:] = ["hermes", "talvan", "run"]
        supervisor.shutil.which = lambda name: None
        self.assertEqual(supervisor._restart_argv(), [sys.executable, "hermes", "talvan", "run"])

    def test_an_empty_command_line_is_just_the_interpreter(self):
        self._older_interpreter()
        sys.argv[:] = []
        self.assertEqual(supervisor._restart_argv(), [sys.executable])


class ClaimsTheRestartInOneStep(unittest.TestCase):
    """The decision is a look; the claim is a commit. They must not be two steps (ENG-105)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self.tmp.name
        self.seat = supervisor.Seat(supervisor.Settings(api_base="http://127.0.0.1:1"))
        self.ready: list[dict] = []

    def tearDown(self):
        if self.old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self.old
        self.tmp.cleanup()

    def watcher(self):
        return supervisor.update_mod.UpdateWatcher(
            is_free=lambda: not self.seat._busy(),
            claim=self.seat._claim_restart,
            on_ready=self.ready.append,
            interval=0.1,
        )

    def test_a_run_claimed_in_the_gap_is_not_taken_from(self):
        # The watcher looked, found nothing, and a wake was claimed before the claim: the
        # claim must refuse, and the change must stay pending rather than be forgotten.
        self.seat.status.begin_run("agr_race", session="ses_1", task="t")
        self.assertFalse(self.seat._claim_restart({"to_version": "0.7.4"}))
        self.assertFalse(self.seat.stop_event.is_set(), "refusing must not arm a stop")
        self.assertIsNone(self.seat._restart_onto)

    def test_a_run_that_is_registered_but_not_started_is_busy(self):
        # The window between `_threads[run] = thread` and `thread.start()` is not a free
        # seat: a restart taken there would exec out from under the run it just claimed.
        self.seat._threads["agr_starting"] = threading.Thread(target=lambda: None)
        self.assertFalse(self.seat._claim_restart({"to_version": "0.7.4"}))
        self.assertFalse(self.seat.stop_event.is_set(), "refusing must not arm a stop")
        self.assertIsNone(self.seat._restart_onto)

    def test_the_join_after_the_drain_shares_one_deadline(self):
        # launchd's ExitTimeOut is 30 s. Four threads each given the whole five seconds
        # would overrun it before the stop was written and the restart ran (ENG-105).
        gates = []
        threads = []
        for i in range(3):
            gate = threading.Event()
            thread = threading.Thread(target=gate.wait)
            thread.start()
            self.seat._threads[f"agr_{i}"] = thread
            gates.append(gate)
            threads.append(thread)
        started = time.monotonic()
        try:
            self.seat._join_all(timeout=0.4)
        finally:
            elapsed = time.monotonic() - started
            for gate in gates:
                gate.set()
            for thread in threads:
                thread.join(1)
        self.assertLess(elapsed, 0.9, "three threads must not each get the full timeout")

    def test_a_free_seat_takes_the_update_and_arms_the_stop_first(self):
        self.assertTrue(self.seat._claim_restart({"to_version": "0.7.4"}))
        self.assertTrue(self.seat.stop_event.is_set())
        self.assertTrue(self.seat._stopping)
        self.assertIn("restarting onto 0.7.4", self.seat._stopping_reason)
        self.assertEqual(self.seat._restart_onto["to_version"], "0.7.4")
        self.assertIsNotNone(self.seat._stop_deadline, "one deadline is armed for the stop")

    def test_a_seat_that_is_already_stopping_does_not_come_back(self):
        self.seat._on_signal(15)
        self.assertFalse(self.seat._claim_restart({"to_version": "0.7.4"}))
        self.assertIsNone(self.seat._restart_onto)

    def test_a_stop_after_the_claim_cancels_the_restart(self):
        # `hermes talvan stop` arrives while the seat is between the claim and the exec.
        self.assertTrue(self.seat._claim_restart({"to_version": "0.7.4"}))
        self.seat._on_signal(15)
        self.assertIsNone(self.seat._restart_onto, "a person's stop outranks an update")
        self.assertEqual(self.seat._stopping_reason, "signal 15")

    def test_a_stop_during_a_status_write_cannot_freeze_the_seat(self):
        # A signal is handled on the main thread, which is often inside a status write. If the
        # claim reads the status while it holds the run lock, the handler waits for the run
        # lock and the claim waits for the status lock: neither releases, the seat freezes
        # and ignores the stop (ENG-105, review 4).
        seat = self.seat
        reached = threading.Event()
        real_active_runs = seat.status.active_runs

        def watched_active_runs():
            reached.set()
            return real_active_runs()

        seat.status.active_runs = watched_active_runs  # type: ignore[method-assign]
        claimed: list[bool] = []
        watcher = threading.Thread(
            target=lambda: claimed.append(seat._claim_restart({"to_version": "0.7.4"})),
            daemon=True)
        stopped = threading.Event()
        try:
            # The main thread is inside a status write for the whole of this block.
            with seat.status._lock:
                watcher.start()
                self.assertTrue(reached.wait(5), "the claim must reach its status read")
                threading.Thread(target=lambda: (seat._on_signal(15), stopped.set()),
                                 daemon=True).start()
                self.assertTrue(stopped.wait(5),
                                "a stop during a status write must not wait on the run lock")
            watcher.join(5)
        finally:
            seat.status.active_runs = real_active_runs  # type: ignore[method-assign]
        self.assertFalse(watcher.is_alive(), "the claim must not be left waiting")
        self.assertEqual(claimed, [False], "the update stays pending once the seat is stopping")
        self.assertIsNone(seat._restart_onto, "a person's stop outranks an update")

    def test_the_watcher_keeps_the_change_pending_when_the_claim_refuses(self):
        self.tmp2 = tempfile.TemporaryDirectory()
        root = Path(self.tmp2.name)
        (root / "talvan_linked").mkdir()
        (root / "talvan_linked" / "seat.py").write_text("v = 1\n", encoding="utf-8")
        (root / "plugin.yaml").write_text('version: "0.7.3"\n', encoding="utf-8")
        try:
            busy = [False]
            watch = supervisor.update_mod.UpdateWatcher(
                is_free=lambda: not busy[0],
                # The look says free; the claim sees the run that arrived in between.
                claim=lambda row: not busy[0] and self.seat._claim_restart(row),
                on_ready=self.ready.append,
                interval=0.1, root=root,
            )
            (root / "talvan_linked" / "seat.py").write_text("v = 2\n", encoding="utf-8")
            busy[0] = True
            self.assertIsNone(watch.check())
            self.assertEqual(watch.pending["to_fingerprint"],
                             supervisor.update_mod.fingerprint(root))
            self.assertEqual(self.ready, [], "a refused claim must not restart")
            busy[0] = False
            self.assertIsNotNone(watch.check(), "the change is retried once the seat is free")
            self.assertEqual(len(self.ready), 1)
        finally:
            self.tmp2.cleanup()


class ComesBackFromTheLoop(SeatCase):
    """A claimed update re-execs from the loop's own thread, and says so before it does."""

    def setUp(self):
        super().setUp()
        self.calls: list[str] = []
        self.original = supervisor.reexec
        supervisor.reexec = lambda: self.calls.append("reexec")

    def tearDown(self):
        supervisor.reexec = self.original
        super().tearDown()

    def test_it_starts_again_on_the_new_code(self):
        seat = self.seat()
        seat._restart_onto = {"from_version": "0.7.3", "to_version": "0.7.4"}
        seat._stopping = True
        seat._stopping_reason = "restarting onto 0.7.4 after an update"
        seat.stop_event.set()
        self.assertEqual(seat.run_forever(), 0)
        self.assertEqual(self.calls, ["reexec"])
        row = supervisor.read_status()
        self.assertEqual(row["state"], "stopped")
        self.assertIn("restarting onto 0.7.4", row["stop_reason"])
        self.assertTrue(row["stopped_at"])
        self.assertEqual(self.mock.stopped_reports, [],
                         "an in-process update restart is not the seat going away")

    def test_a_wake_spawned_after_the_stop_is_put_back(self):
        # The poll loop looked, saw no stop, and the long-poll answered with a wake after the
        # update had armed its stop. The start must refuse, release the slot and give the run
        # back, so the next process claims it instead of it being driven and then cancelled.
        seat = self.seat()
        seat.ensure_client()
        self.mock.open_run("agr_live")
        self.assertTrue(seat._slots.acquire(timeout=0.1))
        seat._stopping = True
        seat._stopping_reason = "restarting onto 0.7.4 after an update"
        seat.stop_event.set()
        self.assertFalse(seat._spawn("agr_live"))
        self.assertNotIn("agr_live", seat._threads)
        self.assertEqual(seat._slots._value, seat.concurrency, "the refused slot went back")
        error = self.mock.ended_bodies[-1].get("error") or ""
        self.assertIn("put back for the next start", error)

    def test_a_plain_stop_does_not_start_again(self):
        seat = self.seat()
        seat._on_signal(15)
        self.assertEqual(seat.run_forever(), 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(supervisor.read_status()["stop_reason"], "signal 15")

    def test_a_failed_reexec_reports_the_stop_and_exits_75(self):
        def fail():
            raise OSError("exec failed")

        supervisor.reexec = fail
        exited: list[int] = []
        original_exit = supervisor.os._exit
        supervisor.os._exit = lambda code: exited.append(code)  # type: ignore[assignment]
        try:
            seat = self.seat()
            seat._restart_onto = {"from_version": "0.7.3", "to_version": "0.7.4"}
            seat._stopping = True
            seat._stopping_reason = "restarting onto 0.7.4 after an update"
            seat.stop_event.set()
            self.assertEqual(seat.run_forever(), 0)
        finally:
            supervisor.os._exit = original_exit  # type: ignore[assignment]
        self.assertEqual(exited, [75])
        self.assertEqual(len(self.mock.stopped_reports), 1,
                         "the failed restart must tell Talvan the seat is gone")
        row = supervisor.read_status()
        self.assertEqual(row["state"], "stopped")
        self.assertIn("could not restart itself", row["stop_reason"])

    def test_the_restart_is_recorded_before_the_exec(self):
        seat = self.seat()
        seat.status.set(update_pending={"to_version": "0.7.4"})
        seat._restart_for_update({"from_version": "0.7.3", "to_version": "0.7.4",
                                  "at": "2026-12-14T05:39:00+00:00"})
        self.assertEqual(self.calls, [], "recording is not the restart")
        self.assertIsNone(supervisor.read_status()["update_pending"])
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
        self.assertEqual(len(self.mock.stopped_reports), 1)

    def test_a_step_that_lands_inside_the_grace_is_not_called_nothing(self):
        # The stop drains the turn in flight; that turn posts its step and the run then gives
        # way. The sentence must say the step was saved, or the person reads a lie about work
        # they can already see (ENG-105, review 2).
        self.mock.queue_session("Read ENG-105 and fix it")
        self.answers('I read it.\n```talvan\n{"calls": [{"name": "tracker_add_comment", '
                     '"input": {"issue_id": "iss_1", "body": "On it."}, "why": "Say so."}]}\n```')
        os.environ["TALVAN_FAKE_SLEEP"] = "1"
        seat = self.seat(stop_grace_seconds=8, max_steps_per_wake=1)
        worker = threading.Thread(target=seat.run_forever, daemon=True)
        worker.start()
        deadline = time.time() + 20
        while time.time() < deadline:
            if (supervisor.read_status() or {}).get("state") == "working":
                break
            time.sleep(0.05)
        self.assertEqual((supervisor.read_status() or {}).get("state"), "working")

        seat._stopping = True
        seat._stopping_reason = "signal 15"
        seat.stop_event.set()
        worker.join(timeout=30)

        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1, "the drained turn lands its step")
        self.assertEqual(steps[0]["calls"][0]["name"], "tracker_add_comment")
        error = self.mock.ended_bodies[-1].get("error") or ""
        self.assertIn("signal 15", error)
        self.assertIn("last step it posted was saved", error)
        self.assertNotIn("nothing was written", error)


class StopWithPollOpen(SeatCase):
    """A stop must not wait out an open long-poll and then overrun launchd's 30 s (ENG-105)."""

    def test_a_stop_with_a_poll_open_and_a_run_in_flight_fits_the_budget(self):
        self.mock.queue_session("Read ENG-105 and fix it")
        self.answers("This turn is meant to be cancelled.")
        os.environ["TALVAN_FAKE_SLEEP"] = "30"
        self.mock.work_gate = threading.Event()
        self.mock.work_gate_skip = 1  # first poll claims the run; second sits open
        seat = self.seat(concurrency=2, wait_seconds=25, stop_grace_seconds=1,
                         turn_timeout_seconds=60)
        runner = threading.Thread(target=seat.run_forever, daemon=True)
        runner.start()
        try:
            self.assertTrue(self.mock.work_waiting.wait(timeout=10),
                            "the second slot never sat in a long-poll")
            deadline = time.time() + 10
            while time.time() < deadline:
                if (supervisor.read_status() or {}).get("state") == "working":
                    break
                time.sleep(0.05)
            self.assertEqual((supervisor.read_status() or {}).get("state"), "working")
            started = time.monotonic()
            seat._on_signal(15)
            runner.join(timeout=10)
            elapsed = time.monotonic() - started
        finally:
            seat.stop_event.set()
            self.mock.work_gate.set()
            runner.join(timeout=10)
        self.assertFalse(runner.is_alive(), "the stop did not finish")
        # grace 1 s + join reserve 5 s = 6 s; an uninterruptible 25 s poll would be far past it.
        self.assertLess(elapsed, 6.0, "the stop waited out the long-poll past its budget")
        error = self.mock.ended_bodies[-1].get("error") or ""
        self.assertIn("signal 15", error)
        self.assertIn("nothing was written", error)


class TellsTalvanItStopped(SeatCase):
    """A stopped seat reports it on the way out, so Talvan marks the machine disconnected at once."""

    def test_a_plain_stop_says_so_after_the_last_run_has_ended(self):
        seat = self.seat()
        seat._on_signal(15)
        self.assertEqual(seat.run_forever(), 0)
        self.assertEqual(len(self.mock.stopped_reports), 1)
        self.assertEqual(self.mock.requests[-1][1], "/v1/ai-agent-runtime/stopped")
        self.assertEqual(supervisor.read_status()["stop_reason"], "signal 15")

    def test_a_failed_report_does_not_keep_the_seat_from_stopping(self):
        self.mock.stopped_failures = [(503, '{"error": "temporarily unavailable"}')]
        seat = self.seat()
        seat._on_signal(15)
        self.assertEqual(seat.run_forever(), 0)
        self.assertEqual(supervisor.read_status()["state"], "stopped")
        self.assertEqual(supervisor.read_status()["stop_reason"], "signal 15")
        self.assertEqual(self.mock.stopped_reports, [])

    def test_a_truncated_report_reply_does_not_crash_the_exit(self):
        self.mock.stopped_raw = [(200, b'{"stopped":', 100)]
        seat = self.seat()
        seat._on_signal(15)
        self.assertEqual(seat.run_forever(), 0)
        self.assertEqual(supervisor.read_status()["state"], "stopped")
        self.assertEqual(supervisor.read_status()["stop_reason"], "signal 15")

    def test_a_garbled_report_reply_does_not_crash_the_exit(self):
        self.mock.stopped_raw = [(200, b"\xff\xfe\x00", None)]
        seat = self.seat()
        seat._on_signal(15)
        self.assertEqual(seat.run_forever(), 0)
        self.assertEqual(supervisor.read_status()["state"], "stopped")
        self.assertEqual(supervisor.read_status()["stop_reason"], "signal 15")

    def test_the_report_goes_out_before_the_single_instance_lock_is_released(self):
        seat = self.seat()
        client = seat.ensure_client()
        original = client.report_stopped
        lock_free: list[bool] = []

        def report_stopped():
            other = self.seat()
            lock_free.append(other.acquire_lock(quiet=True))
            other.release_lock()
            return original()

        client.report_stopped = report_stopped  # type: ignore[method-assign]
        seat._on_signal(15)
        self.assertEqual(seat.run_forever(), 0)
        self.assertEqual(lock_free, [False],
                         "a second supervisor must not take the lock before the stop is reported")

    def test_once_also_reports_the_seat_gone(self):
        self.seat().run_forever(once=True)
        self.assertEqual(len(self.mock.stopped_reports), 1)


class GraceFitsTheBootAgent(unittest.TestCase):
    """launchd kills the job at 30 s: the grace plus the join after it must fit (ENG-105)."""

    def test_a_huge_grace_is_capped_under_the_exit_timeout(self):
        settings = supervisor.load_settings()
        settings.stop_grace_seconds = 120
        self.assertEqual(settings.normalised().stop_grace_seconds, 20)
        # 20 s of drain plus the 5 s join the loop does after it leaves 5 s to spare.
        self.assertLessEqual(settings.stop_grace_seconds + 5, 30)


if __name__ == "__main__":
    unittest.main()
