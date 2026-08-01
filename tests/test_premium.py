"""
Buyer's premium — capped, and configurable.

This is a revenue figure. It feeds Odoo's expected_revenue and, through
that, referral invoicing. The defect it replaces was a flat uncapped 5%
inline in two files, which overstated every lot above the cap threshold.
"""
import pytest

import premium
from premium import (
    buyers_premium, cap_reached, cap_threshold, describe,
    DEFAULT_PREMIUM_RATE, DEFAULT_PREMIUM_CAP,
)

RATE = 0.05
CAP = 7500.0


# --- the boundary: below, at, above ------------------------------------

def test_below_cap_is_the_full_percentage():
    assert buyers_premium(100000, rate=RATE, cap=CAP) == 5000.0
    assert buyers_premium(20000, rate=RATE, cap=CAP) == 1000.0


def test_exactly_at_the_cap_threshold():
    """5% of $150,000 is exactly $7,500 — the last price where rate and
    cap agree."""
    assert cap_threshold() == 150000.0
    assert buyers_premium(150000, rate=RATE, cap=CAP) == 7500.0


def test_above_cap_is_limited_to_the_cap():
    """THE regression. Uncapped 5% of $300,000 is $15,000 — exactly
    double the true figure, in the direction that inflates revenue."""
    assert buyers_premium(300000, rate=RATE, cap=CAP) == 7500.0
    assert buyers_premium(160000, rate=RATE, cap=CAP) == 7500.0
    assert buyers_premium(1000000, rate=RATE, cap=CAP) == 7500.0


def test_the_real_six_figure_listings():
    """The three high-value Nebraska listings, at current terms."""
    assert buyers_premium(160000, rate=RATE, cap=CAP) == 7500.0   # Magnum 340
    assert buyers_premium(123456, rate=RATE, cap=CAP) == 6172.8   # Magnum 280
    assert buyers_premium(112000, rate=RATE, cap=CAP) == 5600.0   # 7260R


def test_cap_reached_flags_the_binding_constraint():
    assert cap_reached(300000, rate=RATE, cap=CAP) is True
    assert cap_reached(150000, rate=RATE, cap=CAP) is True
    assert cap_reached(100000, rate=RATE, cap=CAP) is False


# --- alternative published terms ---------------------------------------

def test_promotional_two_percent_rate():
    """The client has run a promotional 2% period. A hardcoded 5% would
    have silently overstated every lot for its duration."""
    assert buyers_premium(100000, rate=0.02, cap=CAP) == 2000.0
    assert buyers_premium(500000, rate=0.02, cap=CAP) == 7500.0


def test_the_earlier_9500_cap():
    """Terms have already moved once. At the old cap the same $300k lot
    earned $9,500, not $7,500 — so the cap must be data, not a constant."""
    assert buyers_premium(300000, rate=RATE, cap=9500.0) == 9500.0
    assert buyers_premium(150000, rate=RATE, cap=9500.0) == 7500.0


def test_uncapped_is_expressible():
    assert buyers_premium(300000, rate=RATE, cap=None) == 15000.0


# --- unknown must stay unknown -----------------------------------------

@pytest.mark.parametrize("bad", [None, "", "not a price", 0, -5])
def test_unknown_price_returns_none_not_zero(bad):
    """None and 0.0 are different facts: "no sale price known" versus "a
    sale that earns nothing". Returning 0.0 would write a confident zero
    into Odoo's expected_revenue."""
    assert buyers_premium(bad, rate=RATE, cap=CAP) is None


def test_string_prices_are_accepted():
    assert buyers_premium("100000", rate=RATE, cap=CAP) == 5000.0


# --- configuration ------------------------------------------------------

def test_defaults_are_the_current_published_terms():
    assert DEFAULT_PREMIUM_RATE == 0.05
    assert DEFAULT_PREMIUM_CAP == 7500.0


def test_rate_and_cap_come_from_the_environment(monkeypatch):
    monkeypatch.setattr(premium.settings, "get",
                        lambda name, default=None: {"BUYERS_PREMIUM_RATE": "0.02",
                                                    "BUYERS_PREMIUM_CAP": "9500"}.get(name, default))
    assert premium.configured_rate() == 0.02
    assert premium.configured_cap() == 9500.0
    # At 2% the cap does not bind until $475,000, so a $300k lot earns the
    # full 2% rather than the cap.
    assert buyers_premium(300000) == 6000.0
    assert buyers_premium(600000) == 9500.0
    assert premium.cap_threshold() == 475000.0


def test_blank_cap_means_uncapped(monkeypatch):
    monkeypatch.setattr(premium.settings, "get",
                        lambda name, default=None: {"BUYERS_PREMIUM_CAP": "none"}.get(name, default))
    assert premium.configured_cap() is None
    assert buyers_premium(300000) == 15000.0


def test_unparseable_config_falls_back_to_the_documented_default(monkeypatch):
    monkeypatch.setattr(premium.settings, "get",
                        lambda name, default=None: {"BUYERS_PREMIUM_RATE": "banana"}.get(name, default))
    assert premium.configured_rate() == DEFAULT_PREMIUM_RATE


def test_describe_states_the_terms():
    assert "5.0%" in describe()
    assert "7,500" in describe()


# --- the callers no longer inline it ------------------------------------

def test_no_inline_uncapped_percentage_remains():
    import inspect
    import main
    import odoo_client

    for mod in (main, odoo_client):
        src = inspect.getsource(mod)
        assert "* 0.05" not in src, f"{mod.__name__} still inlines an uncapped 5%"


def test_odoo_uses_the_capped_helper():
    import inspect
    from odoo_client import OdooClient
    src = inspect.getsource(OdooClient._push_real)
    assert "buyers_premium" in src
