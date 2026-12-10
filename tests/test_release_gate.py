"""The gate between a turn's answer and the step Talvan posts to the asker (ENG-51)."""
import json
import os
import unittest

try:
    import pytest
except ImportError:  # a runner without pytest (unittest discover) skips this module
    pytest = None

if pytest is None:
    raise unittest.SkipTest("test_release_gate needs pytest")

from talvan_linked import prompt as prompt_mod
from talvan_linked import release as release_mod
from talvan_linked import supervisor as sup
from talvan_linked.config import Settings


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setattr(sup, "data_dir", lambda: tmp_path / "data")
    (tmp_path / "data").mkdir()
    return tmp_path


def seat(**kw):
    s = Settings(api_base="http://127.0.0.1:1", personal_agent=True, owner_id="usr_owner")
    for k, v in kw.items():
        setattr(s, k, v)
    return sup.Seat(s).__class__.__new__(sup.Seat) if False else s


def make_seat(settings):
    obj = sup.Seat.__new__(sup.Seat)
    obj.settings = settings
    obj.status = type("S", (), {"data": {}, "set": lambda *a, **k: None})()
    obj.heartbeat = None
    return obj


def ctx(asker_id="usr_connor", name="Connor", relation=None, scope=None):
    session = {"id": "ses_1", "title": "GR resubmission status", "product": "chat"}
    if relation:
        session["asker_relation"] = relation
    if scope is not None:
        session["scope"] = scope
    return {"session": session, "asker": {"id": asker_id, "name": name}}


def answer(text):
    return prompt_mod.Answer(text=text, calls=[{"id": "call_1", "name": "tracker_create_issue",
                                                "input": {}, "why": "w"}], )


def test_the_owner_passes_untouched(home):
    s = seat(personal_agent=False)
    seat_obj = make_seat(s)
    a = answer("hello <!-- drew_on: never:money -->")
    out = seat_obj.gate_release("agr_x", ctx(relation="owner"), {}, a, 1)
    assert out is a


def test_no_labels_means_held_and_the_asker_gets_one_sentence(home):
    seat_obj = make_seat(seat(release_mode="draft"))
    out = seat_obj.gate_release("agr_x", ctx(), {}, answer("The GR build is red."), 1)
    assert out.text == release_mod.DEFLECT_LINE
    assert out.calls == []
    drafts = list((home / "data" / "drafts").glob("*.md"))
    assert len(drafts) == 1
    body = drafts[0].read_text()
    head = json.loads(body.split("-->", 1)[0].split("draft", 1)[1].strip())
    assert "GR build is red" in body
    assert head["asker"]["name"] == "Connor"
    assert head["outcome"] == "hold"
    assert head["session_title"] == "GR resubmission status"


def test_an_inside_scope_reply_goes_out_without_the_declaration(home):
    seat_obj = make_seat(seat())
    c = ctx(relation="member", scope=["project:alpha"])
    out = seat_obj.gate_release("agr_x", c, c["session"],
                                answer("The build is green.\n\n<!-- drew_on: project:alpha -->"), 1)
    assert out.text.strip() == "The build is green."
    assert "drew_on" not in out.text
    assert out.calls and out.calls[0]["name"] == "tracker_create_issue"


def test_a_never_class_deflects_even_with_scope(home):
    seat_obj = make_seat(seat())
    c = ctx(relation="member", scope=["project:talvan"])
    out = seat_obj.gate_release("agr_x", c, c["session"],
                                answer("His medication changed.\n<!-- drew_on: project:talvan, never:health -->"), 1)
    assert out.text == release_mod.DEFLECT_LINE
    assert out.calls == []


def test_partly_inside_is_summarised_not_held(home):
    seat_obj = make_seat(seat())
    c = ctx(relation="member", scope=["project:alpha"])
    out = seat_obj.gate_release("agr_x", c, c["session"],
                                answer("Games Room is green.\n<!-- drew_on: project:alpha, project:beta -->"), 1)
    assert "Games Room is green" in out.text
    assert (home / "data" / "drafts").is_dir() is False or not list((home / "data" / "drafts").glob("*"))


def test_a_grant_releases_without_a_press(home):
    settings = seat()
    settings.grants_path = str(home / "data" / "grants.json")
    (home / "data" / "grants.json").write_text(json.dumps({"grants": [
        {"person_id": "usr_connor", "kinds": [], "labels": ["project:talvan"]}]}))
    seat_obj = make_seat(settings)
    out = seat_obj.gate_release(
        "agr_x", ctx(), {}, answer("It ships Friday.\n<!-- drew_on: project:talvan -->"), 1)
    assert out.text.strip() == "It ships Friday."


def test_an_expired_grant_does_not_release(home):
    settings = seat()
    settings.grants_path = str(home / "data" / "grants.json")
    (home / "data" / "grants.json").write_text(json.dumps({"grants": [
        {"person_id": "usr_connor", "labels": ["project:talvan"], "until": "2020-01-01"}]}))
    seat_obj = make_seat(settings)
    out = seat_obj.gate_release(
        "agr_x", ctx(), {}, answer("It ships Friday.\n<!-- drew_on: project:talvan -->"), 1)
    assert out.text == release_mod.DEFLECT_LINE


def test_a_broken_grants_file_is_no_grants(home):
    settings = seat()
    settings.grants_path = str(home / "data" / "grants.json")
    (home / "data" / "grants.json").write_text("{not json")
    seat_obj = make_seat(settings)
    assert seat_obj.grants() == {}


def test_the_declaration_parser():
    labels, text = release_mod.parse_drew_on("Body.\n<!-- drew_on: project:a, project:b -->")
    assert labels == ["project:a", "project:b"]
    assert text == "Body."
    assert release_mod.parse_drew_on("No declaration") == ([], "No declaration")
    assert release_mod.parse_drew_on("x <!-- drew_on: none -->")[0] == []
