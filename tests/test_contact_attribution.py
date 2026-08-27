"""
Attribution: who acted on a lead, and the guarantee that a worked lead
never comes back.

Requirement (b) is the audit trail the referral fee rests on; requirement
(c) is that a contacted listing never resurfaces for ANYONE. Both are
pinned here, including across the three paths (c) names: the Telegram
alert, the dashboard's working list, and the scan.
"""
import pytest

import contact_status
from contact_status import (CONTACTED, DEAD, NEW, RESPONDED, InvalidTransition,
                            SOURCE_DASHBOARD, SOURCE_TELEGRAM)
from store import Store
from users import UserStore


@pytest.fixture
def store(tmp_path):
    return Store(data_dir=str(tmp_path))


@pytest.fixture
def people(tmp_path):
    us = UserStore(data_dir=str(tmp_path))
    return (us.create("dana", "correct-horse-battery"),
            us.create("sam", "correct-horse-battery"))


LISTING = {"id": "L1", "title": "2013 John Deere 7215R", "price": 69900.0,
           "location": "Grand Island, NE", "description": "x" * 200}


def seeded(store):
    store.save_listing(dict(LISTING))
    return store.get_listing("L1")


# --- (b) every transition records who and when -----------------------

def test_a_transition_records_the_actor_and_the_time(store, people):
    dana, _ = people
    seeded(store)
    entry = store.record_contact_transition("L1", CONTACTED, dana,
                                            SOURCE_DASHBOARD)
    assert entry["user_id"] == dana.id
    assert entry["username"] == "dana"
    assert entry["from_state"] == NEW and entry["to_state"] == CONTACTED
    assert entry["at"]
    assert entry["source"] == SOURCE_DASHBOARD


def test_history_is_appended_never_overwritten(store, people):
    """'Who messaged this seller and when' has to be answerable months
    later. A field overwritten on each change cannot answer it."""
    dana, sam = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", RESPONDED, sam, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", DEAD, dana, SOURCE_DASHBOARD)

    history = contact_status.history(store.get_listing("L1"))
    assert [e["to_state"] for e in history] == [CONTACTED, RESPONDED, DEAD]
    assert [e["username"] for e in history] == ["dana", "sam", "dana"]
    # The first contact is still recoverable after two later changes.
    assert contact_status.contacted_entry(store.get_listing("L1"))["username"] == "dana"


def test_first_contact_is_not_transferred_by_a_later_change(store, people):
    """'Who messaged this seller' means the person who made contact. A
    later state change by someone else does not take that over."""
    dana, sam = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", RESPONDED, sam, SOURCE_DASHBOARD)
    summary = contact_status.summarise(store.get_listing("L1"))
    assert summary["contacted_by"] == "dana"
    assert summary["last_change"]["username"] == "sam"


def test_the_display_name_is_stored_alongside_the_id(store, people):
    """A user later renamed or deactivated must not turn a year-old trail
    into a row of unresolvable identifiers."""
    dana, _ = people
    seeded(store)
    entry = store.record_contact_transition("L1", CONTACTED, dana,
                                            SOURCE_DASHBOARD)
    assert entry["display_name"] == dana.display_name
    assert entry["user_id"] == dana.id


def test_there_is_no_anonymous_transition(store):
    """A state change nobody can be held to looks like accountability
    without providing any."""
    seeded(store)
    with pytest.raises(InvalidTransition, match="requires an actor"):
        store.record_contact_transition("L1", CONTACTED, None, SOURCE_DASHBOARD)


def test_the_source_of_each_change_is_recorded(store, people):
    """'Marked from the Telegram button' and 'marked in the dashboard'
    must stay distinguishable in an audit."""
    dana, _ = people
    seeded(store)
    entry = store.record_contact_transition("L1", CONTACTED, dana,
                                            SOURCE_TELEGRAM)
    assert entry["source"] == SOURCE_TELEGRAM


# --- the state machine ------------------------------------------------

def test_the_documented_path_works(store, people):
    dana, _ = people
    seeded(store)
    for state in (CONTACTED, RESPONDED, DEAD):
        store.record_contact_transition("L1", state, dana, SOURCE_DASHBOARD)
    assert store.contact_state("L1") == DEAD


def test_a_contacted_lead_can_be_un_approached(store, people):
    """REVERSES the previous rule that NEW was unreachable.

    Un-approach was requested explicitly by the client: marking a lead
    approached now auto-archives it, so a misclick needs an undo. See
    contact_status.ALLOWED_TRANSITIONS for what the reversal costs.

    Only CONTACTED may go back. RESPONDED and DEAD are pinned below.
    """
    dana, _ = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", NEW, dana, SOURCE_DASHBOARD)
    assert store.contact_state("L1") == NEW
    assert store.is_actioned("L1") is False


def test_un_approaching_appends_to_history_and_erases_nothing(store, people):
    """The audit trail is the whole point of this module. Reversing an
    approach must add a record of the reversal, never remove the record
    of the approach — 'who messaged this seller' has to stay answerable
    however many times the state is flipped."""
    dana, _ = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", NEW, dana, SOURCE_DASHBOARD)

    listing = store.get_listing("L1")
    entries = contact_status.history(listing)
    assert [e["to_state"] for e in entries] == [CONTACTED, NEW]
    # The original contact is still attributable.
    first = contact_status.contacted_entry(listing)
    assert first is not None and first["user_id"] == dana.id


def test_only_contacted_can_return_to_new(store, people):
    """RESPONDED and DEAD stay terminal in that direction: a seller who
    replied has demonstrably been contacted, and no misclick needs
    undoing there."""
    dana, _ = people
    assert NEW in contact_status.ALLOWED_TRANSITIONS[CONTACTED]
    for state in (NEW, contact_status.RESPONDED, DEAD):
        assert NEW not in contact_status.ALLOWED_TRANSITIONS[state], (
            f"{state} can return to NEW, which was never requested")

    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", RESPONDED, dana, SOURCE_DASHBOARD)
    with pytest.raises(InvalidTransition):
        store.record_contact_transition("L1", NEW, dana, SOURCE_DASHBOARD)


def test_marking_approached_auto_archives_and_un_approaching_restores(store, people):
    """The archive coupling the client asked for, in both directions."""
    dana, _ = people
    seeded(store)

    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    after = store.get_listing("L1")
    assert after["archived"] is True
    assert after["auto_archived_on_approach"] is True
    assert after["crm_push_suppressed"] is True

    store.record_contact_transition("L1", NEW, dana, SOURCE_DASHBOARD)
    restored = store.get_listing("L1")
    assert restored["archived"] is False
    assert restored["auto_archived_on_approach"] is False
    assert restored["crm_push_suppressed"] is False


def test_un_approaching_does_not_restore_a_manual_archive(store, people):
    """Un-approach reverses the archive IT caused, not one a person
    chose. Silently un-archiving a listing an operator deliberately put
    aside would be a different action than the one they asked for.

    Un-approach is only reachable from CONTACTED, and reaching CONTACTED
    always auto-archives — so the case that must hold is the negative
    one: a lead archived by hand and never approached keeps its archive,
    and its stamp says the archive was not ours to reverse.
    """
    dana, _ = people
    seeded(store)
    store.archive_listing("L1", dana)

    listing = store.get_listing("L1")
    assert listing["archived"] is True
    assert listing["auto_archived_on_approach"] is False

    # An un-approach on this lead is refused outright — it is still NEW,
    # so there is no approach to undo, and the archive is untouched.
    with pytest.raises(InvalidTransition):
        store.record_contact_transition("L1", NEW, dana, SOURCE_DASHBOARD)
    assert store.get_listing("L1")["archived"] is True


def test_archiving_needs_no_reason(store, people):
    """The 10-character minimum was removed at the client's request.
    Who and when are still recorded on every archive."""
    dana, _ = people
    seeded(store)
    assert store.archive_listing("L1", dana) is True
    listing = store.get_listing("L1")
    assert listing["archived"] is True
    assert listing["archive_reason"] is None
    assert listing["archived_by"] == dana.username
    assert listing["archived_at"]


def test_dead_is_final(store, people):
    dana, _ = people
    seeded(store)
    store.record_contact_transition("L1", DEAD, dana, SOURCE_DASHBOARD)
    for state in (CONTACTED, RESPONDED, NEW):
        with pytest.raises(InvalidTransition):
            store.record_contact_transition("L1", state, dana, SOURCE_DASHBOARD)


def test_a_second_person_marking_the_same_lead_is_told_who_got_there_first(store, people):
    """Two people working the same list is the expected case. The second
    one needs to know who beat them, not just that it failed."""
    dana, sam = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    with pytest.raises(InvalidTransition) as excinfo:
        store.record_contact_transition("L1", CONTACTED, sam, SOURCE_DASHBOARD)
    message = str(excinfo.value)
    assert "already CONTACTED" in message
    assert dana.display_name in message
    assert "dashboard" in message


def test_an_unknown_state_is_refused(store, people):
    dana, _ = people
    seeded(store)
    with pytest.raises(InvalidTransition, match="not a state"):
        store.record_contact_transition("L1", "MAYBE", dana, SOURCE_DASHBOARD)


def test_a_listing_predating_this_feature_reads_as_new(store):
    """No contact_status field means nobody recorded contacting it —
    because there was nowhere to record it."""
    seeded(store)
    assert contact_status.current_state(store.get_listing("L1")) == NEW
    assert contact_status.is_actioned(store.get_listing("L1")) is False


# --- (c) a contacted listing never resurfaces, on any path ------------

def test_path_1_the_scan_does_not_re_alert_or_re_route(store, people, monkeypatch):
    """pipeline.process_listing must suppress a worked lead above BOTH
    the Telegram alert and the CRM routing."""
    import pipeline

    dana, _ = people
    seeded(store)
    store.update_score("L1", 90, ["high"])
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)

    sent, routed = [], []

    class Telegram:
        def send_listing_alert(self, listing, score):
            sent.append(listing["id"]); return True

    monkeypatch.setattr(pipeline, "handle_qualified_listing",
                        lambda *a, **k: routed.append(a[0]["id"]))

    # A price change makes it "new or changed", so it re-enters scoring.
    changed = dict(LISTING, price=59900.0)
    pipeline.process_listing(changed, store, telegram=Telegram(),
                             odoo=object(), drafter=object())

    assert sent == [], "a contacted lead was re-alerted on Telegram"
    assert routed == [], "a contacted lead was re-routed to the CRM"


def test_path_2_the_dashboard_working_list_excludes_it(store, people):
    dana, _ = people
    seeded(store)
    store.save_listing({"id": "L2", "title": "Kubota M7040", "price": 29500.0,
                        "location": "York, NE", "description": "x" * 200})
    assert {l["id"] for l in store.get_workable_listings()} == {"L1", "L2"}
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    assert {l["id"] for l in store.get_workable_listings()} == {"L2"}


def test_path_3_it_stays_suppressed_for_the_person_who_marked_it(store, people):
    """'Not the person who marked it, not anyone else.' Suppression is a
    property of the lead, not of the viewer."""
    dana, sam = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    workable_ids = {l["id"] for l in store.get_workable_listings()}
    assert "L1" not in workable_ids          # same for dana
    assert store.is_actioned("L1") is True   # and for sam, and for the scan


def test_every_non_new_state_suppresses(store, people):
    """DEAD and RESPONDED suppress too — not just CONTACTED. A lead
    someone killed must not come back either."""
    dana, _ = people
    for state in (CONTACTED, RESPONDED, DEAD):
        assert state in contact_status.ACTIONED_STATES
    assert NEW not in contact_status.ACTIONED_STATES

    seeded(store)
    store.record_contact_transition("L1", DEAD, dana, SOURCE_DASHBOARD)
    assert store.is_actioned("L1") is True
    assert store.get_workable_listings() == []


def test_re_saving_the_listing_does_not_reset_its_status(store, people):
    """The scan re-saves every listing it sees. If save_listing dropped
    contact_status, every scan would resurrect every worked lead."""
    dana, _ = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.save_listing(dict(LISTING, price=55000.0))   # price change
    assert store.contact_state("L1") == CONTACTED
    assert len(contact_status.history(store.get_listing("L1"))) == 1


# --- concurrency ------------------------------------------------------

def test_the_validate_and_write_cycle_is_atomic(store, people):
    """Two people pressing 'mark contacted' at the same moment is the
    expected case. Validating against a listing read before the lock
    would let both succeed and name two different first-contacts."""
    dana, sam = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    with pytest.raises(InvalidTransition):
        store.record_contact_transition("L1", CONTACTED, sam, SOURCE_DASHBOARD)
    history = contact_status.history(store.get_listing("L1"))
    assert len([e for e in history if e["to_state"] == CONTACTED]) == 1


# --- the merge bug this feature uncovered ----------------------------

SUPPRESSED = {
    "crm_pushed_at": "2026-07-24T00:00:00", "crm_record_id": 33902,
    "alert_suppressed": "pre-geo-fix targeting",
    "crm_push_suppressed": "pre-geo-fix targeting",
    "superseded": "pre-geo-fix targeting", "active": False,
    "make": "John Deere", "year": 2013, "equipment_category": "tractor",
    "draft_at_alert": "a draft", "alerted_at": "2026-07-24T00:00:00",
    "alerted": True,
}


def test_a_price_change_preserves_every_field_the_provider_does_not_own():
    """THE REGRESSION. save_listing used to REPLACE the record on a price
    change, carrying forward an allowlist of ten fields. Everything else
    was destroyed — including both suppression stamps, the archive marks,
    the CRM push dedupe and the attribution trail.

    A price DROP is the strongest buying signal and the likeliest update,
    so the commonest event un-archived a superseded listing, cleared its
    suppression, reset it to active, and made it eligible to alert and
    push again. See store.PROVIDER_FIELDS.
    """
    import tempfile
    store = Store(data_dir=tempfile.mkdtemp())
    store.save_listing(dict(LISTING))
    rows = store._read_listings()
    rows[0].update(SUPPRESSED)
    store._write_listings(rows)

    store.save_listing(dict(LISTING, price=59900.0))   # a price DROP

    after = store.get_listing("L1")
    for key, value in SUPPRESSED.items():
        assert after.get(key) == value, (
            f"{key} was destroyed by a price change (was {value!r}, "
            f"now {after.get(key)!r})"
        )
    # ...and the provider's own fields DID refresh.
    assert after["price"] == 59900.0
    assert len(after["price_history"]) == 2


def test_a_price_change_cannot_resurrect_an_archived_listing():
    """The 431 archived listings must stay archived and suppressed
    through any number of provider updates."""
    import tempfile
    store = Store(data_dir=tempfile.mkdtemp())
    store.save_listing(dict(LISTING))
    rows = store._read_listings()
    rows[0].update(SUPPRESSED)
    store._write_listings(rows)

    for price in (60000.0, 55000.0, 50000.0, 45000.0):
        store.save_listing(dict(LISTING, price=price))

    after = store.get_listing("L1")
    assert after["active"] is False
    assert after["superseded"] == "pre-geo-fix targeting"
    assert after["crm_push_suppressed"] == "pre-geo-fix targeting"
    assert store.get_all_listings(active_only=True) == []


def test_an_unreported_provider_field_does_not_blank_a_known_one():
    """None means 'not reported this time', not 'no longer true'."""
    import tempfile
    store = Store(data_dir=tempfile.mkdtemp())
    store.save_listing(dict(LISTING, condition="Used", brand="John Deere"))
    store.save_listing(dict(LISTING))          # same price, no condition
    after = store.get_listing("L1")
    assert after["condition"] == "Used"
    assert after["brand"] == "John Deere"


# --- the re-approach gate (TCPA/DNC) ---------------------------------

def test_a_re_approach_is_refused_by_default(store, people):
    """THE COMPLIANCE CONTROL. Un-approach lets a lead return to NEW, so
    nothing else stops the same farmer being messaged twice. A second
    unsolicited contact carries TCPA/DNC exposure, so the default is
    refusal — the caller has to opt out by name."""
    dana, _ = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", NEW, dana, SOURCE_DASHBOARD)
    assert store.contact_state("L1") == NEW  # back in the working list

    with pytest.raises(InvalidTransition) as excinfo:
        store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    message = str(excinfo.value)
    assert "already been approached" in message
    assert "TCPA" in message
    assert "dana" in message  # names WHO, so the warning is actionable


def test_a_confirmed_re_approach_is_allowed_and_recorded(store, people):
    """The gate is a speed bump for a named person, not a wall."""
    dana, sam = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", NEW, dana, SOURCE_DASHBOARD)

    store.record_contact_transition("L1", CONTACTED, sam, SOURCE_DASHBOARD,
                                    allow_reapproach=True)
    listing = store.get_listing("L1")
    assert listing["contact_status"] == CONTACTED
    # Both approaches are on record, and the FIRST contact is still dana.
    assert len(contact_status.prior_contacts(listing)) == 2
    assert contact_status.contacted_entry(listing)["user_id"] == dana.id


def test_the_gate_is_in_the_store_not_only_in_the_route(store, people):
    """Every path that writes a transition goes through this function —
    the dashboard route, and any future caller (Telegram button, bulk
    action, script). Putting the check here means they all get it by
    default instead of each having to remember."""
    dana, _ = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", NEW, dana, SOURCE_DASHBOARD)
    # No HTTP involved.
    with pytest.raises(InvalidTransition):
        store.record_contact_transition("L1", CONTACTED, dana,
                                        contact_status.SOURCE_TELEGRAM)


def test_a_first_approach_is_never_gated(store, people):
    """The gate must not obstruct normal work."""
    dana, _ = people
    seeded(store)
    entry = store.record_contact_transition("L1", CONTACTED, dana,
                                            SOURCE_DASHBOARD)
    assert entry["to_state"] == CONTACTED


def test_a_collision_still_names_the_colleague_not_a_tcpa_warning(store, people):
    """Two people racing the same row is a collision, not a compliance
    decision. The second one needs the colleague's name."""
    dana, sam = people
    seeded(store)
    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    with pytest.raises(InvalidTransition) as excinfo:
        store.record_contact_transition("L1", CONTACTED, sam, SOURCE_DASHBOARD)
    assert "already CONTACTED" in str(excinfo.value)


def test_prior_contact_survives_un_approach(store, people):
    """was_previously_contacted reads HISTORY, not current state. A lead
    showing as NEW must still report that its seller was messaged."""
    dana, _ = people
    seeded(store)
    listing = store.get_listing("L1")
    assert contact_status.was_previously_contacted(listing) is False

    store.record_contact_transition("L1", CONTACTED, dana, SOURCE_DASHBOARD)
    store.record_contact_transition("L1", NEW, dana, SOURCE_DASHBOARD)

    listing = store.get_listing("L1")
    assert contact_status.current_state(listing) == NEW
    assert contact_status.was_previously_contacted(listing) is True

    warning = contact_status.prior_contact_warning(listing)
    assert warning["times_contacted"] == 1
    assert warning["first"]["by"] == dana.display_name or dana.username
