"""Regression tests for the price-band and category filters (audit claim 2e).

The band now comes from the active search config rather than module
constants, so these exercise price_within() with explicit bounds. There is
no MIN_PRICE/MAX_PRICE left to import — that was the whole point of the
unification.
"""
import pytest

from config import price_within, matches_category

BAND = (5000, 70000)


def test_price_band_boundaries():
    lo, hi = BAND
    assert price_within(lo, lo, hi) is True
    assert price_within(hi, lo, hi) is True
    assert price_within(lo - 1, lo, hi) is False
    assert price_within(hi + 1, lo, hi) is False


def test_price_band_parses_string_prices():
    lo, hi = BAND
    assert price_within("$18,500", lo, hi) is True
    assert price_within("$1,000", lo, hi) is False
    # An unparseable price reads as 0.0, which is below any positive floor.
    assert price_within(None, lo, hi) is False


def test_null_bounds_mean_unbounded():
    """The config record's bounds are nullable and null must mean 'no
    limit', not 'fall back to a constant'."""
    assert price_within("$160,000", 5000, None) is True
    assert price_within("$15", None, 70000) is True
    assert price_within(None, None, None) is True


def test_no_band_constants_remain():
    """Guard the unification: reintroducing a module-level band would
    recreate the two-source drift this removed."""
    import config
    assert not hasattr(config, "MIN_PRICE")
    assert not hasattr(config, "MAX_PRICE")
    assert not hasattr(config, "in_price_band")


def test_category_filter_excludes_toys_keeps_untagged():
    assert matches_category("Toys & Games") is False
    assert matches_category("toy vehicles") is False
    # Untagged listings are kept (most real tractor listings have no category).
    assert matches_category(None) is True
    assert matches_category("Garden and outdoors") is True
