"""
Outreach draft generation.

WHAT THIS PRODUCES
------------------
A short opening message to a private seller, proposing that they CONSIGN
their machine to the client's auction. One per qualified listing, drafted
for a human to read, edit and send by hand. There is no send path here and
none should be added — see docs/HANDOVER_SOURCE.md section 12.5.

WHAT REPLACED WHAT
------------------
This module used to contain `MockOpenAI`: a class that, despite its name,
made no model call at all. It selected one of three fixed strings via
`random.choice`. The signed scope promises "a tailored opening message
generated for each qualified listing", and a stub named Mock* in delivered
source tells the next engineer the feature was abandoned. It has been
replaced with a real model call, not renamed.

THE THREE FAILURE CLASSES THIS GUARDS
-------------------------------------
This system has already sent, or come within one flag of sending, each of
these. They are not hypothetical.

  1. FABRICATED PRICE HISTORY. A draft told sellers "I noticed the price
     recently dropped" because the code matched the substring "drop"
     inside the reason string "No price history for age/drop analysis".
     Listings with no price history at all were told their price had
     fallen.

  2. FABRICATED VALUATION. Drafts quoted an "estimated value" produced by
     a 16-row hand-typed lookup table, under a third party's real
     trademark. A farmer reading it would reasonably have believed the
     machine had been appraised against dealer transaction data. It had
     been appraised against nothing. 19 archived listings would have sent
     that message; suppression stamps stopped 18 of them.

  3. A BUYING OFFER. The client runs an auction marketplace. It does not
     buy equipment. A draft in the QA CRM offers a seller cash for their
     machine — a commitment the client cannot honour, made in their name.

So a draft is not trusted because the prompt asked nicely. Every generated
draft is VALIDATED after generation (`validate_draft`) and rejected if it
contains buying language, valuation language, a price-change claim the
listing does not support, or any number that is not a fact on the listing.
A rejected draft is regenerated once with the violation fed back; a second
failure falls through to the labelled template.

MISSING FIELDS ARE OMITTED, NEVER FILLED
----------------------------------------
`collect_facts()` returns only what is actually present on the listing. A
missing year, missing hours or missing price history produces no clause at
all — not a hedge, not an estimate, not "recent model". The model is given
the facts and told, in the system prompt and structurally by their
absence, that there is nothing else.

DEGRADATION
-----------
No drafting failure may take down a scan. A missing key, a missing SDK, an
API error, a timeout, or two failed validations all resolve to the
TEMPLATE fallback: a generic message that makes no listing-specific claim
beyond the title, clearly labelled as not generated. The result carries
`source="template"`, which is stamped on the stored record, so nobody can
mistake a fallback for a tailored draft.

See tests/test_drafting.py and tests/test_draft_no_false_drop_claim.py.
"""
import json
import re
from typing import Dict, List, Optional

import settings
from scoring import (has_recent_price_drop, has_any_price_drop,
                     implausible_price)

# Provider is OpenAI because that is what the signed scope and the
# credential registry specify. The call is isolated in `_call_model()` —
# swapping providers means rewriting that one function, not this module.
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_TIMEOUT = 30.0
MAX_DRAFT_CHARS = 700

SOURCE_MODEL = "model"
SOURCE_TEMPLATE = "template"

# Stamped on a fallback draft, in the text itself. It is deliberately
# visible: an operator glancing at the CRM must be able to tell a
# generated draft from a canned one without checking a field.
TEMPLATE_MARKER = "[template — not generated; review before sending]"


class DraftResult:
    """A draft plus how it was produced.

    `source` is the load-bearing field. It is stamped onto the stored
    listing so that "was this tailored to the machine, or is it the
    fallback?" is answerable later, from the record, by someone who was
    not there.
    """

    def __init__(self, text: str, source: str, model: Optional[str] = None,
                 reason: Optional[str] = None, attempts: int = 0):
        self.text = text
        self.source = source
        self.model = model
        # Why the fallback was used, when it was. None on a clean
        # generation.
        self.reason = reason
        self.attempts = attempts

    @property
    def generated(self) -> bool:
        return self.source == SOURCE_MODEL

    def to_dict(self) -> Dict:
        return {"text": self.text, "source": self.source, "model": self.model,
                "reason": self.reason, "attempts": self.attempts}

    def __str__(self) -> str:      # so existing string call sites keep working
        return self.text


# --- facts -------------------------------------------------------------

def collect_facts(listing: Dict) -> Dict:
    """Everything the draft is allowed to reference, and nothing else.

    A field absent from the listing is absent from this dict, which is
    what makes omission the default. There is no branch anywhere below
    that substitutes a value for a missing one.

    Deliberately NOT included, at any time:
      * any estimated or market value (the model that produced one is
        deleted; see scoring.py)
      * the buyer's premium (it is the client's revenue, not the
        seller's business, and quoting it reads as a fee quote)
      * the lead score (an internal ranking; telling a seller their
        machine scored 68 is meaningless and slightly insulting)
    """
    facts: Dict = {}

    title = (listing.get("title") or "").strip()
    if title:
        facts["title"] = title

    for key in ("make", "model", "year", "hours"):
        value = listing.get(key)
        if value not in (None, "", 0):
            facts[key] = value

    # A price the scorer flagged as fabricated is withheld from the model
    # exactly as a missing one is. Quoting "$1,234,567" back at a seller
    # would be repeating a keyboard mash to them as though we had read
    # their listing carefully. See scoring.implausible_price().
    price = listing.get("price")
    if (isinstance(price, (int, float)) and price > 0
            and not implausible_price(price)):
        facts["asking_price"] = float(price)

    location = (listing.get("location") or "").strip()
    if location:
        facts["location"] = location

    condition = (listing.get("condition") or "").strip()
    if condition:
        facts["condition"] = condition

    # A price-change claim is permitted ONLY when the listing's own
    # history supports it. This is the exact condition, evaluated here,
    # once — never inferred from the prose of a score reason.
    if has_recent_price_drop(listing):
        facts["price_recently_reduced"] = True
    elif has_any_price_drop(listing):
        facts["price_reduced_previously"] = True

    days = _days_listed(listing)
    if days is not None:
        facts["days_listed"] = days

    return facts


def _days_listed(listing: Dict) -> Optional[int]:
    from datetime import datetime

    first_seen = listing.get("first_seen")
    if not first_seen:
        return None
    try:
        return (datetime.now() - datetime.fromisoformat(first_seen)).days
    except (ValueError, TypeError):
        return None


def allowed_numbers(facts: Dict) -> List[str]:
    """Every number a draft may legitimately contain, as bare digits.

    The anti-fabrication check compares digit runs in the generated text
    against this set. If the model writes "3,200 hours" for a listing
    whose hours are unknown, "3200" is not in here and the draft is
    rejected — which catches invented specifications generically, rather
    than by maintaining a list of spec words to look for.
    """
    allowed = set()

    def add(value):
        if value is None:
            return
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        text = str(value)
        allowed.add(re.sub(r"[^0-9]", "", text))

    add(facts.get("year"))
    add(facts.get("hours"))
    add(facts.get("days_listed"))
    price = facts.get("asking_price")
    if price is not None:
        add(price)
        add(int(price))

    # Any number appearing in the seller's own title or model designation
    # is fair game — it is the seller's own words being quoted back.
    #
    # Tokenised with the SAME pattern validate_draft() uses, so "8,817"
    # in a title contributes "8817" and not the fragments "8" and "817".
    # Splitting on \d+ here would quietly permit a draft to cite "817
    # hours", which is not a fact about anything.
    for key in ("title", "model", "make", "location", "condition"):
        value = facts.get(key)
        if value:
            for run in re.findall(r"\d[\d,]*", str(value)):
                allowed.add(run.replace(",", ""))

    allowed.discard("")
    return sorted(allowed)


# --- validation --------------------------------------------------------

# Language that offers to BUY, or that names what the seller would
# receive. The client runs an auction; it does not purchase equipment.
# "would you consider X cash" is a real draft that reached the QA CRM.
BUYING_PATTERNS = [
    (r"\bcash\b", "offers cash"),
    (r"\bwe(?:'|’)?(?:d|ll| would| will)\s+(?:pay|buy|offer|give)\b", "offers to buy"),
    (r"\bi(?:'|’)?(?:d|ll| would| will)\s+(?:pay|buy|offer|give)\b", "offers to buy"),
    (r"\b(?:my|our|an?)\s+offer\b", "makes an offer"),
    (r"\bwould you (?:consider|take|accept)\b", "proposes a price to the seller"),
    (r"\bwe (?:buy|purchase|are buying)\b", "claims the client buys equipment"),
    (r"\binterested in (?:buying|purchasing)\b", "offers to buy"),
    (r"\bsell (?:it )?to (?:me|us)\b", "offers to buy"),
    (r"\bhow much (?:would|will) you (?:take|want)\b", "solicits a price"),
    (r"\bnet you\b|\byou(?:'|’)?d (?:get|receive|walk away with)\b",
     "states seller proceeds"),
]

# Language asserting a value, an appraisal, or a judgement about price.
# The valuation model was deleted; nothing may imply one still exists.
VALUATION_PATTERNS = [
    # "worth" only when a VALUE follows it. "Worth a conversation" and
    # "might be worth talking" are ordinary English and must stay legal —
    # a guard that bans the word outright rejects harmless drafts, and a
    # guard that rejects harmless drafts gets loosened wholesale by the
    # next person who trips over it.
    (r"\bworth\s+(?:\$|\d|more\b|less\b|about\b|around\b|roughly\b|north\b"
     r"|upwards\b|every\b|what\b|a lot\b|a good\b)",
     "asserts what the machine is worth"),
    (r"\bmarket value\b|\bfair value\b|\bbook value\b", "asserts a market value"),
    (r"\bapprais\w*", "implies an appraisal"),
    (r"\bvalu(?:ed|ation|ing)\b", "implies a valuation"),
    (r"\b(?:below|under|above|over)\s+market\b", "compares to market"),
    (r"\b(?:great|good|fair|solid)\s+(?:deal|price|value)\b", "judges the price"),
    (r"\b(?:under|over)priced\b", "judges the price"),
    (r"\bestimat\w*", "implies an estimate"),
    (r"\bcomps?\b|\bcomparable sales\b", "implies comparables"),
]

# A price-change claim. Permitted only when the facts say so.
#
# TWO LEVELS, because "the price dropped" and "the price recently dropped"
# are different assertions. A listing that fell and then rose again HAS
# dropped historically, but telling that seller their price recently came
# down is false — and it is the exact shape of the original bug, just one
# step subtler. A recency word therefore demands the stronger fact.
RECENCY_MARKERS = re.compile(
    r"\b(?:recent(?:ly)?|just|lately|now|today|this week)\b")

PRICE_CHANGE_PATTERNS = [
    r"\bprice\s+(?:has\s+)?(?:recently\s+)?(?:dropped|fell|came down|reduced|lowered)\b",
    r"\b(?:dropped|reduced|lowered|cut)\s+(?:the\s+)?price\b",
    r"\bprice\s+(?:drop|reduction|cut)\b",
    r"\brecently\s+reduced\b",
    r"\bmarked\s+(?:it\s+)?down\b",
]


class DraftRejected(Exception):
    """A generated draft violated a content rule. Carries the reason so
    the regeneration attempt can be told exactly what was wrong."""


def validate_draft(text: str, facts: Dict) -> None:
    """Raise DraftRejected unless `text` is safe to put in front of a seller.

    This runs on EVERY generated draft. The prompt asks for these rules;
    this enforces them. A model that follows instructions 99% of the time
    still writes a fabricated appraisal one message in a hundred, and
    these messages go to real farmers under the client's name.
    """
    if not text or not text.strip():
        raise DraftRejected("empty draft")

    if len(text) > MAX_DRAFT_CHARS:
        raise DraftRejected(
            f"draft is {len(text)} characters; the limit is {MAX_DRAFT_CHARS}")

    lowered = text.lower()

    for pattern, why in BUYING_PATTERNS:
        if re.search(pattern, lowered):
            raise DraftRejected(
                f"contains buying language ({why}). The client runs an auction "
                "marketplace and never purchases equipment. Propose consignment "
                "only, and never name a price the seller would receive.")

    for pattern, why in VALUATION_PATTERNS:
        if re.search(pattern, lowered):
            raise DraftRejected(
                f"contains valuation language ({why}). No valuation of any kind "
                "exists in this system and none may be implied.")

    claims_change = any(re.search(p, lowered) for p in PRICE_CHANGE_PATTERNS)
    if claims_change:
        ever_reduced = (facts.get("price_recently_reduced")
                        or facts.get("price_reduced_previously"))
        if not ever_reduced:
            raise DraftRejected(
                "claims the price changed, but this listing has no price "
                "history showing a reduction. Never assert a price change "
                "that did not happen.")
        if (RECENCY_MARKERS.search(lowered)
                and not facts.get("price_recently_reduced")):
            raise DraftRejected(
                "claims the price changed RECENTLY, but the most recent "
                "change on this listing was not a reduction. The price fell "
                "at some earlier point and has since gone back up; saying it "
                "recently came down is false. Drop the recency, or drop the "
                "claim.")

    # Anti-fabrication: every digit run in the draft must be a fact.
    permitted = set(allowed_numbers(facts))
    for run in re.findall(r"\d[\d,]*", text):
        bare = run.replace(",", "")
        if bare not in permitted:
            raise DraftRejected(
                f"contains the number {run!r}, which is not a fact on this "
                "listing. Use only the values supplied; omit anything unknown "
                "rather than estimating it.")


# --- the model call ----------------------------------------------------

SYSTEM_PROMPT = """\
You write short opening messages to private sellers of used farm equipment \
on behalf of an auction marketplace.

WHAT THE BUSINESS IS. The company runs auctions. It earns a commission when \
a machine sells. It DOES NOT BUY EQUIPMENT and has no inventory. You are \
proposing that the seller CONSIGN their machine to an upcoming auction, \
where it is exposed to a national buyer base and they pay nothing unless it \
sells.

ABSOLUTE RULES. Breaking any one of these makes the message unusable:

1. NEVER offer to buy the machine, name a price you would pay, ask what the \
   seller would take, or state what the seller would receive. No cash offers. \
   No numbers you invent.
2. NEVER state or imply what the machine is worth. No valuations, no \
   appraisals, no market comparisons, no "great deal", no "priced below \
   market". You have not valued anything and must not suggest otherwise.
3. USE ONLY THE FACTS SUPPLIED BELOW. If a fact is not in the list, it is \
   unknown — omit the clause entirely. Do not estimate hours, do not guess a \
   year, do not describe condition you were not told about, do not invent \
   specifications. Every number you write must appear in the supplied facts.
4. ONLY mention a price reduction if the facts explicitly say the price was \
   reduced. If they do not, the price has never changed as far as you know.
5. Do not quote or mention the asking price back to the seller unless it \
   reads naturally as referring to their own listing. Never characterise it.

STYLE. Two to four sentences. Plain, direct, and specific to this machine — \
the way one person who knows equipment writes to another. No exclamation \
marks, no marketing voice, no emoji, no subject line, no signature, no \
placeholder like [Name]. Open by referring to the actual machine. Close with \
a low-pressure question.

Return only the message text."""


def build_user_prompt(facts: Dict) -> str:
    """The facts, and nothing else.

    Rendered as JSON rather than prose so that absence is unmistakable:
    a key that is not there was not supplied, and there is no sentence
    structure implying something ought to fill it.
    """
    lines = [
        "Write the opening message for this listing.",
        "",
        "FACTS (this is the complete set; anything not here is unknown):",
        json.dumps(facts, indent=2, sort_keys=True),
    ]
    notes = []
    if "asking_price" not in facts:
        notes.append("- The asking price is unknown. Do not mention a price.")
    if "year" not in facts:
        notes.append("- The year is unknown. Do not state or guess an age.")
    if "hours" not in facts:
        notes.append("- The hours are unknown. Do not mention hours.")
    if not facts.get("price_recently_reduced") and not facts.get("price_reduced_previously"):
        notes.append("- There is no record of any price change. Do not mention one.")
    if notes:
        lines += ["", "EXPLICITLY UNKNOWN — omit these entirely:"] + notes
    return "\n".join(lines)


def _model_name() -> str:
    return settings.get("OPENAI_MODEL", DEFAULT_MODEL)


def _call_model(system: str, user: str, timeout: float) -> str:
    """One model call. The only provider-specific code in this module.

    Raises on any failure — the caller converts that into the template
    fallback. Deliberately does not retry internally: retry policy is the
    caller's, and lives next to the validation loop that shares it.
    """
    api_key = settings.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY is not set — see the Setup page. Drafts will use "
            "the labelled template until it is configured.")

    try:
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError(
            "the `openai` package is not installed (pip install -r "
            "requirements.txt)") from exc

    client = OpenAI(api_key=api_key, timeout=timeout)
    response = client.chat.completions.create(
        model=_model_name(),
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": user}],
        temperature=0.7,
        max_tokens=300,
    )
    return (response.choices[0].message.content or "").strip()


# --- the fallback ------------------------------------------------------

def template_draft(facts: Dict) -> str:
    """The degraded path: no model, no listing-specific claims.

    References the machine by the seller's own title and says nothing
    else about it. It is labelled in the text so that a human reading the
    CRM sees immediately that this was not tailored.
    """
    title = facts.get("title") or "your machine"
    return (
        f"Hi — I saw your listing for the {title}. We run farm equipment "
        "auctions and can put it in front of a national buyer base, with "
        "nothing to pay unless it sells. Would you be open to a short "
        "conversation about consigning it?\n\n"
        f"{TEMPLATE_MARKER}"
    )


# --- the drafter -------------------------------------------------------

class Drafter:
    """Generates one outreach draft per qualified listing.

    Never raises. A drafting failure of any kind degrades to the labelled
    template, because a scan that dies because a message could not be
    written has lost the lead as well as the message.
    """

    def __init__(self, timeout: Optional[float] = None,
                 max_attempts: int = 2, logger=print):
        self.timeout = timeout if timeout is not None else float(
            settings.get("OPENAI_TIMEOUT", DEFAULT_TIMEOUT))
        # One regeneration on a validation failure, then the template. A
        # model that violated a hard rule twice with the violation fed
        # back is not going to comply on the third try, and each attempt
        # is billed to the operator.
        self.max_attempts = max_attempts
        self._log = logger

    def draft(self, listing: Dict, score: int = None,
              reasons: List[str] = None) -> DraftResult:
        """Produce a draft for `listing`.

        `score` and `reasons` are accepted for call-site compatibility and
        are deliberately NOT passed to the model: the score is an internal
        ranking, and the reasons are internal prose that has already once
        been mistaken for a statement of fact about a listing.
        """
        facts = collect_facts(listing)
        system = SYSTEM_PROMPT
        user = build_user_prompt(facts)

        last_error = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                text = _call_model(system, user, self.timeout)
            except Exception as exc:
                # Key missing, SDK missing, network, rate limit, timeout,
                # malformed response — all the same outcome.
                self._log(f"   ⚠️ Draft generation unavailable ({exc}). "
                          f"Using the labelled template for listing "
                          f"{listing.get('id')}.")
                return DraftResult(template_draft(facts), SOURCE_TEMPLATE,
                                   reason=str(exc), attempts=attempt - 1)

            try:
                validate_draft(text, facts)
            except DraftRejected as rejection:
                last_error = str(rejection)
                self._log(f"   ⚠️ Draft rejected for listing "
                          f"{listing.get('id')} (attempt {attempt}): {rejection}")
                # Feed the violation back verbatim. The next attempt is
                # told what it did, not merely asked again.
                user = (build_user_prompt(facts) + "\n\nYOUR PREVIOUS ATTEMPT "
                        f"WAS REJECTED: {rejection}\nRewrite it without that "
                        "problem. Omit anything you are unsure of.")
                continue

            return DraftResult(text, SOURCE_MODEL, model=_model_name(),
                               attempts=attempt)

        self._log(f"   ⚠️ Draft failed validation {self.max_attempts} times for "
                  f"listing {listing.get('id')} — falling back to the template. "
                  f"Last reason: {last_error}")
        return DraftResult(template_draft(facts), SOURCE_TEMPLATE,
                           reason=f"validation failed: {last_error}",
                           attempts=self.max_attempts)

    def generate_draft(self, listing: Dict, score: int = None,
                       reasons: List[str] = None) -> str:
        """String-returning wrapper, for callers that only want the text.

        Prefer `draft()` — it carries `source`, which is what tells a
        reader later whether the message was tailored or fell back.
        """
        return self.draft(listing, score, reasons).text


# --- demo --------------------------------------------------------------

DEMO_LISTINGS = [
    {
        "name": "complete listing",
        "listing": {
            "id": "demo-complete",
            "title": "2013 John Deere 7215R – 8,817 Hr MFWD – new rear tires",
            "price": 69900.0,
            "location": "Grand Island, NE",
            "description": "2013 John Deere 7215R, 8817 hours, MFWD, new rear "
                           "tires last season, 20-speed powershift, 3 remotes. "
                           "Always shedded. Runs and works as it should.",
            "make": "John Deere", "model": "7215R", "year": 2013, "hours": 8817,
            "condition": "Used",
            "first_seen": "2026-06-20T10:00:00",
            "price_history": [
                {"old_price": None, "new_price": 74900.0, "timestamp": "2026-06-20T10:00:00"},
                {"old_price": 74900.0, "new_price": 69900.0, "timestamp": "2026-07-10T10:00:00"},
            ],
        },
    },
    {
        "name": "no price history",
        "listing": {
            "id": "demo-no-history",
            "title": "2015 John Deere 6105D 4x4 tractor",
            "price": 57500.0,
            "location": "Kearney, NE",
            "description": "6105D, 4x4, cab, 105 hp. Good solid tractor.",
            "make": "John Deere", "model": "6105D", "year": 2015,
            "first_seen": "2026-07-28T10:00:00",
            "price_history": [
                {"old_price": None, "new_price": 57500.0, "timestamp": "2026-07-28T10:00:00"},
            ],
        },
    },
    {
        "name": "no year",
        "listing": {
            "id": "demo-no-year",
            "title": "Kubota M7040 tractor, 4x4, shuttle shift",
            "price": 29500.0,
            "location": "York, NE",
            "description": "Kubota M7040, four wheel drive, shuttle shift "
                           "transmission, loader ready. Selling because I "
                           "bought bigger.",
            "make": "Kubota", "model": "M7040",
            "first_seen": "2026-07-01T10:00:00",
            "price_history": [
                {"old_price": None, "new_price": 29500.0, "timestamp": "2026-07-01T10:00:00"},
            ],
        },
    },
]


def demo() -> int:
    """Generate and print a draft for each demo listing.

    Run with: python -m drafting  (or python drafting.py)

    Prints the exact facts and prompt alongside each draft, so what the
    model was given is auditable next to what it produced. Exits non-zero
    if any draft fell back, so this doubles as a smoke test of the
    credential and SDK wiring.
    """
    drafter = Drafter()
    fell_back = 0
    for case in DEMO_LISTINGS:
        facts = collect_facts(case["listing"])
        print("=" * 72)
        print(f"CASE: {case['name']}")
        print("=" * 72)
        print("FACTS PASSED TO THE MODEL:")
        print(json.dumps(facts, indent=2, sort_keys=True))
        print()
        print("NUMBERS THE DRAFT IS ALLOWED TO CONTAIN:")
        print("  " + ", ".join(allowed_numbers(facts)))
        print()
        result = drafter.draft(case["listing"], 70, [])
        print(f"SOURCE: {result.source}"
              + (f" ({result.model}, attempt {result.attempts})" if result.generated else "")
              + (f" — {result.reason}" if result.reason else ""))
        print("-" * 72)
        print(result.text)
        print("-" * 72)
        print()
        if not result.generated:
            fell_back += 1

    if fell_back:
        print(f"{fell_back} of {len(DEMO_LISTINGS)} drafts fell back to the "
              "template. Set OPENAI_API_KEY and install requirements to "
              "generate real drafts.")
        return 1
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(demo())
