"""The screens a person reads: the status panel answers three questions, warnings say how to fix."""

from talvan_linked import cli, guide
from talvan_linked.config import Settings


def settings(**overrides) -> Settings:
    base = {"personal_agent": True, "owner_id": "usr_owner", "release_mode": "draft"}
    base.update(overrides)
    return Settings(**base)


def test_idle_panel_answers_is_it_running_who_can_ask_what_needs_me():
    text = "\n".join(guide.status_lines(
        version="0.6.0", status={"state": "idle", "pid": 7, "concurrency": 4},
        alive=True, settings=settings(), pending=2, drafts=1))
    assert "Running — idle" in text
    assert "only you (usr_owner)" in text
    assert "approved by you in Talvan" in text
    assert "1 held reply, 2 asks waiting" in text
    assert "hermes talvan drafts" in text, "the panel names the next command"
    assert "personal_agent" not in text, "no settings names in a human screen"


def test_a_dead_thread_reads_as_degraded_with_its_id_not_as_idle():
    """ENG-128: a seat that lost a thread is degraded, and the line names the thread."""
    text = "\n".join(guide.status_lines(
        version="0.7.5",
        status={"state": "degraded", "pid": 7, "dead": [
            {"id": "thread-9f2c", "run": "agr_1", "at": "2026-12-16T01:00:00+00:00",
             "reason": "stalled", "minutes": 10}]},
        alive=True, settings=settings()))
    assert "degraded: 1 stalled thread (thread-9f2c)" in text
    assert "Running — idle" not in text, "a seat with a dead thread must not read quiet"


def test_two_dead_threads_are_counted_and_an_unnamed_one_falls_back_to_its_run():
    text = "\n".join(guide.status_lines(
        version="0.7.5",
        status={"state": "degraded", "pid": 7, "dead": [
            {"id": "thread-a", "run": "agr_1", "reason": "stalled"},
            {"id": "", "run": "agr_2", "reason": "stalled"}]},
        alive=True, settings=settings()))
    assert "degraded: 2 stalled threads (thread-a, run agr_2)" in text


def test_a_stopped_seat_still_names_the_threads_it_lost():
    text = "\n".join(guide.status_lines(
        version="0.7.5",
        status={"state": "stopped", "pid": 7,
                "dead": [{"id": "thread-b", "run": "agr_3", "reason": "stalled"}]},
        alive=False, settings=settings()))
    assert "Stopped" in text
    assert "thread-b" in text


def test_a_stopped_seat_points_at_start():
    text = "\n".join(guide.status_lines(
        version="0.6.0", status={"state": "working", "pid": 7},
        alive=False, settings=settings()))
    assert "Stopped" in text
    assert "hermes talvan start" in text


def test_setup_is_the_first_next_step_when_unconfigured():
    text = "\n".join(guide.status_lines(
        version="0.6.0", status={}, alive=False, settings=settings()))
    assert "Not set up yet" in text
    assert "hermes talvan setup" in text


def test_no_owner_reads_as_nobody():
    said = guide.who_can_ask(settings(owner_id="", owner_names=""))
    assert "nobody" in said
    assert "setup" in said


def test_the_owner_rule_off_is_stated_plainly():
    said = guide.other_people(settings(personal_agent=False))
    assert "can ask it directly" in said
    assert "setup" in said


def test_refuse_mode_reads_as_refused():
    said = guide.other_people(settings(release_mode="refuse"))
    assert said.startswith("are refused")


def test_every_gate_warning_carries_a_fix():
    for current in (Settings(), Settings(personal_agent=True),
                    Settings(personal_agent=True, owner_names="Alex", owner_id="")):
        warnings = cli.gate_warnings(current)
        assert warnings, current
        assert all("Fix:" in warning for warning in warnings), warnings


def test_a_running_seat_on_older_code_is_named():
    text = "\n".join(guide.status_lines(
        version="0.6.1", status={"state": "idle", "pid": 7, "version": "0.5.0"},
        alive=True, settings=settings()))
    assert "running 0.5.0, installed 0.6.1" in text
    assert "restart when idle" in text
