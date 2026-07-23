"""
Odoo CRM client.

Real path: Odoo's standard external XML-RPC API. Authenticate against
`/xmlrpc/2/common`, then create a `crm.lead` record via
`/xmlrpc/2/object`. This is the documented, version-stable Odoo interface
(Odoo 12–17+), so the code below is a genuine implementation, not a stub.

Configuration (all four required for the real push; any blank -> the JSON
export fallback is used instead, with a logged reason):
    ODOO_URL       e.g. https://mycompany.odoo.com
    ODOO_DB        database name
    ODOO_USERNAME  login (email)
    ODOO_API_KEY   API key (Preferences -> Account Security -> API Keys)

NOTE: this has NOT been verified end-to-end against a live Odoo instance —
we don't have one here. It is written to the published XML-RPC contract.
See the acceptance report for exactly what's needed to prove it live.
"""
import os
import json
import socket
import xmlrpc.client
from datetime import datetime
from typing import Dict, Optional

import settings
from paths import DATA_DIR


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
    def __init__(
        self,
        odoo_url: Optional[str] = None,
        db: Optional[str] = None,
        username: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: Optional[float] = None,
    ):
        self.odoo_url = (odoo_url if odoo_url is not None else settings.ODOO_URL)
        self.db = db if db is not None else settings.ODOO_DB
        self.username = username if username is not None else settings.ODOO_USERNAME
        self.api_key = api_key if api_key is not None else settings.ODOO_API_KEY
        self.timeout = timeout if timeout is not None else settings.HTTP_TIMEOUT

        self.export_file = os.path.join(DATA_DIR, "odoo_export.json")
        os.makedirs(os.path.dirname(self.export_file), exist_ok=True)

    @property
    def is_configured(self) -> bool:
        return all([self.odoo_url, self.db, self.username, self.api_key])

    def push_lead(self, listing: Dict, score: int, draft: str, outreach_status: str = "contacted") -> bool:
        valuation = listing.get("valuation") or {}
        iron_value = valuation.get("value")
        asking = listing.get("price")
        lead = {
            "timestamp": datetime.now().isoformat(),
            "listing_id": listing.get("id"),
            "title": listing.get("title"),
            "url": listing.get("url"),
            "asking_price": asking,
            "iron_value": iron_value,
            "score": score,
            "draft": draft,
            "outreach_status": outreach_status,
            "location": listing.get("location"),
            "first_seen": listing.get("first_seen"),
        }

        if self.is_configured:
            ok = self._push_real(lead)
            if ok:
                return True
            # Real push failed — still keep a local record so the lead
            # isn't lost, and surface that we fell back.
            print("   ⚠️ Odoo push failed — falling back to JSON export for this lead.")
            return self._push_mock(lead)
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
            return self._push_mock(lead)

    def _transport_for(self, url: str):
        use_https = url.lower().startswith("https")
        return _SafeTransport(self.timeout) if use_https else _TimeoutTransport(self.timeout, use_https)

    def _push_real(self, lead: Dict) -> bool:
        """Create a crm.lead in Odoo via XML-RPC. Returns True on success,
        False on any auth/network/API error (never raises — a CRM hiccup
        must not crash the scan)."""
        url = self.odoo_url.rstrip("/")
        try:
            common = xmlrpc.client.ServerProxy(
                f"{url}/xmlrpc/2/common", transport=self._transport_for(url), allow_none=True
            )
            uid = common.authenticate(self.db, self.username, self.api_key, {})
            if not uid:
                print("   ⚠️ Odoo authentication failed (bad db/username/api key).")
                return False

            models = xmlrpc.client.ServerProxy(
                f"{url}/xmlrpc/2/object", transport=self._transport_for(url), allow_none=True
            )

            commission = None
            base = lead.get("iron_value") or lead.get("asking_price")
            if base:
                commission = round(float(base) * 0.05, 2)

            description_lines = [
                lead.get("draft") or "",
                "",
                f"Listing: {lead.get('url')}",
                f"Asking: {lead.get('asking_price')}",
                f"IronValue est.: {lead.get('iron_value')}",
                f"Score: {lead.get('score')}/100",
                f"Location: {lead.get('location')}",
                f"First seen: {lead.get('first_seen')}",
                f"Marketplace listing id: {lead.get('listing_id')}",
            ]

            values = {
                "name": f"{lead.get('title') or 'Tractor lead'} (score {lead.get('score')})",
                "type": "lead",
                "description": "\n".join(description_lines),
                "expected_revenue": commission,
            }
            if lead.get("location"):
                values["city"] = lead["location"]

            lead_id = models.execute_kw(
                self.db, uid, self.api_key, "crm.lead", "create", [values]
            )
            print(f"   📤 [ODOO] Created crm.lead id={lead_id} for '{lead.get('title')}'")
            return bool(lead_id)

        except (xmlrpc.client.Fault, xmlrpc.client.ProtocolError) as e:
            print(f"   ⚠️ Odoo API error: {e}")
            return False
        except (socket.timeout, TimeoutError):
            print(f"   ⚠️ Odoo timed out after {self.timeout}s.")
            return False
        except OSError as e:
            print(f"   ⚠️ Odoo connection error: {e}")
            return False
        except Exception as e:  # last-resort guard: never crash the scan
            print(f"   ⚠️ Unexpected Odoo error: {e}")
            return False

    def _push_mock(self, lead: Dict) -> bool:
        """Fallback: append the lead to a local JSON export."""
        asking = lead.get("asking_price")
        iron = lead.get("iron_value")
        print(f"\n📤 [ODOO EXPORT] {lead.get('title')}  score={lead.get('score')}/100"
              f"  asking={asking}  ironvalue={iron}")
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
