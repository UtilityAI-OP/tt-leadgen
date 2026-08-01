"""
The draft content contract.

Three failure classes have already happened on this project, and every one
of them reached, or nearly reached, a real farmer:

  1. A fabricated price drop ("I noticed the price recently dropped" on a
     listing with no price history at all).
  2. A fabricated appraisal, quoted under a third party's trademark.
  3. A cash purchase offer, from a company that runs auctions and does not
     buy equipment.

The model is instructed not to do these things. That is not the control.
`validate_draft` is the control, and these tests are what pin it. They run
entirely offline: no test here makes a model call, because the point is to
prove the guard holds for arbitrary model output, including output no live
call would happen to produce today.
"""
import pytest

import drafting
from drafting import (Drafter, DraftRejected, DraftResult, SOURCE_MODEL,
                      SOURCE_TEMPLATE, TEMPLATE_MARKER, allowed_numbers,
                      collect_facts, template_draft, validate_draft)


def hist(*prices):
    out = [{"old_price": None, "new_price": prices[0], "timestamp": "t0"}]
    prev = prices[0]
    for p in prices[1:]:
        out.append({"old_price": prev, "new_price": p, "timestamp": "t"})
        prev = p
    return out


COMPLETE = {
    "id": "c1",
    "title": "2013 John Deere 7215R",
    "price": 69900.0,
    "location": "Grand Island, NE",
    "description": "x" * 200,
    "make": "John Deere", "model": "7215R", "year": 2013, "hours": 8817,
    "first_seen": "2026-06-20T10:00:00",
    "price_history": hist(74900.0, 69900.0),
}

BARE = {
    "id": "b1",
    "title": "Kubota tractor",
    "description": "Runs good.",
    "price_history": [],
}


class FakeModel:
    """Returns scripted text in place of a model call.

    Records the prompts it was given so the tests can assert what the
    model was and was not told.
    """

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, system, user, timeout):
        self.calls.append({"system": system, "user": user})
        if not self.replies:
            raise AssertionError("model called more times than scripted")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def fake(monkeypatch):
    """Install a scripted model and a key, so Drafter takes the real path."""
    def install(*replies):
        model = FakeModel(*replies)
        monkeypatch.setattr(drafting, "_call_model", model)
        monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-a-real-secret")
        return model
    return install


def drafter(**kw):
    # Silence the fallback logging; the tests assert on results, not noise.
    return Drafter(logger=lambda *a, **k: None, **kw)


# --- 1. no fabricated price-change language ----------------------------

PRICE_CLAIMS = [
    "Saw your tractor — I noticed the price recently dropped, are you motivated?",
    "Your price dropped, so I thought I would reach out.",
    "Since you reduced the price, would consigning make sense?",
    "Nice machine. Price drop caught my eye.",
    "You marked it down recently — worth talking?",
    "I see the price came down.",
]


@pytest.mark.parametrize("text", PRICE_CLAIMS)
def test_price_change_language_is_rejected_without_history(text):
    facts = collect_facts(BARE)
    assert "price_recently_reduced" not in facts
    with pytest.raises(DraftRejected, match="price changed"):
        validate_draft(text, facts)


@pytest.mark.parametrize("text", PRICE_CLAIMS)
def test_the_same_language_is_allowed_when_the_drop_is_real(text):
    """The guard must not simply ban the words — a genuine reduction is a
    legitimate and useful thing to mention."""
    facts = collect_facts(COMPLETE)
    assert facts["price_recently_reduced"] is True
    validate_draft(text, facts)   # must not raise


def test_a_price_rise_does_not_license_a_drop_claim():
    listing = dict(BARE, price_history=hist(15000.0, 18000.0), price=18000.0)
    facts = collect_facts(listing)
    assert "price_recently_reduced" not in facts
    assert "price_reduced_previously" not in facts
    with pytest.raises(DraftRejected):
        validate_draft("Your price dropped — shall we talk?", facts)


def test_drop_then_rise_is_not_a_recent_reduction():
    listing = dict(BARE, price_history=hist(18000.0, 15000.0, 17000.0), price=17000.0)
    facts = collect_facts(listing)
    assert "price_recently_reduced" not in facts
    assert facts["price_reduced_previously"] is True


def test_generated_draft_claiming_a_false_drop_falls_back(fake):
    """End to end: a model that fabricates a drop twice must not reach a
    seller. The result is the labelled template, not the fabrication."""
    fake("The price recently dropped, so I wanted to reach out.",
         "I noticed you dropped the price.")
    result = drafter().draft(BARE, 70, [])
    assert result.source == SOURCE_TEMPLATE
    assert "dropped" not in result.text.lower()
    assert TEMPLATE_MARKER in result.text


# --- 2. no valuation language, ever ------------------------------------

VALUATION_CLAIMS = [
    "Your 7215R is worth more than you are asking.",
    "Our estimate puts its market value higher.",
    "We appraised it at a solid figure.",
    "That is priced below market for a machine like this.",
    "Great deal for whoever buys it — want to reach more buyers?",
    "Comparable sales suggest strong demand.",
    "It is underpriced for the hours.",
]


@pytest.mark.parametrize("text", VALUATION_CLAIMS)
def test_valuation_language_is_always_rejected(text):
    """Unlike the price-drop rule, this has no legitimate case. There is
    no valuation model in this system; nothing may imply one exists."""
    for listing in (COMPLETE, BARE):
        with pytest.raises(DraftRejected, match="valuation language"):
            validate_draft(text, collect_facts(listing))


def test_no_valuation_field_is_ever_offered_to_the_model():
    """Even if a legacy record still carries a stored valuation, it must
    not reach the prompt."""
    listing = dict(COMPLETE, valuation={"market_value": 82000},
                   estimated_value=82000)
    facts = collect_facts(listing)
    blob = str(facts).lower()
    for banned in ("valuation", "market_value", "estimated", "82000"):
        assert banned not in blob


# --- 3. no buying offers -----------------------------------------------

BUYING_CLAIMS = [
    "Would you consider $45,000 cash for it?",
    "We would pay 60000 for that tractor.",
    "I'd offer a fair price today.",
    "We buy equipment like this every week.",
    "Interested in buying your 7215R.",
    "How much would you take for it?",
    "You'd walk away with more than a private sale.",
    "Happy to make an offer.",
    "Would you take less if I picked it up this week?",
]


@pytest.mark.parametrize("text", BUYING_CLAIMS)
def test_buying_language_is_always_rejected(text):
    with pytest.raises(DraftRejected, match="buying language"):
        validate_draft(text, collect_facts(COMPLETE))


def test_the_real_qa_crm_draft_would_be_rejected_today():
    """The specific mistake that reached the QA CRM: a cash offer, in the
    client's name, from a company that does not buy equipment."""
    text = ("Hi, I saw your John Deere 7215R. Would you consider $55,000 "
            "cash? We can close quickly.")
    with pytest.raises(DraftRejected, match="buying language"):
        validate_draft(text, collect_facts(COMPLETE))


def test_a_consignment_pitch_passes():
    text = ("Hi — I saw your 2013 John Deere 7215R with 8817 hours. We run "
            "farm equipment auctions and can put it in front of a national "
            "buyer base, with nothing to pay unless it sells. Would you be "
            "open to a short conversation about consigning it?")
    validate_draft(text, collect_facts(COMPLETE))


def test_generated_buying_offer_falls_back(fake):
    fake("Would you consider $50,000 cash?", "We'd pay well for it.")
    result = drafter().draft(COMPLETE, 70, [])
    assert result.source == SOURCE_TEMPLATE
    assert "cash" not in result.text.lower()


# --- 4. no invented specifications -------------------------------------

def test_a_number_that_is_not_a_fact_is_rejected():
    """Generic anti-fabrication: any digit run not traceable to a listing
    field is rejected, which catches invented hours, invented horsepower
    and invented years without enumerating spec words."""
    facts = collect_facts(BARE)
    with pytest.raises(DraftRejected, match="not a fact"):
        validate_draft("Saw your Kubota with 3,200 hours on it.", facts)


def test_invented_year_is_rejected():
    facts = collect_facts(BARE)
    assert "year" not in facts
    with pytest.raises(DraftRejected, match="not a fact"):
        validate_draft("That 2018 Kubota looks well kept.", facts)


def test_invented_horsepower_is_rejected():
    facts = collect_facts(BARE)
    with pytest.raises(DraftRejected, match="not a fact"):
        validate_draft("A 95 hp machine like that moves quickly at auction.", facts)


def test_real_facts_are_allowed_in_any_formatting():
    facts = collect_facts(COMPLETE)
    validate_draft("Your 2013 7215R with 8,817 hours, listed at $69,900.", facts)
    validate_draft("Your 2013 7215R with 8817 hours, listed at 69900.", facts)


def test_numbers_from_the_sellers_own_title_are_allowed():
    """Quoting the seller's own words back is not fabrication."""
    listing = dict(BARE, title="Kubota M7040 4x4, 540 PTO")
    facts = collect_facts(listing)
    validate_draft("Saw your Kubota M7040 4x4 with the 540 PTO.", facts)


def test_allowed_numbers_excludes_anything_not_present():
    assert allowed_numbers(collect_facts(BARE)) == []
    permitted = set(allowed_numbers(collect_facts(COMPLETE)))
    assert {"2013", "8817", "69900", "7215"} <= permitted
    assert "3200" not in permitted


# --- 5. missing fields are omitted, never filled -----------------------

def test_absent_fields_are_absent_from_the_facts():
    facts = collect_facts(BARE)
    for absent in ("year", "hours", "asking_price", "make", "model",
                   "location", "price_recently_reduced"):
        assert absent not in facts, f"{absent} was invented for a bare listing"


def test_zero_price_is_treated_as_unknown_not_as_zero():
    """A parse failure yields 0.0. That is 'no asking price', which must
    not become a price of zero in a message to a seller."""
    facts = collect_facts(dict(BARE, price=0.0))
    assert "asking_price" not in facts


def test_the_prompt_states_what_is_unknown(fake):
    """Absence is communicated explicitly, not left for the model to
    notice. Silence about a missing field is how a model fills it in."""
    model = fake("Hi — saw your Kubota tractor. Open to consigning it?")
    drafter().draft(BARE, 70, [])
    user = model.calls[0]["user"]
    assert "EXPLICITLY UNKNOWN" in user
    assert "asking price is unknown" in user
    assert "year is unknown" in user
    assert "no record of any price change" in user


def test_score_and_reasons_are_never_sent_to_the_model(fake):
    """The score is an internal ranking. The reason strings are internal
    prose that has already once been mistaken for fact about a listing."""
    model = fake("Hi — saw your 2013 John Deere 7215R. Open to consigning it?")
    drafter().draft(COMPLETE, 74, ["No price history for age/drop analysis",
                                   "Est. buyer's premium $3,495"])
    user = model.calls[0]["user"]
    assert "74" not in user
    assert "premium" not in user.lower()
    assert "age/drop" not in user.lower()


# --- 6. degradation ----------------------------------------------------

def test_missing_key_falls_back_and_does_not_raise(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    result = drafter().draft(COMPLETE, 70, [])
    assert result.source == SOURCE_TEMPLATE
    assert TEMPLATE_MARKER in result.text
    assert "OPENAI_API_KEY" in result.reason


def test_api_error_falls_back_and_does_not_raise(fake):
    fake(RuntimeError("503 upstream unavailable"))
    result = drafter().draft(COMPLETE, 70, [])
    assert result.source == SOURCE_TEMPLATE
    assert "503" in result.reason


def test_timeout_falls_back(fake):
    fake(TimeoutError("timed out after 30s"))
    assert drafter().draft(COMPLETE, 70, []).source == SOURCE_TEMPLATE


def test_the_fallback_is_labelled_in_its_own_text():
    """An operator scanning the CRM must see it without checking a field."""
    assert TEMPLATE_MARKER in template_draft(collect_facts(COMPLETE))


def test_the_fallback_makes_no_listing_specific_claim():
    """It may quote the seller's own title back — that is their words, not
    a claim. It may not assert anything the system derived: no hours, no
    price, no price change, no value judgement, no offer."""
    text = template_draft(collect_facts(COMPLETE)).lower()
    assert COMPLETE["title"].lower() in text          # the seller's own words
    for banned in ("8817", "69,900", "69900", "dropped", "reduced",
                   "worth", "cash", "offer", "market"):
        assert banned not in text


def test_worth_a_conversation_is_not_valuation_language():
    """A guard that rejects ordinary English gets loosened wholesale by
    the next person who trips over it. Keep it precise."""
    facts = collect_facts(COMPLETE)
    validate_draft("Might be worth a conversation if you are open to it.", facts)
    validate_draft("Worth talking through if private sale is slow.", facts)
    with pytest.raises(DraftRejected, match="valuation language"):
        validate_draft("Honestly it is worth more than you are asking.", facts)
    with pytest.raises(DraftRejected, match="valuation language"):
        validate_draft("That machine is worth north of what you listed.", facts)


def test_the_fallback_itself_passes_validation():
    """The degraded path must obey the same content rules as the model."""
    for listing in (COMPLETE, BARE):
        facts = collect_facts(listing)
        validate_draft(template_draft(facts), facts)


def test_a_valid_draft_is_returned_with_source_model(fake):
    fake("Hi — saw your 2013 John Deere 7215R. Open to consigning it?")
    result = drafter().draft(COMPLETE, 70, [])
    assert result.source == SOURCE_MODEL
    assert result.generated is True
    assert result.attempts == 1


def test_one_rejection_then_a_clean_draft_succeeds(fake):
    model = fake("Would you consider $50,000 cash?",
                 "Hi — saw your 2013 John Deere 7215R. Open to consigning it?")
    result = drafter().draft(COMPLETE, 70, [])
    assert result.source == SOURCE_MODEL
    assert result.attempts == 2
    # The retry is told exactly what was wrong, not merely asked again.
    assert "REJECTED" in model.calls[1]["user"]
    assert "buying language" in model.calls[1]["user"]


def test_generation_stops_after_max_attempts(fake):
    """Each attempt is billed. A model that broke a hard rule twice with
    the violation fed back will not comply on the third try."""
    model = fake("Would you consider $50,000 cash?", "We'd pay cash today.")
    result = drafter().draft(COMPLETE, 70, [])
    assert result.source == SOURCE_TEMPLATE
    assert len(model.calls) == 2


def test_empty_model_output_is_rejected():
    with pytest.raises(DraftRejected, match="empty"):
        validate_draft("   ", collect_facts(COMPLETE))


def test_an_overlong_draft_is_rejected():
    with pytest.raises(DraftRejected, match="limit"):
        validate_draft("consign " * 200, collect_facts(COMPLETE))


# --- 7. the interface the rest of the system uses ----------------------

def test_generate_draft_still_returns_a_string(fake):
    fake("Hi — saw your 2013 John Deere 7215R. Open to consigning it?")
    text = drafter().generate_draft(COMPLETE, 70, [])
    assert isinstance(text, str)


def test_draft_result_stringifies_to_its_text():
    result = DraftResult("hello", SOURCE_MODEL)
    assert str(result) == "hello"


def test_no_class_named_mock_survives_in_the_drafting_module():
    """A stub named Mock* in delivered source tells the next engineer the
    feature was never finished. There is no longer one."""
    names = [n for n in dir(drafting) if n.lower().startswith("mock")]
    assert names == []


def test_there_is_no_send_path():
    """Drafts are reviewed by a human. Nothing in this module transmits."""
    import inspect

    source = inspect.getsource(drafting)
    for banned in ("smtplib", "sendmail", "send_message", "requests.post",
                   "messenger"):
        assert banned not in source


def test_comma_grouped_numbers_do_not_leak_fragments():
    """A title containing "8,817 Hr" must permit "8817" and "8,817" — but
    NOT the fragments "8" and "817". Tokenising the title on \\d+ would
    quietly license a draft citing "817 hours", which is a fact about
    nothing."""
    listing = dict(BARE, title="2013 John Deere 7215R – 8,817 Hr MFWD")
    permitted = set(allowed_numbers(collect_facts(listing)))
    assert {"2013", "8817", "7215"} <= permitted
    assert "817" not in permitted
    facts = collect_facts(listing)
    validate_draft("Your 7215R with 8,817 hours.", facts)
    with pytest.raises(DraftRejected, match="not a fact"):
        validate_draft("Your 7215R with 817 hours.", facts)
