"""
Buyer's premium calculation.

This is a REVENUE figure, not a display nicety. It feeds Odoo's
`expected_revenue` field and the console alert, and downstream of that it
feeds referral invoicing — so an error here propagates into money owed
and money billed.

THE DEFECT THIS REPLACES: the premium was computed as a flat 5% with no
cap, inline in two places (odoo_client._push_real and main.print_alert).
The published premium is capped. Uncapped 5% overstates every lot above
the cap threshold — at the current 5%/$7,500 figures, a $300,000 lot was
recorded as $15,000 of expected revenue against a true $7,500. Exactly
double, in the direction that inflates apparent revenue.

RATE AND CAP ARE CONFIGURABLE, NOT CONSTANTS. The client's published
figures have already moved at least twice (an earlier $9,500 cap, a
promotional 2% period, currently 5% capped at $7,500). A constant would
have to be found and edited in a code release every time commercial terms
change, and the value it replaced would be silently wrong until someone
noticed. Read from the environment via settings, with the current
published figures as documented defaults.

    BUYERS_PREMIUM_RATE   fractional, e.g. 0.05 for 5%
    BUYERS_PREMIUM_CAP    dollars, or blank/"none" for uncapped

See tests/test_premium.py — below cap, exactly at cap, above cap, a
promotional rate, and the uncapped case are all pinned.
"""
from typing import Optional

import settings

# Current published figures, used when the environment does not override.
# These are the CLIENT'S commercial terms and are expected to change;
# they are defaults, not truths about the world.
DEFAULT_PREMIUM_RATE = 0.05
DEFAULT_PREMIUM_CAP = 7500.0


def _float_or_none(raw) -> Optional[float]:
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if text in ("", "none", "null", "uncapped", "0"):
        # An explicit zero cap would mean "no premium ever", which is
        # never the intent — read it as uncapped, same as blank.
        return None
    try:
        return float(text)
    except ValueError:
        return None


def configured_rate() -> float:
    """The live premium rate.

    Read from the ADMIN CONFIG, which an admin edits in Settings. .env is
    the bootstrap seed used only until someone saves a value — see
    admin_config.py for why there is exactly one source rather than two.

    Falls back to the documented default if the config store cannot be
    read at all, because a scan must not die over a settings file; the
    store itself raises rather than silently defaulting, so the loud path
    is preferred and this is the last resort.
    """
    try:
        import admin_config

        return admin_config.premium_rate()
    except Exception:
        raw = settings.get("BUYERS_PREMIUM_RATE")
        if raw is None:
            return DEFAULT_PREMIUM_RATE
        try:
            value = float(str(raw).strip())
        except ValueError:
            return DEFAULT_PREMIUM_RATE
        return value if value > 0 else DEFAULT_PREMIUM_RATE


def configured_cap() -> Optional[float]:
    """The live premium cap, or None for uncapped. Same source and same
    precedence as configured_rate()."""
    try:
        import admin_config

        return admin_config.premium_cap()
    except Exception:
        raw = settings.get("BUYERS_PREMIUM_CAP")
        if raw is None:
            return DEFAULT_PREMIUM_CAP
        return _float_or_none(raw)


def buyers_premium(hammer_price, rate: Optional[float] = None,
                   cap: Optional[float] = "unset") -> Optional[float]:
    """Premium earned on `hammer_price`, capped.

    Returns None when the hammer price is unknown or non-positive —
    NEVER 0.0, because "no sale price known" and "a sale that earns
    nothing" are different facts and the caller must be able to tell them
    apart. A None here is what keeps an unknown out of Odoo's
    expected_revenue rather than writing a confident zero.

    `cap` defaults to the configured cap; pass None explicitly for
    uncapped.
    """
    if hammer_price is None:
        return None
    try:
        price = float(hammer_price)
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None

    rate = configured_rate() if rate is None else rate
    if cap == "unset":
        cap = configured_cap()

    premium = price * rate
    if cap is not None:
        premium = min(premium, cap)
    return round(premium, 2)


def cap_reached(hammer_price, rate: Optional[float] = None,
                cap: Optional[float] = "unset") -> bool:
    """True when the premium is limited by the cap rather than the rate.

    Useful for display: above this point additional machine value earns
    the client nothing more, which is exactly why the search band has no
    ceiling but also why a $300k lot is not worth more than a $150k one.
    """
    if cap == "unset":
        cap = configured_cap()
    if cap is None:
        return False
    rate = configured_rate() if rate is None else rate
    try:
        price = float(hammer_price)
    except (TypeError, ValueError):
        return False
    return price > 0 and price * rate >= cap


def describe() -> str:
    """Human-readable current terms, for logs and UI."""
    rate = configured_rate()
    cap = configured_cap()
    if cap is None:
        return f"{rate:.1%} of hammer price, uncapped"
    return f"{rate:.1%} of hammer price, capped at ${cap:,.0f}"


def cap_threshold() -> Optional[float]:
    """Hammer price at which the cap starts binding, or None if uncapped."""
    cap = configured_cap()
    rate = configured_rate()
    if cap is None or rate <= 0:
        return None
    return cap / rate
