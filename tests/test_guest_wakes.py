"""Who may wake a personal seat at all, and with what tools (ENG-51)."""
from talvan_linked import supervisor as sup
from talvan_linked.config import Settings


def settings(**kw):
    s = Settings(personal_agent=True, owner_id="usr_owner")
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def ctx(asker_id="usr_connor", name="Connor"):
    return {"asker": {"id": asker_id, "name": name},
            "session": {"id": "ses_1", "asker_relation": "member"}}


def test_refuse_mode_never_lets_a_guest_run():
    s = settings(release_mode="refuse", draft_for="*")
    assert sup.guest_draft_allowed(s, ctx()) is False


def test_draft_mode_with_no_names_lets_nobody_run():
    assert sup.guest_draft_allowed(settings(release_mode="draft", draft_for=""), ctx()) is False


def test_draft_mode_admits_only_the_named_people():
    s = settings(release_mode="draft", draft_for="usr_connor, Darcy")
    assert sup.guest_draft_allowed(s, ctx()) is True
    assert sup.guest_draft_allowed(s, ctx(asker_id="usr_evil", name="Mallory")) is False
    assert sup.guest_draft_allowed(s, {"asker": {"id": "x", "name": "darcy"}}) is True


def test_star_admits_everyone_but_is_the_owners_choice():
    assert sup.guest_draft_allowed(settings(release_mode="draft", draft_for="*"), ctx()) is True


def test_a_guest_turn_gets_the_guest_toolsets_and_the_owner_does_not():
    obj = sup.Seat.__new__(sup.Seat)
    obj.settings = settings(guest_toolsets="web,memory")
    guest = obj._turn_settings(ctx())
    owner = obj._turn_settings({"asker": {"id": "usr_owner", "name": "Alex"}, "session": {}})
    assert guest.toolsets == "web,memory"
    assert owner.toolsets == ""
    assert obj.settings.toolsets == ""
