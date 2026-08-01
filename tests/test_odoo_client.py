"""
OdooClient tests against a mocked XML-RPC transport.

No test here contacts a real server. The mock is installed at the
*transport* layer (xmlrpc.client.Transport.request) rather than by
replacing ServerProxy, so the real xmlrpc marshalling/unmarshalling code
still runs: the request body each test sees is the actual XML the client
would have put on the wire, and the values returned go back through the
real response path. That means these tests would catch a malformed
execute_kw payload, not just a wrong Python call.

Covered: successful create, auth failure, timeout, rejected create.
"""
import json
import socket
import xmlrpc.client

import pytest

from odoo_client import OdooClient, OdooStageError


# --- Mock transport ---------------------------------------------------

class FakeTransport(xmlrpc.client.Transport):
    """Answers XML-RPC calls from a responder function; never opens a socket.

    `responder(handler, method, params)` returns the value to marshal back,
    or raises to simulate a Fault / timeout / connection error.
    """

    def __init__(self, responder):
        super().__init__()
        self._responder = responder
        self.calls = []

    def request(self, host, handler, request_body, verbose=False):
        params, method = xmlrpc.client.loads(request_body)
        self.calls.append({"handler": handler, "method": method, "params": params})
        result = self._responder(handler, method, params)
        # xmlrpc.client unwraps a 1-tuple into the bare value, matching
        # what a real <methodResponse> single <param> produces.
        return (result,)

    def call_named(self, method):
        return [c for c in self.calls if c["method"] == method]


def make_client(tmp_path, responder):
    """A fully-configured client wired to a FakeTransport.

    Credentials are passed explicitly so the test never reads the real
    .env, and export_file is redirected into tmp_path so the JSON
    fallback can't touch the project's data/ directory.
    """
    client = OdooClient(
        odoo_url="https://odoo.invalid",
        db="testdb",
        username="tester",
        api_key="test-key-not-a-real-secret",
        timeout=5,
        # ODOO_STAGE_ID is required now: push_lead refuses to create a
        # record without one, because Odoo would otherwise assign its
        # lowest-sequence stage (typically "Contacted").
        stage_id=1,
    )
    client.export_file = str(tmp_path / "odoo_export.json")
    transport = FakeTransport(responder)
    client._transport_for = lambda url: transport  # noqa: SLF001 - test seam
    return client, transport


LISTING = {
    "id": "123456789",
    "title": "2003 New Holland TN65",
    "url": "https://example.invalid/item/123456789",
    "price": 18250.0,
    "location": "Smithville, TX",
    "first_seen": "2026-07-01T00:00:00",
    "valuation": {"value": 21000.0},
}


# --- 1. Successful create --------------------------------------------

def test_successful_create_returns_record_id_and_sends_expected_payload(tmp_path):
    def responder(handler, method, params):
        if handler.endswith("/xmlrpc/2/common") and method == "authenticate":
            return 7
        if handler.endswith("/xmlrpc/2/object") and method == "execute_kw":
            return 4242
        raise AssertionError(f"unexpected call {method} to {handler}")

    client, transport = make_client(tmp_path, responder)
    assert client.push_lead(LISTING, score=88, draft="Hi there") == 4242

    auth = transport.call_named("authenticate")[0]
    assert auth["params"][:3] == ("testdb", "tester", "test-key-not-a-real-secret")

    create = transport.call_named("execute_kw")[0]
    db, uid, key, model, op, args, kwargs = create["params"]
    assert (db, uid, model, op) == ("testdb", 7, "crm.lead", "create")
    values = args[0]
    assert values["type"] == "opportunity"
    assert "2003 New Holland TN65" in values["name"]
    # Capped buyer's premium on the SELLER'S ASKING PRICE (18250 * 5%).
    #
    # Basis changed deliberately. It used to be 5% of the in-house
    # "IronValue" estimate — but that estimate is a hardcoded make-to-value
    # table, not a market measurement (see ironvalue_client.py), so
    # expected_revenue was a percentage of a fabricated number. The asking
    # price is at least the seller's own figure. Neither is the hammer
    # price; the asking price is the better available proxy.
    assert values["expected_revenue"] == pytest.approx(912.5)
    assert values["city"] == "Smithville, TX"
    assert "Hi there" in values["description"]

    # A real create must NOT leave a fallback export behind.
    assert not (tmp_path / "odoo_export.json").exists()


def test_expected_revenue_key_is_omitted_when_there_is_no_value(tmp_path):
    """expected_revenue is a monetary field. Never marshal nil onto it —
    omit the key entirely. It is not required, so this is safe."""
    def responder(handler, method, params):
        return 7 if method == "authenticate" else 4242

    client, transport = make_client(tmp_path, responder)
    bare = {"id": "1", "title": "No price anywhere", "url": "u"}
    assert client.push_lead(bare, score=70, draft="d") == 4242

    values = transport.call_named("execute_kw")[0]["params"][5][0]
    assert "expected_revenue" not in values
    # city is likewise omitted rather than sent empty
    assert "city" not in values


# --- ownership + attribution -----------------------------------------

def test_ownership_and_attribution_are_stamped(tmp_path):
    """Ownership keeps the record out of the 'My Pipeline' blind spot;
    attribution is what makes the commission trail a query."""
    def responder(handler, method, params):
        return 7 if method == "authenticate" else 4242

    client, transport = make_client(tmp_path, responder)
    client.user_id, client.team_id = 7, 1
    client.source_id, client.medium_id, client.campaign_id = 53, 7, 1
    client.tag_ids, client.stage_id = [184, 226], 12

    assert client.push_lead(LISTING, score=88, draft="d") == 4242
    values = transport.call_named("execute_kw")[0]["params"][5][0]

    assert values["user_id"] == 7
    assert values["team_id"] == 1
    assert values["source_id"] == 53
    assert values["medium_id"] == 7
    assert values["campaign_id"] == 1
    # many2many replace-set syntax, not a bare id list. Note the tuple is
    # marshalled onto the wire as an array and arrives as a list — this
    # asserts what Odoo actually receives, not what we passed in.
    assert values["tag_ids"] == [[6, 0, [184, 226]]]
    # queryable handle back to the marketplace listing
    assert values["referred"] == "123456789"
    # The entry stage is always explicit — never left for Odoo to choose.
    assert values["stage_id"] == 12


def test_unset_attribution_ids_are_omitted_not_sent_as_none(tmp_path):
    """A fresh database (or an unconfigured deploy) must not marshal None
    onto many2one fields."""
    def responder(handler, method, params):
        return 7 if method == "authenticate" else 4242

    client, transport = make_client(tmp_path, responder)
    for attr in ("user_id", "team_id", "source_id", "medium_id",
                 "campaign_id"):
        setattr(client, attr, None)
    client.tag_ids = []
    # stage_id is NOT in that list: it is required, and an unset one is a
    # refusal rather than an omission — see the next test.

    assert client.push_lead(LISTING, score=88, draft="d") == 4242
    values = transport.call_named("execute_kw")[0]["params"][5][0]
    for key in ("user_id", "team_id", "source_id", "medium_id",
                "campaign_id", "tag_ids"):
        assert key not in values, f"{key} must be omitted when unset"


def test_an_unset_stage_refuses_to_create_rather_than_letting_odoo_choose(tmp_path):
    """The stage is the one id that must never be omitted.

    Omitting it does not leave the field blank — Odoo fills it with its
    lowest-sequence stage, which on a stock pipeline is named
    "Contacted". Every sourced lead would then assert an outreach event
    that never happened, silently, with no error anywhere. So an unset
    stage refuses the create, preserves the lead locally, and returns
    None so the next scan retries once it is configured.
    """
    def responder(handler, method, params):
        return 7 if method == "authenticate" else 4242

    client, transport = make_client(tmp_path, responder)
    client.stage_id = None

    assert client.push_lead(LISTING, score=88, draft="d") is None
    assert transport.call_named("execute_kw") == [], (
        "no record may be created without an explicit stage"
    )
    # The lead is preserved, not dropped.
    with open(client.export_file) as f:
        assert len(json.load(f)) == 1


def test_assert_stage_ok_raises_when_the_configured_stage_is_absent(tmp_path):
    """Stage ids are per-database and can be renamed or deleted by anyone
    with CRM settings access. "It was right last month" is not evidence,
    so the check runs live, every startup, and fails loudly."""
    def responder(handler, method, params):
        if method == "authenticate":
            return 7
        return [{"id": 1, "name": "New", "sequence": 1},
                {"id": 2, "name": "Contacted", "sequence": 2}]

    client, _ = make_client(tmp_path, responder)
    client.stage_id = 999

    with pytest.raises(OdooStageError) as excinfo:
        client.assert_stage_ok()
    message = str(excinfo.value)
    assert "999" in message
    # The operator is told what the valid options actually are.
    assert "New (id 1)" in message and "Contacted (id 2)" in message


def test_assert_stage_ok_passes_when_the_stage_exists(tmp_path):
    def responder(handler, method, params):
        if method == "authenticate":
            return 7
        return [{"id": 1, "name": "Sourced — Unworked", "sequence": 1}]

    client, _ = make_client(tmp_path, responder)
    client.stage_id = 1
    assert client.assert_stage_ok()["name"] == "Sourced — Unworked"


def test_create_passes_mail_suppressing_context(tmp_path):
    """Regression: assigning user_id makes Odoo send an assignment
    notification. On an instance with no sender address configured that
    raises and rolls the whole create back, blocking every lead. The
    create must carry a context that suppresses the notification."""
    def responder(handler, method, params):
        return 7 if method == "authenticate" else 4242

    client, transport = make_client(tmp_path, responder)
    client.user_id = 7
    assert client.push_lead(LISTING, score=88, draft="d") == 4242

    create = transport.call_named("execute_kw")[0]
    # execute_kw(db, uid, key, model, method, args, kwargs)
    assert len(create["params"]) == 7, "create must send a kwargs dict"
    ctx = create["params"][6]["context"]
    assert ctx["mail_auto_subscribe_no_notify"] is True
    assert ctx["mail_create_nolog"] is True


# --- description is an html field ------------------------------------

def test_description_is_html_and_escapes_listing_derived_text(tmp_path):
    """Facebook titles carry &, <, quotes and emoji. The field is html
    with sanitize=True — Odoo strips dangerous markup but will not escape
    stray text, so we must. Assert the raw characters survive intact."""
    def responder(handler, method, params):
        return 7 if method == "authenticate" else 4242

    import html as _html

    client, transport = make_client(tmp_path, responder)
    title = 'Ford 3000 & <b>Loader</b> "as-is" 🚜'
    nasty = dict(LISTING, title=title, location='Smith & Sons <TX>')
    # The draft is generated from the listing, so it carries the title's
    # characters into the description — the field we're escaping.
    draft = f'Re: {title}\nOffer <under> 5% & firm'
    assert client.push_lead(nasty, score=91, draft=draft) == 4242

    values = transport.call_named("execute_kw")[0]["params"][5][0]
    desc = values["description"]

    # Structure: real HTML line breaks, not collapsed newlines.
    assert "<br/>" in desc and "<div>" in desc
    assert "\n" not in desc

    # Escaping: injected markup is inert...
    assert "<b>Loader</b>" not in desc
    assert "<under>" not in desc
    assert "&amp;" in desc and "&lt;b&gt;Loader&lt;/b&gt;" in desc
    assert "Smith &amp; Sons &lt;TX&gt;" in desc
    # ...and the draft's own line breaks became <br/>, not lost newlines.
    assert f"Re: {_html.escape(title)}<br/>Offer &lt;under&gt; 5% &amp; firm" in desc
    # ...and unescaping round-trips back to the exact original text.
    unescaped = _html.unescape(desc)
    assert f"Re: {title}" in unescaped
    assert "Offer <under> 5% & firm" in unescaped
    assert "Smith & Sons <TX>" in unescaped

    # city and name are plain char fields — they must NOT be escaped.
    assert values["city"] == "Smith & Sons <TX>"
    assert title in values["name"]


# --- 2. Auth failure --------------------------------------------------

def test_auth_failure_falls_back_and_does_not_raise(tmp_path, capsys):
    """Odoo returns False (not a Fault) for bad credentials."""
    def responder(handler, method, params):
        if method == "authenticate":
            return False
        raise AssertionError("must not call execute_kw after failed auth")

    client, transport = make_client(tmp_path, responder)
    # None, not a record id: the lead is preserved in the JSON fallback,
    # but the caller must not mark it pushed, so the next scan retries.
    assert client.push_lead(LISTING, score=88, draft="Hi") is None
    assert transport.call_named("execute_kw") == []
    assert (tmp_path / "odoo_export.json").exists()

    out = capsys.readouterr().out
    assert "authentication failed" in out.lower()
    assert "test-key-not-a-real-secret" not in out


# --- 3. Timeout -------------------------------------------------------

@pytest.mark.parametrize("exc", [socket.timeout("timed out"), TimeoutError("timed out")])
def test_timeout_is_caught_and_reported(tmp_path, capsys, exc):
    def responder(handler, method, params):
        raise exc

    client, _ = make_client(tmp_path, responder)
    assert client.push_lead(LISTING, score=88, draft="Hi") is None
    assert "timed out" in capsys.readouterr().out.lower()


def test_unreachable_host_is_caught(tmp_path, capsys):
    def responder(handler, method, params):
        raise OSError("Name or service not known")

    client, _ = make_client(tmp_path, responder)
    assert client.push_lead(LISTING, score=88, draft="Hi") is None
    assert "connection error" in capsys.readouterr().out.lower()


# --- 4. Rejected create ----------------------------------------------

def test_rejected_create_is_logged_and_lead_is_not_lost(tmp_path, capsys):
    """Odoo raises a Fault when a required field is missing or a
    validation rule rejects the record."""
    def responder(handler, method, params):
        if method == "authenticate":
            return 7
        raise xmlrpc.client.Fault(
            2, "odoo.exceptions.ValidationError: required field 'partner_id'"
        )

    client, transport = make_client(tmp_path, responder)
    assert client.push_lead(LISTING, score=88, draft="Hi") is None
    assert len(transport.call_named("execute_kw")) == 1

    out = capsys.readouterr().out
    assert "odoo api error" in out.lower()
    assert "test-key-not-a-real-secret" not in out
    assert (tmp_path / "odoo_export.json").exists()


# --- The real transport actually carries a timeout -------------------

def test_real_transport_applies_timeout():
    """The tests above stub _transport_for, so this one checks the thing
    they stub: that the production transport really does set a socket
    timeout. Constructing the connection does not connect, so this stays
    offline."""
    client = OdooClient(
        odoo_url="https://odoo.invalid", db="d", username="u", api_key="k", timeout=7
    )
    https = client._transport_for("https://odoo.invalid")
    assert isinstance(https, xmlrpc.client.SafeTransport)
    assert https.make_connection("odoo.invalid").timeout == 7

    http = client._transport_for("http://odoo.invalid")
    assert http.make_connection("odoo.invalid").timeout == 7


# --- Scan-continuity guarantee ---------------------------------------

def test_push_lead_never_raises_for_any_transport_error(tmp_path):
    """The CLI must never abort a scan because one Odoo call failed."""
    for exc in (
        xmlrpc.client.ProtocolError("odoo.invalid", 500, "Internal Server Error", {}),
        xmlrpc.client.Fault(1, "boom"),
        socket.timeout(),
        OSError("unreachable"),
        ValueError("something totally unexpected"),
    ):
        def responder(handler, method, params, _e=exc):
            raise _e

        client, _ = make_client(tmp_path, responder)
        assert client.push_lead(LISTING, score=88, draft="Hi") is None
