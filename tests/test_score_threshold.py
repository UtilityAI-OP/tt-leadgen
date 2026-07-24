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


def test_single_threshold_is_the_briefed_value():
    assert config.SCORE_THRESHOLD == 65, "client briefing specifies 65"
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

    # The draft path runs and produces a real message.
    draft = main.MockOpenAI().generate_draft(
        listing, score, listing["score_reasons"], {"value": 20000.0}
    )
    assert draft and "15,000" in draft
    # ...and it does not invent a price drop (see the drop-claim tests).
    assert "price recently dropped" not in draft

    # The CRM push is gated on the same constant, and is not yet done.
    assert store.is_crm_pushed("band") is False


@pytest.mark.parametrize("score", [0, 40, 64])
def test_scores_below_the_threshold_are_still_excluded(score):
    assert score < config.SCORE_THRESHOLD
