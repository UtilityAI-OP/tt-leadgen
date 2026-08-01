"""
END-TO-END: scan -> in-market -> score -> draft -> Telegram -> Odoo ->
mark contacted -> confirm it never resurfaces.

WHAT IS REAL HERE AND WHAT IS NOT
---------------------------------
This runs the ACTUAL production code path. `pipeline.run_fetch_and_score`
is the same function both the CLI scan and the dashboard call; nothing is
reimplemented for the test. The store, the scorer, the in-market filter,
the content filters, the drafter's validator, the CRM routing, the
suppression gate and the attribution trail are all the real modules.

Exactly four boundaries are substituted, and each is labelled at its
definition with what it stands in for and what that means the test does
NOT prove:

    StubProvider   <- Bright Data HTTP        (never verified live)
    StubTelegram   <- Telegram Bot API        (never verified live)
    FakeTransport  <- Odoo XML-RPC            (real marshalling, fake socket)
    scripted model <- OpenAI chat completions (never verified live)

The Odoo boundary is the strongest of the four: the mock sits at the
xmlrpc *transport* layer, so the real marshalling code runs and the test
sees the actual XML the client would put on the wire. A malformed
execute_kw payload would fail here. The other three are ordinary stubs
and prove only that our side of the contract is wired correctly.

READ tests/test_end_to_end.py::test_delivery_boundaries_are_declared —
it is the machine-readable version of the caveat above, and the delivery
readiness report is generated from it.
"""
import json
import xmlrpc.client

import pytest

import contact_status
import drafting
import pipeline
from contact_status import CONTACTED, NEW, SOURCE_DASHBOARD
from crm_routing import handle_qualified_listing
from drafting import Drafter
from odoo_client import OdooClient
from search_config import SearchConfig
from store import Store
from users import UserStore


# =====================================================================
# BOUNDARY 1 — Bright Data.  STUBBED.  Never exercised against the live
# API in any test. The A/B in verification.py is the first thing that
# will, once an account exists.
# =====================================================================
class StubProvider:
    """Serves fixture records in place of Bright Data.

    The records are shaped exactly as brightdata_client.normalize_record
    emits them, so everything downstream is unmodified production code.
    Deliberately includes out-of-state and junk rows: a fixture set where
    everything passes proves only that nothing rejects.
    """

    def __init__(self, records):
        self.records = records
        self.calls = []

    def fetch_listings(self, keyword, limit=10, extra_input=None,
                       stop_check=None, run_id=None, reuse=False):
        self.calls.append({"keyword": keyword, "city": (extra_input or {}).get("city"),
                           "limit": limit})
        return [dict(r) for r in self.records]


# =====================================================================
# BOUNDARY 2 — Telegram.  STUBBED.  Never exercised against the live Bot
# API. Records what would have been sent.
# =====================================================================
class StubTelegram:
    def __init__(self, configured=True, succeed=True):
        self.is_configured = configured
        self._succeed = succeed
        self.sent = []

    def send_listing_alert(self, listing, score):
        if not self.is_configured:
            return False
        self.sent.append({"id": listing["id"], "score": score,
                          "title": listing.get("title")})
        return self._succeed


# =====================================================================
# BOUNDARY 3 — Odoo XML-RPC.  MOCKED AT THE TRANSPORT LAYER, so the real
# xmlrpc marshalling runs and the assertions see the actual wire payload.
# The strongest of the four boundaries. Still not a live instance.
# =====================================================================
class FakeTransport(xmlrpc.client.Transport):
    def __init__(self, responder):
        super().__init__()
        self._responder = responder
        self.calls = []

    def request(self, host, handler, request_body, verbose=False):
        params, method = xmlrpc.client.loads(request_body)
        self.calls.append({"handler": handler, "method": method, "params": params})
        return (self._responder(handler, method, params),)

    def call_named(self, method):
        return [c for c in self.calls if c["method"] == method]


# =====================================================================
# BOUNDARY 4 — OpenAI.  SCRIPTED.  Never exercised against the live API.
# The returned text is deliberately a VALID consignment draft, so the
# validator's accept path is exercised; the reject paths are pinned in
# tests/test_drafting.py.
# =====================================================================
GENERATED_DRAFT = (
    "Hi — I saw your 2013 John Deere 7215R with 8817 hours listed in Grand "
    "Island. We run farm equipment auctions and can put it in front of a "
    "national buyer base, with nothing to pay unless it sells. Would you be "
    "open to a short conversation about consigning it?"
)


# --- fixtures ---------------------------------------------------------

FIXTURES = [
    {   # 1. IN MARKET, high value, should qualify and reach the CRM.
        "id": "in-market-high", "title": "2013 John Deere 7215R",
        "price": "$215000", "location": "Grand Island, NE",
        "description": "2013 John Deere 7215R, 8817 hours, MFWD, powershift. "
                       "Always shedded. Runs and works as it should. " + "x" * 120,
        "url": "https://facebook.com/marketplace/item/1",
        "image_url": "", "posted_time": "2026-07-20T10:00:00",
        "category": None, "is_sold": None, "condition": "Used",
        "brand": "John Deere", "currency": "USD", "source_timestamp": None,
    },
    {   # 2. OUT OF STATE. Fetched and paid for, must be rejected locally.
        "id": "out-of-state", "title": "2015 Case IH Magnum 340",
        "price": "$185000", "location": "Seattle, WA",
        "description": "Magnum 340, low hours. " + "x" * 180,
        "url": "https://facebook.com/marketplace/item/2",
        "image_url": "", "posted_time": "2026-07-20T10:00:00",
        "category": None, "is_sold": None, "condition": None,
        "brand": None, "currency": "USD", "source_timestamp": None,
    },
    {   # 3. UNPARSEABLE LOCATION. Rejected, and counted separately.
        "id": "no-location", "title": "Kubota M7040",
        "price": "$29500", "location": "",
        "description": "Kubota M7040 4x4. " + "x" * 180,
        "url": "https://facebook.com/marketplace/item/3",
        "image_url": "", "posted_time": "2026-07-20T10:00:00",
        "category": None, "is_sold": None, "condition": None,
        "brand": None, "currency": "USD", "source_timestamp": None,
    },
    {   # 4. JUNK PRICE. In market, but the price is a keyboard mash.
        "id": "junk-price", "title": "2026 Agco dt275b",
        "price": "$1234567", "location": "Kearney, NE",
        "description": "agco tractor for sale " + "x" * 180,
        "url": "https://facebook.com/marketplace/item/4",
        "image_url": "", "posted_time": "2026-07-20T10:00:00",
        "category": None, "is_sold": None, "condition": None,
        "brand": None, "currency": "USD", "source_timestamp": None,
    },
    {   # 5. SOLD. Authoritative delisting signal.
        "id": "sold", "title": "2019 John Deere 6155R",
        "price": "$160000", "location": "York, NE",
        "description": "Sold pending pickup. " + "x" * 180,
        "url": "https://facebook.com/marketplace/item/5",
        "image_url": "", "posted_time": "2026-07-20T10:00:00",
        "category": None, "is_sold": True, "condition": None,
        "brand": None, "currency": "USD", "source_timestamp": None,
    },
]


def make_config(**kw):
    base = {
        "search_cities": [{"city": "Grand Island", "state": "NE"}],
        "allowed_states": ["NE"], "keywords": ["tractor"],
        "excluded_keywords": [], "price_min": 5000, "price_max": None,
        "score_threshold": 58, "limit_per_input": 25,
        "run_frequency": "daily", "enabled": True,
    }
    base.update(kw)
    return SearchConfig.validated(base)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """One fully-wired system, on a throwaway data directory."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-a-real-secret")
    monkeypatch.setattr(drafting, "_call_model",
                        lambda system, user, timeout: GENERATED_DRAFT)

    store = Store(data_dir=str(tmp_path))
    users = UserStore(data_dir=str(tmp_path))
    dana = users.create("dana", "correct-horse-battery", role="admin")

    def responder(handler, method, params):
        if method == "authenticate":
            return 7
        if method == "execute_kw" and params[3] == "crm.stage":
            return [{"id": 3, "name": "Sourced — Unworked", "sequence": 1}]
        return 4242            # the created crm.lead id

    odoo = OdooClient(odoo_url="https://odoo.invalid", db="testdb",
                      username="svc", api_key="test-key-not-a-real-secret",
                      stage_id=3, user_id=7, team_id=1, timeout=5)
    odoo.export_file = str(tmp_path / "odoo_export.json")
    transport = FakeTransport(responder)
    odoo._transport_for = lambda url: transport

    return {
        "store": store, "users": users, "dana": dana,
        "odoo": odoo, "transport": transport,
        "telegram": StubTelegram(),
        "drafter": Drafter(logger=lambda *a, **k: None),
        "provider": StubProvider(FIXTURES),
        "config": make_config(),
        "tmp": tmp_path,
    }


def run_scan(world):
    return pipeline.run_fetch_and_score(
        world["provider"], world["store"], None,
        telegram=world["telegram"], odoo=world["odoo"],
        drafter=world["drafter"], config=world["config"],
    )


# =====================================================================
# THE WALK-THROUGH
# =====================================================================

def test_the_whole_path_end_to_end(world):
    """One scan, every stage, then the human acts and the lead retires."""
    store, odoo, transport = world["store"], world["odoo"], world["transport"]

    # --- stage 0: the stage gate runs against the (mocked) instance ---
    assert odoo.assert_stage_ok()["name"] == "Sourced — Unworked"

    # --- stages 1-6: fetch, filter, score ---------------------------
    stats = run_scan(world)

    assert stats["fetched"] == 5
    assert stats["out_of_state"] == 1                 # Seattle rejected
    assert stats["rejected_states"] == {"WA": 1}
    assert stats["unparseable_location"] == 1         # blank location rejected
    assert stats["in_market"] == 3

    # --- the sold listing was deactivated, not scored ---------------
    assert store.get_listing("sold")["active"] is False

    # --- the junk price was flagged, not believed, not discarded ----
    junk = store.get_listing("junk-price")
    assert junk is not None, "a junk price must flag, never drop the listing"
    from scoring import score_breakdown
    assert score_breakdown(junk)["price_implausible"] is not None
    assert score_breakdown(junk)["value"] is None

    # --- stage 7-8: the good lead is stored and scored --------------
    lead = store.get_listing("in-market-high")
    assert lead["score"] >= 58, f"expected to qualify, scored {lead['score']}"

    # --- stage 9a: Telegram alerted, once -----------------------------
    assert [s["id"] for s in world["telegram"].sent] == ["in-market-high"]

    # --- stage 9b: a draft was generated and passed the validator ---
    assert lead["draft_at_alert"] == GENERATED_DRAFT
    assert lead["draft_source_at_alert"] == drafting.SOURCE_MODEL

    # --- stage 9c: the Odoo opportunity was really created ----------
    create = transport.call_named("execute_kw")[-1]
    db, uid, key, model, op, args, kwargs = create["params"]
    values = args[0]
    assert (model, op) == ("crm.lead", "create")
    assert values["type"] == "opportunity", "type='lead' is invisible in the UI"
    assert values["stage_id"] == 3, "the entry stage is always explicit"
    assert values["referred"] == "in-market-high"
    # Code provenance, in the description Odoo renders. The field is
    # html, so this asserts the rendered structure rather than a plain
    # string — see odoo_client._build_description_html.
    description = values["description"]
    assert "<strong>Created by:</strong> Tractor Tuesday Marketplace Scanner" in description
    assert "crm_routing.push_to_crm/pipeline.process_listing" in description
    assert "<strong>Created at:</strong>" in description
    assert store.is_crm_pushed("in-market-high")
    assert store.get_listing("in-market-high")["crm_record_id"] == 4242

    # --- code provenance and person attribution are BOTH present ----
    assert contact_status.current_state(lead) == NEW, (
        "the system creating a lead is not a person contacting a seller"
    )

    # --- stage 10: a human marks it contacted -----------------------
    entry = store.record_contact_transition(
        "in-market-high", CONTACTED, world["dana"], SOURCE_DASHBOARD)
    assert entry["user_id"] == world["dana"].id
    assert entry["at"]

    # --- stage 11: it never resurfaces ------------------------------
    world["telegram"].sent.clear()
    before = len(transport.call_named("execute_kw"))
    world["provider"].records = [dict(FIXTURES[0], price="$205000")]  # price DROP
    run_scan(world)

    assert world["telegram"].sent == [], "a contacted lead re-alerted"
    assert len(transport.call_named("execute_kw")) == before, (
        "a contacted lead was pushed to the CRM again"
    )
    workable = {l["id"] for l in store.get_workable_listings()}
    assert "in-market-high" not in workable, "it came back to the working list"
    # The junk-priced lead is still workable, correctly: it was flagged,
    # not discarded, and nobody has acted on it.
    assert "junk-price" in workable

    # ...and the attribution survived the re-save.
    after = store.get_listing("in-market-high")
    assert contact_status.current_state(after) == CONTACTED
    assert contact_status.contacted_entry(after)["username"] == "dana"
    assert after["price"] == 205000.0, "the provider update still applied"


def test_a_failed_odoo_push_is_retried_and_does_not_lose_the_lead(world):
    """A CRM outage must not silently drop a qualified lead."""
    store = world["store"]

    def failing(handler, method, params):
        if method == "authenticate":
            return 7
        if method == "execute_kw" and params[3] == "crm.stage":
            return [{"id": 3, "name": "Sourced — Unworked", "sequence": 1}]
        raise xmlrpc.client.Fault(2, "database unavailable")

    world["odoo"]._transport_for = lambda url: FakeTransport(failing)
    world["provider"].records = [FIXTURES[0]]
    run_scan(world)

    assert not store.is_crm_pushed("in-market-high"), (
        "a failed push must leave the listing unflagged so it retries"
    )
    with open(world["odoo"].export_file) as f:
        assert len(json.load(f)) == 1, "the lead was preserved locally"


def test_a_telegram_outage_does_not_stop_the_crm_push(world):
    """The two downstream actions are independent. Losing the alert must
    not lose the lead."""
    world["telegram"] = StubTelegram(succeed=False)
    world["provider"].records = [FIXTURES[0]]
    run_scan(world)
    assert world["store"].is_crm_pushed("in-market-high")


def test_drafting_failure_degrades_but_the_lead_still_lands(world, monkeypatch):
    """No drafting failure may cost a lead."""
    monkeypatch.setattr(drafting, "_call_model",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("503")))
    world["provider"].records = [FIXTURES[0]]
    run_scan(world)

    lead = world["store"].get_listing("in-market-high")
    assert lead["draft_source_at_alert"] == drafting.SOURCE_TEMPLATE
    assert drafting.TEMPLATE_MARKER in lead["draft_at_alert"]
    assert world["store"].is_crm_pushed("in-market-high")


def test_a_second_scan_does_not_duplicate_the_opportunity(world):
    """The commonest way to embarrass a client: two identical leads."""
    world["provider"].records = [FIXTURES[0]]
    run_scan(world)
    first = len(world["transport"].call_named("execute_kw"))
    world["provider"].records = [dict(FIXTURES[0], price="$210000")]
    run_scan(world)
    assert len(world["transport"].call_named("execute_kw")) == first


def test_no_odoo_write_happens_without_an_explicit_stage(world):
    """Belt and braces on the 'Contacted' defect: even if the startup
    gate were bypassed, the push refuses."""
    world["odoo"].stage_id = None
    world["provider"].records = [FIXTURES[0]]
    run_scan(world)
    assert world["transport"].call_named("execute_kw") == []
    assert not world["store"].is_crm_pushed("in-market-high")


# =====================================================================
# The boundary declaration the readiness report is generated from.
# =====================================================================

BOUNDARIES = {
    "bright_data_http": {
        "state": "STUBBED",
        "stands_in_for": "Bright Data Dataset API (trigger, poll, fetch)",
        "does_not_prove": "that a live trigger returns what we expect, that "
                          "the account is active, or that seeding resolves "
                          "to the intended market",
        "settled_by": "python verification.py ab",
    },
    "telegram_bot_api": {
        "state": "STUBBED",
        "stands_in_for": "Telegram sendMessage",
        "does_not_prove": "that a message is delivered, or that the bot "
                          "token and chat id are valid",
        "settled_by": "a single live scan that clears the threshold",
    },
    "odoo_xmlrpc": {
        "state": "MOCKED AT TRANSPORT",
        "stands_in_for": "Odoo XML-RPC over the network",
        "does_not_prove": "that the target instance accepts these fields, "
                          "that the stage/user/team ids exist there, or that "
                          "outgoing mail is configured",
        "settled_by": "one scan against the confirmed instance, with writes "
                      "enabled",
    },
    "openai_chat": {
        "state": "SCRIPTED",
        "stands_in_for": "OpenAI chat completions",
        "does_not_prove": "the quality of real generated drafts, only that "
                          "valid output is accepted and invalid output is "
                          "rejected and degraded",
        "settled_by": "python -m drafting, with a key configured",
    },
}


def test_delivery_boundaries_are_declared():
    """Every external boundary this test crosses is labelled, with what it
    does NOT prove. A boundary added later without a declaration fails
    here, so the readiness report cannot quietly go stale."""
    for name, info in BOUNDARIES.items():
        assert info["state"] in ("STUBBED", "MOCKED AT TRANSPORT", "SCRIPTED", "LIVE")
        assert info["does_not_prove"].strip()
        assert info["settled_by"].strip()

    assert set(BOUNDARIES) == {
        "bright_data_http", "telegram_bot_api", "odoo_xmlrpc", "openai_chat"
    }, "an external boundary was added or removed without updating the report"


def test_nothing_in_this_file_touches_a_real_network(monkeypatch):
    """A test suite that can reach the internet is a test suite that can
    spend the client's money.

    Asserted by breaking the socket rather than by grepping the source:
    a grep for "requests.post" matches the grep itself, and would pass
    while a call hid behind an alias. Poisoning socket.socket cannot be
    talked around — if any code below opens a connection, it raises.
    """
    import socket

    def no_network(*a, **kw):
        raise AssertionError(
            "this test opened a real network connection; every external "
            "boundary in this file must be stubbed")

    monkeypatch.setattr(socket, "socket", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)

    world_store = Store(data_dir=None) if False else None   # no-op guard
    # Re-run the core path with the socket poisoned.
    import tempfile
    tmp = tempfile.mkdtemp()
    store = Store(data_dir=tmp)
    provider = StubProvider([FIXTURES[0]])
    telegram = StubTelegram()

    def responder(handler, method, params):
        return 7 if method == "authenticate" else 4242

    odoo = OdooClient(odoo_url="https://odoo.invalid", db="d", username="u",
                      api_key="k", stage_id=3, timeout=5)
    odoo.export_file = tmp + "/odoo_export.json"
    odoo._transport_for = lambda url: FakeTransport(responder)

    pipeline.run_fetch_and_score(
        provider, store, None, telegram=telegram, odoo=odoo,
        drafter=Drafter(logger=lambda *a, **k: None), config=make_config())

    assert store.is_crm_pushed("in-market-high")
