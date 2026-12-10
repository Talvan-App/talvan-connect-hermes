"""The table ENG-51 asks for: release() decides send, summarise, hold or deflect."""
from talvan_linked.release import (NEVER_RELEASE, deflect_line, deflect_text, grant_covers,
                                   is_owner, release)


def test_owner_gets_everything():
    out = release(["project:talvan", "never:money"], ["project:talvan"], relation="owner")
    assert out["outcome"] == "send"


def test_inside_scope_sends():
    out = release(["project:alpha"], ["project:alpha"], relation="member")
    assert out["outcome"] == "send"
    assert out["held"] == []


def test_partly_inside_scope_summarises_and_never_quotes_the_rest():
    out = release(["project:alpha", "project:beta"], ["project:alpha"],
                  relation="member")
    assert out["outcome"] == "summarise"
    assert out["releasable"] == ["project:alpha"]
    assert out["held"] == ["project:beta"]


def test_outside_scope_holds_for_the_owner():
    out = release(["project:beta"], ["project:alpha"], relation="member")
    assert out["outcome"] == "hold"


def test_no_labels_at_all_holds_because_nothing_is_proven():
    for drew in ([], None):
        assert release(drew, ["project:alpha"], relation="member")["outcome"] == "hold"


def test_a_never_class_deflects_even_inside_scope():
    for label in NEVER_RELEASE:
        out = release(["project:alpha", label], ["project:alpha"], relation="member")
        assert out["outcome"] == "deflect", label


def test_a_grant_cannot_widen_a_never_class():
    out = release(["never:health"], ["project:talvan"],
                  grants=[{"kinds": ["status"], "labels": ["never:health"]}],
                  kind="status", relation="member")
    assert out["outcome"] == "deflect"


def test_the_deflect_line_is_the_same_whether_or_not_something_exists():
    assert deflect_text("deflect") == deflect_text("deflect")
    assert deflect_text("send") is None
    assert deflect_text("deflect") == "I can pass that to the owner. They'll come back to you."


def test_the_deflect_line_names_the_owner_only_when_configured():
    assert deflect_text("deflect", deflect_line("Alex")) == (
        "I can pass that to Alex. They'll come back to you.")


def test_an_org_ceiling_narrows_and_never_widens():
    # scope says games-room, the org cap says talvan only: the intersection is empty
    out = release(["project:alpha"], ["project:alpha"], ceiling=["project:talvan"],
                  relation="member")
    assert out["outcome"] == "hold"
    # and an empty cap does not block what scope already allows
    assert release(["project:alpha"], ["project:alpha"], ceiling=[],
                   relation="member")["outcome"] == "send"


def test_a_standing_grant_covers_its_kind_only():
    grant = {"kinds": ["status"], "labels": ["project:beta"]}
    assert grant_covers(grant, "status")
    assert not grant_covers(grant, "financials")
    inside = release(["project:beta"], ["project:alpha"], grants=[grant],
                     kind="status", relation="member")
    assert inside["outcome"] == "send"
    other = release(["project:beta"], ["project:alpha"], grants=[grant],
                    kind="financials", relation="member")
    assert other["outcome"] == "hold"


def test_who_is_asking():
    assert is_owner({"id": "usr_1", "name": "Someone"}, owner_id="usr_1")
    assert is_owner({"id": "usr_2", "name": "Alex Maxwell"}, owner_names="Alex Maxwell")
    assert not is_owner({"id": "usr_2", "name": "Connor"}, owner_id="usr_1",
                        owner_names="Alex Maxwell")
    assert not is_owner({}, owner_id="usr_1", owner_names="")
