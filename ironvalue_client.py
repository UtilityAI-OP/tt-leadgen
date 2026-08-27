"""
Real IronValue valuation client.

Added 2026-08-08, at Kyle's request, using IronValue's actual API
(endpoint/keys supplied by Kyle directly). This REPLACES the earlier
`ironvalue_client.py` that was deleted — see docs/HANDOVER_SOURCE.md —
for fabricating market-value numbers under IronValue's own trademark
without ever calling IronValue's real service.

This version is different in one respect that matters: it makes a real
HTTP call to IronValue's own API and returns whatever IronValue's own
API actually says. If IronValue has no comparable data, or the call
fails for any reason, this returns None — the same as no valuation at
all. IT NEVER INVENTS A NUMBER. A None valuation is not a bug; it is
the honest answer when IronValue itself doesn't have one.

AUTH — CONFIRMED SCHEME, MAPPING STILL NEEDS A REAL TEST CALL
---------------------------------------------------------------
The OpenAPI security schemes are:

    apiKeyHeader   (apiKey, in: header, name: X-API-Key)
    BearerAuth     (http, Bearer)

Two schemes, but four credential pieces (API key, API Gateway key id,
report secret, plus the URL). The mapping below is the most likely
reading — API Gateway key id -> X-API-Key (that header name is the
standard shape for an AWS API Gateway usage-plan key, and "API Gateway
key id" is exactly that concept), API key -> the Bearer token. Where
IRONVALUE_REPORT_SECRET fits is NOT yet known — it may belong on
/valuations/explain rather than /valuations, or as a body field rather
than a header. It is intentionally NOT sent as a guessed header below,
because sending a secret under the wrong header name is indistinguishable
from not sending it at all, except that it's now been transmitted
somewhere unconfirmed. Confirm the whole mapping (and the report
secret's actual purpose) against one real call before trusting this.
"""
from typing import Dict, Optional

import requests

import settings

TIMEOUT = 10.0

# Why a listing does or does not have a valuation. get_valuation() folds
# all four failure cases into None for scoring's benefit; these keep them
# distinct for the operator, who does need to tell "nobody configured the
# key" apart from "IronValue has never seen this machine".
OK = "ok"
NOT_CONFIGURED = "not_configured"      # IRONVALUE_API_URL/KEY absent
INSUFFICIENT_DATA = "insufficient_data"  # no make/model/year to ask with
NO_COMPARABLES = "no_comparables"      # IronValue answered: nothing to compare
LOOKUP_FAILED = "lookup_failed"        # network error, 5xx, unparseable JSON
NOT_CHECKED = "not_checked"            # never attempted for this listing


def is_configured() -> bool:
    # Only URL + API key are confirmed required for /valuations (see
    # module docstring). Gateway key id / report secret are not checked
    # here — their purpose is unconfirmed and they may be unused.
    return (
        settings.get("IRONVALUE_API_URL") is not None
        and settings.get("IRONVALUE_API_KEY") is not None
    )


def _build_headers() -> Dict[str, str]:
    # CONFIRMED 2026-08-08 from a real working curl example: X-API-Key
    # alone, holding IRONVALUE_API_KEY. No Bearer token. IRONVALUE_
    # GATEWAY_KEY_ID and IRONVALUE_REPORT_SECRET are NOT used on this
    # endpoint — their purpose (if any) is still unknown; possibly for
    # /valuations/explain, not implemented here yet.
    return {
        "X-API-Key": settings.get("IRONVALUE_API_KEY"),
    }


def _build_request(listing: Dict) -> Optional[Dict]:
    """Build a ValuationRequest body from facts we actually have.

    manufacturer, model and year are required by the API. If any of
    those three is missing on the listing, there is nothing honest to
    send — return None rather than filling in a placeholder.

    Every other field is sent ONLY if we actually have it. Omitted,
    never guessed — same discipline as everywhere else in this
    codebase (e.g. Odoo's expected_revenue, which is omitted rather
    than sent as 0 when the asking price is unknown).
    """
    manufacturer = listing.get("make")
    model = listing.get("model")
    year = listing.get("year")
    if not manufacturer or not model or not year:
        return None

    body = {
        "manufacturer": manufacturer,
        "model": model,
        "year": year,
    }
    hours = listing.get("hours")
    if hours is not None:
        body["hours"] = hours

    location = listing.get("location")
    if location:
        body["location"] = location

    # Mapped from this codebase's internal category taxonomy (see
    # equipment_category.py) onto IronValue's enum. The full enum wasn't
    # visible (truncated in a real 422 response on 2026-08-08) — only
    # entries confirmed from that error message are mapped; anything
    # else is omitted rather than guessed, same reasoning as `condition`
    # above. If IronValue's actual API docs give the full enum later,
    # extend this mapping rather than guessing further categories.
    _CATEGORY_MAP = {
        "tractor": "Tractors",
        "combine": "Harvesting",
        "hay": "Hay and Forage",
        "planter": "Planting",
        "sprayer": "Applicators",
        "tillage": "Tillage",
        "skid_steer": "Skid Steers",
        "mower": "Lawn Mowers",
    }
    raw_category = listing.get("equipment_category") or listing.get("category")
    mapped_category = _CATEGORY_MAP.get((raw_category or "").lower())
    if mapped_category:
        body["category"] = mapped_category

    # `condition` deliberately NOT sent. IronValue's API only accepts
    # exactly 'poor'/'fair'/'good'/'excellent' (confirmed via a real 422
    # on 2026-08-08), but what we have is free text from the seller's own
    # listing (e.g. "Used - like new") with no reliable mapping onto
    # those four categories. Guessing a mapping risks silently
    # misrepresenting the machine's condition to the valuation, which is
    # worse than just omitting an optional field.

    return body


def missing_facts(listing: Dict) -> list:
    """Which of the three required facts this listing lacks.

    Named so the UI can say "no valuation: we don't know the year"
    rather than showing an unexplained blank.
    """
    required = (("make", "make"), ("model", "model"), ("year", "year"))
    return [label for key, label in required if not listing.get(key)]


class IronValueClient:
    """One real call per listing. Never raises out to the caller —
    a valuation failure must not lose the lead, same principle as
    drafting.Drafter and OdooClient elsewhere in this codebase."""

    def __init__(self, timeout: float = TIMEOUT, logger=print):
        self.timeout = timeout
        self._log = logger

    @property
    def is_configured(self) -> bool:
        return is_configured()

    def get_valuation(self, listing: Dict) -> Optional[Dict]:
        """Return IronValue's real ValuationResponse dict, or None.

        None means: not configured, not enough facts to ask, IronValue
        had no comparable data, or the call failed. All four cases are
        handled the same way by the caller (scoring.py) — no
        valuation input — because a caller should not have to
        distinguish "IronValue said nothing" from "we never asked".
        """
        return self.get_valuation_outcome(listing)["response"]

    def get_valuation_outcome(self, listing: Dict) -> Dict:
        """The same call, but reporting WHY as well as what.

        Returns {"response": <ValuationResponse dict or None>,
                 "status": one of the module constants,
                 "detail": a human sentence or None}.

        `get_valuation` remains the scoring path's entry point and still
        collapses every failure to None, because scoring genuinely does
        not care why there is no number. The operator does: a blank
        valuation column that means "the API key was never set" and one
        that means "IronValue has no comparable sales for a 1974
        Farmall" require completely different actions, and rendering
        both as an em-dash was the actual defect. Nothing here invents,
        substitutes or derives a value in any branch.
        """
        if not self.is_configured:
            return {"response": None, "status": NOT_CONFIGURED,
                    "detail": "IRONVALUE_API_URL / IRONVALUE_API_KEY are "
                              "not set on this deployment."}

        body = _build_request(listing)
        if body is None:
            missing = missing_facts(listing)
            return {"response": None, "status": INSUFFICIENT_DATA,
                    "detail": "IronValue needs make, model and year; this "
                              "listing's text gave no "
                              + ", ".join(missing) + "."}

        url = settings.get("IRONVALUE_API_URL").rstrip("/") + "/valuations"
        try:
            resp = requests.post(url, json=body, headers=_build_headers(),
                                 timeout=self.timeout)
        except requests.RequestException as exc:
            self._log(f"   \u26a0\ufe0f IronValue call failed for listing "
                      f"{listing.get('id')}: {exc}. Continuing without a "
                      f"valuation.")
            return {"response": None, "status": LOOKUP_FAILED,
                    "detail": f"Could not reach IronValue: {exc}"}

        if resp.status_code == 404:
            # No comparable data for this machine. Not an error.
            return {"response": None, "status": NO_COMPARABLES,
                    "detail": "IronValue has no comparable sales for this "
                              "machine."}
        if not resp.ok:
            self._log(f"   \u26a0\ufe0f IronValue returned {resp.status_code} for "
                      f"listing {listing.get('id')}: {resp.text[:200]}. "
                      f"Continuing without a valuation.")
            return {"response": None, "status": LOOKUP_FAILED,
                    "detail": f"IronValue returned HTTP {resp.status_code}."}

        try:
            parsed = resp.json()
        except ValueError:
            self._log(f"   \u26a0\ufe0f IronValue returned unparseable JSON for "
                      f"listing {listing.get('id')}. Continuing without a "
                      f"valuation.")
            return {"response": None, "status": LOOKUP_FAILED,
                    "detail": "IronValue returned a response that was not "
                              "JSON."}

        # A 200 carrying no usable estimate is IronValue saying it has
        # nothing, not a number we may fill in from somewhere else.
        if not isinstance(parsed, dict) or not isinstance(
                parsed.get("estimate"), (int, float)):
            return {"response": parsed if isinstance(parsed, dict) else None,
                    "status": NO_COMPARABLES,
                    "detail": "IronValue answered without an estimate for "
                              "this machine."}

        return {"response": parsed, "status": OK, "detail": None}

def listing_valuation_state(listing: Dict, configured: Optional[bool] = None) -> Dict:
    """What the UI should show in this listing's valuation cell.

    Returns {"state", "estimate", "message"}. There is deliberately no
    branch that produces a number the API did not return: when there is
    no estimate, the caller gets a state and a sentence explaining it,
    and renders that instead of a blank. A previous version of this
    module fabricated valuations from a hand-typed table and nearly sent
    19 sellers invented figures under IronValue's trademark; nothing
    here derives, defaults or estimates.
    """
    iv = listing.get("ironvalue")
    if isinstance(iv, dict) and isinstance(iv.get("estimate"), (int, float)):
        return {"state": OK, "estimate": iv["estimate"], "message": ""}

    stored = listing.get("ironvalue_status")
    if stored in (NOT_CONFIGURED, INSUFFICIENT_DATA, NO_COMPARABLES,
                  LOOKUP_FAILED):
        return {"state": stored, "estimate": None,
                "message": _MESSAGES[stored](listing)}

    # No status recorded. Distinguish "we never asked" from "the key is
    # missing so we never could" — both render blank today, and they
    # need different actions from the operator.
    if configured is False:
        return {"state": NOT_CONFIGURED, "estimate": None,
                "message": _MESSAGES[NOT_CONFIGURED](listing)}
    if missing_facts(listing):
        return {"state": INSUFFICIENT_DATA, "estimate": None,
                "message": _MESSAGES[INSUFFICIENT_DATA](listing)}
    return {"state": NOT_CHECKED, "estimate": None,
            "message": "Not looked up yet — runs on the next scan."}


_MESSAGES = {
    NOT_CONFIGURED: lambda l: ("IronValue is not configured on this "
                               "deployment (IRONVALUE_API_URL / "
                               "IRONVALUE_API_KEY are unset)."),
    INSUFFICIENT_DATA: lambda l: (
        "IronValue needs make, model and year; this listing's text gave "
        "no " + ", ".join(missing_facts(l) or ["usable details"]) + "."),
    NO_COMPARABLES: lambda l: ("IronValue has no comparable sales for this "
                               "machine."),
    LOOKUP_FAILED: lambda l: ("The IronValue lookup failed. This is a fault, "
                              "not a missing valuation — it retries on the "
                              "next scan."),
}
