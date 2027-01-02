"""Each Hermes profile gets its own launchd job (ENG-315).

The default profile keeps the original label, ``ai.hermes.talvan-seat``. A named
profile uses ``ai.hermes.talvan-seat.<profile>`` and its own plist file, so installing
from one profile never rewrites or unloads another profile's seat.
"""

import contextlib
import io
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from talvan_linked import boot, cli, secrets  # noqa: E402

UID = os.getuid()
DEFAULT = "ai.hermes.talvan-seat"


def _darwin():
    return mock.patch.object(boot, "sys", SimpleNamespace(platform="darwin"))


def _ok(stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], 0, stdout, "")


class ProfileNames(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.hermes = self.root / ".hermes"
        self.backup = dict(os.environ)
        os.environ.pop("HERMES_PROFILE", None)
        os.environ["HERMES_HOME"] = str(self.hermes)
        self.home = mock.patch("pathlib.Path.home", return_value=self.root)
        self.home.start()

    def tearDown(self):
        self.home.stop()
        os.environ.clear()
        os.environ.update(self.backup)
        self.tmp.cleanup()

    def named(self, name: str) -> Path:
        path = self.hermes / "profiles" / name
        path.mkdir(parents=True, exist_ok=True)
        os.environ["HERMES_HOME"] = str(path)
        return path

    def test_the_default_profile_keeps_the_original_job(self):
        self.assertEqual(boot.profile_name(), "default")
        self.assertEqual(boot.label(), DEFAULT)
        self.assertEqual(boot.plist_path(),
                         self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.plist")
        self.assertEqual(boot.payload()["Label"], DEFAULT)

    def test_a_profile_home_names_its_own_job(self):
        home = self.named("reviewer")
        self.assertEqual(boot.profile_name(), "reviewer")
        self.assertEqual(boot.label(), f"{DEFAULT}.reviewer")
        self.assertEqual(boot.plist_path(),
                         self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.reviewer.plist")
        body = boot.payload()
        self.assertEqual(body["Label"], f"{DEFAULT}.reviewer")
        self.assertEqual(body["EnvironmentVariables"]["HERMES_HOME"], str(home))
        self.assertEqual(body["WorkingDirectory"], str(home))
        self.assertEqual(body["StandardOutPath"], str(home / "logs" / "talvan-seat.out.log"))

    def test_hermes_profile_names_the_job_when_the_home_is_the_root(self):
        os.environ["HERMES_PROFILE"] = "writer"
        self.assertEqual(boot.profile_name(), "writer")
        self.assertEqual(boot.label(), f"{DEFAULT}.writer")
        self.assertEqual(boot.payload()["EnvironmentVariables"]["HERMES_PROFILE"], "writer")

    def test_a_profile_name_cannot_escape_the_launch_agents_folder(self):
        os.environ["HERMES_PROFILE"] = "../reviewer"
        self.assertEqual(boot.profile_name(), "default")
        self.assertEqual(boot.plist_path(),
                         self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.plist")


class JobsStayApart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.hermes = self.root / ".hermes"
        self.backup = dict(os.environ)
        os.environ.pop("HERMES_PROFILE", None)
        os.environ["HERMES_HOME"] = str(self.hermes)
        self.home = mock.patch("pathlib.Path.home", return_value=self.root)
        self.home.start()
        self.calls: list[tuple[str, ...]] = []

        def fake_launchctl(*args, timeout=20):
            self.calls.append(args)
            if args[0] == "print":
                return _ok("state = running\npid = 4242\n")
            return _ok()

        self.launchctl = mock.patch.object(boot, "_launchctl", side_effect=fake_launchctl)
        self.launchctl.start()
        self.wait = mock.patch.object(
            boot, "wait_running",
            return_value={"loaded": True, "pid": 4242, "state": "running"})
        self.wait.start()
        self.platform = _darwin()
        self.platform.start()

    def tearDown(self):
        self.platform.stop()
        self.wait.stop()
        self.launchctl.stop()
        self.home.stop()
        os.environ.clear()
        os.environ.update(self.backup)
        self.tmp.cleanup()

    def use(self, name: str) -> Path:
        path = self.hermes / "profiles" / name
        path.mkdir(parents=True, exist_ok=True)
        os.environ["HERMES_HOME"] = str(path)
        return path

    def test_two_profiles_install_without_touching_each_other(self):
        self.use("reviewer")
        boot.install(quiet=True)
        reviewer_plist = self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.reviewer.plist"
        self.assertTrue(reviewer_plist.exists())
        before = reviewer_plist.read_bytes()
        self.calls.clear()

        self.use("writer")
        boot.install(quiet=True)
        writer_plist = self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.writer.plist"
        self.assertTrue(writer_plist.exists())
        self.assertEqual(reviewer_plist.read_bytes(), before)
        self.assertEqual(plistlib.loads(reviewer_plist.read_bytes())["Label"],
                         f"{DEFAULT}.reviewer")
        self.assertEqual(plistlib.loads(writer_plist.read_bytes())["Label"],
                         f"{DEFAULT}.writer")

        services = [c for c in self.calls if c[0] in ("bootout", "bootstrap")]
        self.assertIn(("bootout", f"gui/{UID}/{DEFAULT}.writer"), services)
        self.assertIn(("bootstrap", f"gui/{UID}", str(writer_plist)), services)
        for call in services:
            self.assertNotIn(f"{DEFAULT}.reviewer", " ".join(call))

    def legacy_plist(self, hermes_home: Path, profile: str = "") -> Path:
        env = {"HERMES_HOME": str(hermes_home), "PATH": "/usr/bin:/bin"}
        if profile:
            env["HERMES_PROFILE"] = profile
        path = self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.plist"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(plistlib.dumps({"Label": DEFAULT, "EnvironmentVariables": env}))
        return path

    def test_installing_a_named_profile_moves_its_old_shared_job(self):
        profile = self.use("reviewer")
        legacy = self.legacy_plist(profile)
        boot.install(quiet=True)
        self.assertFalse(legacy.exists())
        self.assertIn(("bootout", f"gui/{UID}/{DEFAULT}"), self.calls)
        self.assertIn(("unload", "-w", str(legacy)), self.calls)
        self.assertTrue(
            (self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.reviewer.plist").exists())

    def test_installing_a_named_profile_never_touches_the_default_profiles_job(self):
        legacy = self.legacy_plist(self.hermes)
        before = legacy.read_bytes()
        self.use("reviewer")
        boot.install(quiet=True)
        self.assertTrue(legacy.exists())
        self.assertEqual(legacy.read_bytes(), before)
        self.assertNotIn(("bootout", f"gui/{UID}/{DEFAULT}"), self.calls)

    def test_status_reads_this_profiles_job(self):
        self.use("reviewer")
        state = boot.status()
        self.assertEqual(state["label"], f"{DEFAULT}.reviewer")
        self.assertEqual(state["plist"],
                         str(self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.reviewer.plist"))
        self.assertTrue(state["loaded"])
        self.assertEqual(state["pid"], 4242)
        self.assertIn(("print", f"gui/{UID}/{DEFAULT}.reviewer"), self.calls)

    def test_uninstall_removes_only_this_profiles_job(self):
        self.use("reviewer")
        boot.install(quiet=True)
        self.use("writer")
        boot.install(quiet=True)
        self.calls.clear()

        self.assertTrue(boot.uninstall())
        reviewer_plist = self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.reviewer.plist"
        writer_plist = self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.writer.plist"
        self.assertTrue(reviewer_plist.exists())
        self.assertFalse(writer_plist.exists())
        self.assertIn(("bootout", f"gui/{UID}/{DEFAULT}.writer"), self.calls)
        self.assertIn(("unload", "-w", str(writer_plist)), self.calls)


class DoctorNamesTheJob(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.hermes = self.root / ".hermes"
        self.profile = self.hermes / "profiles" / "reviewer"
        self.profile.mkdir(parents=True)
        self.backup = dict(os.environ)
        os.environ.pop("HERMES_PROFILE", None)
        os.environ["HERMES_HOME"] = str(self.profile)
        self.patches = [
            mock.patch("pathlib.Path.home", return_value=self.root),
            mock.patch.object(boot, "sys", SimpleNamespace(platform="darwin")),
            mock.patch.object(boot, "_launchctl",
                              return_value=_ok("state = running\npid = 4242\n")),
            mock.patch.object(boot, "program_argv", return_value=["hermes", "talvan", "run"]),
            mock.patch.object(secrets, "read_token",
                              side_effect=secrets.TokenError("no token here")),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        os.environ.clear()
        os.environ.update(self.backup)
        self.tmp.cleanup()

    def test_doctor_reports_the_active_profiles_job(self):
        report = cli.diagnose()
        self.assertEqual(report["boot"]["label"], f"{DEFAULT}.reviewer")
        self.assertEqual(report["boot"]["plist"],
                         str(self.root / "Library" / "LaunchAgents" / f"{DEFAULT}.reviewer.plist"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli._doctor()
        self.assertIn(f"job {DEFAULT}.reviewer", out.getvalue())


if __name__ == "__main__":
    unittest.main()
