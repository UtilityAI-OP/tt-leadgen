"""Regression tests for the price-band and category filters (audit claim 2e)."""
from config import in_price_band, matches_category, MIN_PRICE, MAX_PRICE


def test_price_band_boundaries():
    assert in_price_band(MIN_PRICE) is True
    assert in_price_band(MAX_PRICE) is True
    assert in_price_band(MIN_PRICE - 1) is False
    assert in_price_band(MAX_PRICE + 1) is False


def test_price_band_parses_string_prices():
    assert in_price_band("$18,500") is True
    assert in_price_band("$1,000") is False
    assert in_price_band(None) is False


def test_category_filter_excludes_toys_keeps_untagged():
    assert matches_category("Toys & Games") is False
    assert matches_category("toy vehicles") is False
    # Untagged listings are kept (most real tractor listings have no category).
    assert matches_category(None) is True
    assert matches_category("Garden and outdoors") is True
