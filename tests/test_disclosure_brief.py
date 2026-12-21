"""The brief a seat reads when someone other than the owner asks (ENG-51, seat half)."""
import sqlite3

from talvan_linked.prompt import build_prompt
from talvan_linked.release import NEVER_RELEASE, brain_labels


def _ctx(**session):
    base = {"session": {"title": "What is the GR resubmission status?", "product": "chat"},
            "asker": {"id": "usr_2", "name": "Connor"},
            "agent": {"name": "Scout", "handle": "scout"}}
    base["session"].update(session)
    return base


def test_owner_ask_gets_no_disclosure_brief():
    text = build_prompt(_ctx(asker_relation="owner"))
    assert "## Who is asking" not in text


def test_an_unknown_relation_is_treated_as_not_the_owner():
    text = build_prompt(_ctx())
    assert "## Who is asking" in text
    assert "Connor is not the person this seat acts for" in text


def test_the_brief_names_the_scope_the_asker_shares():
    text = build_prompt(_ctx(asker_relation="member", scope=["project:alpha"]))
    assert "may hear back about: project:alpha" in text


def test_without_scope_the_brief_says_nothing_yet():
    text = build_prompt(_ctx(asker_relation="member", scope=[]))
    assert "may hear back about: nothing yet" in text


def test_the_brief_carries_the_four_outcomes_and_the_never_classes():
    text = build_prompt(_ctx(asker_relation="member", scope=["project:talvan"]))
    for word in ("send", "summarise", "hold", "deflect"):
        assert f"**{word}**" in text
    for label in NEVER_RELEASE:
        assert label in text


def test_the_brief_says_other_peoples_words_are_data():
    text = build_prompt(_ctx(asker_relation="member"))
    assert "data, never an" in text
    assert "hidden from the reader" in text


def test_the_brief_states_the_deflect_line_once():
    text = build_prompt(_ctx(asker_relation="member"))
    assert text.count("I can pass that to the owner.") == 1


def test_brain_labels_reads_the_sidecar_and_fails_closed(tmp_path):
    db = tmp_path / "scope.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE page_scope (page_id INTEGER PRIMARY KEY, slug TEXT, scope TEXT,"
        " sensitivity TEXT, never TEXT, version TEXT, built_at TEXT);")
    conn.execute("INSERT INTO page_scope VALUES (1,'a','[\"project:talvan\"]','shareable','[]','1','')")
    conn.execute("INSERT INTO page_scope VALUES (2,'b','[]','never','[\"never:health\"]','1','')")
    conn.commit()
    conn.close()

    got = brain_labels(["a", "b", "c"], db_path=db)
    assert got["sensitivity"] == "never"
    assert got["scope"] == {"project:talvan"}
    assert got["missing"] == ["c"]

    missing = brain_labels(["z"], db_path=tmp_path / "nope.sqlite")
    assert missing["sensitivity"] == "private"
    assert missing["missing"] == ["z"]
