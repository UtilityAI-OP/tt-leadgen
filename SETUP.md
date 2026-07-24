# Production Setup

Operational reference for deploying Tractor Tuesday against a production
Odoo instance. Verified against QA (`sales-qa.tractorhq.com`,
`tractorhq_qa`, Odoo **18.0-20260513**) on 2026-07-24.

---

## 1. Odoo records to recreate in production

Record IDs are **per-database**. The QA IDs below will NOT match
production. Recreate the three marked CREATE, then put the new IDs in
`.env`.

| Model | Name | QA ID | Action |
|---|---|---:|---|
| `utm.source` | `Tractor Tuesday Marketplace Scanner` | 53 | **CREATE** |
| `utm.campaign` | `TT Sourced Leads 2026` | 1 | **CREATE** |
| `crm.tag` | `TT Auto-Sourced` | 226 | **CREATE** |
| `utm.medium` | `Facebook` | 7 | exists — reuse |
| `crm.tag` | `Facebook` | 184 | exists — reuse |
| `res.users` | Kyle (`kyle@tractortuesday.com`) | 7 | exists — reuse |
| `crm.team` | `Sales` | 1 | exists — reuse |

Creation is **name-idempotent**: the provisioning step searches by exact
`name` first and reuses a match, so re-running against a database that
already has them creates nothing.

### Permissions required for the integration user

`crm.lead`: read, write, create, unlink. `crm.tag`, `utm.source`,
`utm.medium`, `utm.campaign`: read, create.

Not required and not held by the QA user: `ir.actions.act_window` read
(Settings group), `res.users` write.

### Fields written to `crm.lead`

`name`, `type`, `description`, `expected_revenue`, `city`, `user_id`,
`team_id`, `stage_id`, `source_id`, `medium_id`, `campaign_id`,
`tag_ids`, `referred`.

Notes:

- `type` is set to **`opportunity`**, not `lead`. On QA, `crm.group_use_lead`
  is disabled instance-wide (0 of 14 users hold it), so `type='lead'`
  records are created successfully over XML-RPC but are **invisible in the
  CRM UI**. Confirm the same setting in production before changing this.
- `description` is an **html** field (`sanitize=True`). Content is built as
  escaped HTML; plain newlines would collapse.
- `expected_revenue` is **monetary**. The key is omitted entirely when
  there is no value — never send nil to a monetary field.
- `referred` carries the Facebook Marketplace listing ID as a queryable
  handle. This is a stand-in; a dedicated `x_listing_id` custom field
  would be cleaner but needs Settings access.
- Only `name` and `type` are required on `crm.lead`. QA has no custom
  (`x_`-prefixed) fields — re-verify with `fields_get` on production.

---

## 2. Environment variables (`.env`)

Copy `.env.example` to `.env`. **`.env` is gitignored — never commit it.**

### Odoo connection

| Variable | Notes |
|---|---|
| `ODOO_URL` | e.g. `https://sales.tractorhq.com` |
| `ODOO_DB` | database name |
| `ODOO_USERNAME` | integration user login |
| `ODOO_API_KEY` | Preferences → Account Security → API Keys |

All four must be set. Any blank disables the real push and falls back to
a local JSON export at `data/odoo_export.json`.

### Odoo record IDs (from section 1)

`ODOO_USER_ID`, `ODOO_TEAM_ID`, `ODOO_SOURCE_ID`, `ODOO_MEDIUM_ID`,
`ODOO_CAMPAIGN_ID`, `ODOO_TAG_IDS` (comma-separated), `ODOO_STAGE_ID`.

Any unset ID is omitted from the create payload rather than sent as null.

`ODOO_STAGE_ID` is currently **blank** — Odoo then picks the
lowest-sequence stage (`Contacted`, id 1 on QA). QA stages are global
(`team_id` unset), so team assignment does not change the stage set.

### Other services

`BRIGHT_DATA_API_KEY`, `BRIGHT_DATA_DATASET_ID`, `TELEGRAM_BOT_TOKEN`,
`TELEGRAM_CHAT_ID`, `IRONVALUE_API_KEY`, `OPENAI_API_KEY`, `HTTP_TIMEOUT`
(seconds, default 30).

---

## 3. Scan configuration — `config.py`, not environment

These are module constants in `config.py`. They are **not** environment
variables; changing them requires a code edit and redeploy.

| Constant | Current | Purpose |
|---|---|---|
| `SEARCH_CITY` | `"Nebraska"` | Bright Data geo anchor — **see section 5** |
| `SEARCH_KEYWORD` | `"tractor"` | discovery keyword |
| `MAX_LISTINGS` | `100` | records per scan (billing unit) |
| `REFRESH_INTERVAL_MINUTES` | `60` | dashboard background refresh cadence |
| `MIN_PRICE` / `MAX_PRICE` | `5000` / `70000` | price band, enforced after fetch |
| `SCORE_THRESHOLD` | `65` | single gate for Telegram, draft, and CRM push |
| `STALE_AFTER_DAYS` | `60` | time-based aging window |
| `ENABLE_STALE_AGING` | `False` | **must stay False — see section 5** |

`SCORE_THRESHOLD` gates all three downstream actions. `TELEGRAM_SCORE_THRESHOLD`
remains as a deprecated alias.

Bright Data billing is **$0.0025/record** ($250/100K). Cost per scan =
`MAX_LISTINGS × anchors × $0.0025`. At 100 records hourly that is
~$182/month; every 4 hours, ~$46/month.

---

## 4. QA-only mail workaround

Every `crm.lead` create is sent with this context:

```python
CREATE_CONTEXT = {
    "mail_auto_subscribe_no_notify": True,
    "mail_create_nolog": True,
}
```

**Why:** setting `user_id` makes Odoo send an assignment notification. The
QA instance has no outgoing sender address configured, so the notification
raises `Fault 2: "Unable to send message, please configure the sender's
email address."` — and because the mail send is in the same transaction,
**the entire create rolls back**. Without this context, no lead can be
created at all on that instance.

Neither flag disables field tracking; the chatter still records changes.
The only suppressed behaviour is the assignment notification email and the
"created" chatter entry.

**Production action:** if production has outgoing mail configured and the
team wants assignment notifications, remove `mail_auto_subscribe_no_notify`
from `OdooClient.CREATE_CONTEXT` in `odoo_client.py`. Keep it if the
integration should stay silent. Verify production mail is configured
either way — this failure mode is silent from the caller's side apart
from the logged error.

---

## 5. Listing lifecycle — `ENABLE_STALE_AGING` must stay off

A listing is deactivated only on an authoritative signal:

1. Bright Data reports `is_sold=True` → immediate deactivation.
2. Not seen for `STALE_AFTER_DAYS` → time-based aging, **currently disabled**.

`absent_count` increments when a known listing is missing from a fetch and
resets on any sighting, but **never** deactivates anything. It is a
staleness signal only. Absence is not evidence of a sale: the Bright Data
call is a capped discovery slice (`discover_new` / `discover_by=keyword`,
`limit_per_input`), not an enumeration of a stable result set. At the
observed re-match rate, a 3-consecutive-miss rule would falsely mark ~79%
of live listings as sold.

Absence is computed from the **pre-filter** fetch. A listing repriced
outside the band or retagged into an excluded category is still present
and must not read as a delisting.

### Why aging is disabled

`SEARCH_CITY` is geo-targeted incorrectly. The Bright Data `city` input is
transmitted and honoured, but expects a **city name**; `"Nebraska"` is a
state and resolves to a location in Indiana. Measured:

| `city` sent | Locations returned |
|---|---|
| `"Nebraska"` | Indiana ×9, Ohio ×1 |
| `"Omaha"` | Iowa ×3, Missouri ×2, Kansas ×2, Nebraska ×1, Illinois ×1 |

Because scans do not currently cover the target market, listings are never
re-seen and the staleness clock would deactivate live inventory.

**Do not set `ENABLE_STALE_AGING = True` until geo-targeting is confirmed
against the intended market.** The aging logic is implemented and tested;
enabling it is a one-line change once `SEARCH_CITY` is correct.

Note the anchor radius is wide and crosses state lines — a single city
anchor does not yield single-state results. Statewide coverage requires
several anchors, at proportionally higher per-scan cost.

---

## 6. Verification

```bash
python -m pytest -q        # 73 tests, no network access required
python main.py --scan      # one live scan
```

All Odoo client tests use a mocked XML-RPC transport and never contact a
real server. Odoo failures (auth, timeout, unreachable host, rejected
create) are logged and skipped — a CRM error never aborts a scan. Leads
that fail to push are preserved in `data/odoo_export.json` and retried on
the next scan; only a real Odoo record ID marks a listing as pushed.
