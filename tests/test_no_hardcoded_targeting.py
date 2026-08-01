"""
No hardcoded search values may survive in the scrape path.

The original defect was a module-level SEARCH_CITY = "Nebraska" that four
call sites read. Removing the bad value is not enough — the *shape* that
allowed it has to go, or the next person re-adds a constant and the same
class of bug returns silently.
"""
import inspect

import pytest

import config
import main
import pipeline
from search_config import SearchConfig, InvalidSearchConfigError


def make_config(**over):
    raw = {
        "search_cities": [{"city": "Grand Island", "state": "NE"}],
        "allowed_states": ["NE"],
        "keywords": ["tractor"],
        "excluded_keywords": [],
        "price_min": 5000, "price_max": 70000,
        "score_threshold": 65, "limit_per_input": 10,
        "run_frequency": "daily", "enabled": True,
    }
    raw.update(over)
    return SearchConfig.validated(raw)


def test_config_module_no_longer_exposes_search_targeting():
    """These four names were the hardcoded targeting. They must be gone,
    not merely unused — an importable constant invites a caller."""
    for removed in ("SEARCH_CITY", "SEARCH_KEYWORD", "MAX_LISTINGS", "build_search_filters"):
        assert not hasattr(config, removed), f"config.{removed} still exists"


def test_no_module_reads_the_old_targeting_names():
    import dashboard
    for mod in (main, pipeline, dashboard):
        code = _code_only(mod)
        assert "SEARCH_CITY" not in code, f"{mod.__name__} references SEARCH_CITY"
        assert "build_search_filters" not in code, f"{mod.__name__} builds legacy filters"


def _code_only(module) -> str:
    """Module source with comments and docstrings stripped.

    Needed because the fix DOCUMENTS the old bad value at length —
    config.py explains that city="Nebraska" returned 0 of 431 — and that
    prose must not read as a reintroduction.
    """
    import ast
    tree = ast.parse(inspect.getsource(module))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (node.body and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)):
                node.body.pop(0)
    return ast.unparse(tree)


def test_no_state_name_is_assigned_as_a_city_anywhere_in_the_scrape_path():
    """The specific shape that produced 431 listings with zero in the
    target state: a state name sitting in a city-valued position."""
    import dashboard
    from search_config import US_STATES

    names = set(US_STATES.values())
    for mod in (config, main, pipeline, dashboard):
        code = _code_only(mod)
        for name in names:
            assert f"'city': '{name}'" not in code, f"{mod.__name__}: city={name}"
            assert f'city="{name}"' not in code, f"{mod.__name__}: city={name}"


class ExplodingProvider:
    def fetch_listings(self, *a, **kw):
        raise AssertionError("provider was called despite invalid config")


def test_missing_config_aborts_the_run_before_any_fetch(tmp_path, monkeypatch):
    """No fallback. A run with no valid targeting must abort, and must
    abort BEFORE spending money at the provider."""
    import search_config
    monkeypatch.setattr(search_config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pipeline, "load_config",
                        lambda: search_config.load_config(data_dir=str(tmp_path)))

    from store import Store
    with pytest.raises(InvalidSearchConfigError):
        pipeline.run_fetch_and_score(
            ExplodingProvider(), Store(data_dir=str(tmp_path)), None,
        )


def test_run_scan_aborts_cleanly_on_invalid_config(tmp_path, monkeypatch, capsys, configured_credentials):
    """main.run_scan logs and returns rather than raising — a scheduled
    job must not crash on a config error, but it must not scan either."""
    def boom():
        raise InvalidSearchConfigError("no config for this test")
    monkeypatch.setattr(main, "load_config", boom)

    assert main.run_scan() is None
    assert "aborting scan" in capsys.readouterr().out.lower()


def test_disabled_config_does_not_scan(monkeypatch, capsys, configured_credentials):
    monkeypatch.setattr(main, "load_config", lambda: make_config(enabled=False))
    assert main.run_scan() is None
    assert "disabled" in capsys.readouterr().out.lower()


def test_caller_supplied_keyword_and_limit_are_ignored():
    """run_fetch_and_score still accepts keyword/limit positionally for
    signature compatibility, but must not honour them — targeting comes
    only from the validated config."""
    seen = []

    class Recorder:
        def fetch_listings(self, keyword, limit=None, extra_input=None, stop_check=None):
            seen.append({"keyword": keyword, "limit": limit, "extra_input": extra_input})
            return []

    from store import Store
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        pipeline.run_fetch_and_score(
            Recorder(), Store(data_dir=d), None,
            keyword="IGNORE_ME", limit=9999,
            config=make_config(keywords=["tractor"], limit_per_input=10),
        )
    assert seen == [{
        "keyword": "tractor", "limit": 10,
        # "City, ST", never a bare city name — see
        # SearchConfig.provider_city().
        "extra_input": {"city": "Grand Island, NE"},
    }]


def test_provider_payload_carries_only_keyword_and_city():
    """`state` is rejected by the provider and `radius` does not filter,
    so neither may ever be sent. Verified 2026-07-28; see
    tests/test_search_config.py."""
    for record in make_config().input_records():
        assert set(record) == {"keyword", "city"}


def test_the_unsourced_cost_constant_is_gone():
    """main.py inlined `record_count * 0.0025` with no source for the
    rate. It is replaced by a configurable field defaulting to the
    published list price and flagged unverified."""
    src = inspect.getsource(main)
    assert "0.0025" not in src
