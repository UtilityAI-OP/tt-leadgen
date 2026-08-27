"""
Who did what to a lead, and when.

TWO KINDS OF PROVENANCE, KEPT SEPARATE
--------------------------------------
This project already records what CODE wrote a record: `origin` and
`written_at` on every Odoo push identify the function and entry point
that created it (see odoo_client.push_lead). That answers "what produced
this row".

This module answers a different question: **which PERSON acted on this
lead**. They are deliberately not merged. Code provenance is about
auditing the system; contact attribution is about auditing people, and it
is what the referral fee rests on. A row needs both, and conflating them
would mean a maintenance script's identity and a salesperson's identity
occupying the same field.

    origin           = "crm_routing.push_to_crm/pipeline.process_listing"
    contact_history  = [{state: CONTACTED, user_id: ..., at: ...}, ...]

HISTORY IS APPENDED, NEVER OVERWRITTEN
--------------------------------------
`contact_status` is the current state, a convenience for filtering.
`contact_history` is the record, and it only grows. "Who messaged this
seller and when" has to be answerable months later, and a field that is
overwritten on each change cannot answer it — by the time the question is
asked, the answer has been replaced three times.

Every entry carries the user id AND the display name at the time. The id
is the durable key; the name is stored alongside because a user who is
later renamed or deactivated must not turn a year-old audit trail into a
row of unresolvable identifiers.

NO ANONYMOUS TRANSITIONS
------------------------
`record_transition` requires an actor. There is no default, no "system"
user, and no None path. A state change nobody can be held to is worse
than no state change: it looks like accountability without providing any.
The one caller that could not always supply an identity — the Telegram
button — is required to resolve one first and to refuse if it cannot.
See telegram_identity.py.

See tests/test_contact_status.py.
"""
from datetime import datetime
from typing import Dict, List, Optional

NEW = "NEW"
CONTACTED = "CONTACTED"
RESPONDED = "RESPONDED"
DEAD = "DEAD"

STATES = (NEW, CONTACTED, RESPONDED, DEAD)

# The permitted moves. Deliberately narrow.
#
# CONTACTED -> NEW ("un-approach") was added at the client's explicit
# request. IT REVERSES A PRIOR DESIGN DECISION, recorded here so the
# reversal is not mistaken for an oversight:
#
#   Until now NEW was unreachable from anywhere, so that a contacted
#   listing could never resurface for anyone. That was the state-machine
#   mechanism behind requirement (c), chosen precisely because a filter
#   elsewhere could be undone by a later filter.
#
# What the reversal does and does not cost:
#
#   * The AUDIT TRAIL is untouched. contact_history is append-only and
#     stays that way — un-approaching appends a CONTACTED->NEW entry
#     naming who reversed it and when. Nothing is erased, and
#     contacted_entry() still returns the FIRST contact, so "who
#     messaged this seller" survives any number of reversals.
#   * What IS lost is the guarantee that a seller contacted once can
#     never be re-alerted. is_actioned() reads the CURRENT state, so a
#     lead moved back to NEW becomes eligible for outreach again. That
#     is the point of the feature — an operator who marked the wrong row
#     needs it back — but it means the protection against contacting the
#     same farmer twice is now procedural, not structural.
#
# Only CONTACTED -> NEW is allowed. RESPONDED and DEAD stay terminal in
# that direction: a seller who has replied has demonstrably been
# contacted, and no misclick needs undoing there.
ALLOWED_TRANSITIONS: Dict[str, tuple] = {
    NEW: (CONTACTED, DEAD),
    CONTACTED: (RESPONDED, DEAD, NEW),
    RESPONDED: (DEAD,),
    DEAD: (),
}

# Any state other than NEW means someone has already acted on this lead.
# Used by every outreach path.
ACTIONED_STATES = frozenset({CONTACTED, RESPONDED, DEAD})

# How a transition was made. Recorded so "marked from the Telegram
# button" and "marked in the dashboard" stay distinguishable in an audit.
SOURCE_DASHBOARD = "dashboard"
SOURCE_TELEGRAM = "telegram"
SOURCE_API = "api"


class InvalidTransition(ValueError):
    """A state change was refused. The message names both states and says
    why, because the commonest cause is two people working the same lead
    and the second one needs to know that."""


def current_state(listing: Dict) -> str:
    """The lead's current state. Absent means NEW.

    A listing created before this feature existed has no
    `contact_status`, and NEW is the correct reading: nobody had recorded
    contacting it, because there was nowhere to record it.
    """
    state = (listing or {}).get("contact_status")
    return state if state in STATES else NEW


def history(listing: Dict) -> List[Dict]:
    return list((listing or {}).get("contact_history") or [])


def can_transition(from_state: str, to_state: str) -> bool:
    return to_state in ALLOWED_TRANSITIONS.get(from_state, ())


def is_actioned(listing: Dict) -> bool:
    """True once anyone has moved this lead off NEW.

    THE suppression predicate. Every outreach path consults this: the
    Telegram alert, the dashboard's working list, and the scan's
    per-listing routing. A single predicate rather than three
    independent conditions, because three conditions drift.
    """
    return current_state(listing) in ACTIONED_STATES


def is_contacted(listing: Dict) -> bool:
    """True if a human has been recorded as contacting this seller."""
    return current_state(listing) in (CONTACTED, RESPONDED)


def contacted_entry(listing: Dict) -> Optional[Dict]:
    """The history entry for the FIRST contact, or None.

    The first, not the latest: "who messaged this seller" means the
    person who made contact, and a later state change by someone else
    does not transfer that.
    """
    for entry in history(listing):
        if entry.get("to_state") == CONTACTED:
            return entry
    return None


def prior_contacts(listing: Dict) -> List[Dict]:
    """Every past CONTACTED entry, oldest first.

    THIS IS A COMPLIANCE CONTROL, NOT A CONVENIENCE.

    Un-approach (CONTACTED -> NEW, see ALLOWED_TRANSITIONS) removed the
    structural guarantee that a seller contacted once could never be
    re-alerted: is_actioned() reads the CURRENT state, so a lead moved
    back to NEW is eligible for outreach again. This system sends
    messages to farmers, which carries TCPA/DNC exposure — contacting
    the same person a second time is a real harm to a real person, not
    a duplicated row.

    History is append-only, so the evidence of a prior approach survives
    any number of reversals. This reads it back, and every path that
    would contact a seller again must consult it first.
    """
    return [e for e in history(listing) if e.get("to_state") == CONTACTED]


def was_previously_contacted(listing: Dict) -> bool:
    """True if this seller has been approached before, whatever the
    CURRENT state says. A lead un-approached back to NEW still returns
    True here — that is the entire point."""
    return bool(prior_contacts(listing))


def prior_contact_warning(listing: Dict) -> Optional[Dict]:
    """Who approached this seller before, and when. None if nobody has.

    Returned to the operator BEFORE a second approach is recorded, so
    the decision to contact someone twice is made deliberately by a
    named person rather than by a misclick.
    """
    entries = prior_contacts(listing)
    if not entries:
        return None
    first, last = entries[0], entries[-1]

    def _describe(entry):
        return {
            "by": entry.get("display_name") or entry.get("username") or "someone",
            "at": entry.get("at"),
            "via": entry.get("source"),
        }

    return {
        "times_contacted": len(entries),
        "first": _describe(first),
        "most_recent": _describe(last),
        "message": (
            f"This seller has already been approached "
            f"{len(entries)} time(s). First by "
            f"{_describe(first)['by']} at {first.get('at')}"
            + (f" (via {first.get('source')})" if first.get("source") else "")
            + ". Contacting the same person again may breach TCPA/DNC "
              "rules. Approach again only if you are sure this is a "
              "different conversation."
        ),
    }


def build_entry(from_state: str, to_state: str, user, source: str,
                note: Optional[str] = None) -> Dict:
    """One immutable history record.

    `user` must be a users.User. There is no code path that accepts a
    bare id or a name string, because either would let a caller invent an
    actor that does not correspond to an account.
    """
    if user is None:
        raise InvalidTransition(
            "A status change requires an actor. There is no anonymous "
            "transition: a state change nobody can be held to looks like "
            "accountability without providing any.")
    return {
        "from_state": from_state,
        "to_state": to_state,
        # The durable key.
        "user_id": user.id,
        # Denormalised on purpose: an account may later be renamed or
        # deactivated, and a year-old audit trail must not decay into
        # unresolvable identifiers.
        "username": user.username,
        "display_name": user.display_name,
        "at": datetime.now().isoformat(),
        "source": source,
        "note": note,
    }


def apply_transition(listing: Dict, to_state: str, user, source: str,
                     note: Optional[str] = None) -> Dict:
    """Return the fields to persist for this transition.

    Pure: computes and validates, writes nothing. `store.record_contact_
    transition` does the writing, under the store's lock, so the
    read-validate-write cycle cannot interleave with another actor's.
    """
    if to_state not in STATES:
        raise InvalidTransition(
            f"{to_state!r} is not a state. Valid: {', '.join(STATES)}.")

    from_state = current_state(listing)

    if from_state == to_state:
        raise InvalidTransition(
            f"This lead is already {to_state}."
            + _who_and_when(listing, to_state))

    if not can_transition(from_state, to_state):
        allowed = ALLOWED_TRANSITIONS.get(from_state, ())
        raise InvalidTransition(
            f"Cannot move a lead from {from_state} to {to_state}. "
            + (f"From {from_state} the only moves are "
               f"{', '.join(allowed)}." if allowed
               else f"{from_state} is final.")
            + _who_and_when(listing, from_state))

    entry = build_entry(from_state, to_state, user, source, note)
    return {
        "contact_status": to_state,
        "contact_history": history(listing) + [entry],
        "entry": entry,
    }


def _who_and_when(listing: Dict, state: str) -> str:
    """Attribution for an error message.

    When two people work the same lead, the second one's action is
    refused — and the useful thing to tell them is who got there first,
    not that the transition was invalid.
    """
    for entry in reversed(history(listing)):
        if entry.get("to_state") == state:
            who = entry.get("display_name") or entry.get("username") or "someone"
            when = entry.get("at", "")
            via = entry.get("source")
            return (f" Marked by {who} at {when}"
                    + (f" (via {via})" if via else "") + ".")
    return ""


def summarise(listing: Dict) -> Dict:
    """Everything the UI needs to render a lead's attribution."""
    state = current_state(listing)
    first_contact = contacted_entry(listing)
    entries = history(listing)
    return {
        "state": state,
        "actioned": state in ACTIONED_STATES,
        "contacted_by": (first_contact or {}).get("display_name"),
        "contacted_at": (first_contact or {}).get("at"),
        "contacted_via": (first_contact or {}).get("source"),
        "last_change": entries[-1] if entries else None,
        "history": entries,
        "available_transitions": list(ALLOWED_TRANSITIONS.get(state, ())),
    }
