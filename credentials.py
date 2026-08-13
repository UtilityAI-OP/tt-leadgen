"""
The credential registry — one declaration of every external secret the
system touches, and the startup gate that enforces it.

WHY THIS EXISTS
---------------
This codebase is operated by whoever owns the accounts. Every credential
below belongs to the operator's own Bright Data / Odoo / Telegram /
OpenAI accounts; none ship with the source and none have defaults.

Three rules, and they are the whole design:

  1. NOTHING IS HARDCODED. Every value is read from the environment
     (populated from .env by settings.py). There is no fallback value, no
     "if unset use ours", and no placeholder that would function.

  2. A MISSING REQUIRED CREDENTIAL ABORTS, LOUDLY, NAMING THE KEY. Not a
     partial run, not a degraded mode, not a silent skip. Same discipline
     as search_config.load_config(): a run without explicit configuration
     is a bug, not a run mode.

  3. A VALUE IS NEVER DISPLAYED OR LOGGED. Not in the setup page, not in
     an error message, not masked, not the first four characters. The
     only thing anything here reports is the boolean "is it set". A
     masked secret is still a secret with a hint attached.

PARTIAL GROUPS ARE ERRORS TOO
-----------------------------
Credentials come in groups that are useless individually — a Telegram bot
token with no chat id sends nothing, and it fails at send time, per
listing, buried in scan output. So a group that is partially filled is a
hard startup error even when the group as a whole is optional. "Half
configured" is the state that produces a plausible-looking run with a
silently missing output, which is the failure class this project exists
to stop making.

See tests/test_credentials.py.
"""
from typing import Dict, List, Optional

import settings


class MissingCredentialsError(RuntimeError):
    """Raised at startup when a required credential is absent, or when a
    credential group is partially configured.

    Deliberately fatal and deliberately specific: the message names every
    offending key and says where to obtain it. A credential error that
    forces someone to read source code is a credential error that will be
    guessed at instead."""


class Credential:
    """One environment variable, and everything an operator needs to know
    about it without opening the code."""

    def __init__(self, key: str, group: str, label: str, purpose: str,
                 where: str, breaks_without: str, required: bool = True,
                 secret: bool = True, notes: Optional[str] = None):
        self.key = key
        self.group = group
        self.label = label
        self.purpose = purpose
        self.where = where
        self.breaks_without = breaks_without
        self.required = required
        # `secret` marks a value that must never be rendered anywhere.
        # Non-secret entries (record ids, tuning numbers) are still never
        # rendered by this module — the flag exists so a future UI cannot
        # accidentally decide an id is safe to print by inspecting only
        # the name.
        self.secret = secret
        self.notes = notes

    def is_set(self) -> bool:
        """True when the variable holds a non-blank value.

        Reads through settings.get(), which treats whitespace-only as
        absent — an operator who pasted a stray space has an unset key,
        not a key with a space in it."""
        return settings.get(self.key) is not None


class Group:
    """A set of credentials that are only meaningful together."""

    def __init__(self, name: str, label: str, required: bool, summary: str,
                 partial_is_error: bool = True):
        self.name = name
        self.label = label
        self.required = required
        self.summary = summary
        self.partial_is_error = partial_is_error


# --- Groups ------------------------------------------------------------

GROUPS: Dict[str, Group] = {
    "brightdata": Group(
        "brightdata", "Bright Data (listing source)", required=True,
        summary=(
            "The only source of listings. Without it there is no scan at "
            "all — every other feature operates on data this produces. "
            "BILLED TO YOUR ACCOUNT, per record fetched, including records "
            "the in-market filter later discards."
        ),
    ),
    "odoo": Group(
        "odoo", "Odoo CRM (lead destination)", required=True,
        summary=(
            "Where a qualified lead is written as a crm.lead of "
            "type='opportunity'. Without it, scored leads exist only in "
            "the local store and nobody in sales ever sees them."
        ),
    ),
    "odoo_ids": Group(
        "odoo_ids", "Odoo record ids (ownership and attribution)",
        required=False,
        summary=(
            "Per-database record ids. Not credentials and not secret, but "
            "they must be filled in per instance: ids are NOT portable "
            "between databases, so QA ids are wrong in production."
        ),
        # These are independently optional — a team id with no user id is
        # a legitimate setup — so a partial group is not an error here.
        partial_is_error=False,
    ),
    "telegram": Group(
        "telegram", "Telegram (operator alerts)", required=False,
        summary=(
            "Push notification to a human when a listing clears the score "
            "threshold. Optional: the scan, the scoring and the CRM push "
            "all work without it. Leave the whole group blank to disable."
        ),
    ),
    "openai": Group(
        "openai", "OpenAI (outreach drafting)", required=False,
        summary=(
            "Generates the tailored opening message for each qualified "
            "listing. BILLED TO YOUR ACCOUNT, per draft — one call per "
            "qualified listing, occasionally two when a draft is rejected "
            "by the content rules and regenerated. Optional but strongly "
            "recommended: without it every draft falls back to a generic "
            "template that is labelled as such in the message text and "
            "stamped draft_source='template' on the record. Scanning, "
            "scoring and the CRM push are unaffected — the lead is still "
            "created, with a generic draft."
        ),
    ),
    "ironvalue": Group(
        "ironvalue", "IronValue (machine valuation)", required=False,
        summary=(
            "Real comparable-sales valuation for a listing, from "
            "IronValue's own API — added 2026-08-08, replacing the "
            "hand-typed, fabricated valuation model deleted earlier (see "
            "docs/HANDOVER_SOURCE.md). Optional: without it, scoring.py's "
            "valuation input stays None exactly as before, and nothing "
            "degrades. When set, a missing match or an API error also "
            "yields None for that listing — the client never guesses a "
            "number and never fabricates one. Confirmed 2026-08-08: only "
            "IRONVALUE_API_URL + IRONVALUE_API_KEY are required for the "
            "/valuations call; the other two are independently optional."
        ),
        # Only URL + API key are confirmed required together; gateway key
        # id / report secret may be unused, so a partial group here is
        # not an error.
        partial_is_error=False,
    ),
}


# --- The registry ------------------------------------------------------

CREDENTIALS: List[Credential] = [
    Credential(
        "BRIGHT_DATA_API_KEY", "brightdata", "Bright Data API key",
        purpose=(
            "Bearer token on every call to Bright Data's Dataset API — the "
            "trigger, the snapshot poll, and the snapshot fetch."
        ),
        where=(
            "brightdata.com -> Account settings -> API keys. The key must "
            "belong to an ACTIVE account with a payment method: an inactive "
            "account returns HTTP 400 'Customer is not active' on trigger, "
            "which is an account state, not a code fault."
        ),
        breaks_without=(
            "Everything. BrightDataClient refuses to construct, so no scan "
            "runs and no listings are ever fetched."
        ),
        required=True,
    ),
    Credential(
        "BRIGHT_DATA_DATASET_ID", "brightdata", "Bright Data dataset id",
        purpose=(
            "Selects which Bright Data dataset the trigger runs against. "
            "This system expects the Facebook Marketplace 'discover by "
            "keyword' dataset; its record shape is what "
            "brightdata_client.normalize_record() reads."
        ),
        where=(
            "Bright Data control panel -> the dataset's page; the id is the "
            "'gd_'-prefixed string shown on the dataset and in its API "
            "reference tab. Dataset ids are catalog identifiers, not "
            "secrets, but they are still per-account configuration and "
            "are never hardcoded here."
        ),
        breaks_without=(
            "Everything. Same as the API key: the client will not "
            "construct and no scan runs."
        ),
        required=True,
        secret=False,
    ),
    Credential(
        "ODOO_URL", "odoo", "Odoo instance URL",
        purpose=(
            "Base URL of the Odoo instance. XML-RPC endpoints are derived "
            "from it as {URL}/xmlrpc/2/common and {URL}/xmlrpc/2/object."
        ),
        where=(
            "The address staff use to log into Odoo, scheme included and "
            "no trailing path — https, not http, unless the instance is "
            "genuinely plain HTTP on a private network."
        ),
        breaks_without=(
            "No CRM push. Qualified leads are written to "
            "data/odoo_export.json instead and no opportunity is created."
        ),
        required=True,
        secret=False,
    ),
    Credential(
        "ODOO_DB", "odoo", "Odoo database name",
        purpose=(
            "The database to authenticate against. An Odoo host can serve "
            "several; XML-RPC will not guess."
        ),
        where=(
            "Odoo -> Settings -> the database name appears in the About "
            "dialog, and in the database selector at login on multi-db "
            "hosts. It is usually NOT the same string as the hostname."
        ),
        breaks_without="No CRM push. Same failure as a missing URL.",
        required=True,
        secret=False,
    ),
    Credential(
        "ODOO_USERNAME", "odoo", "Odoo service user login",
        purpose=(
            "The login this system authenticates as. Every opportunity it "
            "creates is created by this user, so it is also what appears "
            "in the record's chatter."
        ),
        where=(
            "Create a dedicated Odoo user for this integration rather than "
            "reusing a salesperson's account — it needs create rights on "
            "crm.lead and read on crm.stage, and having its own login is "
            "what makes 'what did the scanner do' answerable in Odoo's own "
            "audit trail."
        ),
        breaks_without="No CRM push. Same failure as a missing URL.",
        required=True,
        secret=False,
    ),
    Credential(
        "ODOO_API_KEY", "odoo", "Odoo API key",
        purpose="Authenticates the service user over XML-RPC.",
        where=(
            "Log in as the service user -> avatar -> Preferences -> Account "
            "Security -> New API Key. The key is shown once, at creation. "
            "An account password also works but an API key is revocable "
            "without disturbing the login."
        ),
        breaks_without="No CRM push. Same failure as a missing URL.",
        required=True,
    ),
    Credential(
        "ODOO_STAGE_ID", "odoo", "Odoo entry stage id",
        purpose=(
            "The crm.stage a newly sourced opportunity lands in. REQUIRED "
            "and explicit: the stage is never left to Odoo to choose."
        ),
        where=(
            "Odoo -> CRM -> Configuration -> Stages; the id is in the URL "
            "when a stage is opened. Or start the dashboard and open the "
            "Setup page, which lists every stage on your instance with its "
            "id. Pick one meaning 'new / not yet worked', and create one if "
            "your pipeline has none."
        ),
        breaks_without=(
            "The scan refuses to start. This used to be optional, and a "
            "blank value meant Odoo picked its own default — the "
            "LOWEST-SEQUENCE stage, which on a stock pipeline is named "
            "'Contacted'. Every sourced lead then asserted an outreach "
            "event that never happened. There is no default now: the stage "
            "is stated, or nothing runs."
        ),
        required=True,
        secret=False,
        notes=(
            "Validated against the live instance at startup — a stage id "
            "that does not exist fails loudly rather than silently falling "
            "back. Stage ids are per-database and can be deleted or renamed "
            "by anyone with CRM settings access."
        ),
    ),
    Credential(
        "ODOO_USER_ID", "odoo_ids", "Odoo salesperson (res.users) id",
        purpose="Assigns each created opportunity to a real salesperson.",
        where="Odoo -> Settings -> Users; the id is in the URL of the user form.",
        breaks_without=(
            "The opportunity is owned by the service account and is "
            "therefore hidden behind the CRM's default 'My Pipeline' "
            "filter — it exists, but the sales team does not see it."
        ),
        required=False,
        secret=False,
    ),
    Credential(
        "ODOO_TEAM_ID", "odoo_ids", "Odoo sales team (crm.team) id",
        purpose="Assigns each opportunity to a sales team.",
        where="Odoo -> CRM -> Configuration -> Sales Teams; id is in the URL.",
        breaks_without=(
            "The opportunity belongs to no team, which hides it from "
            "team-scoped pipeline views and excludes it from team reporting."
        ),
        required=False,
        secret=False,
    ),
    Credential(
        "ODOO_SOURCE_ID", "odoo_ids", "utm.source id",
        purpose=(
            "Attribution. Marks the record as sourced by this system so "
            "'everything the scanner found' is a CRM filter rather than "
            "someone's memory — which is what a commission trail needs."
        ),
        where=(
            "Odoo -> CRM -> Configuration -> Sources. Create one for this "
            "system if none exists; the id is in the URL."
        ),
        breaks_without=(
            "Records carry no source. They are still created and still "
            "usable, but they cannot be told apart from manually entered "
            "leads."
        ),
        required=False,
        secret=False,
    ),
    Credential(
        "ODOO_MEDIUM_ID", "odoo_ids", "utm.medium id",
        purpose="Attribution — the channel the lead came through.",
        where="Odoo -> CRM -> Configuration -> Mediums; id is in the URL.",
        breaks_without="Records carry no medium. Same impact as a missing source.",
        required=False,
        secret=False,
    ),
    Credential(
        "ODOO_CAMPAIGN_ID", "odoo_ids", "utm.campaign id",
        purpose="Attribution — groups sourced leads under a named campaign.",
        where="Odoo -> CRM -> Configuration -> Campaigns; id is in the URL.",
        breaks_without="Records carry no campaign. Same impact as a missing source.",
        required=False,
        secret=False,
    ),
    Credential(
        "ODOO_TAG_IDS", "odoo_ids", "crm.tag ids (comma-separated)",
        purpose=(
            "Tags applied to every created opportunity. Written as a "
            "many2many replace, so this list is the complete tag set."
        ),
        where=(
            "Odoo -> CRM -> Configuration -> Tags; ids are in the URLs. "
            "Supply as a comma-separated list, e.g. two ids as '11,42'."
        ),
        breaks_without="Records are untagged. No functional impact.",
        required=False,
        secret=False,
    ),
    Credential(
        "TELEGRAM_BOT_TOKEN", "telegram", "Telegram bot token",
        purpose="Authenticates sendMessage calls to the Telegram Bot API.",
        where=(
            "Message @BotFather on Telegram, send /newbot and follow the "
            "prompts. It replies with the token."
        ),
        breaks_without=(
            "No Telegram alerts. Scanning, scoring and the CRM push are "
            "unaffected; nobody gets a phone notification."
        ),
        required=False,
    ),
    Credential(
        "TELEGRAM_CHAT_ID", "telegram", "Telegram chat id",
        purpose="The chat alerts are delivered to (a person, or a group).",
        where=(
            "Send your new bot any message, then open "
            "https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates in a "
            "browser and read message.chat.id from the JSON. Group ids are "
            "negative; the leading minus sign is part of the id."
        ),
        breaks_without="No Telegram alerts. Same impact as a missing token.",
        required=False,
        secret=False,
    ),
    Credential(
        "OPENAI_API_KEY", "openai", "OpenAI API key",
        purpose=(
            "Authenticates the model call that writes each outreach draft "
            "(drafting.Drafter). Billed per draft to whoever owns the key; "
            "one call per qualified listing, occasionally two when a draft "
            "is rejected by the content rules and regenerated."
        ),
        where=(
            "platform.openai.com -> API keys. The account needs a payment "
            "method and available quota; an exhausted quota degrades to the "
            "template exactly like a missing key, and says so in the log."
        ),
        breaks_without=(
            "No tailored drafts. Every qualified listing still becomes a "
            "CRM opportunity, but with a generic template message that is "
            "labelled in its own text and stamped draft_source='template' "
            "on the record. Nothing else changes and no scan fails."
        ),
        required=False,
        notes=(
            "Set OPENAI_MODEL to override the model. Drafts are always "
            "reviewed by a human before sending — there is no send path."
        ),
    ),
    Credential(
        "IRONVALUE_API_URL", "ironvalue", "IronValue API base URL",
        purpose="Base URL the client calls for /valuations.",
        where="Given directly by IronValue/the account owner.",
        breaks_without="No valuation. scoring.py's valuation input stays None.",
        required=False,
        secret=False,
    ),
    Credential(
        "IRONVALUE_API_KEY", "ironvalue", "IronValue API key",
        purpose="Auth credential sent on every /valuations call.",
        where="Given directly by IronValue/the account owner.",
        breaks_without="No valuation. scoring.py's valuation input stays None.",
        required=False,
    ),
    Credential(
        "IRONVALUE_GATEWAY_KEY_ID", "ironvalue", "IronValue API Gateway key id",
        purpose=(
            "The API is fronted by an API Gateway; this identifies the "
            "gateway-level key, separate from the API key itself."
        ),
        where="Given directly by IronValue/the account owner.",
        breaks_without="No valuation. scoring.py's valuation input stays None.",
        required=False,
    ),
    Credential(
        "IRONVALUE_REPORT_SECRET", "ironvalue", "IronValue report secret",
        purpose=(
            "Additional secret required alongside the API key — exact use "
            "not documented publicly; sent as given by IronValue."
        ),
        where="Given directly by IronValue/the account owner.",
        breaks_without="No valuation. scoring.py's valuation input stays None.",
        required=False,
    ),
]

CREDENTIALS_BY_KEY: Dict[str, Credential] = {c.key: c for c in CREDENTIALS}


# --- Non-credential tuning knobs ---------------------------------------
# Declared so the setup page and .env.example can be generated from one
# list, and so an operator can see that these exist. They have documented
# defaults in code and are safe to leave blank; a credential is not.

class Tunable:
    def __init__(self, key: str, label: str, default: str, purpose: str):
        self.key = key
        self.label = label
        self.default = default
        self.purpose = purpose

    def is_set(self) -> bool:
        return settings.get(self.key) is not None


TUNABLES: List[Tunable] = [
    Tunable("BUYERS_PREMIUM_RATE", "Buyer's premium rate", "0.05",
            "Fractional rate applied to the asking price to estimate "
            "revenue. Feeds the score's value component and Odoo's "
            "expected_revenue. Commercial terms change; this is why it is "
            "not a constant."),
    Tunable("BUYERS_PREMIUM_CAP", "Buyer's premium cap (USD)", "7500",
            "Ceiling on the premium. Blank or 'none' means uncapped. An "
            "uncapped rate overstates expected_revenue on every lot above "
            "the cap threshold, and that figure feeds invoicing."),
    Tunable("OPENAI_MODEL", "Model used for outreach drafts", "gpt-4o-mini",
            "Which OpenAI model writes the drafts. The default is chosen "
            "for cost — drafts are short and are reviewed by a human "
            "before sending. Any chat-completions model works."),
    Tunable("OPENAI_TIMEOUT", "Draft generation timeout (seconds)", "30",
            "How long to wait for a draft before falling back to the "
            "labelled template. A slow drafter must never hold up a scan."),
    Tunable("HTTP_TIMEOUT", "Outbound HTTP timeout (seconds)", "30",
            "Applied to every Bright Data request and to the Odoo XML-RPC "
            "transport, so an unreachable host cannot hang a scan."),
    Tunable("USE_MOCK_LISTINGS", "Use mock listings instead of the provider",
            "false",
            "Development only. When true, ListingProvider reads "
            "data/mock_listings.json and never calls Bright Data. Must be "
            "false or blank in production."),
]


# --- Status reporting --------------------------------------------------

def status() -> Dict:
    """Report configured/missing for every declared variable.

    Returns booleans and guidance text ONLY. No value from the
    environment is read into the result, in whole or in part — this is
    the function the HTTP setup page renders, and it must be impossible
    for it to leak a secret even if the page is left publicly reachable.
    """
    groups = []
    for group in GROUPS.values():
        entries = []
        for cred in CREDENTIALS:
            if cred.group != group.name:
                continue
            entries.append({
                "key": cred.key,
                "label": cred.label,
                "required": cred.required,
                "configured": cred.is_set(),   # boolean, never the value
                "purpose": cred.purpose,
                "where": cred.where,
                "breaks_without": cred.breaks_without,
                "notes": cred.notes,
            })
        set_count = sum(1 for e in entries if e["configured"])
        groups.append({
            "name": group.name,
            "label": group.label,
            "required": group.required,
            "summary": group.summary,
            "entries": entries,
            "configured_count": set_count,
            "total": len(entries),
            "partial": group.partial_is_error and 0 < set_count < len(entries),
            "complete": set_count == len(entries),
        })

    problems = _problems()
    return {
        "groups": groups,
        "tunables": [
            {"key": t.key, "label": t.label, "default": t.default,
             "purpose": t.purpose, "configured": t.is_set()}
            for t in TUNABLES
        ],
        "problems": problems,
        "ok": not problems,
        "missing_required": [c.key for c in CREDENTIALS
                             if c.required and not c.is_set()],
    }


def _problems() -> List[Dict]:
    """Every startup-blocking condition, as structured entries.

    Two kinds, and they are different faults:
      * missing_required — a credential the system cannot run without.
      * partial_group    — a group half-filled, which would fail later,
                           per-listing, inside a scan instead of here.
    """
    problems: List[Dict] = []

    for cred in CREDENTIALS:
        if cred.required and not cred.is_set():
            problems.append({
                "kind": "missing_required",
                "key": cred.key,
                "group": cred.group,
                "message": (
                    f"{cred.key} ({cred.label}) is not set. "
                    f"What stops working: {cred.breaks_without} "
                    f"Where to get it: {cred.where}"
                ),
            })

    for group in GROUPS.values():
        if not group.partial_is_error:
            continue
        members = [c for c in CREDENTIALS if c.group == group.name]
        present = [c for c in members if c.is_set()]
        if not present or len(present) == len(members):
            continue
        missing = [c for c in members if not c.is_set()]
        # A required group already reported each missing member above;
        # reporting the partial state again would be noise.
        if group.required:
            continue
        problems.append({
            "kind": "partial_group",
            "key": ", ".join(c.key for c in missing),
            "group": group.name,
            "message": (
                f"{group.label} is partially configured: "
                + ", ".join(c.key for c in present)
                + " is set but "
                + ", ".join(c.key for c in missing)
                + " is not. This group is optional as a whole — leave every "
                "key in it blank to disable the feature — but a half-filled "
                "group fails at use time instead of here. Missing: "
                + "; ".join(f"{c.key} — {c.where}" for c in missing)
            ),
        })

    return problems


def report_lines() -> List[str]:
    """Console rendering of current credential status, for startup.

    Names and states only. Never a value."""
    snap = status()
    lines = ["Credential check:"]
    for group in snap["groups"]:
        tag = "required" if group["required"] else "optional"
        lines.append(f"  [{tag}] {group['label']}")
        for entry in group["entries"]:
            mark = "OK     " if entry["configured"] else "MISSING"
            suffix = "" if entry["required"] else "  (optional)"
            lines.append(f"      {mark}  {entry['key']}{suffix}")
    return lines


def enforce(context: str = "startup") -> Dict:
    """Fail loudly unless every required credential is present.

    Call this at the top of any path that will spend money or write to
    the client's CRM. It raises MissingCredentialsError naming every
    offending key and where to obtain it; it never returns partially
    satisfied, never substitutes a default, and never continues in a
    reduced mode.

    Returns the status snapshot when everything checks out, so a caller
    can log what it verified.
    """
    snap = status()
    if snap["problems"]:
        detail = "\n".join(
            f"  * {p['key']}: {p['message']}" for p in snap["problems"]
        )
        raise MissingCredentialsError(
            f"Cannot start ({context}): the environment is not fully "
            f"configured.\n{detail}\n"
            "Copy .env.example to .env and fill in the keys named above "
            "(or export them in the environment). Every credential belongs "
            "to your own accounts; none ship with this software. The "
            "dashboard's Setup page (/setup) shows the same list."
        )
    return snap