# Tractor Tuesday Marketplace Scanner
## Engineering Handover

**Audience.** An engineer who has never seen this codebase and will own it
without access to the people who built it.

**How to read the claims in this document.** Every statement about how the
listing provider behaves is labelled **Measured** — with the date and the dataset
or snapshot it was measured against — or **Unverified**, with what would settle
it. Nothing is asserted that was not observed, and nothing observed is softened.
Where a number could not be established, this document says so rather than
supplying a plausible one.

**If you read only one section**, read **5 (Provider behaviour)** before changing
anything about targeting, and **13 (Known limitations)** before trusting any
number the system produces.

---

## 0. Scope and ownership

This software was commissioned as **work for hire**. All rights are assigned to
the client on delivery; the author retains no licence-back and no residual claim.
See `LICENSE`.

The signed contract covered lead sourcing: scrape, filter, score, draft, alert,
push to CRM. Two further features were requested after signing and **delivered at
no additional charge**, recorded here so the distinction is legible to whoever
inherits this:

| Addition | Requested | Covered in |
|---|---|---|
| Authentication and per-user contact attribution | 2026-08-01 | Section 8 |
| Account requests, three roles, admin-configurable settings | 2026-08-02 | Sections 7.2, 8 |

**This document is the single handover reference.** An earlier, longer draft of
the same material existed and was deleted rather than kept with a banner on it —
two documents claiming to be the handover is exactly the drift this system is
built to avoid, and it remains in git history if the working notes are ever
wanted.

Two companions, neither an alternative to this one:

| Document | Purpose |
|---|---|
| `docs/CLICK_TEST.md` | Manual browser checklist. Covers what automated tests cannot: layout, clicking, and JavaScript actually executing |
| `docs/DELIVERY_READINESS.md` | A point-in-time statement of what had and had not been exercised at handover |

---

## 1. What this is

### 1.1 The problem

A farm equipment auction house needs machines to sell. Its supply comes from
persuading owners to consign equipment rather than sell it privately. Finding
those owners is manual work: someone scrolls Facebook Marketplace looking for
tractors listed for private sale, and messages the promising ones.

This system does the finding. It watches Facebook Marketplace through a scraping
provider, scores each listing for how likely the seller is to consign, and writes
the good ones into Odoo CRM as opportunities for a salesperson to work.

It is a **lead sourcing** tool. It does not buy anything, does not value
machinery, and does not contact anyone.

### 1.2 The business model, and why it determines everything

The operator runs auctions and earns a **buyer's premium**: a percentage of the
hammer price, capped at a fixed dollar amount. Revenue comes from *getting
machines consigned*, not from buying them cheaply.

**This single fact determines the entire scoring model.** An underpriced machine
earns the operator *less*, and the discount goes to the buyer. Any scoring that
rewards a bargain is scoring for a different business. Section 6 is the long
version, and it is the section most likely to be misunderstood by someone
improving this system in good faith.

---

## 2. The funnel

Each stage removes something, and each removal has a reason.

| # | Stage | Removes | Why | Module |
|---|---|---|---|---|
| 1 | **Trigger** | — | One provider request per (keyword × seed city) | `brightdata_client.trigger_async` |
| 2 | **Collect** | — | Poll until the snapshot is ready, then fetch it | `brightdata_client.poll_status` |
| 3 | **Normalise** | — | Provider record → internal listing shape | `brightdata_client.normalize_record` |
| 4 | **In-market filter** | Listings outside the allowed states, and listings whose location cannot be parsed | **The only real geographic filter.** The provider's city input is a bias, not a filter (5.5) | `in_market.filter_to_market` |
| 5 | **Category tag** | Nothing | Tags every listing with a detected equipment type. Tagging always happens; filtering on it is opt-in (12.9) | `equipment_category.tag_listing` |
| 6 | **Content filters** | Outside the price band, outside the year range, matching an excluded keyword, or an excluded category | Local enforcement of what the provider cannot do | `pipeline.run_fetch_and_score` |
| 7 | **Store** | Duplicates | Deduplicated by listing id; price history accumulated | `store.Store.save_listing` |
| 8 | **Score** | Nothing | 0–100 plus human-readable reasons | `scoring.score_breakdown` |
| 9 | **Route** | Below-threshold listings, and anything a person has already acted on | Draft, alert, CRM push | `crm_routing.handle_qualified_listing` |

**Stages 4 and 6 discard most of what was paid for.** The provider bills per
record fetched, including every record these stages reject. Stage 4's counts are
therefore the operator's real economics and are persisted per run (section 10).

Three things this funnel deliberately does **not** do:

- It does not re-filter results on the search keyword. Doing so destroys yield,
  because machines are titled by make and model (5.6).
- It does not deactivate a listing merely because it was absent from a scan
  (12.6).
- It does not send anything to a seller (12.5).

---

## 3. Architecture

### 3.1 Shape

A single Python process. No database, no message queue, no external state store.
The dashboard is a FastAPI application that runs the scan on a background thread;
the CLI runs the same pipeline once and exits. Both write to the same JSON files
under `data/`, guarded by a cross-process advisory file lock.

**The two entry points share one pipeline, deliberately.** They did not always:
the dashboard once had its own record normaliser and never pushed to the CRM, so
whether a lead reached Odoo depended on which button started the scan. Do not
reintroduce a second path.

### 3.2 Modules

| Module | Owns |
|---|---|
| `main.py` | CLI: `--check`, `--scan`, `--dashboard`, `--dry-run`, `--clean`, `--inspect`, `--add-user`, `--list-users` |
| `dashboard.py` | FastAPI app, routes, background scan thread, dashboard markup |
| `pipeline.py` | The scan: fetch → filter → store → score → route. Both entry points call this |
| `brightdata_client.py` | Provider HTTP: trigger, poll, fetch, normalise |
| `listing_provider.py` | Thin indirection over the provider, plus a mock path for development |
| `snapshot_ledger.py` | Records every snapshot id at trigger time so a paid-for snapshot is never lost |
| `in_market.py` | Geographic enforcement, post-fetch. The only hard location filter |
| `search_config.py` | The persisted search configuration: schema, validation, provider payload, cost estimate |
| `equipment_category.py` | Category tagging heuristic over listing text |
| `parsing.py` | Make, model, hours and year parsed from listing text |
| `scoring.py` | The scoring model |
| `premium.py` | Buyer's premium: rate, cap, and the revenue figure written to Odoo |
| `store.py` | The listing store: dedup, price history, lifecycle flags, suppression stamps, contact attribution |
| `contact_status.py` | The `NEW → CONTACTED → RESPONDED → DEAD` state machine and its history |
| `crm_routing.py` | What happens to a listing that clears threshold. The audited CRM write path |
| `drafting.py` | Outreach draft generation and the content validator that rejects unsafe drafts |
| `odoo_client.py` | Odoo XML-RPC: authenticate, create `crm.lead`, verify stage, JSON export fallback |
| `telegram_client.py` | Telegram Bot API alerts |
| `telegram_identity.py` | Resolving a Telegram button press to an accountable person (12.7) |
| `users.py` | Accounts, scrypt password hashing, Telegram identity binding |
| `auth.py` | Server-side sessions and the role dependencies |
| `account_requests.py` | The public request queue, setup tokens, rate limiting |
| `admin_config.py` | Admin-editable operational settings and the change audit |
| `credentials.py` | The credential registry and the startup gate |
| `settings.py` | Environment loading. The single place a secret is read |
| `config.py` | Scoring and lifecycle constants, shared filter helpers. **No search targeting** |
| `run_stats.py` | Per-run yield counts, as a bounded rolling history |
| `yield_measure.py` | Funnel measurement harness. Measures; never alerts, drafts or pushes |
| `verification.py` | The three queued verification experiments |
| `write_manifest.py` | Reports exactly what a live scan would write, and where. Read-only |
| `frontend_audit.py` | Static audit of every page's HTML and JavaScript |
| `repo_audit.py` | Does the repository contain the system? Run before any delivery (4.8) |
| `archive_legacy.py` | One-off: stamps pre-fix listings as superseded and suppressed |
| `paths.py`, `filelock_compat.py`, `exceptions.py` | Path resolution, cross-platform locking, shared exception types |

### 3.3 Where state lives

Everything is a JSON file in `data/`, beside the application. Every store creates
its own directory and copes with an absent file, so a fresh install needs no
manual setup.

| File | Contents |
|---|---|
| `search_config.json` | The active search configuration |
| `listings.json` | Every listing ever seen: history, lifecycle flags, contact attribution |
| `alerts.json` | Append-only alert log |
| `run_stats.json` | The last 50 runs' yield counts |
| `snapshot_ledger.json` | Every snapshot triggered, and its state |
| `odoo_export.json` | Leads whose CRM push did not succeed |
| `users.json` | Accounts and password hashes |
| `sessions.json` | Live sessions. Deleting a row logs that session out |
| `account_requests.json` | The account request queue |
| `admin_config.json`, `config_audit.json` | Admin settings and every change to them |
| `verification_runs.json`, `yield_measurements.json` | Verification results |

`listings.json` is read and rewritten whole under a lock on every mutation. That
is fine at hundreds of records and is the first thing to replace if the store
grows into the tens of thousands.

### 3.4 Scheduled versus on demand

| Runs | Trigger | Cadence |
|---|---|---|
| Background scan | Dashboard startup, in-process thread | From the config's `run_frequency`: hourly, every 6h, or daily |
| On-demand scan | "Run now", or `python main.py --scan` | Manual |
| Everything else | HTTP request | On demand |

There is no external scheduler and no worker process. **If the dashboard process
stops, scanning stops.** The background thread is not started at all when a
required credential is missing (4.5).

---

## 4. Setup from zero

### 4.1 Requirements

- **Python 3.10 or newer.** This floor is set by the dependencies, not by our
  code — every package in `requirements.txt` declares `requires-python >= 3.10`.
  Our own source parses under the 3.10 grammar, asserted by
  `tests/test_portability.py`.
- Accounts you own and pay for (4.2).

```bash
git clone https://github.com/UtilityAI-OP/tt-leadgen.git
cd tt-leadgen                      # or whatever you named the directory
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

That is the whole installation. No file to create by hand, no directory to
pre-make. `tests/test_portability.py` proves it by copying only the tracked files
into an empty directory with a blank `.env`, starting the app, and asserting it
names every missing credential.

### 4.2 Whose accounts these are

> Every credential is **yours**. You create each account, you hold each key, and
> **per contract you pay all API and hosting costs**: Bright Data per record
> fetched, OpenAI per draft generated, Odoo and Telegram per your own plans.
>
> No key ships with this software. Nothing has a working default. There is no
> shared or vendor-supplied account to fall back to — deliberately, because a
> system that can silently spend someone else's money is a system nobody can
> audit.

| Key | Required | What breaks without it |
|---|---|---|
| `BRIGHT_DATA_API_KEY` | **Yes** | Everything. No scan runs at all |
| `BRIGHT_DATA_DATASET_ID` | **Yes** | Everything |
| `ODOO_URL`, `ODOO_DB`, `ODOO_USERNAME`, `ODOO_API_KEY` | **Yes** | No CRM push; leads land only in `data/odoo_export.json` |
| `ODOO_STAGE_ID` | **Yes** | The scan refuses to start. See 4.4 |
| `ODOO_USER_ID` | No | The opportunity is owned by the service account and hidden behind the CRM's default "My Pipeline" filter |
| `ODOO_TEAM_ID` | No | Belongs to no team; missing from team views and reporting |
| `ODOO_SOURCE_ID`, `ODOO_MEDIUM_ID`, `ODOO_CAMPAIGN_ID`, `ODOO_TAG_IDS` | No | Sourced leads cannot be told apart from manually entered ones — this is the commission trail |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | No, **all-or-nothing** | No alerts. Scan, scoring and CRM push unaffected |
| `OPENAI_API_KEY` | No, recommended | No tailored drafts; every lead still reaches the CRM with a labelled template |

`.env.example` documents each one: what it is, where to obtain it, and what stops
working without it.

**Where to get them.** Bright Data: account settings → API keys, on an *active*
account with a payment method. Odoo: create a dedicated integration user, then
Preferences → Account Security → New API Key. Telegram: message @BotFather, send
`/newbot`; find the chat id by messaging the bot and reading `message.chat.id`
from `getUpdates`. OpenAI: platform.openai.com → API keys.

### 4.3 Odoo: the constraint that matters

> **Records are created as `type='opportunity'`, never `type='lead'`.**
>
> Where Odoo's separate Leads stage is switched off instance-wide (the
> `crm.group_use_lead` group held by no users), a record created with
> `type='lead'` over XML-RPC **succeeds** — the API returns a record id, no error
> is raised, nothing logs a problem — and the record is **invisible in the CRM
> UI**. A silent write to nowhere.
>
> Leads were disabled instance-wide on the QA environment this was verified
> against (Odoo 18.0, 2026-07-24; 0 of 14 users held the group). **Check your own
> production instance** before changing this. Test it directly: create one record
> with `type='lead'` over XML-RPC and look for it in the UI.

The integration user needs create rights on `crm.lead`, read on `crm.stage`, and
read/create on `crm.tag`, `utm.source`, `utm.medium`, `utm.campaign`. It does not
need Settings access.

### 4.4 `ODOO_STAGE_ID` is required and validated live

It used to be optional. A blank value did not leave the stage empty — Odoo filled
it with its **lowest-sequence stage**, which on a stock pipeline is named
**"Contacted"**. Every sourced lead therefore asserted an outreach event that
never happened, successfully, with no error anywhere.

Three layers enforce it now:

| Layer | Behaviour |
|---|---|
| Credential gate | A blank value fails startup, naming the key |
| `OdooClient.assert_stage_ok()` | Reads `crm.stage` from the live instance at every scan start; raises listing every real stage if the configured id is absent |
| `OdooClient.push_lead()` | Refuses to create a record with no stage, preserves the lead in the JSON export, returns `None` so the next scan retries |

The live check runs every startup because stage ids are per-database and can be
renamed or deleted by anyone with CRM settings access.

**Record ids are not portable between databases.** Read every `ODOO_*_ID` from
the instance you are configuring.

### 4.5 First run

```bash
python main.py --check                      # names every missing credential. No network, no spend
python main.py --add-user you --admin       # the first account; password prompted, never echoed
python main.py --dashboard
```

There is no public sign-up, so the first administrator is created from the
terminal. The password is read with `getpass` — never a command-line argument,
because arguments land in shell history and in `ps` output.

Then sign in, open **Settings**, and save a search configuration. **There is no
default configuration and no fallback**: until one is saved, every scan path
refuses to run (12.1).

Optional deployment settings: `TT_HOST` (default `0.0.0.0`), `TT_PORT` (default
`8000`), `TT_OPEN_BROWSER`.

### 4.6 Confirming it works

| Check | Command | Good |
|---|---|---|
| Credentials | `python main.py --check` | "Every required credential is present" |
| Tests | `python -m pytest -q` | All pass. No network required |
| Front end | `python frontend_audit.py` | No findings |
| **The repository itself** | `python repo_audit.py` | No findings. **Run this before any delivery** — see 4.8 |
| What a scan would write | `python write_manifest.py` | Names your Odoo instance and every field. Read-only |
| Provider reachable | Dashboard → Run now | A snapshot id, then a record count |
| Geography | Run stats | `in_market` a meaningful fraction of `fetched` (section 10) |
| Drafting | `python -m drafting` | Three drafts; exits non-zero if any fell back |
| CRM | Odoo pipeline | An opportunity in your entry stage, description ending "Created by … Created at …" |

### 4.7 Security notes for deployment

- **`.env` is the only file holding secrets.** It is gitignored. If a value is
  ever exposed, rotate it at the provider.
- **Every route is behind a login**, which is why binding `0.0.0.0` is
  reasonable. Sessions use an `HttpOnly; SameSite=Lax` cookie **without**
  `Secure`, deliberately: this is often deployed over plain HTTP on a private
  network, and a `Secure` cookie would silently never be sent, locking everyone
  out with no error. **Set it at the reverse proxy when serving over HTTPS.**
- **No credential is ever logged.** The provider's `Authorization` header is
  never printed and the dataset id is redacted from request logging.

### 4.8 Before you deliver a change: `repo_audit.py`

```bash
python repo_audit.py        # exits non-zero on any finding
```

The test suite runs against the **working tree**. Nothing about a green suite
tells you what a `git clone` contains, and the two can differ completely.

They did here. On 2026-08-01 this repository tracked 35 files; twenty-three
modules, the whole of `docs/` and twenty-one test files existed only in one
working tree. A clone therefore produced the **pre-fix** system — with
`SEARCH_CITY = "Nebraska"`, no authentication, no in-market filter, no
suppression stamps, and a resurrected `ironvalue_client.py` drafting fabricated
appraisals under a third party's trademark.

**And it imported cleanly and ran.** A clone that fails announces itself. That
one would not have.

The trap is symmetric and both halves are checked:

| Direction | Failure | Consequence |
|---|---|---|
| **Forward** | A file on disk, not in the index | Their clone does not have it |
| **Backward** | A file in the index, not on disk | Their clone **resurrects** it |

`tests/test_repo_audit.py` runs the same checks in CI, and additionally proves
the audit catches each failure rather than passing because it matches nothing.

---

## 5. Provider behaviour

**This is the most valuable section in this document.** Everything here was
established by measurement, most of it after the corresponding assumption had
already been wrong in production. **The provider's published input schema is not
a reliable guide to what the provider does.**

All measurements are against Bright Data's Facebook Marketplace *discover by
keyword* dataset (`gd_lvt9iwuh6fbcwmx1a`) on the dates given. Dataset and
snapshot ids appear as evidence citations — a dataset id is a catalog entry and a
snapshot id is a receipt; neither authenticates anything.

### 5.1 A state name in the `city` field returns essentially none of that state

**Measured.** A scan configured with `city="Nebraska"` produced **431 listings
containing zero Nebraska records.** 315 were Texas.

The provider accepted the value silently, returned HTTP 200, and produced a
plausible-looking result set that was entirely wrong. Nothing in the response
indicated a problem. The defect survived until someone read the locations.

Those 431 listings are still in the store, archived and suppressed (12.3).

**Guard:** `search_config.looks_like_a_state()` rejects a state name or two-letter
code in a `city` field at save time. A state in a city field is structurally
impossible to save.

### 5.2 A bare city name can resolve to a different state entirely

**Measured 2026-07-29.** Seeding `city="Hastings"` returned **236 of 300 listings
from Washington State** and exactly **one** from Nebraska. Seeding `"Grand
Island"` returned 203 Nebraska.

Same failure shape as 5.1: accepted, plausible, wrong. And "it worked for Grand
Island" was luck — every city this project has seeded exists in several states
(Hastings NE/MN/MI/NY, York NE/PA/SC, Kearney NE/MO, Grand Island NE/NY).

**Guard:** `SearchConfig.provider_city()` is the only place a provider `city`
string is constructed, and it always produces `"City, ST"`.

> **Unverified.** That the `"City, ST"` form actually fixes resolution **has never
> been confirmed against the provider** — the account was inactive throughout.
> **What would settle it:** `python verification.py ab`. Two requests, one
> variable. **This is the first thing you should run** (13.2).

### 5.3 The published schema is wrong: `radius` does not filter

**Measured 2026-07-28.** `radius` is in the documented input schema and is
accepted — where a nonsense field and a `state` field are both rejected, so the
acceptance is meaningful rather than the API ignoring unknown keys.

It does not filter. `radius=25` around Grand Island returned listings from
**Brainerd, Minnesota** and **Excelsior Springs, Missouri**, and the Nebraska
share was unchanged (56% → 57%).

`state` is rejected outright: `"This input should not contain a state field"`.

**Consequence:** `radius` is deliberately absent from this system's configuration
(12.4).

### 5.4 `city` performs no validation at all

**Measured 2026-07-28.** Both `"Nebraska"` and the literal string
`"zzzz not a real place zzzz"` returned HTTP 200.

There is no server-side validation to lean on. Every guard the operator gets is
in `search_config.py`, which is why that module raises rather than falling back.

### 5.5 `city` is a soft bias, never a hard filter

**Measured.** Even with correct targeting, a substantial fraction of every batch
is out-of-market:

| Seed | In-market | Out-of-market | Date |
|---|---|---|---|
| Grand Island | 10 of 18 | 44% | 2026-07-28 |
| Grand Island | 13 of 23 | 43% | 2026-07-28 |
| Grand Island | 203 of 300 | 32% | 2026-07-29 |

Out-of-market records spread across Iowa, Kansas, South Dakota, Oklahoma, North
Carolina, New York and California.

**Across the runs recorded in this repository, roughly one third to nearly half of
every batch was out-of-market under correct targeting. You pay for all of it.**
This is the single largest driver of cost per usable lead (section 9).

**Consequence:** geographic enforcement is local and post-fetch, in `in_market.py`,
on the state suffix of each listing's own location string. No geocoding — the
provider returns well-formed `"City, ST"` values. A listing whose state **cannot
be parsed is rejected**, not admitted, and counted separately, so a change in the
provider's location format shows up as a rising `unparseable_location` count
rather than silently readmitting out-of-state inventory.

### 5.6 Re-filtering results on the search keyword destroys yield

**Measured against snapshot `sd_ms5crxb4u76uz4c0v` (2026-07-28).** Requiring the
word "tractor" to appear in the title or description dropped **13 of 19 in-market
listings** — including **every single one that cleared the price band.** Among
those discarded: "2012 John Deere 4940" at $50,000, "Case IH Magnum 340", "2014
Massey Ferguson 1840". Yield was zero.

The reason is obvious in hindsight: **real machines are titled by make and
model**, not by category noun.

**Consequence:** `pipeline.matches_keywords()` applies the **exclusion** list
only. The `keywords` parameter is accepted and deliberately unused — every record
in the batch was already found by searching for one of them. Exclusions *are*
enforced locally, because the provider has no exclusion mechanism at all.

**Do not "fix" the unused parameter by using it.**

### 5.7 One keyword per input record; arrays are rejected

**Measured 2026-07-28.** `{"keyword": ["tractor", "combine"]}` is rejected with
`["keyword", "This field must be a valid text"]`. `city` is required on every
record.

**Consequence:** the input array is `len(keywords) × len(search_cities)` records,
one provider call each. Spend scales with that product.

### 5.8 `limit_per_input` is approximate

**Measured 2026-07-28.** Requesting 25 returned **18** in one snapshot and **23**
in another. Two 25-record scans from the same seed returned 19 and 22 in-market.

Treat `expected_records_per_scan()` as an **upper bound**, and any single run as a
sample rather than a rate.

### 5.9 Account state surfaces as an HTTP 400

**Measured.** An inactive account returns HTTP 400 `"Customer is not active"` on
trigger — indistinguishable from a malformed request unless you read the body.

### 5.10 Snapshots can be triggered, billed, and never delivered

**Measured.** During a 12-request measurement run the process was interrupted
twice — once killed, once crashed on the unhandled 400 above. Both times the
already-billed snapshots survived on the provider's side, but nothing local had
recorded their ids. A recovery script then waited 30 minutes for one snapshot,
gave up, and returned an empty list: **282 already-paid records silently became
"no results".**

**Consequence:** `snapshot_ledger.py`. Every snapshot id is written down at
trigger time, *before* the first poll. A snapshot polled past its deadline is
recorded `stuck`, never treated as empty, and `records: null` means *unknown*,
which is a different fact from zero.

### 5.11 Evidence summary

**What "Measured" means here, precisely.** Each of these was observed against the
live provider on the date given. The observations themselves are **not
reproducible from this repository**: the raw snapshots are not committed (`data/`
is gitignored, and the snapshots are scraped listing data rather than source).
You cannot re-derive these numbers — you can only re-run the experiments.

**What the tests do and do not do.** `test_search_config.py`,
`test_in_market.py`, `test_content_filters.py` and `test_equipment_category.py`
assert that these findings remain *stated* in the code — that the error message a
user sees still explains the 431-listing result, that the module docstring still
records 10/18, and that the guards derived from them still reject what they
should. They **do not verify the measurements**, which would require the provider.

That distinction matters: the tests stop the reasoning being deleted by someone
who does not know why it is there. They are not evidence that the numbers are
right. The evidence is the dates and snapshot ids below, and your own re-run.

| Claim | Status | What would settle it |
|---|---|---|
| A state name in `city` returns ~0% of that state (0 of 431) | **Measured** | — |
| A bare city can resolve to another state (236/300 WA) | **Measured** | — |
| `radius` is accepted but does not filter | **Measured** | — |
| `state` is rejected outright | **Measured** | — |
| `city` accepts any string, including garbage | **Measured** | — |
| `city` is a soft bias; 32–44% out-of-market observed | **Measured** | — |
| One keyword per record; arrays rejected | **Measured** | — |
| Re-filtering on the keyword destroys yield (13 of 19) | **Measured** | — |
| `limit_per_input` is approximate | **Measured** | — |
| Inactive account → HTTP 400 "Customer is not active" | **Measured** | — |
| **That `"City, ST"` fixes city resolution** | **Unverified** | `python verification.py ab` — written, tested offline, never run |
| **Whether errored records are billed** | **Unverified** | Compare an invoice line against `snapshot_ledger.json` counts for the same period |
| **The account's actual per-record rate** | **Unverified** | Read it off the plan page and set `cost_rate_confirmed`. `/customer/balance` returns 403 |
| **Whether a re-fetched snapshot is billed again** | **Unverified** | Fetch one consumed snapshot twice and compare invoice lines |
| **Whether out-of-market share improves with better seeds** | **Never measured** | `python verification.py yield` across two seed strategies |
| **New qualifying listings per week** | **Never measured** | `verification.py yield`, then `repeat` at T+7 |

---

## 6. The scoring model

### 6.1 What the score predicts

> **The score is the likelihood that this seller will consign this machine, and
> how much that consignment is worth if they do.**
>
> **It is not, and must never become, an assessment of whether a machine is a
> bargain.**

Revenue is a capped percentage of hammer price. An underpriced machine earns
*less*, and the discount goes to the buyer. Buy-low arbitrage scoring is correct
for a dealer buying inventory to resell, and wrong here.

### 6.2 Why this is stated so emphatically

The previous model awarded **45 of 100 points** for an asking price *below* an
estimated market value. It produced exactly the inversion you would predict.
Measured against real listings on 2026-07-28:

| Listing | Old score |
|---|---|
| $10,000 zero-turn mower | **52** |
| $160,000 Case IH Magnum 340 | **33** — labelled "priced above market" |

The three most valuable machines the system had ever seen all scored 31–34 out of
100.

The "estimated market value" it compared against was a **16-row hand-typed
make-to-value table with an arithmetic ceiling of $45,000** — it could not
represent a six-figure machine at all. It was deleted rather than repaired;
raising its ceiling would only have invented larger numbers. Worse, its output was
quoted in outreach drafts under a third party's real trademark, implying an
appraisal that had never happened.

**If you are about to reintroduce a valuation-versus-asking-price term, this
section is the reasoning you were looking for.** The business model has to change
first.

### 6.3 Components

**Base — 100 points**

| Component | Weight | Measures | Why weighted this way |
|---|---|---|---|
| Value | **60** | Expected buyer's premium as a fraction of the cap | It is the revenue. Monotonic and **saturating exactly at the cap**, because above the cap additional machine value earns nothing. Never a penalty |
| Category fit | **30** | How well the detected equipment type matches what the platform moves | Second-largest driver. Coarse on purpose — a heuristic over a heuristic |
| Engagement | **10** | Description length, as a proxy for a seller who is actually trying to sell | Weakest of the three, and honestly labelled a proxy |

Category fit multipliers: tractor, combine, planter, sprayer, tillage, hay = 1.0;
skid steer, implement = 0.5; truck, mower = 0.15; **unknown = 0.4**. Unknown sits
mid-range and is labelled unknown in the reasons — never silently treated as a
good match.

Engagement is `min(10, description_length / 200 × 10)`, maxing out at 200
characters.

**Bonus — up to +25, clipped so the total never exceeds 100**

| Signal | Points |
|---|---|
| Most recent price change was a decrease | +15 |
| Price dropped at some earlier point | +10 |
| Days unsold | up to +10, starting at day 7, maxing at day 52 |

### 6.4 Why engagement was reduced from 20 to 10

**Measured against the 431 archived listings:** 230 of 431 (53%) scored the full
20/20, and 107 of the 118 scoring ≥55. Exactly one scored zero. At that
distribution the component was not ranking anything — it was handing almost every
listing the same flat bonus and diluting the two components that do discriminate.

It was reduced rather than deleted: a seller who wrote 200 characters really is
more engaged than one who wrote 20. The reweight reordered **413 of 431** listings,
so it separates rather than shifting everything uniformly.

### 6.5 Why motivation is a bonus, not part of the base

Evidence of seller motivation only accrues **after a listing has been seen more
than once.** Folding it into the base made every first sighting score ~0 on that
component, so the threshold measured "how long have we been watching" rather than
"how good is this lead".

**Measured:** on the archived set that put **0 of 431 above threshold**, with a
maximum score of 49.

### 6.6 Missing data is missing

A listing with no asking price does **not** get a neutral or estimated value
score. Its value component is not scored at all, and `basis` records why.

**And the base is not rescaled.** An earlier draft divided by the components it
could evaluate, so a listing with no asking price but a good category and a full
description scored **100 — the maximum possible, precisely because we knew least
about it.** Rescaling rewards missing data. The value component simply contributes
nothing, capping an unpriced listing at 30 + 10 + bonus.

**An implausible price is treated identically to a missing one.** "2026 Agco
dt275b" at $1,234,567 and "ISO grass hay" at $123,456 both scored 100 under the
old weights. `scoring.implausible_price()` flags a price whose digits form a
strictly ascending run, a descending run, or a single repeated digit, of length 5
or more. Such a price is not believed; the listing is **never discarded**, only
the price claim is.

**Why not a price ceiling**, which is the obvious alternative:

| Ceiling | Would have rejected |
|---|---|
| $250,000 | John Deere S780 combine ($385k), Fendt 1050 Vario ($612k), New Holland CR10.90 ($499k) |
| $500,000 | Fendt 1050 Vario ($612,500) |

Those six-figure machines are exactly the leads this system was rebuilt to
surface. Magnitude cannot separate a fabricated price from a genuinely expensive
one, because expensive machines really exist. The digit *pattern* can: measured
against all 431 archived listings it flags **4, with 0 false positives** — all
four at $12,345, on listings titled "Tractor", "Skid loader" and two dealer
sale-event posts.

### 6.7 The premium calculation

`premium.py` owns it, and it is a **revenue figure, not a display nicety** — it
feeds Odoo's `expected_revenue` and, downstream, referral invoicing.

It replaced a flat, **uncapped** 5% inlined in two places. At the current figures
that recorded a $300,000 lot as **$15,000** of expected revenue against a true
**$7,500** — exactly double, in the direction that inflates apparent revenue.

`buyers_premium()` returns `None` — never `0.0` — when the price is unknown,
because "no sale price known" and "a sale that earns nothing" are different facts.
That `None` is what keeps an unknown out of `expected_revenue` rather than writing
a confident zero.

Current terms: **5% of hammer price, capped at $7,500** — so the cap binds at a
hammer price of $150,000, above which additional machine value earns nothing more.

### 6.8 The threshold

`config.SCORE_THRESHOLD = 58`. One number gates the Telegram alert, the drafted
message and the CRM push. There used to be two (65 for Telegram, a hardcoded 70
for drafts and CRM), creating a silent 65–69 dead band.

**58 is provisional. See 13.3 before relying on it.**

---

## 7. Configuration reference

### 7.1 Search configuration

Lives at `data/search_config.json`, edited on the Settings page, validated before
it ever reaches disk. **An invalid config is never saved and never loaded.**

| Field | Valid values | Effect | Boundaries |
|---|---|---|---|
| `search_cities` | Non-empty list of `{city, state}`. `city` a real city, no comma, **not** a state name or code | Provider seeds | Empty → error. State in `city` → error. Missing `state` → error |
| `allowed_states` | Non-empty list of 2-letter codes | **The hard geographic filter** | Omitted → defaults to the seed cities' states. Unknown code → error |
| `keywords` | At least one non-blank | Provider discovery terms | Empty → error. **Not re-applied to results** (5.6) |
| `excluded_keywords` | May be empty | Substring match on title + description | Applied locally; the provider has no exclusion feature |
| `price_min` / `price_max` | Integer ≥ 0, or null | Price band, post-fetch | `null` means genuinely unbounded. `min > max` → error |
| `year_min` / `year_max` | 1900–2100, or null | Year range | **A listing with no parseable year is kept** |
| `score_threshold` | 0–100 | Used by the measurement harness only — **not the live gate** | Outside range → error |
| `limit_per_input` | 1–1000 | Records per input record. **The billing lever** | Approximate (5.8) |
| `run_frequency` | `hourly`, `every_6h`, `daily` | Background cadence: 24, 4 or 1 runs/day | Anything else → error |
| `enabled` | boolean | False → the worker and Run now both refuse, and say why | Non-boolean → error |
| `equipment_categories` | Keys from `ALL_CATEGORIES` | Which to keep **when enforcement is on** | Unknown key → error |
| `require_known_category` | boolean, default **false** | Turns category filtering on | True with an empty list → error: it would discard everything |
| `cost_per_record` | > 0 | Rate used by the estimator | Default is a **list price, not your rate** (section 9) |

**The two geographic concepts are separate fields, deliberately.**
`search_cities` is a *seed* — it changes what you are more likely to get, not what
you get. `allowed_states` is the *filter*. Seeding from one city while accepting a
neighbouring state is a legitimate setup that one combined field could not express.

### 7.2 Admin-editable operational settings

Settings page → Operational settings. Admin only.

| Setting | Validation |
|---|---|
| **Live score threshold** | 0–100, **and a written reason of ≥10 characters** |
| **Buyer's premium rate** | `0 < rate ≤ 1.0`. A value above 1 names the likely mistake: 5% is 0.05, not 5 |
| **Buyer's premium cap** | `> 0`, or blank for genuinely uncapped |

Every change is recorded in `data/config_audit.json` with the old value, the new
value, who, when and why, and shown in the page's history table.

**The threshold's warning and its audit log ship together.** The warning without
the log means nobody can reconstruct why the number changed; the log without the
warning means they change it unaware the value is provisional.

**Precedence:** for the premium terms the **stored value wins** and `.env` is the
bootstrap seed used only until an admin first saves one. After that, editing
`BUYERS_PREMIUM_RATE` in `.env` does nothing — the Settings page says so at the
point of editing.

### 7.3 Environment variables

| Variable | Default | Purpose |
|---|---|---|
| Credentials (4.2) | none | No defaults, ever |
| `BUYERS_PREMIUM_RATE` / `_CAP` | 0.05 / 7500 | Bootstrap seed for the admin setting |
| `OPENAI_MODEL` | `gpt-4o-mini` | Which model writes drafts |
| `OPENAI_TIMEOUT` | 30 | Before falling back to the template |
| `HTTP_TIMEOUT` | 30 | Every outbound request and the Odoo transport |
| `USE_MOCK_LISTINGS` | false | Development only. Must be false in production |
| `TT_HOST` | `0.0.0.0` | Bind address. `127.0.0.1` for loopback only |
| `TT_PORT` | 8000 | Refused with a reason if not 1–65535 |
| `TT_OPEN_BROWSER` | auto | Off by default on headless Linux |

---

## 8. Users, roles and attribution

### 8.1 Two kinds of provenance, kept separate

| Records | Field | Example |
|---|---|---|
| What **code** wrote a record | `origin`, `written_at` on the Odoo push | `crm_routing.push_to_crm/pipeline.process_listing` |
| What **person** acted on a lead | `contact_status`, `contact_history` | `{to_state: CONTACTED, user_id: …, username: "dana", at: …, source: "dashboard"}` |

They are deliberately not merged. Code provenance audits the system; contact
attribution audits people, and it is what the referral fee rests on.

### 8.2 The state machine

```
NEW → CONTACTED → RESPONDED → DEAD
 └────────────────────────────→┘
```

**Nothing returns to `NEW`, from any state.** That is the mechanism behind "a
contacted listing never resurfaces" — a property of the state machine rather than
a filter, so no future filter can undo it.

`contact_status` is the current state, for filtering. `contact_history` is the
record, and it **only grows**. Each entry stores the user id *and* the username
and display name as they were, so a renamed or deactivated account does not decay
a year-old trail into unresolvable identifiers.

**There are no anonymous transitions.** `build_entry` requires a `User`; there is
no default actor and no `None` path.

**Suppression is one predicate** — `contact_status.is_actioned()` — consulted by
the Telegram alert, the CRM routing and the dashboard's working list. One
predicate rather than three conditions, because three conditions drift. **DEAD and
RESPONDED suppress too**, not just CONTACTED.

### 8.3 Record shape, and tracing a CRM record back to code

Every listing in `data/listings.json` carries provider fields verbatim (`title`,
`price`, `location`, `description`, `url`, `is_sold`, `condition`, `brand`,
`currency`, `source_timestamp`), and our own bookkeeping alongside: `first_seen`,
`last_seen`, `price_history` (append-only; the first entry has `old_price: null`),
`absent_count`, `active`, `make`/`model`/`hours`/`year` parsed from the seller's
own text, `equipment_category`, `score`, `score_reasons`, the alert and push
stamps, the suppression stamps, and `contact_status` / `contact_history`.

**No estimated market value is stored anywhere.** That field and the model behind
it were deleted, not renamed (6.2).

Every opportunity this system creates carries, in its description:

```
Created by: Tractor Tuesday Marketplace Scanner — <origin>
Created at: <ISO timestamp>
```

`origin` identifies the code path — `crm_routing.push_to_crm/<entry point>` — and
`referred` carries the marketplace listing id as a queryable handle back to the
source.

**To trace any CRM record to the code that made it:** read *Created by* for the
origin, read *Marketplace listing id*, find that id in `listings.json`, and
confirm its `crm_record_id` matches the Odoo record. The loop closes in both
directions.

A record stamped `UNATTRIBUTED-direct-call` was created by something calling
`OdooClient.push_lead()` directly, bypassing `crm_routing`. That stamp is
deliberately ugly so it is obvious in the CRM and greppable in the export. It
exists because of a real incident: an ad-hoc script created a record with a
hand-written cash-offer draft and `outreach_status="contacted"`, and nothing on
the record said where it came from. **A write with no provenance is a write
nobody can audit.**

### 8.4 Roles

| Capability | rep | manager | admin |
|---|:--:|:--:|:--:|
| View and work leads, mark status | ✅ | ✅ | ✅ |
| View everyone's attribution history | ✅ | ✅ | ✅ |
| Read scan status | ✅ | ✅ | ✅ |
| Run a scan on demand | ❌ | ✅ | ✅ |
| Pause / resume scanning | ❌ | ✅ | ✅ |
| Run stats, yield, cost per usable lead | ❌ | ✅ | ✅ |
| Settings, Setup, Users, operational settings | ❌ | ❌ | ✅ |
| Approve / deny account requests | ❌ | ❌ | ✅ |

**Attribution history is visible to everyone, including reps**, deliberately.
Hiding it makes *"has anyone already contacted this seller?"* invisible to the
person most likely to ask — which is how a farmer gets messaged twice by two
different reps. There is nothing sensitive in it; it is a record of work on shared
leads.

**Scan control is manager-and-up** because running a scan spends money at the
provider, per record, including records the filter then discards.

Three enforcement properties:

1. **Refused, not hidden.** A non-admin who types `/settings` gets **403** — not a
   redirect (which would confirm the page exists) and not a rendered page with
   greyed-out controls (which is presentation, and would have served them the
   values anyway).
2. **Server-side enforcement is the control; hiding the nav is courtesy.** Both
   are tested.
3. **The role is read from the store on every request**, never cached in the
   session, so a demotion takes effect on the very next request.

### 8.5 Authentication

Server-side opaque sessions: a 256-bit random token in an `HttpOnly; SameSite=Lax`
cookie, with the record on disk. **Not** signed cookies, for one decisive reason —
**revocation**. A signed cookie stays valid wherever it is until it expires, so
deactivating a user would leave them working the lead list for hours.

Passwords are scrypt with a per-user salt. No plaintext is stored, logged, echoed
to a template, or present in any shape the system returns — `User.public()` has no
password field at all, rather than a redacted one.

Route protection is an **allowlist** applied by middleware, so a route added later
is protected until someone consciously exempts it.

**Removing a user deactivates the account; it is never deleted**, because every
contact record references a user id. The last active admin cannot be deactivated
or demoted.

### 8.6 Account requests

A public form queues a request. **A pending request grants nothing** — no session,
no partial view. An admin approves (assigning the role; the requester has no way
to express one) or denies, and denial is recorded with a cooldown rather than
silently dropped.

Approval mints a **single-use setup token**, stored as a SHA-256 hash, expiring in
48 hours, shown to the admin exactly once. **Why a token and not an admin-set
password:** if an admin sets the initial password, the admin knows a credential
that person logs in with — which makes every attribution to that person arguable,
permanently. With a token the admin never learns it.

`/request-account` is the only unauthenticated write in the system, and is rate
limited **per-IP and globally** — per-IP alone is bypassed by changing address.

---

## 9. Cost model

### 9.1 What drives spend

The provider bills **per record fetched**. Not per request, not per usable record.
You pay for out-of-market listings, excluded categories and out-of-band prices,
all discarded locally after you have paid for them.

```
input records = len(keywords) × len(search_cities)
records/scan  ≤ input records × limit_per_input       (upper bound — 5.8)
cost/scan     = records/scan × cost_per_record
cost/day      = cost/scan × runs_per_day              (24 / 4 / 1)
```

The steepest lever is **keywords × cities**, because it is a product. Adding one
keyword to a five-city configuration adds five provider calls per scan,
permanently. The Settings page estimates this live.

### 9.2 The number that matters

**Cost per *usable* listing**, not cost per record. With one third to nearly half
of every batch out-of-market (5.5), the true cost of a usable listing is
substantially above the headline rate. `/api/runs` computes
`spend / in_market` for the last run.

### 9.3 What remains unknown

| Question | Status |
|---|---|
| **The account's per-record rate** | **Unknown.** `/customer/balance` returns 403 for the tokens tried. `DEFAULT_COST_PER_RECORD = 0.0015` is Bright Data's **published list price**, not a rate read from an account. The UI labels it unverified until `cost_rate_confirmed` is set |
| **Whether errored records are billed** | **Unknown.** Snapshot metadata exposes an error count but no cost field |
| **Whether a re-fetched snapshot is billed again** | **Believed free**; the ledger's reuse path depends on it. Unverified |
| **Whether better seeds improve out-of-market share** | **Never measured.** The highest-value open experiment |

**No leads-per-month figure appears anywhere in this document, and none should be
quoted.** The only two comparable measurements returned 19 and 22 in-market from
identical 25-record scans. One run is a sample, not a rate.

---

## 10. Operations

### 10.1 Running a scan

| Method | Command |
|---|---|
| Background | Automatic on dashboard startup, at the configured cadence |
| On demand, UI | Dashboard → Run now (manager and up) |
| On demand, CLI | `python main.py --scan` |
| Credential check | `python main.py --check` — no network, no spend |
| Re-score only | `python main.py --dry-run` — no network |
| Prune the store | `python main.py --clean` |

Pause and resume take effect within a couple of seconds even mid-poll.

### 10.2 Reading run stats

`GET /api/runs` returns the last run and the previous ten.

| Field | Meaning |
|---|---|
| `fetched` | Records returned by the provider. **What you paid for** |
| `in_market` | Survived the state filter. **What is usable** |
| `out_of_state` | Rejected: resolved to a state not in `allowed_states` |
| `unparseable_location` | Rejected: location could not be resolved at all |
| `rejected_states` | Count per rejected state, descending |
| `provider_calls` | Input records issued |
| `kept_after_content_filters` | Survived price band, year, exclusions, category |
| `processed` | Reached the store and the scorer |
| `equipment_categories` | Tag counts — recorded even when enforcement is off |
| `error` | Set when the run failed. **A failed run and an empty one must never look alike** |

### 10.3 Interpreting yield

- **`in_market / fetched`** is the geographic yield. In the three correctly
  targeted runs recorded here it fell between 56% and 68% — three observations,
  not a rate. A value far below that means the targeting is wrong, not that the
  market is thin.
- **`rejected_states`** is the diagnostic. A single dominant foreign state is the
  signature of a mis-resolved seed city (5.2). A broad spread is the provider's
  normal soft-bias behaviour.
- **`unparseable_location` rising** means the provider changed its location
  format. Nothing is silently readmitted; the count is the alarm.
- **`processed` below `kept_after_content_filters`** means listings errored
  individually and were skipped. Check the console for "Skipping listing".

### 10.4 What a healthy run looks like

`fetched` in the same ballpark as the estimate allowing for the ±20% wobble;
`in_market` a clear majority; `rejected_states` a spread of neighbours with no
single dominant one; `unparseable_location` near zero; `error` null; no new
`stuck` entries in the snapshot ledger.

### 10.5 When one looks wrong

1. `GET /api/runs` — is `error` set?
2. `data/snapshot_ledger.json` — any `stuck` or unconsumed entries? Those are
   paid-for records that never arrived.
3. `rejected_states` — a dominant foreign state means a seed is resolving
   somewhere unintended.
4. Setup page — did a credential go missing?
5. `data/odoo_export.json` — growing means the CRM push is failing.

---

## 11. Troubleshooting

### `Customer is not active` (HTTP 400)

Account state, not a code fault: the provider account is suspended, unpaid, or has
no payment method. Reactivate it. **Do not** interpret this as an API change and
start editing the payload.

### Empty results

**Never assume this means "nothing was listed."** Check in order: the snapshot
ledger for a `stuck` entry (records may still arrive); whether a valid search
config exists; whether `enabled` is false; whether `fetched > 0` with
`in_market == 0`, which is a targeting failure not an empty market; and the
content filters, where a narrow price band is the usual culprit.

### Out-of-state results

**Expected, up to a point** — one third to nearly half of every batch, even
correctly targeted (5.5). Those records are fetched, paid for, and rejected. It is
a real fault when they reach **the store or the CRM** (the filter is not running),
when `rejected_states` is dominated by **one** foreign state (a seed is resolving
wrongly), or when `in_market` is **zero** across a whole scan (a state name in a
city field — the original defect).

### Stuck snapshots

The snapshot was triggered and **billed**. It is not empty; it is not ready. The
id is in `data/snapshot_ledger.json`; `snapshot_ledger.unconsumed()` lists
everything paid for but unused, and `fetch_snapshot(id)` re-fetches it. **Never
treat a stuck snapshot as zero results.** That mistake has already cost 282
records once.

### Odoo authentication failed

In order of likelihood: wrong `ODOO_DB` (usually not the hostname); the API key
was revoked; `ODOO_URL` has a trailing path; the service user was deactivated. The
client **never raises** on a CRM error — it returns `None`, leaving
`crm_pushed_at` unset so the next scan retries.

### Odoo create rolls back with a mail error

`Fault 2: "Unable to send message, please configure the sender's email address."`
and **no lead is created at all.** Assigning `user_id` makes Odoo's mail layer
send an assignment notification; on an instance with no outgoing sender that
raises, and because the send is in the same transaction the entire create rolls
back. Already handled: every create is sent with `mail_auto_subscribe_no_notify`
and `mail_create_nolog`, neither of which disables field tracking. If your
production instance has mail configured and you want assignment notifications,
remove the first from `OdooClient.CREATE_CONTEXT`.

### Leads land in a stage named "Contacted"

`ODOO_STAGE_ID` is unset, so Odoo assigned its lowest-sequence stage (4.4). Setup
page → *Read stages from Odoo* → put the right id in `.env` → restart.

### Leads exist but nobody in sales sees them

`ODOO_USER_ID` and/or `ODOO_TEAM_ID` unset: the record is owned by the service
account and belongs to no team, hiding it behind the CRM's default "My Pipeline"
filter.

### Records are created but invisible in the CRM UI

`type` was changed to `'lead'` on an instance with Leads disabled (4.3). Query
`crm.lead` over XML-RPC to confirm they exist.

### `POST /login` returns 500

`python-multipart` is not installed. Starlette needs it to parse an HTML form
body. The page renders perfectly and the button does nothing useful — this was a
real shipping bug, caught only because a test finally submitted a form. It is a
pinned requirement.

### A missing credential

Startup prints `NOT CONFIGURED — SCANNING IS DISABLED`, names the keys, and does
not start the background scan. The dashboard still serves the Setup page — a
server that refuses to start cannot tell you what is wrong.

### Telegram alerts stopped

Both keys blank means alerts are off by design. **One** key set is a startup
error, deliberately: a token with no chat id fails at send time, per listing,
buried in scan output.

### A draft says `[template — not generated]`

The drafter fell back — missing key, missing SDK, API error, timeout, or two
failed content validations. The lead still reached the CRM. The reason is in the
scan log.

---

## 12. Design decisions that look like omissions

Each of these was a defect once.

### 12.1 There is no fallback search configuration

`load_config()` raises when the config is absent, unreadable or invalid. It does
not fall back to defaults, to the last known good config, or to hardcoded values.

The provider validates nothing (5.4), so a bad target produces a plausible-looking
wrong scan rather than an error. The predecessor substituted `{"city": "all"}` when
targeting was absent, turning a config error into a **silent nationwide scrape,
billed per record.** A missing target is a bug, not a scan mode.

### 12.2 Missing data is never substituted

Applied consistently: no asking price → the value component is not scored, and the
base is **not rescaled** (6.6); `buyers_premium()` returns `None`, never `0.0`;
`is_sold: None` means "not reported", which is not sold; `records: null` in the
ledger means unknown, not zero; an **unparseable location is rejected** while an
unparseable year is **kept** — deliberately asymmetric, because an unreadable
location could hide out-of-state inventory while unreadable years are common in
real listings; category `unknown` is a real outcome.

### 12.3 Suppression stamps must survive

`alert_suppressed` and `crm_push_suppressed` are two independent fields. They look
redundant. They are not: alerting and the CRM push are decoupled so a failed push
can retry **without re-alerting a seller already contacted**, which means
`alerted == True` does not gate the push. Collapse them and a suppressed record
becomes pushable again.

**What they protect.** The 431 listings collected under the broken targeting are
archived, not purged — they are the only surviving evidence of what the defect
produced. Under the old scoring model **19 of those 431 scored ≥65, and every one
carried a fabricated valuation**, so all 19 would have generated an outreach draft
asserting an appraisal that never happened, under a third party's trademark.
Exactly one such draft was ever produced. **These stamps stopped the other 18.**

> **A related bug worth knowing about**, because it is the kind that recurs.
> `store.save_listing` used to **replace** the record on a price change, carrying
> forward an allowlist of ten fields. Everything else was destroyed — including
> both suppression stamps, the archive marks, the CRM push dedupe and the
> attribution trail. A **price drop** — the strongest buying signal and the
> likeliest update — would have un-archived a superseded listing and made it
> eligible to alert and push again. The fix was structural: the record persists
> and only provider-owned fields are overwritten (`store.PROVIDER_FIELDS`), so
> forgetting to list one of *our* fields is no longer a data-loss bug.

### 12.4 There is no `radius` field

It is in the provider's schema and it is accepted. It does not filter (5.3). A
stored field that looks like it constrains geography while doing nothing is worse
than no field: it invites someone to set it and believe the problem is solved.

### 12.5 There is no send path

The system drafts outreach messages. It never sends them. No Messenger
integration, no email, no SMS.

A draft is reviewed by a human before a seller sees it. The one time a message was
composed by a machine and acted on directly, it quoted a fabricated appraisal. The
gap between "drafted" and "sent" is where a person checks the claim.

**The prompt is not the control.** Every generated draft is validated after
generation and rejected if it contains buying language (the client runs an auction
and does not buy equipment — a cash-offer draft reached the QA CRM once),
valuation language, a price-change claim the listing does not support, or **any
number not traceable to a listing field**. A rejected draft is regenerated once
with the violation fed back, then falls through to a labelled template.

### 12.6 `absent_count` never deactivates a listing

A listing is deactivated only on an authoritative signal: provider `is_sold=True`,
or time-based aging. The fetch is a capped discovery slice, not an enumeration, so
"missing from this scan" is dominated by sampling. **At the observed re-match rate
a three-consecutive-miss rule would have falsely marked ~79% of live listings as
sold.**

`ENABLE_STALE_AGING` is likewise **off**, pending evidence that listings are
re-seen across runs.

### 12.7 The Telegram callback receiver was deferred

**Identity is available.** Telegram's `callback_query` carries a `from` object
identifying the presser, correctly, even in a shared group chat. The common worry
— that a shared chat cannot attribute a press — is false for callback queries.

Three cases where identity is genuinely absent, all handled by a **refusal that
records nothing**: anonymous group admins (`from.id` is `GroupAnonymousBot`),
channel-origin callbacks, and a Telegram account not bound to a user.

**Why the receiver is not built.** It needs either a **webhook** (a public HTTPS
URL with a valid certificate, reachable from Telegram's servers — meaning a
reverse proxy, a certificate, a DNS name, and a new internet-facing surface on the
box holding the lead list) or **long polling** (a process owning the update cursor,
which the CLI would then contend with). That is a decision about where this runs
and what you are willing to expose. Until then, marking contacted happens in the
dashboard, where the actor is the session user.

`telegram_identity.py` holds the resolution logic, tested. A test fails if a
receiver appears, so this cannot be half-built by accident.

### 12.8 Scoring weights are not editable through the UI

They are a **model, not a setting**. An admin moving `value` from 60 to 75 changes
what the system *means* by a good lead, with no feedback loop to tell them whether
it helped. **The last time this model was tuned without evidence, it ranked a
$10,000 mower above a $160,000 Magnum** (6.2), and nobody noticed until someone
read the scores.

They stay in `scoring.py`, where changing them requires someone who understands
the consequence and can run the archived set through the change first.

For the same reason `ENABLE_STALE_AGING` is not a toggle, session lifetimes and
API timeouts stay in `.env`, and **credentials are never editable through a web
page**.

### 12.9 Category enforcement is off by default

Every listing is **tagged**; filtering on the tag is opt-in. The mapping is a
heuristic over seller-written free text, and deciding what "counts" is a business
call. A tractor dealer may well want skid steers. The operator should see a Bobcat
and say "exclude that" rather than never see it and never learn it was dropped.

### 12.10 Snapshot ids are written down before polling

The ledger write happens between trigger and first poll, closing the window in
which money is spent but nothing local knows the snapshot exists (5.10).

---

## 13. Known limitations and what is not built

### 13.1 No complete scan has ever run under corrected targeting

**State this plainly to anyone who asks what has been proven.**

The evidence is in the repository, not recollection: a fresh install contains no
`search_config.json`, no `run_stats.json` and no `snapshot_ledger.json` — the
three files any real scan writes. Every claim about what a real scan produces is
inference from fixtures and from pre-fix data.

The system is **structurally complete and internally verified**: the suite (806
tests as of 2026-08-01 — run `python -m pytest -q` for the current figure)
includes an end-to-end walk through the real production path, a static audit of
every page, and a live-HTTP exercise of every route and form.

It is **not operationally proven.** The gap is not defects; it is that the
accounts needed to prove it were not available. Read that sentence as the
limitation it is: a system can pass every test it has and still be wrong about
the world, and this one has never met the world under corrected targeting.

### 13.2 The Hastings A/B is the first thing to run

Whether qualifying a seed city with its state fixes resolution (5.2) is **the top
unverified claim in the system**, and every multi-state configuration depends on
it.

```bash
python verification.py ab --dry-run   # the plan and cost. Spends nothing
python verification.py ab             # two requests, one variable
```

It reports `conclusive: false` when the arms differ by less than 15 points,
because a smaller difference is inside the run-to-run variation this provider
already shows. **It will also report the fix making things worse, if that is what
happens** — the experiment exists to settle the question, not to confirm the
expected answer.

Then, in order:

```bash
python write_manifest.py              # confirm the Odoo target BEFORE any write
python verification.py yield          # one live scan, resumable
python verification.py repeat         # at T+7, for a weekly rate
```

`verification.py yield` threads a stable run id through every call and reuses
snapshots from the ledger, so a crash at request 9 resumes without re-spending.
`repeat` **refuses** to compute a rate from runs less than 5 days apart.

### 13.3 The score threshold is provisional

**`SCORE_THRESHOLD = 58` is not a calibrated number.**

It moved from 65 together with the reweight to 60/30/10; the two are one change,
because holding 65 while reweighting would have cut the qualifying population from
12 listings to 1. 58 is the value that preserves exactly the same population under
the new weights.

**Why that calibration cannot be trusted.** It was computed against the 431
archived listings, collected under the broken geo-targeting. Every one is a
sub-$25,000 machine, and **not one comes close to the buyer's premium cap** —
value fractions run 0.03 to 0.47 of the cap. The value component is now 60% of the
base, and every observation the threshold was derived from sits in the bottom half
of its range.

That is not the market this system will scan. A single live Grand Island run
surfaced **$215,000 and $185,000** machines, both of which saturate the cap and
score the full 60. On real inventory the distribution shifts upward and **58 will
be too low.**

**Re-set it from the first clean yield run**, and record the run id in the comment
above `config.SCORE_THRESHOLD`. A test fails if that provisional warning is
deleted without being replaced by a real calibration.

### 13.4 Not built

| Missing | Detail |
|---|---|
| **Any send path** | Deliberate (12.5) |
| **The Telegram callback receiver** | Deliberate, pending a deployment decision (12.7) |
| **A real database** | Everything is JSON files under a file lock. Fine at hundreds of records; replace before tens of thousands |
| **An external scheduler** | The background thread lives in the dashboard process. If it stops, scanning stops |
| **Multi-process scaling** | One lock guards the whole store; sessions are local files. Concurrent scans serialise |
| **A custom `x_listing_id` field in Odoo** | The marketplace id rides in `referred`, an unused char field |
| **Retry/backoff within a single Odoo push** | A failed push retries on the *next scan*, not within one |
| **HTTPS** | Terminate at a reverse proxy and set the `Secure` cookie flag there (4.7) |

### 13.5 Known-weak

- **Equipment category is a heuristic over free text.** Not authoritative.
  `unknown` is common and treated as mid-range.
- **Engagement scoring is description length.** An honest proxy, not a measurement
  of intent.
- **Price parsing returns `0.0` for anything unparseable**, which the scorer
  correctly treats as "no asking price" — but it cannot distinguish a genuinely
  free listing from a parse failure.
- **Location parsing has no geocoding.** It reads the state suffix, and works
  because the provider returns well-formed values today. A format change breaks
  it *visibly*, via `unparseable_location`.
- **`limit_per_input` is approximate**, so cost estimates are bounds rather than
  forecasts.
- **The drafter has never run against a live model.** Every test drives it with a
  scripted response, which proves the validator and the degradation path but not
  the quality of real output.
- **No page has been executed in a browser under automated test.** The static
  audit parses every script and the live-HTTP tests exercise every route, but
  neither runs the JavaScript or sees layout. `docs/CLICK_TEST.md` is the manual
  checklist for what remains.

### 13.6 Current data state

`data/listings.json` holds **431 listings, all archived**: `active: false`,
`superseded: "pre-geo-fix targeting"`, and both suppression stamps set. They were
collected under the broken targeting and are worthless as leads, but they are kept
as evidence and as the provenance trail for one Odoo record. **Any first real scan
starts from an effectively empty active set.**

### 13.7 Open verification work, in priority order

1. **The Hastings A/B** (13.2). Blocked only on an active provider account.
2. **One live scan** against the confirmed Odoo instance with writes enabled.
   Converts the provider, Telegram and Odoo integrations from stubbed to proven in
   a single run, and produces the first run stats this project has ever had.
3. **Generate three real drafts** (`python -m drafting`) with a key configured.
4. **Re-calibrate the threshold** from step 2.
5. **Confirm the per-record rate** against the actual plan, then set
   `cost_rate_confirmed`. Every cost figure is labelled unverified until this is
   done.
6. **Confirm the Leads/opportunity setting** on the production instance (4.3).
7. **Establish whether errored records are billed** — invoice against ledger.
8. **Walk `docs/CLICK_TEST.md`** in a browser.
