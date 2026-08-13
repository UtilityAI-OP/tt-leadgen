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

    # `condition` deliberately NOT sent. IronValue's API only accepts
    # exactly 'poor'/'fair'/'good'/'excellent' (confirmed via a real 422
    # on 2026-08-08), but what we have is free text from the seller's own
    # listing (e.g. "Used - like new") with no reliable mapping onto
    # those four categories. Guessing a mapping risks silently
    # misrepresenting the machine's condition to the valuation, which is
    # worse than just omitting an optional field.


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
        if not self.is_configured:
            return None

        body = _build_request(listing)
        if body is None:
            return None

        url = settings.get("IRONVALUE_API_URL").rstrip("/") + "/valuations"
        try:
            resp = requests.post(url, json=body, headers=_build_headers(),
                                 timeout=self.timeout)
        except requests.RequestException as exc:
            self._log(f"   \u26a0\ufe0f IronValue call failed for listing "
                      f"{listing.get('id')}: {exc}. Continuing without a "
                      f"valuation.")
            return None

        if resp.status_code == 404:
            # No comparable data for this machine. Not an error.
            return None
        if not resp.ok:
            self._log(f"   \u26a0\ufe0f IronValue returned {resp.status_code} for "
                      f"listing {listing.get('id')}: {resp.text[:200]}. "
                      f"Continuing without a valuation.")
            return None

        try:
            return resp.json()
        except ValueError:
            self._log(f"   \u26a0\ufe0f IronValue returned unparseable JSON for "
                      f"listing {listing.get('id')}. Continuing without a "
                      f"valuation.")
            return None