"""
A scrape with no search targeting must abort, not silently go nationwide.

brightdata_client.fetch_listings used to substitute {"city": "all"} when
extra_input was absent. That turned a configuration error into a full
nationwide Facebook Marketplace scrape — billed per record, and returning
inventory from anywhere in the country. It is a plausible independent
cause of the out-of-state results seen in data/odoo_export.json (both
records are Indiana) alongside the SEARCH_CITY="Nebraska" defect.

These tests pin the abort: no default, no partial run, and the exception
message must name what is missing.
"""
import pytest

from brightdata_client import BrightDataClient
from exceptions import MissingSearchConfigError


class _NoNetworkClient(BrightDataClient):
    """BrightDataClient without the settings.require() credential check or
    any network access. If the guard under test ever fails to fire, these
    raise instead of quietly issuing a real (billable) nationwide scrape."""

    def __init__(self):
        self.api_key = "test-key"
        self.dataset_id = "test-dataset"
        self.timeout = 5
        self.async_url = "https://api.brightdata.com/datasets/v3/trigger"

    def start_fetch(self, keyword, limit=1000, extra_input=None, run_id=None):
        raise AssertionError(
            "start_fetch() reached — an untargeted scrape was about to be "
            f"triggered with extra_input={extra_input!r}"
        )


@pytest.mark.parametrize(
    "extra_input",
    [None, {}, {"city": ""}, {"city": None}, {"keyword": "tractor"}],
    ids=["none", "empty", "blank-city", "null-city", "no-city-key"],
)
def test_untargeted_fetch_aborts(extra_input):
    client = _NoNetworkClient()
    with pytest.raises(MissingSearchConfigError):
        client.fetch_listings("tractor", limit=10, extra_input=extra_input)


def test_abort_message_names_the_problem():
    """Fail loudly and specifically — a bare exception type would leave the
    operator guessing which config went missing."""
    client = _NoNetworkClient()
    with pytest.raises(MissingSearchConfigError) as exc:
        client.fetch_listings("tractor", limit=10, extra_input=None)
    message = str(exc.value)
    assert "extra_input" in message
    assert "nationwide" in message.lower()


def test_no_city_all_default_remains_in_source():
    """Regression guard on the literal that caused it.

    Comments are stripped first — the fix documents the old default in a
    comment explaining why it was removed, and that prose must not count
    as a reintroduction.
    """
    import inspect

    lines = inspect.getsource(BrightDataClient.fetch_listings).splitlines()
    code = "\n".join(l for l in lines if not l.strip().startswith("#"))
    assert '"city": "all"' not in code
    assert "'city': 'all'" not in code


def test_targeted_fetch_passes_the_guard():
    """The guard must reject only untargeted calls — a real payload gets
    through to the trigger step (which this stub intercepts)."""
    client = _NoNetworkClient()
    with pytest.raises(AssertionError, match="start_fetch"):
        client.fetch_listings(
            "tractor", limit=10, extra_input={"city": "Grand Island"}
        )
