"""
Shared handling for a listing that clears the score threshold.

Why this module exists: the Odoo push used to live only in main.py's
run_scan. pipeline.run_fetch_and_score — the path behind BOTH the
dashboard's background refresh and its "Run now" button — sent Telegram
alerts and never pushed anything to the CRM. So whether a qualified
listing reached the client's Odoo depended entirely on which entry point
triggered the scan, and the way the client actually uses the system (the
dashboard) reached the CRM never.

Both entry points now call handle_qualified_listing(), so a listing over
threshold is drafted, alert-stamped and pushed identically regardless of
scan origin.
"""
from typing import Callable, Dict, List, Optional

from scoring import has_recent_price_drop
from store import Store


def _draft(drafter, listing: Dict, score: int, reasons: List[str]):
    """Call a drafter and return (text, source).

    Accepts both shapes so a test double that only implements
    `generate_draft` keeps working: the real Drafter returns a
    DraftResult carrying `source`, and anything else is reported with
    source None rather than being guessed at.

    A drafter that raises must not kill a scan — the real one never does,
    but a stub or a future provider might, and losing the lead because
    the message could not be written is the wrong trade.
    """
    try:
        if hasattr(drafter, "draft"):
            result = drafter.draft(listing, score, reasons)
            return result.text, result.source
        return drafter.generate_draft(listing, score, reasons), None
    except Exception as exc:
        print(f"   ⚠️ Drafting failed for listing {listing.get('id')}: {exc}. "
              "Continuing without a draft.")
        return None, "failed"


def push_to_crm(listing: Dict, score: int, draft: str, store: Store, odoo,
                entry_point: str = "unspecified") -> str:
    """Push one qualified listing to Odoo, honouring both suppression stamps.

    Deliberately NOT gated on the alert flag: alerted_at and crm_pushed_at
    track two different things, so a push that failed on an earlier scan
    retries here without re-alerting a seller we have already contacted.

    Legacy imported records carry crm_push_suppressed and must never
    retroactively create opportunities. The alerted flag alone would not
    stop this — alerting and the CRM push are decoupled on purpose, so
    suppression needs its own stamp, checked FIRST.

    Returns one of: "suppressed", "already_pushed", "pushed", "failed".
    """
    listing_id = listing["id"]

    if listing.get("crm_push_suppressed"):
        print(f"   🚫 CRM push suppressed ({listing['crm_push_suppressed']}).")
        return "suppressed"

    if store.is_crm_pushed(listing_id):
        return "already_pushed"

    # THE audited write path. Every CRM record the system creates is
    # created here, and carries an origin identifying this function and
    # the entry point that invoked it.
    crm_record_id = odoo.push_lead(listing, score, draft,
                                   origin=f"crm_routing.push_to_crm/{entry_point}")
    if crm_record_id:
        store.mark_crm_pushed(listing_id, crm_record_id)
        return "pushed"
    # push_lead returns None on any failure and never raises. Leaving the
    # listing unflagged is what makes the next scan retry it.
    return "failed"


def handle_qualified_listing(
    listing: Dict,
    score: int,
    reasons: List[str],
    store: Store,
    odoo,
    drafter,
    on_alert: Optional[Callable[[Dict, int, List[str], str], None]] = None,
    entry_point: str = "unspecified",
) -> Dict:
    """Draft, alert-stamp and CRM-push one listing that cleared threshold.

    `odoo` and/or `drafter` may be None (unit tests, and any caller that
    has no CRM configured); the corresponding step is skipped rather than
    faked. `on_alert` is an optional callback for a caller that wants to
    render the alert — the CLI passes its console printer.

    Returns a dict of what happened, for the caller to log.
    """
    listing_id = listing["id"]
    outcome = {"drafted": False, "alerted": False, "followup": False,
               "crm": "skipped", "draft_source": None}

    draft = listing.get("draft_at_alert")
    draft_source = listing.get("draft_source_at_alert")

    if not store.is_alerted(listing_id):
        if drafter is not None:
            draft, draft_source = _draft(drafter, listing, score, reasons)
            outcome["drafted"] = True
            outcome["draft_source"] = draft_source
        if on_alert is not None:
            on_alert(listing, score, reasons, draft)
        # draft_source is stamped alongside the draft so a reader can tell
        # a tailored message from the labelled fallback later, from the
        # record, without having been present when it was written.
        store.mark_alerted(listing_id, score, draft, draft_source=draft_source)
        outcome["alerted"] = True
    elif (
        drafter is not None
        and has_recent_price_drop(listing)
        and not store.is_followup_alerted(listing_id)
    ):
        # Price-drop follow-up. Moved here from main.run_scan so a
        # dashboard-triggered scan raises it too — it was previously
        # CLI-only, the same asymmetry as the CRM push.
        #
        # has_recent_price_drop() is the gate, NOT the prose of a score
        # reason: the reason string "No price history for age/drop
        # analysis" contains "drop", and matching on it is how listings
        # with no price history were told their price had dropped.
        followup_text, _ = _draft(drafter, listing, score, reasons)
        followup = f"FOLLOW‑UP: Price dropped! {followup_text}"
        if on_alert is not None:
            on_alert(listing, score, reasons, followup)
        store.mark_followup_alerted(listing_id)
        outcome["followup"] = True

    if odoo is not None:
        if draft is None and drafter is not None:
            draft, draft_source = _draft(drafter, listing, score, reasons)
            outcome["draft_source"] = draft_source
        outcome["crm"] = push_to_crm(listing, score, draft, store, odoo,
                                     entry_point=entry_point)

    return outcome
