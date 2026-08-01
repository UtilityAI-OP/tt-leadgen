"""
Odoo CRM client.

Real path: Odoo's standard external XML-RPC API. Authenticate against
`/xmlrpc/2/common`, then create a `crm.lead` record via
`/xmlrpc/2/object`. This is the documented, version-stable Odoo interface
(Odoo 12–18), so the code below is a genuine implementation, not a stub.

Verified against a QA instance (Odoo 18.0-20260513) on 2026-07-24. The
instance hostname, database and record ids are deliberately absent from
this file — they are per-install and are read from the environment; see
.env.example and docs/HANDOVER_SOURCE.md section 4.3. Findings that shaped the
mapping:
  - crm.lead required fields are only `name` (char) and `type`
    (selection). No custom/x_ fields exist on that instance.
  - `type` is set to 'opportunity', not 'lead': crm.group_use_lead is
    disabled instance-wide (0 of 14 users hold it), so type='lead'
    records are created successfully but are invisible in the CRM UI.
  - `description` is an html field, so it is built as escaped HTML.
  - `expected_revenue` is monetary and optional — the key is omitted
    entirely rather than sending nil.

Configuration (all four required for the real push; any blank -> the JSON
export fallback is used instead, with a logged reason):
    ODOO_URL       e.g. https://mycompany.odoo.com
    ODOO_DB        database name
    ODOO_USERNAME  login (email)
    ODOO_API_KEY   API key (Preferences -> Account Security -> API Keys)
"""
import os
import json
import html
import socket
import xmlrpc.client
from datetime import datetime
from typing import Dict, Optional

import settings
from paths import DATA_DIR

# Stamped when a caller does not identify itself. Deliberately ugly so it
# is obvious in the CRM and greppable in the export.
UNATTRIBUTED_ORIGIN = "UNATTRIBUTED-direct-call"
from premium import buyers_premium


class OdooStageError(RuntimeError):
    """Raised when the configured entry stage is absent or unusable.

    Deliberately fatal, and deliberately checked before a scan rather
    than at push time. ODOO_STAGE_ID was once optional; a blank value let
    Odoo assign its lowest-sequence stage, which on the client's pipeline
    is NAMED 'Contacted'. Every record this system created therefore
    landed in a stage asserting an outreach event that never happened,
    and nothing anywhere reported a problem.

    Stage ids are also per-database and can be renamed or deleted by
    anyone with CRM settings access, so 'it was right last month' is not
    evidence that it is right now. Hence a live check, every startup.
    """


class _TimeoutTransport(xmlrpc.client.Transport):
    """xmlrpc.client.ServerProxy has no timeout kwarg; inject one so an
    unreachable Odoo host can't hang a scan indefinitely."""

    def __init__(self, timeout: float, use_https: bool):
        super().__init__()
        self._timeout = timeout
        self._use_https = use_https

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


class _SafeTransport(xmlrpc.client.SafeTransport):
    def __init__(self, timeout: float):
        super().__init__()
        self._timeout = timeout

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


class OdooClient:
    # Context applied to every crm.lead create. `mail_auto_subscribe_no_notify`
    # stops the assignment notification email; `mail_create_nolog` skips the
    # "created" chatter entry. Both are standard for automated imports and
    # neither disables field tracking, so the chatter still records changes.
    CREATE_CONTEXT = {
        "mail_auto_subscribe_no_notify": True,
        "mail_create_nolog": True,
    }

    def __init__(
        self,
        odoo_url: Optional[str] = None,
        db: Optional[str] = None,
        username: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: Optional[float] = None,
        user_id: Optional[int] = None,
        team_id: Optional[int] = None,
        source_id: Optional[int] = None,
        medium_id: Optional[int] = None,
        campaign_id: Optional[int] = None,
        tag_ids: Optional[list] = None,
        stage_id: Optional[int] = None,
    ):
        self.odoo_url = (odoo_url if odoo_url is not None else settings.ODOO_URL)
        self.db = db if db is not None else settings.ODOO_DB
        self.username = username if username is not None else settings.ODOO_USERNAME
        self.api_key = api_key if api_key is not None else settings.ODOO_API_KEY
        self.timeout = timeout if timeout is not None else settings.HTTP_TIMEOUT

        # Per-database record ids. See settings.py / .env.example.
        self.user_id = user_id if user_id is not None else settings.ODOO_USER_ID
        self.team_id = team_id if team_id is not None else settings.ODOO_TEAM_ID
        self.source_id = source_id if source_id is not None else settings.ODOO_SOURCE_ID
        self.medium_id = medium_id if medium_id is not None else settings.ODOO_MEDIUM_ID
        self.campaign_id = campaign_id if campaign_id is not None else settings.ODOO_CAMPAIGN_ID
        self.tag_ids = tag_ids if tag_ids is not None else settings.ODOO_TAG_IDS
        self.stage_id = stage_id if stage_id is not None else settings.ODOO_STAGE_ID

        self.export_file = os.path.join(DATA_DIR, "odoo_export.json")
        os.makedirs(os.path.dirname(self.export_file), exist_ok=True)

    def verify_stage(self) -> Dict:
        """Check the configured entry stage exists, and report it.

        WHY: ODOO_STAGE_ID was blank, so Odoo assigned its own default —
        the lowest-sequence stage, which on the client's instance is
        NAMED "Contacted". Every record this system created therefore
        landed in a stage asserting an outreach event that never
        happened. That is independent of the outreach_status field and
        was not fixed by fixing it.

        Returns {"ok": bool, "stage_id", "name", "message", "stages"}.
        Never raises — callers decide whether to abort.
        """
        if not self.is_configured:
            return {"ok": False, "stage_id": self.stage_id,
                    "message": "Odoo not configured — cannot verify stage."}
        try:
            url = self.odoo_url.rstrip("/")
            common = xmlrpc.client.ServerProxy(
                f"{url}/xmlrpc/2/common", transport=self._transport_for(url),
                allow_none=True)
            uid = common.authenticate(self.db, self.username, self.api_key, {})
            if not uid:
                return {"ok": False, "stage_id": self.stage_id,
                        "message": "Odoo authentication failed."}
            models = xmlrpc.client.ServerProxy(
                f"{url}/xmlrpc/2/object", transport=self._transport_for(url),
                allow_none=True)
            stages = models.execute_kw(
                self.db, uid, self.api_key, "crm.stage", "search_read",
                [[]], {"fields": ["id", "name", "sequence"], "order": "sequence"})
        except Exception as e:
            return {"ok": False, "stage_id": self.stage_id,
                    "message": f"Could not read crm.stage: {e}"}

        listing = [{"id": s["id"], "name": s["name"], "sequence": s.get("sequence")}
                   for s in stages]

        if self.stage_id is None:
            default = listing[0] if listing else None
            return {
                "ok": False, "stage_id": None, "stages": listing,
                "name": default["name"] if default else None,
                "message": (
                    "ODOO_STAGE_ID is not set, so Odoo will assign its "
                    f"lowest-sequence stage: {default['name']!r} (id "
                    f"{default['id']}). " if default else "ODOO_STAGE_ID is not set. ")
                + "Set it explicitly to a stage meaning 'new / not yet "
                  "contacted'. Available stages: "
                + ", ".join(f"{s['name']} (id {s['id']})" for s in listing),
            }

        match = next((s for s in listing if s["id"] == self.stage_id), None)
        if match is None:
            return {
                "ok": False, "stage_id": self.stage_id, "stages": listing,
                "message": (
                    f"ODOO_STAGE_ID={self.stage_id} does not exist on this "
                    "instance. Stage ids are per-database and the client may "
                    "rename or delete stages at any time. Available: "
                    + ", ".join(f"{s['name']} (id {s['id']})" for s in listing)),
            }
        return {"ok": True, "stage_id": match["id"], "name": match["name"],
                "stages": listing,
                "message": f"Entry stage: {match['name']!r} (id {match['id']})."}

    def assert_stage_ok(self) -> Dict:
        """Verify the configured entry stage against the LIVE instance.

        Call this at scan startup, after the credential gate. Raises
        OdooStageError with the full stage list when the configured id is
        absent, unset, or cannot be read.

        WHY IT RAISES RATHER THAN WARNS. The failure it guards is
        invisible from the outside: records are created successfully, in
        a stage whose name asserts something false about them. Nobody
        notices until a salesperson asks why a lead marked 'Contacted'
        has no call logged. A loud failure at startup costs one restart;
        the quiet version costs the client's credibility with a seller.

        Returns the verify_stage() report on success.
        """
        report = self.verify_stage()
        if not report.get("ok"):
            stages = report.get("stages") or []
            listing = ", ".join(
                f"{s['name']} (id {s['id']})" for s in stages) or "none readable"
            raise OdooStageError(
                f"ODOO_STAGE_ID is not usable: {report.get('message')}\n"
                f"Stages on this instance: {listing}\n"
                "Set ODOO_STAGE_ID in .env to a stage meaning 'new / not yet "
                "worked' and restart. Do not leave it blank: Odoo would then "
                "assign its lowest-sequence stage, which on a stock pipeline "
                "is named 'Contacted' — every sourced lead would claim an "
                "outreach event that never happened."
            )
        return report

    @property
    def is_configured(self) -> bool:
        return all([self.odoo_url, self.db, self.username, self.api_key])

    # Status stamped on a record at creation. A newly sourced listing has
    # not been contacted by anyone — the previous default was "contacted",
    # which asserted an outreach event that never happened. Creation is not
    # evidence of contact; only a human marking it so is.
    INITIAL_OUTREACH_STATUS = "new"

    def push_lead(self, listing: Dict, score: int, draft: str,
                  outreach_status: Optional[str] = None,
                  origin: Optional[str] = None):
        """Push one listing to Odoo as a crm.lead.

        `origin` records WHAT made this write, and is required. Every
        record created carries it, so any row in the client's CRM can be
        traced back to the code that produced it.

        WHY THIS EXISTS: on 2026-07-24 an ad-hoc script called this method
        directly, bypassing crm_routing, and created record 33902 with a
        hand-written cash-offer draft and outreach_status="contacted".
        Nothing on the record said where it came from; recovering that
        took a filesystem-wide search and a session transcript. A write
        with no provenance is a write nobody can audit.

        Returns the created Odoo record id on a real successful push, or
        None if the push did not happen (not configured, auth failure,
        network error, rejected create). Callers use a truthy return to
        set crm_pushed_at; a None return leaves the listing unflagged so
        the next scan retries it. Never raises.
        """
        asking = listing.get("price")
        lead = {
            "timestamp": datetime.now().isoformat(),
            "listing_id": listing.get("id"),
            "title": listing.get("title"),
            "url": listing.get("url"),
            "asking_price": asking,
            "score": score,
            "draft": draft,
            "outreach_status": (
                outreach_status if outreach_status is not None
                else self.INITIAL_OUTREACH_STATUS
            ),
            "location": listing.get("location"),
            "first_seen": listing.get("first_seen"),
            "origin": origin or UNATTRIBUTED_ORIGIN,
            "written_at": datetime.now().isoformat(),
        }
        if not origin:
            # Loud, not fatal: a direct call still works (a maintenance
            # script may legitimately need one) but it can never again be
            # anonymous in the CRM or in the log.
            print(f"   ⚠️ push_lead called with no origin — recording as "
                  f"{UNATTRIBUTED_ORIGIN!r}. Route CRM writes through "
                  f"crm_routing.push_to_crm so they are attributable.")

        if self.stage_id is None:
            # Defence in depth behind assert_stage_ok(). Reaching here
            # means something bypassed the startup check; creating the
            # record anyway would let Odoo pick 'Contacted', which is the
            # exact defect. Preserve the lead locally and leave it
            # unflagged so the next scan retries once the stage is set.
            print("   ❌ ODOO_STAGE_ID is not set — refusing to create an "
                  "opportunity. Odoo would assign its lowest-sequence stage "
                  "(typically 'Contacted'), asserting outreach that never "
                  "happened. Lead preserved in the JSON export; set "
                  "ODOO_STAGE_ID and re-run.")
            self._push_mock(lead)
            return None

        if self.is_configured:
            record_id = self._push_real(lead)
            if record_id:
                return record_id
            # Real push failed — still keep a local record so the lead
            # isn't lost, and surface that we fell back. Returning None
            # (not True) is deliberate: the caller must NOT mark this as
            # pushed, so the next scan retries it.
            print("   ⚠️ Odoo push failed — falling back to JSON export for this lead.")
            self._push_mock(lead)
            return None
        else:
            missing = [
                n for n, v in (
                    ("ODOO_URL", self.odoo_url),
                    ("ODOO_DB", self.db),
                    ("ODOO_USERNAME", self.username),
                    ("ODOO_API_KEY", self.api_key),
                ) if not v
            ]
            print(f"   ℹ️ Odoo not configured (missing: {', '.join(missing)}) — using JSON export.")
            self._push_mock(lead)
            return None

    def _transport_for(self, url: str):
        use_https = url.lower().startswith("https")
        return _SafeTransport(self.timeout) if use_https else _TimeoutTransport(self.timeout, use_https)

    @staticmethod
    def _build_description_html(lead: Dict) -> str:
        """Build the crm.lead description.

        crm.lead.description is an `html` field (sanitize=True), not text
        — plain newlines collapse and the whole summary renders as one
        run-on line. Everything interpolated here is listing-derived
        (Facebook titles routinely contain &, <, ", and emoji), so every
        value is HTML-escaped. Odoo's sanitizer strips dangerous markup
        but does not escape stray text, so escaping is on us.
        """
        def esc(value) -> str:
            return html.escape("" if value is None else str(value), quote=True)

        parts = []

        draft = lead.get("draft")
        if draft:
            # Preserve the drafted message's own line breaks.
            parts.append("<div>" + "<br/>".join(esc(l) for l in str(draft).splitlines()) + "</div>")
            parts.append("<div><br/></div>")

        url = lead.get("url")
        rows = []
        if url:
            rows.append(f'<strong>Listing:</strong> <a href="{esc(url)}">{esc(url)}</a>')
        premium_note = lead.get("premium_note")
        rows.extend([
            f"<strong>Asking:</strong> {esc(lead.get('asking_price'))}",
        ] + ([f"<strong>Est. buyer's premium:</strong> {esc(premium_note)}"]
             if premium_note else []) + [
            f"<strong>Score:</strong> {esc(lead.get('score'))}/100",
            f"<strong>Location:</strong> {esc(lead.get('location'))}",
            f"<strong>First seen:</strong> {esc(lead.get('first_seen'))}",
            f"<strong>Marketplace listing id:</strong> {esc(lead.get('listing_id'))}",
            # Provenance, written for someone who has never seen this
            # codebase: what created the record, and when.
            f"<strong>Created by:</strong> Tractor Tuesday Marketplace Scanner "
            f"&mdash; {esc(lead.get('origin'))}",
            f"<strong>Created at:</strong> {esc(lead.get('written_at'))}",
        ])
        parts.append("<div>" + "<br/>".join(rows) + "</div>")
        return "".join(parts)

    def _push_real(self, lead: Dict) -> Optional[int]:
        """Create a crm.lead in Odoo via XML-RPC. Returns the new record
        id on success, None on any auth/network/API error (never raises —
        a CRM hiccup must not crash the scan)."""
        url = self.odoo_url.rstrip("/")
        try:
            common = xmlrpc.client.ServerProxy(
                f"{url}/xmlrpc/2/common", transport=self._transport_for(url), allow_none=True
            )
            uid = common.authenticate(self.db, self.username, self.api_key, {})
            if not uid:
                print("   ⚠️ Odoo authentication failed (bad db/username/api key).")
                return None

            models = xmlrpc.client.ServerProxy(
                f"{url}/xmlrpc/2/object", transport=self._transport_for(url), allow_none=True
            )

            # Buyer's premium, CAPPED. This was a flat uncapped 5%, which
            # overstated expected_revenue on every lot above the cap
            # threshold — a $300k lot recorded $15,000 against a true
            # $7,500. That figure feeds referral invoicing downstream, so
            # the error propagated into money. See premium.py.
            #
            # Basis is the SELLER'S ASKING PRICE. It was previously a
            # percentage of an internally-invented "market value"; that
            # model has been deleted. The asking price is at least a real
            # number the seller published.
            commission = buyers_premium(lead.get("asking_price"))

            values = {
                "name": f"{lead.get('title') or 'Tractor lead'} (score {lead.get('score')})",
                # 'opportunity', NOT 'lead': crm.group_use_lead is disabled
                # on this instance (0 of 14 users hold it), so type='lead'
                # records are created fine over XML-RPC but are invisible
                # in the CRM UI. Verified against Odoo 18.0. Check the
                # same setting on your own instance before changing this
                # — see docs/HANDOVER_SOURCE.md section 4.3.
                "type": "opportunity",
                "description": self._build_description_html(lead),
            }
            # expected_revenue is a monetary field. Only send it when we
            # actually have a number — never marshal None onto a monetary
            # field. It is not required, so omitting the key is safe.
            if commission is not None:
                values["expected_revenue"] = commission
            if lead.get("location"):
                values["city"] = lead["location"]

            # Ownership. Without these the record is assigned to the
            # service account and to no sales team, which hides it behind
            # the CRM's default "My Pipeline" filter.
            if self.user_id:
                values["user_id"] = self.user_id
            if self.team_id:
                values["team_id"] = self.team_id
            if self.stage_id:
                values["stage_id"] = self.stage_id

            # Attribution — the commission trail. Lets their team filter
            # "everything this tool sourced" instead of relying on memory.
            if self.source_id:
                values["source_id"] = self.source_id
            if self.medium_id:
                values["medium_id"] = self.medium_id
            if self.campaign_id:
                values["campaign_id"] = self.campaign_id
            if self.tag_ids:
                # many2many write: (6, 0, ids) replaces the whole set.
                values["tag_ids"] = [(6, 0, list(self.tag_ids))]

            # Queryable handle back to the source listing. crm.lead has no
            # field for a marketplace id, and adding a custom one needs
            # Settings access we don't have, so `referred` (an unused char
            # field) is the stand-in pending a proper x_ field in prod.
            if lead.get("listing_id"):
                values["referred"] = str(lead["listing_id"])

            # Assigning user_id makes Odoo's mail layer send an assignment
            # notification. On an instance with no outgoing mail sender
            # configured that raises "Unable to send message, please
            # configure the sender's email address" and rolls the whole
            # create back — so a CRM mail misconfiguration silently blocks
            # every lead. Suppressing just the auto-subscribe notification
            # keeps field tracking intact while making the create robust.
            lead_id = models.execute_kw(
                self.db, uid, self.api_key, "crm.lead", "create", [values],
                {"context": self.CREATE_CONTEXT},
            )
            print(f"   📤 [ODOO] Created crm.lead id={lead_id} for '{lead.get('title')}'")
            return lead_id or None

        except (xmlrpc.client.Fault, xmlrpc.client.ProtocolError) as e:
            print(f"   ⚠️ Odoo API error: {e}")
            return None
        except (socket.timeout, TimeoutError):
            print(f"   ⚠️ Odoo timed out after {self.timeout}s.")
            return None
        except OSError as e:
            print(f"   ⚠️ Odoo connection error: {e}")
            return None
        except Exception as e:  # last-resort guard: never crash the scan
            print(f"   ⚠️ Unexpected Odoo error: {e}")
            return None

    def _push_mock(self, lead: Dict) -> bool:
        """Fallback: append the lead to a local JSON export."""
        print(f"\n📤 [ODOO EXPORT] {lead.get('title')}  score={lead.get('score')}/100"
              f"  asking={lead.get('asking_price')}")
        try:
            existing = []
            if os.path.exists(self.export_file):
                with open(self.export_file, "r") as f:
                    existing = json.load(f)
            existing.append(lead)
            tmp = self.export_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump(existing, f, indent=2)
            os.replace(tmp, self.export_file)
            return True
        except Exception as e:
            print(f"⚠️ Error writing to export file: {e}")
            return False
