"""
Exactly what a live scan will write, and where — computed, not described.

WHY THIS IS A PROGRAM AND NOT A PARAGRAPH
-----------------------------------------
Before the first live scan touches a client's CRM, somebody has to be able
to confirm the target instance and the precise shape of what lands in it.
A prose description of that goes stale the first time a field is added,
and nobody notices until a record appears with something unexpected on it.

This reads the ACTUAL configuration and the ACTUAL client objects and
reports what a run would do. It performs one read-only Odoo call
(`crm.stage` search_read, via verify_stage) to confirm the target is
reachable and the stage exists. **It creates nothing, sends nothing, and
triggers nothing.**

    python write_manifest.py            # human-readable
    python write_manifest.py --json     # machine-readable

Read it, confirm the instance, THEN run the scan.
"""
import argparse
import json
import os
import sys
from typing import Dict, List

import credentials
import settings
from paths import DATA_DIR
from premium import describe as describe_premium


def _redact_host(url: str) -> str:
    """The hostname is the whole point of this report — it is what the
    operator is confirming — so it is shown. Nothing else about the
    connection is."""
    return url or "(not set)"


def odoo_target() -> Dict:
    """Where CRM records would go, and whether it is reachable."""
    from odoo_client import OdooClient

    client = OdooClient()
    target = {
        "url": _redact_host(client.odoo_url),
        "database": client.db or "(not set)",
        "authenticating_as": client.username or "(not set)",
        "credentials_complete": client.is_configured,
        "stage_id": client.stage_id,
        "salesperson_user_id": client.user_id,
        "sales_team_id": client.team_id,
        "utm_source_id": client.source_id,
        "utm_medium_id": client.medium_id,
        "utm_campaign_id": client.campaign_id,
        "tag_ids": list(client.tag_ids or []),
    }
    if client.is_configured:
        report = client.verify_stage()          # read-only search_read
        target["stage_reachable"] = bool(report.get("ok"))
        target["stage_name"] = report.get("name")
        target["stage_check_message"] = report.get("message")
        target["stages_on_instance"] = report.get("stages")
    else:
        target["stage_reachable"] = False
        target["stage_check_message"] = (
            "Odoo credentials are incomplete — cannot confirm the target.")
    return target


CRM_FIELDS = [
    ("name", "char", "The listing title plus the score, e.g. "
                     "'2013 John Deere 7215R (score 74)'"),
    ("type", "selection", "ALWAYS 'opportunity', never 'lead'. Where the Leads "
                          "feature is disabled instance-wide, a type='lead' "
                          "record is created successfully and is INVISIBLE in "
                          "the UI"),
    ("description", "html", "The outreach draft, the asking price, the score, "
                            "the location, first-seen, the marketplace listing "
                            "id, and the provenance stamps (Created by / "
                            "Created at)"),
    ("expected_revenue", "monetary", "The CAPPED buyer's premium on the "
                                     "seller's asking price. OMITTED entirely "
                                     "when there is no price — never sent as 0"),
    ("city", "char", "The listing's location string, when present"),
    ("stage_id", "many2one", "ODOO_STAGE_ID. Never omitted — a create without "
                             "it is refused"),
    ("user_id", "many2one", "ODOO_USER_ID, when set"),
    ("team_id", "many2one", "ODOO_TEAM_ID, when set"),
    ("source_id", "many2one", "ODOO_SOURCE_ID, when set"),
    ("medium_id", "many2one", "ODOO_MEDIUM_ID, when set"),
    ("campaign_id", "many2one", "ODOO_CAMPAIGN_ID, when set"),
    ("tag_ids", "many2many", "ODOO_TAG_IDS as a REPLACE (6, 0, ids) — this "
                             "list becomes the complete tag set"),
    ("referred", "char", "The Facebook Marketplace listing id, as a queryable "
                         "handle back to the source"),
]


def local_writes() -> List[Dict]:
    """Every file a scan touches, under the data directory."""
    def state(name):
        path = os.path.join(DATA_DIR, name)
        return "exists" if os.path.exists(path) else "would be created"

    return [
        {"file": "listings.json", "state": state("listings.json"),
         "written": "Every fetched in-market listing, with score, price "
                    "history, lifecycle flags and contact attribution"},
        {"file": "run_stats.json", "state": state("run_stats.json"),
         "written": "One entry per run: the yield counts and any error"},
        {"file": "snapshot_ledger.json", "state": state("snapshot_ledger.json"),
         "written": "Every Bright Data snapshot id, at TRIGGER time, before "
                    "polling — so a paid-for snapshot is never lost"},
        {"file": "alerts.json", "state": state("alerts.json"),
         "written": "One append per Telegram alert raised"},
        {"file": "odoo_export.json", "state": state("odoo_export.json"),
         "written": "ONLY leads whose CRM push failed. A growing file means "
                    "the CRM is rejecting writes"},
    ]


def external_effects() -> List[Dict]:
    telegram_configured = bool(settings.get("TELEGRAM_BOT_TOKEN")
                               and settings.get("TELEGRAM_CHAT_ID"))
    openai_configured = bool(settings.get("OPENAI_API_KEY"))
    return [
        {"service": "Bright Data", "effect": "BILLABLE READ",
         "detail": "One trigger per (keyword x seed city). Billed per record "
                   "returned, including records the in-market filter then "
                   "discards. Creates nothing on their side beyond a snapshot.",
         "active": True},
        {"service": "OpenAI", "effect": "BILLABLE READ",
         "detail": "One draft per listing that clears the score threshold; "
                   "occasionally two when a draft is rejected by the content "
                   "rules and regenerated. Nothing is stored on their side.",
         "active": openai_configured},
        {"service": "Telegram", "effect": "MESSAGE SENT",
         "detail": "One message to the configured chat per qualifying "
                   "listing, once. Seen by whoever is in that chat.",
         "active": telegram_configured},
        {"service": "Odoo", "effect": "RECORD CREATED",
         "detail": "One crm.lead per qualifying listing. THE ONLY WRITE THIS "
                   "SYSTEM MAKES TO ANYTHING THE CLIENT OWNS.",
         "active": True},
    ]


def what_is_never_written() -> List[str]:
    """Bounds on the blast radius, stated positively."""
    return [
        "Nothing is ever UPDATED or DELETED in Odoo. The only operation is "
        "crm.lead create. No existing record is touched.",
        "No message is ever sent to a seller. Drafts are written for a human "
        "to review; there is no send path of any kind.",
        "A listing already marked CONTACTED, RESPONDED or DEAD by anyone is "
        "never re-alerted and never re-pushed.",
        "A listing already pushed (crm_pushed_at set) is never pushed again.",
        "The 431 archived listings carry crm_push_suppressed and can never "
        "create an opportunity, at any price.",
        "No record is created without an explicit stage_id.",
        "expected_revenue is omitted rather than sent as 0 when the asking "
        "price is unknown.",
    ]


def scan_shape() -> Dict:
    """How much of everything, from the live configuration."""
    from search_config import InvalidSearchConfigError, load_config

    try:
        config = load_config()
    except InvalidSearchConfigError as exc:
        return {"configured": False, "problem": str(exc)}

    estimate = config.cost_estimate()
    return {
        "configured": True,
        "seed_cities": [f"{c['city']}, {c['state']}" for c in config.search_cities],
        "keywords": list(config.keywords),
        "in_market_states": list(config.allowed_states),
        "provider_requests": estimate["input_records"],
        "limit_per_input": config.limit_per_input,
        "max_records_fetched": estimate["records_per_scan"],
        "cost_per_scan_estimate": estimate["cost_per_scan"],
        "cost_rate_confirmed": estimate["cost_rate_confirmed"],
        "score_threshold": _live_threshold(),
        "premium_terms": describe_premium(),
        "seed_states_outside_market": estimate["seed_states_outside_market"],
    }


def _live_threshold() -> int:
    from config import active_score_threshold

    return active_score_threshold()


def manifest() -> Dict:
    return {
        "scan": scan_shape(),
        "odoo_target": odoo_target(),
        "crm_fields": [{"field": f, "type": t, "value": v}
                       for f, t, v in CRM_FIELDS],
        "local_writes": local_writes(),
        "external_effects": external_effects(),
        "never_written": what_is_never_written(),
        "credentials_ok": credentials.status()["ok"],
    }


def render(report: Dict) -> str:
    lines = []
    add = lines.append

    add("=" * 72)
    add("  WHAT A LIVE SCAN WILL WRITE")
    add("=" * 72)
    add("")

    scan = report["scan"]
    if not scan.get("configured"):
        add("NO SEARCH CONFIGURATION. A scan cannot run.")
        add(f"  {scan['problem']}")
        add("")
    else:
        add("SCAN SHAPE")
        add(f"  Seeds ............. {', '.join(scan['seed_cities'])}")
        add(f"  Keywords .......... {', '.join(scan['keywords'])}")
        add(f"  In-market states .. {', '.join(scan['in_market_states'])}")
        add(f"  Provider requests . {scan['provider_requests']} "
            f"x {scan['limit_per_input']} = up to "
            f"{scan['max_records_fetched']} records")
        add(f"  Estimated cost .... ${scan['cost_per_scan_estimate']}"
            + ("" if scan["cost_rate_confirmed"] else "   *** RATE UNCONFIRMED ***"))
        add(f"  Score threshold ... {scan['score_threshold']} "
            "(provisional — see HANDOVER_SOURCE 13.3)")
        add(f"  Premium terms ..... {scan['premium_terms']}")
        if scan["seed_states_outside_market"]:
            add(f"  ⚠️  Seeds in states the filter will discard: "
                f"{', '.join(scan['seed_states_outside_market'])}")
        add("")

    target = report["odoo_target"]
    add("ODOO TARGET  — CONFIRM THIS BEFORE RUNNING")
    add(f"  URL ............... {target['url']}")
    add(f"  Database .......... {target['database']}")
    add(f"  Authenticating as . {target['authenticating_as']}")
    add(f"  Entry stage ....... id {target['stage_id']} "
        f"({target.get('stage_name') or 'UNCONFIRMED'})")
    add(f"  Reachable ......... {'yes' if target['stage_reachable'] else 'NO'}")
    if not target["stage_reachable"]:
        add(f"    {target.get('stage_check_message')}")
    add(f"  Salesperson ....... {target['salesperson_user_id']}")
    add(f"  Sales team ........ {target['sales_team_id']}")
    add(f"  Attribution ....... source={target['utm_source_id']} "
        f"medium={target['utm_medium_id']} campaign={target['utm_campaign_id']} "
        f"tags={target['tag_ids']}")
    add("")

    add("FIELDS WRITTEN TO EACH crm.lead")
    for field in report["crm_fields"]:
        add(f"  {field['field']:<18} {field['type']:<11} {field['value']}")
    add("")

    add("EXTERNAL EFFECTS")
    for effect in report["external_effects"]:
        mark = " " if effect["active"] else "-"
        state = "" if effect["active"] else "   (not configured — will not run)"
        add(f"  [{mark}] {effect['service']:<12} {effect['effect']}{state}")
        add(f"      {effect['detail']}")
    add("")

    add("LOCAL FILES")
    for write in report["local_writes"]:
        add(f"  {write['file']:<22} {write['state']}")
        add(f"      {write['written']}")
    add("")

    add("WHAT IS NEVER WRITTEN")
    for item in report["never_written"]:
        add(f"  • {item}")
    add("")

    add("=" * 72)
    if not report["credentials_ok"]:
        add("  NOT READY — credentials incomplete. Run: python main.py --check")
    elif not target["stage_reachable"]:
        add("  NOT READY — the Odoo target could not be confirmed.")
    elif not scan.get("configured"):
        add("  NOT READY — no search configuration saved.")
    else:
        add("  READY. Confirm the Odoo target above, then run the scan.")
    add("=" * 72)
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--json", action="store_true",
                        help="Machine-readable output")
    args = parser.parse_args(argv)

    report = manifest()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
