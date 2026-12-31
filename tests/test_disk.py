"""Disk housekeeping for a seat that runs every day (ENG-287).

Two things fill this machine if nobody takes them back:

- **Throwaway Hermes homes** that a connect, setup or probe run left behind. Each one can hold
  an isolated Hermes runtime (hundreds of megabytes), and a single ``rmtree`` can land while a
  detached Hermes pass is still writing in it, so the folder survives. A week of them fills
  the disk and the next turn dies with "No space left on device" before it can say why.
- **Lane build caches**: a cargo folder per lane under the user cache. One no run has touched
  for days is rebuilt on demand, so an idle one is free space.

The seat sweeps an old throwaway home and an idle lane cache, never a folder a live process
still holds open. A turn that cannot even write its brief says so in words and names the
command that fixes it.
"""

from __future__ import annotations

import os
import shlex
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from talvan_linked import disk, hermes_turn, workspace  # noqa: E402
from talvan_linked.cli import _clean  # noqa: E402
from talvan_linked.config import Settings  # noqa: E402
from talvan_linked.hermes_turn import TurnError  # noqa: E402
from tests.test_e2e import SeatCase  # noqa: E402


class LeftoverHomes(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="talvan-disk-test-"))
        self.addCleanup(self._cleanup)
        self.no_cache = str(self.root / "no-cache")

    def _cleanup(self):
        import shutil

        shutil.rmtree(self.root, ignore_errors=True)

    def make(self, name: str, *, age_minutes: float = 120.0, size: int = 1024) -> Path:
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "payload.bin").write_bytes(b"x" * size)
        when = time.time() - age_minutes * 60.0
        os.utime(path, (when, when))
        os.utime(path / "payload.bin", (when, when))
        return path

    def test_an_old_connect_home_is_found_and_a_fresh_one_is_not(self):
        old = self.make("talvan-connect-old", age_minutes=120)
        fresh = self.make("talvan-connect-fresh", age_minutes=1)
        found = disk.leftover_homes(roots=[self.root])
        self.assertEqual([p.name for p in found], ["talvan-connect-old"])
        self.assertIn(fresh, [p for p in self.root.iterdir()])
        self.assertEqual(found[0], old)

    def test_a_folder_that_is_not_a_throwaway_home_is_never_touched(self):
        self.make("important-work", age_minutes=1000)
        self.assertEqual(disk.leftover_homes(roots=[self.root]), [])

    def test_setup_and_tpl_probe_homes_are_both_found(self):
        self.make("talvan-setup-a", age_minutes=60)
        self.make("talvan-tpl-probe2", age_minutes=60)
        names = sorted(p.name for p in disk.leftover_homes(roots=[self.root]))
        self.assertEqual(names, ["talvan-setup-a", "talvan-tpl-probe2"])

    def test_a_sweep_removes_an_old_home_and_reports_what_it_freed(self):
        home = self.make("talvan-connect-old", age_minutes=120, size=4096)
        result = disk.sweep(roots=[self.root], cache_root=self.no_cache)
        self.assertFalse(home.exists(), "the old throwaway home must be gone")
        self.assertEqual(result.paths, [str(home)])
        self.assertEqual(result.homes, 1)
        self.assertGreater(result.freed_bytes, 0)
        self.assertIn("Freed", result.line())
        self.assertIn("1 throwaway folder", result.line())

    def test_a_live_writer_makes_the_sweep_leave_the_home_alone(self):
        home = self.make("talvan-connect-live", age_minutes=120)
        saved = disk._is_busy
        disk._is_busy = lambda _p: True  # a detached Hermes pass still writing inside it
        try:
            result = disk.sweep(roots=[self.root], cache_root=self.no_cache)
        finally:
            disk._is_busy = saved
        self.assertTrue(home.exists(), "a home a live process holds must never be removed")
        self.assertIn(str(home), result.kept)

    def test_a_dry_run_removes_nothing_and_still_counts_what_it_would_free(self):
        home = self.make("talvan-connect-old", age_minutes=120, size=2048)
        result = disk.sweep(roots=[self.root], cache_root=self.no_cache, dry_run=True)
        self.assertTrue(home.exists())
        self.assertIn(str(home), result.paths)
        self.assertGreater(result.freed_bytes, 0)


class LaneCaches(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="talvan-disk-test-"))
        self.addCleanup(self._cleanup)
        self.cache = self.root / "lanes"
        self.cache.mkdir()

    def _cleanup(self):
        import shutil

        shutil.rmtree(self.root, ignore_errors=True)

    def make_cache(self, name: str, *, age_hours: float = 200.0) -> Path:
        cache = self.cache / name
        (cache / "debug").mkdir(parents=True)
        payload = cache / "debug" / "big.bin"
        payload.write_bytes(b"x" * 1024)
        when = time.time() - age_hours * 3600.0
        os.utime(payload, (when, when))
        os.utime(cache / "debug", (when, when))
        os.utime(cache, (when, when))
        return cache

    def test_an_idle_lane_cache_is_freed_and_says_so(self):
        old = self.make_cache("lane1-eng121", age_hours=200)
        result = disk.sweep(roots=[], cache_root=str(self.cache))
        self.assertFalse(old.exists(), "an idle lane cache is freed")
        self.assertEqual(result.paths, [str(old)])
        self.assertEqual(result.caches, 1)
        self.assertIn("1 idle lane cache", result.line())

    def test_a_recent_lane_cache_is_kept_even_with_a_small_write(self):
        cache = self.make_cache("lane-old-but-recent", age_hours=200)
        fresh = cache / "debug" / "fresh.bin"
        fresh.write_bytes(b"y")
        os.utime(fresh, None)
        disk.sweep(roots=[], cache_root=str(self.cache))
        self.assertTrue(cache.exists(), "a lane cache written to recently may still be in use")

    def test_a_lane_cache_a_live_process_holds_is_kept(self):
        cache = self.make_cache("lane1-live", age_hours=200)
        with mock.patch.object(disk, "_is_busy", lambda _p: True):
            result = disk.sweep(roots=[], cache_root=str(self.cache))
        self.assertTrue(cache.exists(), "a cache cargo is using must never be removed")
        self.assertIn(str(cache), result.kept)

    def test_an_unreadable_lane_cache_root_is_ignored_not_fatal(self):
        cache_file = self.root / "not-a-dir"
        cache_file.write_text("x", encoding="utf-8")
        self.assertEqual(disk.lane_cache_dirs(str(cache_file)), [])
        locked = self.root / "locked"
        locked.mkdir()
        locked.chmod(0o000)
        self.addCleanup(locked.chmod, 0o700)
        self.assertEqual(disk.lane_cache_dirs(str(locked)), [])


class DiskErrorText(unittest.TestCase):
    def test_the_message_names_the_command_that_fixes_it(self):
        text = disk.disk_error_text(free=0.0)
        self.assertIn("hermes talvan clean", text)
        self.assertIn("full", text.lower())

    def test_enospc_is_recognised_and_other_errors_are_not(self):
        self.assertTrue(disk.looks_full(OSError(28, "No space left on device")))
        self.assertFalse(disk.looks_full(OSError(13, "Permission denied")))
        self.assertTrue(disk.looks_full(RuntimeError("write failed: No space left on device")))
        self.assertTrue(disk.looks_full("fatal: Out of diskspace"))
        self.assertFalse(disk.looks_full("fatal: authentication failed"))

    def test_cramped_means_almost_no_free_space_left(self):
        with mock.patch.object(disk, "temp_free_gb", lambda: 0.1):
            self.assertTrue(disk.cramped())
        with mock.patch.object(disk, "temp_free_gb", lambda: 30.0):
            self.assertFalse(disk.cramped())


class TurnDiskFull(unittest.TestCase):
    def make_script(self, body: str) -> str:
        tmp = Path(tempfile.mkdtemp(prefix="talvan-disk-turn-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        script = tmp / "hermes_fake.py"
        script.write_text(body, encoding="utf-8")
        return f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"

    def test_a_full_disk_at_turn_start_is_a_plain_disk_error(self):
        broken = SimpleNamespace(mkstemp=mock.Mock(side_effect=OSError(28, "No space left on device")))
        with mock.patch.object(hermes_turn, "tempfile", broken):
            with self.assertRaises(TurnError) as caught:
                hermes_turn._run_once("prompt", Settings(), "cli", timeout=5)
        self.assertEqual(caught.exception.kind, "disk")
        self.assertIn("hermes talvan clean", str(caught.exception))

    def test_a_turn_whose_hermes_hit_enospc_is_a_disk_error(self):
        cmd = self.make_script(
            "import sys\n"
            "sys.stderr.write('fatal: write failed: No space left on device\\n')\n"
            "sys.exit(1)\n",
        )
        with mock.patch.dict(os.environ, {"TALVAN_TURN_CMD": cmd}):
            with self.assertRaises(TurnError) as caught:
                hermes_turn._run_once("prompt", Settings(), "cli", timeout=10)
        self.assertEqual(caught.exception.kind, "disk")
        self.assertIn("hermes talvan clean", str(caught.exception))

    def test_a_failed_result_whose_stderr_names_a_full_disk_is_a_disk_error(self):
        cmd = self.make_script(
            "import json, sys\n"
            "sys.stderr.write('fatal: write failed: No space left on device\\n')\n"
            "print(json.dumps({'type': 'result', 'exit_code': 1, 'text': ''}), flush=True)\n"
            "sys.exit(1)\n",
        )
        with mock.patch.dict(os.environ, {"TALVAN_TURN_CMD": cmd}):
            with self.assertRaises(TurnError) as caught:
                hermes_turn._run_once("prompt", Settings(), "cli", timeout=10)
        self.assertEqual(caught.exception.kind, "disk")

    def test_a_finished_turn_whose_stderr_mentions_a_full_disk_still_answers(self):
        cmd = self.make_script(
            "import json, sys\n"
            "sys.stderr.write('warning: earlier step mentioned disk full while reading notes\\n')\n"
            "print(json.dumps({'type': 'result', 'session_id': 'local-x', 'exit_code': 0,\n"
            "                  'text': 'The answer.'}), flush=True)\n"
            "sys.exit(0)\n",
        )
        with mock.patch.dict(os.environ, {"TALVAN_TURN_CMD": cmd}):
            result = hermes_turn._run_once("prompt", Settings(), "cli", timeout=10)
        self.assertEqual(result.text, "The answer.")
        self.assertEqual(result.exit_code, 0)

    def test_a_stopped_turn_is_only_a_disk_error_when_the_disk_really_is_cramped(self):
        cmd = self.make_script(
            "import sys, time\n"
            "sys.stderr.write('fatal: write failed: No space left on device\\n')\n"
            "time.sleep(30)\n",
        )
        with mock.patch.dict(os.environ, {"TALVAN_TURN_CMD": cmd}), \
                mock.patch.object(hermes_turn.disk, "cramped", lambda: False):
            with self.assertRaises(TurnError) as caught:
                hermes_turn._run_once("prompt", Settings(), "cli", timeout=1)
        self.assertEqual(caught.exception.kind, "ceiling")
        with mock.patch.dict(os.environ, {"TALVAN_TURN_CMD": cmd}), \
                mock.patch.object(hermes_turn.disk, "cramped", lambda: True):
            with self.assertRaises(TurnError) as caught:
                hermes_turn._run_once("prompt", Settings(), "cli", timeout=1)
        self.assertEqual(caught.exception.kind, "disk")


class SeatDisk(SeatCase):
    def test_a_full_disk_posts_the_reason_on_the_issue_and_ends_the_run(self):
        self.mock.queue_session("Work while the disk is full")
        self.answers("unused")
        broken = SimpleNamespace(mkstemp=mock.Mock(side_effect=OSError(28, "No space left on device")))
        with mock.patch.object(hermes_turn, "tempfile", broken):
            self.seat().run_forever(once=True)
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1, "the person reads why on the issue")
        self.assertEqual(steps[0]["outcome"], "failed")
        self.assertIn("hermes talvan clean", steps[0]["text"])
        self.assertIn("hermes talvan clean", self.mock.ended_bodies[-1].get("error", ""))

    def test_a_workspace_git_failure_on_a_full_disk_names_the_fix(self):
        self.mock.queue_session("Fix the bug", task="Fix ENG-412")
        lanes = self.home / "lanes"
        (lanes / "lane1" / ".git").mkdir(parents=True)
        self.answers("unused")
        failed = workspace.WorkspaceError("git fetch origin failed: fatal: unpack-objects failed")
        with mock.patch.object(workspace, "prepare", side_effect=failed), \
                mock.patch.object(disk, "cramped", lambda: True):
            self.seat(lanes_dir=str(lanes)).run_forever(once=True)
        steps = self.mock.step_bodies()
        self.assertEqual(len(steps), 1)
        self.assertIn("hermes talvan clean", steps[0]["text"])
        self.assertIn("hermes talvan clean", self.mock.ended_bodies[-1].get("error", ""))
        self.assertNotIn("Fix the bug", self.briefs(), "no turn ran without its lane")

    def test_an_old_throwaway_home_is_swept_at_seat_start_and_recorded(self):
        root = self.home / "tmp"
        root.mkdir()
        old = root / "talvan-connect-old"
        old.mkdir()
        (old / "payload.bin").write_bytes(b"x" * 4096)
        when = time.time() - 120 * 60.0
        os.utime(old, (when, when))
        self.mock.queue_session("Say hello")
        self.answers("Hello.")
        with mock.patch.object(disk, "_temp_dirs", lambda: [root]), \
                mock.patch.object(disk, "_is_busy", lambda _p: False):
            self.seat().run_forever(once=True)
        self.assertFalse(old.exists(), "the seat frees what an older run left at start")
        events = (self.home / "plugin-data" / "talvan-linked-seat" / "events.jsonl").read_text()
        self.assertIn("disk.swept", events)


class CleanCommand(unittest.TestCase):
    def test_clean_runs_and_prints_how_much_it_freed(self):
        import io
        from contextlib import redirect_stdout

        freed = disk.Sweep(paths=["/tmp/talvan-connect-old"], freed_bytes=512 * 1024 * 1024,
                           homes=1)
        out = io.StringIO()
        with mock.patch.object(disk, "sweep", lambda **_kw: freed), \
                mock.patch.object(disk, "temp_free_gb", side_effect=[4.0, 5.0]):
            with redirect_stdout(out):
                rc = _clean()
        self.assertEqual(rc, 0)
        body = out.getvalue()
        self.assertIn("Freed 0.50 GB", body)
        self.assertIn("/tmp/talvan-connect-old", body)
        self.assertIn("Disk: 5.0 GB free (was 4.0)", body)

    def test_a_clean_that_finds_nothing_says_so_in_words(self):
        import io
        from contextlib import redirect_stdout

        out = io.StringIO()
        with mock.patch.object(disk, "sweep", lambda **_kw: disk.Sweep()), \
                mock.patch.object(disk, "temp_free_gb", return_value=5.0):
            with redirect_stdout(out):
                self.assertEqual(_clean(), 0)
        self.assertIn("Nothing to free", out.getvalue())


class SweepLine(unittest.TestCase):
    def test_a_sweep_that_freed_nothing_says_so_in_words(self):
        self.assertIn("Nothing to free", disk.Sweep().line())

    def test_a_sweep_that_freed_something_names_the_amount(self):
        line = disk.Sweep(paths=["/tmp/talvan-connect-a"], freed_bytes=512 * 1024 * 1024,
                          homes=1).line()
        self.assertIn("0.50 GB", line)
        self.assertIn("1 throwaway folder", line)


if __name__ == "__main__":
    unittest.main()
