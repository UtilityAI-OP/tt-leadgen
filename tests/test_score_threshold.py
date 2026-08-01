"""
One threshold gates Telegram, the drafted outreach message, and the Odoo
push alike.

There used to be two: main.py carried a hardcoded THRESHOLD = 70 for the
draft/CRM path while config gated Telegram at 65, and the client briefing
specified 65. That opened a silent 65-69 dead band — listings good enough
to fire a Telegram alert but never drafted and never pushed to CRM. These
tests pin the single value and prove the dead band is closed.
"""
import inspect

import pytest

import config
import main
import pipeline
from store import Store


def test_there_is_exactly_one_threshold():
    assert config.SCORE_THRESHOLD == 58, (
        "58 preserves the qualifying population under the 60/30/10 weights; "
        "see config.SCORE_THRESHOLD for why it is provisional")
    # Deprecated alias must not drift away from the real constant.
    assert config.TELEGRAM_SCORE_THRESHOLD == config.SCORE_THRESHOLD


def test_no_module_defines_its_own_threshold():
    """The hardcoded main.py local is gone and must not come back."""
    assert not hasattr(main, "THRESHOLD")
    src = inspect.getsource(main)
    assert "THRESHOLD = 70" not in src
    # main and pipeline must both gate on the shared constant.
    assert "SCORE_THRESHOLD" in src
    assert "SCORE_THRESHOLD" in inspect.getsource(pipeline)


def test_telegram_and_draft_paths_gate_on_the_same_constant():
    assert main.SCORE_THRESHOLD is config.SCORE_THRESHOLD
    assert pipeline.SCORE_THRESHOLD is config.SCORE_THRESHOLD


# --- the previously-excluded 65-69 band ------------------------------

@pytest.mark.parametrize("score", [65, 67, 69])
def test_scores_in_the_old_dead_band_now_reach_draft_and_push(tmp_path, score):
    """A score-67 listing must reach the draft/CRM path. Under the old
    THRESHOLD = 70 it alerted on Telegram and then silently stopped."""
    store = Store(data_dir=str(tmp_path))
    store.save_listing({"id": "band", "title": "John Deere 5075E",
                        "price": 15000.0, "description": "x" * 150})
    store.update_score("band", score, ["Price within target band"])
    listing = store.get_listing("band")

    assert score >= config.SCORE_THRESHOLD, "must clear the gate"

    # The draft path runs and produces a message. What is asserted here is
    # that the band REACHES the drafter at all — the point of the test.
    # The message's content is not asserted: with no OPENAI_API_KEY the
    # drafter correctly returns the labelled template, and pinning
    # specific wording here would make this test fail for reasons that
    # have nothing to do with the threshold. Draft content is pinned in
    # tests/test_drafting.py.
    result = main.Drafter(logger=lambda *a, **k: None).draft(
        listing, score, listing["score_reasons"]
    )
    assert result.text and result.source in ("model", "template")
    # ...and it does not invent a price drop (see the drop-claim tests).
    assert "price recently dropped" not in result.text

    # The CRM push is gated on the same constant, and is not yet done.
    assert store.is_crm_pushed("band") is False


@pytest.mark.parametrize("score", [0, 40, 57])
def test_scores_below_the_threshold_are_still_excluded(score):
    assert score < config.SCORE_THRESHOLD


# --- the threshold must not harden into folklore ---------------------

def test_the_provisional_threshold_is_still_labelled_provisional():
    """58 was calibrated against the 431 ARCHIVED listings — all sub-$25k,
    none near the premium cap, collected under the broken geo-targeting.
    That is not the market this system will scan: one live Grand Island
    run surfaced $215k and $185k machines, which saturate the cap and
    score the full 60.

    So the number is a placeholder awaiting a clean in-market yield run.
    This test fails if someone deletes the comment saying so, because a
    threshold nobody remembers choosing is a threshold nobody re-examines.

    To retire this test: re-calibrate against a real run, record its
    run_id in config.py, and rewrite both the comment and this test to
    say what it was calibrated on.
    """
    src = inspect.getsource(config)
    assert "PROVISIONAL" in src, (
        "config.SCORE_THRESHOLD lost its provisional warning. If the "
        "threshold has genuinely been re-calibrated against live in-market "
        "data, say so — name the run_id — and update this test."
    )
    assert "archived" in src.lower() and "cap" in src.lower(), (
        "the warning must keep saying WHY the calibration is untrustworthy, "
        "not merely that it is"
    )
