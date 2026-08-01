> **This is an earlier draft. The canonical handover document is
> [`HANDOVER_SOURCE.md`](HANDOVER_SOURCE.md).**
>
> Both cover the same system. This one is longer and retains working notes that
> did not survive the edit; where the two disagree, `HANDOVER_SOURCE.md` is
> correct. It is kept because some of the reasoning here is recorded at more
> length, not because it is more current.

# Tractor Tuesday Marketplace Scanner — Engineering Handover

**Audience.** An engineer who has never seen this codebase and will maintain it
without access to the people who wrote it.

**Status of the claims in this document.** Every statement about how the listing
provider behaves is labelled either **Measured** (with the date and the snapshot
or dataset it was measured against) or **Unverified** (believed, but never
observed). Nothing is asserted that was not observed, and nothing observed is
softened. Where a number could not be established, this document says so rather
than supplying a plausible one. There are no projected lead volumes anywhere in
this manual, because none have been measured.

---

## 0. Scope record

The signed contract covered lead sourcing: scrape, filter, score, draft, alert,
push to CRM. Everything below was **requested by the client after signing and
delivered at no additional charge.** It is recorded here so the difference
between contracted and gifted work is legible to whoever inherits this, and so
that a future dispute about what was paid for has a written answer.

| # | Addition | Requested | State |
|---|---|---|---|
| 1 | **Authentication and per-user attribution** — login, server-side sessions, roles, and a permanent record of who moved each lead to which status | 2026-08-01 | Delivered. Six client-stated acceptance criteria, all met — §10.5 and `tests/test_auth_acceptance.py` |
| 2 | **Account requests, three roles, header identity** — a public request queue with admin approval, admin/manager/rep, and always-visible signed-in identity | 2026-08-02 | Delivered. §10.6 |

Neither was in the signed scope. Both were built to the same standard as the
contracted work: same test discipline, same documentation, same refusal to ship
anything that has not been exercised.

**Two related proposals are outstanding and were deliberately not built** — the
full permission matrix beyond the stated non-negotiables, and the list of
values that move from `.env`/JSON into an admin UI. Both were put to the client
for confirmation first, because both are decisions about how the client's own
staff work rather than engineering choices.

---

## 1. What the system does

### 1.1 In one paragraph

The system watches Facebook Marketplace for used farm equipment being sold
privately, scores each listing for how likely the seller is to consign the
machine to an auction, and writes the good ones into Odoo CRM as opportunities
for a salesperson to work. It is a **lead sourcing** tool. It does not buy
anything, does not value machinery, and does not contact anyone.

### 1.2 The business model it serves

The operator runs farm equipment auctions and earns a **buyer's premium**: a
percentage of the hammer price, capped at a fixed dollar amount. Revenue
therefore comes from *getting machines consigned*, not from buying them cheaply.

This single fact determines the entire scoring model, and it is the most
important thing in this document to understand before changing anything. See
section 6.

### 1.3 The funnel

| Stage | What happens | Where |
|---|---|---|
| 1. Trigger | One provider request per (keyword × seed city) pair | `brightdata_client.trigger_async` |
| 2. Collect | Poll the snapshot until ready, then fetch its records | `brightdata_client.poll_status` / `fetch_snapshot` |
| 3. Normalise | Provider record → internal listing shape | `brightdata_client.normalize_record` |
| 4. In-market filter | Discard anything not in an allowed state — **this is the only real geographic filter** | `in_market.filter_to_market` |
| 5. Tag | Detect an equipment category from the seller's own text | `equipment_category.tag_listing` |
| 6. Content filters | Price band, year range, excluded keywords, category | `pipeline.run_fetch_and_score` |
| 7. Store | Deduplicate by id, track price history, stamp first/last seen | `store.Store.save_listing` |
| 8. Score | 0–100, plus human-readable reasons | `scoring.score_breakdown` |
| 9. Route | Above threshold → draft, Telegram alert, Odoo opportunity | `crm_routing.handle_qualified_listing` |

Stages 4 and 6 are the ones that discard most of what was paid for. Stage 4's
counts are the operator's real economics and are persisted per run — see
section 8.

---

## 2. Architecture

### 2.1 Shape

A single Python process. No database, no queue, no external state store. The
dashboard is a FastAPI app that runs a background scan thread in-process; the
CLI runs the same pipeline once and exits. Both write to the same JSON files
under `data/`, guarded by a cross-process file lock.

There are two entry points and **they share the pipeline deliberately**. They did
not always: the dashboard once had its own normaliser and never pushed to the
CRM, so whether a lead reached Odoo depended on which button started the scan.
Do not reintroduce a second path.

### 2.2 Modules

| Module | Owns |
|---|---|
| `main.py` | CLI entry point: `--check`, `--scan`, `--inspect`, `--dry-run`, `--clean`, `--dashboard` |
| `dashboard.py` | FastAPI app, HTTP routes, background scan thread, dashboard HTML |
| `settings_page.py` | Search settings page markup |
| `setup_page.py` | Credential status page markup |
| `pipeline.py` | The scan: fetch → filter → store → score → route. Both entry points call this |
| `brightdata_client.py` | Provider HTTP: trigger, poll, fetch, normalise |
| `listing_provider.py` | Thin indirection over the provider, plus the mock-data path |
| `snapshot_ledger.py` | Records every snapshot id at trigger time so a paid-for snapshot is never lost |
| `in_market.py` | Geographic enforcement, post-fetch. The only hard location filter |
| `search_config.py` | The persisted search configuration: schema, validation, provider payload, cost estimate |
| `equipment_category.py` | Category tagging heuristic over listing text |
| `parsing.py` | Make/model/hours/year parsed from listing text |
| `scoring.py` | The scoring model |
| `premium.py` | Buyer's premium: rate, cap, and the revenue figure written to Odoo |
| `store.py` | The listing store: dedup, price history, lifecycle flags, suppression stamps |
| `crm_routing.py` | What happens to a listing that clears threshold. The audited CRM write path |
| `drafting.py` | Outreach draft generation: fact collection, the model call, and the content validator that rejects unsafe drafts |
| `odoo_client.py` | Odoo XML-RPC: authenticate, create `crm.lead`, verify stage, JSON export fallback |
| `telegram_client.py` | Telegram Bot API alerts |
| `credentials.py` | The credential registry and the startup gate |
| `users.py` | Accounts, scrypt password hashing, the Telegram identity binding |
| `auth.py` | Server-side sessions and the route-protection dependencies |
| `auth_pages.py` | Login and user-management page markup |
| `contact_status.py` | The NEW→CONTACTED→RESPONDED→DEAD state machine and its history |
| `telegram_identity.py` | Resolving a Telegram button press to an accountable person |
| `verification.py` | The three queued verification experiments. Measures; never alerts, drafts or pushes |
| `frontend_audit.py` | Static audit of every page's HTML and JavaScript. **Keep running it** — see §2.6 |
| `admin_config.py` | Admin-editable operational settings, their bounds, and the change audit |
| `account_requests.py` | The account request queue, setup tokens, and rate limiting |
| `settings.py` | Environment loading. The single place a secret is read |
| `config.py` | Scoring/lifecycle constants and shared filter helpers. **No search targeting** |
| `run_stats.py` | Per-run yield counts, persisted as a rolling history |
| `yield_measure.py` | Funnel measurement harness. Measures; never alerts, drafts or pushes |
| `archive_legacy.py` | One-off: stamps pre-fix listings as superseded and suppressed |
| `paths.py` | Base/data/env paths, correct under PyInstaller |
| `filelock_compat.py` | File lock with a fallback when `filelock` is unavailable |
| `exceptions.py` | `ScanAborted`, `MissingSearchConfigError` |

### 2.3 Data flow

```
search config (data/search_config.json)
        │
        ▼
input_records()  ──►  one provider request per (keyword, city)
        │                         │
        │                         ▼
        │              snapshot_ledger.json   (id written BEFORE polling)
        ▼
raw records ──► in_market filter ──► category tag ──► content filters
                      │                                     │
                      ▼                                     ▼
              run_stats.json                        data/listings.json
                                                            │
                                                score ≥ threshold
                                                            │
                        ┌───────────────────────────────────┤
                        ▼                                   ▼
                 Telegram alert                      Odoo crm.lead
                                                            │
                                              (on failure) data/odoo_export.json
```

### 2.4 Where state lives

Everything is a JSON file in `data/`, next to the application (or next to the
`.exe` when frozen — see `paths.py`).

| File | Contents | Written by |
|---|---|---|
| `search_config.json` | The active search configuration | Settings page / `search_config.save_config` |
| `listings.json` | Every listing ever seen, with history and lifecycle flags | `store.Store` |
| `alerts.json` | Append-only alert log | `store.mark_alerted` |
| `users.json` | Accounts and password hashes | `users.UserStore` |
| `sessions.json` | Live sessions. Deleting a row logs that session out | `auth.SessionStore` |
| `run_stats.json` | Last 50 runs' yield counts | `run_stats.record_run_stats` |
| `snapshot_ledger.json` | Every snapshot triggered, and its state | `snapshot_ledger` |
| `odoo_export.json` | Leads whose CRM push did not succeed | `odoo_client._push_mock` |
| `yield_measurements.json` | Funnel measurement runs | `yield_measure.save_measurement` |
| `backups/` | Pre-archive copies of `listings.json` | `archive_legacy` |

`listings.json` is read and rewritten whole under a lock on every mutation.
That is fine at the current scale (hundreds of records) and is the first thing
to replace if the store grows into the tens of thousands. See section 12.

### 2.5 Scheduled vs on demand

| Runs | Trigger | Cadence |
|---|---|---|
| Background scan | Dashboard startup, in-process thread | From the config's `run_frequency`: hourly / every 6h / daily |
| On-demand scan | `POST /data/refresh` ("Run now"), or `python main.py --scan` | Manual |
| Everything else | HTTP request | On demand |

There is no external scheduler, no cron, no worker process. If the dashboard
process stops, scanning stops. The background thread is **not started at all**
when a required credential is missing (section 3.6).

---

### 2.6 Keep running `frontend_audit.py`

```bash
python frontend_audit.py     # exits non-zero on any finding
```

It parses every `<script>` with a real JavaScript parser (`node --check`),
validates HTML structure and duplicate ids, checks every `getElementById`
resolves, and verifies every `fetch()`, form action and internal link against the
live route table — across all 13 page variants, at both admin and rep.

**It has caught two things that would otherwise have shipped**, which is why it is
worth a line in this document rather than a footnote:

| # | Caught | What would have happened |
|---|---|---|
| 1 | `python-multipart` missing, so `request.form()` raised | `GET /login` rendered perfectly; `POST /login` returned 500. **Nobody could have signed in.** No test had ever submitted a form |
| 2 | A JavaScript syntax error in the account-request queue, in code written minutes earlier — escaped quotes consumed by the Python string literal, producing `approve(''+r.id+'')` | The admin approve/deny buttons would have been dead on arrival, on the feature that had just been requested |

Both were in code that looked correct on review. Neither would have failed any
other test in the suite.

It also reported one **false positive** on its first run — an id created at
runtime inside a JS template literal, flagged as a dangling reference. The
checker was fixed rather than the code, and the case is pinned by
`tests/test_frontend.py::test_it_does_not_flag_an_id_created_by_the_script_itself`.
That matters: **a checker that cries wolf is a checker people switch off.** If it
ever produces a false positive again, fix the checker.

The companion test file additionally starts a **real uvicorn server** and drives
every page, endpoint and form over HTTP through the authentication middleware. It
still cannot execute JavaScript or see layout — `docs/CLICK_TEST.md` covers what
only a human can.

## 3. Setup from zero

Assume a clean machine and empty accounts.

### 3.1 Prerequisites

- Python 3.11 or newer (developed and tested on 3.14).
- Accounts, all owned and paid for by you: **Bright Data** (required), **Odoo**
  (required), **Telegram** (optional).

### 3.2 Install

```bash
git clone <your fork>
cd tractor-tuesday
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

### 3.3 The credentials

> **Whose accounts these are.** Every credential in this system is **yours**.
> You create each account, you hold each key, and **per contract you pay all API
> and hosting costs**: Bright Data per record fetched, OpenAI per draft
> generated, Odoo and Telegram per your own plans.
>
> No key ships with this software. Nothing has a working default. There is no
> shared or vendor-supplied account to fall back to, deliberately — a system
> that can silently spend someone else's money is a system nobody can audit. If
> a scan runs, it is billing to the account whose key is in your `.env`.

`.env.example` is the authoritative list — every key, blank, with a comment
saying what it is, where to obtain it, and what stops working without it. The
table below is the summary; the file has the detail.

| Key | Required | What breaks without it |
|---|---|---|
| `BRIGHT_DATA_API_KEY` | **Yes** | Everything. No scan runs at all |
| `BRIGHT_DATA_DATASET_ID` | **Yes** | Everything. Same as above |
| `ODOO_URL` | **Yes** | No CRM push; leads land in `data/odoo_export.json` only |
| `ODOO_DB` | **Yes** | Same as above |
| `ODOO_USERNAME` | **Yes** | Same as above |
| `ODOO_API_KEY` | **Yes** | Same as above |
| `ODOO_STAGE_ID` | **Yes** | The scan refuses to start. Read 3.5 — this is required precisely because a blank value is silently wrong |
| `ODOO_USER_ID` | No | Opportunity owned by the service account; hidden behind "My Pipeline" |
| `ODOO_TEAM_ID` | No | Opportunity belongs to no team; missing from team views and reporting |
| `ODOO_SOURCE_ID` | No | Sourced leads indistinguishable from manually entered ones |
| `ODOO_MEDIUM_ID` | No | As above |
| `ODOO_CAMPAIGN_ID` | No | As above |
| `ODOO_TAG_IDS` | No | Records untagged. No functional impact |
| `TELEGRAM_BOT_TOKEN` | No | No alerts. Scan, scoring and CRM push unaffected |
| `TELEGRAM_CHAT_ID` | No | As above |
| `OPENAI_API_KEY` | No, but recommended | No tailored drafts. Every lead still reaches the CRM, with a generic message labelled `[template — not generated]` and stamped `draft_source="template"` |

Non-credential tuning: `BUYERS_PREMIUM_RATE`, `BUYERS_PREMIUM_CAP`,
`OPENAI_MODEL`, `OPENAI_TIMEOUT`, `HTTP_TIMEOUT`, `USE_MOCK_LISTINGS`. All have documented defaults; leave blank
unless overriding. The premium figures are **commercial terms** and feed the
expected-revenue number written into your CRM — see section 6.4.

**All-or-nothing groups.** Telegram's two keys must both be set or both be
blank. A token with no chat id would fail at send time, once per listing, buried
in scan output; it is a startup error instead.

**Nothing has a default.** No credential falls back to a value, and no missing
credential is substituted. This is the same discipline as the search config:
running without explicit configuration is a bug, not a run mode.

### 3.4 Getting the Bright Data credentials

1. Create an account at brightdata.com and attach a payment method. **The
   account must be active.** An inactive account returns HTTP 400
   `"Customer is not active"` on trigger — that is an account state, not a
   software fault (section 9).
2. Account settings → API keys → create one → `BRIGHT_DATA_API_KEY`.
3. Add the Facebook Marketplace *discover by keyword* dataset. Its id is the
   `gd_`-prefixed string on the dataset page → `BRIGHT_DATA_DATASET_ID`.

The dataset's record shape is what `brightdata_client.normalize_record()` reads.
A different dataset will return records this system cannot interpret.

### 3.5 Getting the Odoo credentials — and the constraint that matters

1. **Create a dedicated integration user.** Do not reuse a salesperson's login.
   Required permissions: `crm.lead` read/write/create/unlink; `crm.tag`,
   `utm.source`, `utm.medium`, `utm.campaign` read/create; `crm.stage` read.
   Settings-group access and `res.users` write are **not** needed.
2. As that user: avatar → Preferences → Account Security → **New API Key**. The
   key is shown once → `ODOO_API_KEY`.
3. `ODOO_URL` is the address staff log in at, scheme included, no trailing path.
   `ODOO_DB` is the database name — usually *not* the hostname; find it in
   Settings → About, or in the login database selector.

> ### Records are created as `type='opportunity'`, never `type='lead'`
>
> **This is not a stylistic choice and it must not be "corrected".**
>
> Where Odoo's separate Leads stage is switched off instance-wide (the
> `crm.group_use_lead` group held by no users), a record created with
> `type='lead'` over XML-RPC **succeeds** — the API returns a record id, no error
> is raised, nothing logs a problem — and the record is **invisible in the CRM
> UI**. It is a silent write to nowhere.
>
> Leads were disabled instance-wide on the QA environment this was verified
> against (Odoo 18.0, 2026-07-24, 0 of 14 users held the group). **Check your own
> production instance** — Settings → CRM → "Leads". If Leads are enabled there
> and you want two-stage qualification, changing `type` in
> `odoo_client._push_real` is safe. If they are disabled, it is not.
>
> Test for it directly: create one record with `type='lead'` over XML-RPC and
> look for it in the UI. If it is not there, leave the code alone.

4. **`ODOO_STAGE_ID` is required, and validated live at every startup.**

   It used to be optional. A blank value did not leave the stage empty — Odoo
   filled it with its **lowest-sequence stage**, which on a stock CRM pipeline
   is named **"Contacted"**. Every sourced lead therefore asserted an outreach
   event that never happened, successfully, with no error anywhere. Nobody
   notices until a salesperson asks why a lead marked "Contacted" has no call
   logged.

   There is no default now. Three layers enforce it:

   | Layer | Behaviour |
   |---|---|
   | Credential gate | A blank `ODOO_STAGE_ID` fails startup, naming the key |
   | `OdooClient.assert_stage_ok()` | Reads `crm.stage` from the live instance at every scan start; raises `OdooStageError` listing every real stage if the configured id is absent |
   | `OdooClient.push_lead()` | Refuses to create a record with no stage, preserves the lead in the JSON export, and returns `None` so the next scan retries |

   The live check runs every startup because stage ids are per-database and can
   be renamed or deleted by anyone with CRM settings access — "it was right last
   month" is not evidence that it is right now.

   To find the id: start the dashboard, open **Setup**, and click *Read stages
   from Odoo* — it lists every `crm.stage` on your instance with its id. That
   read is `search_read` only and creates nothing. Pick one meaning "new / not
   yet worked", and create one if your pipeline has none.

5. **Record ids are per-database.** Ids that are correct on one Odoo database
   are wrong — or point at an unrelated record — on another. Read every
   `ODOO_*_ID` from the instance you are configuring. Never copy them between
   environments.

### 3.6 First run

```bash
python main.py --check
```

Prints every credential as configured or missing. It makes no network calls and
spends nothing. Fix anything it names before continuing.

```bash
python main.py --dashboard
```

Opens on `http://localhost:8000`.

1. Go to **Setup**. Everything required should read *Configured*. The page shows
   status only — it never displays a value, in whole or in part.
2. Go to **Search settings** and save a configuration. **There is no default
   config and no fallback**: until one is saved, every scan path refuses to run.
   Section 4 documents every field.
3. Press **Run now**.

### 3.7 Confirming it works

| Check | Where | What good looks like |
|---|---|---|
| Credentials | `python main.py --check` | "Every required credential is present" |
| Tests | `python -m pytest -q` | All pass. No network needed |
| Provider reachable | Dashboard → Run now | Console logs a snapshot id, then a record count |
| Geography | Dashboard run stats | `in_market` is a meaningful fraction of `fetched` (section 5) |
| Scoring | `python main.py --dry-run` | Rescores the stored listings; no network |
| Drafting | `python -m drafting` | Generates a draft for three fixtures. Exits non-zero if any fell back to the template |
| CRM | Odoo → CRM pipeline | An opportunity in your entry stage, description ending in "Created by … Created at …" |

If a scan produces listings but no opportunity, the likeliest causes are: nothing
cleared the score threshold; the records are suppressed (section 11.3); or the
push failed and the lead is sitting in `data/odoo_export.json` (section 9).

### 3.8 Security notes for whoever deploys this

- **`.env` is the only file holding values.** It is gitignored. Never commit it,
  never paste it into a ticket. If a value is ever exposed, rotate it at the
  provider — an exposed key stays exposed.
- **The dashboard has no authentication** and `start_server()` binds
  `0.0.0.0:8000`. As shipped it is intended for localhost or a trusted network.
  Do not expose it to the internet without putting authentication in front of
  it. Anyone who can reach it can trigger billable scans and read every lead.
- **No credential is ever logged.** The provider's `Authorization` header is
  never printed and the dataset id is redacted from request logging. Keep it
  that way: scan output ends up in log files, screenshots and support tickets.

---

## 4. Configuration reference

The search configuration lives at `data/search_config.json`, is edited from the
dashboard's Settings page, and is validated by `search_config.SearchConfig`
before it ever reaches disk. **An invalid config is never saved and never
loaded**; a scan with no valid config aborts (section 11.1).

Validation is strict because the provider validates almost nothing — it accepts
any non-empty string as a city, including a state name and literal garbage
(section 5). Every guard the operator gets is in this module.

### 4.1 Fields

| Field | Type | Valid values | Effect | Boundaries |
|---|---|---|---|---|
| `search_cities` | list of `{city, state}` | Non-empty. `city` a real city name, no comma, **not** a state name or code. `state` a 2-letter US code | Provider seeds. One request per (keyword × city) | Empty list → error. State name in `city` → error. Missing `state` → error. Comma in `city` → error |
| `allowed_states` | list of 2-letter codes | Non-empty, valid US codes | **The hard geographic filter.** A listing is kept only if its own location resolves to one of these | Omitted → defaults to the states of the seed cities. Empty → error. Unknown code → error. Duplicates deduped |
| `keywords` | list of strings | At least one non-blank | Provider discovery terms. One request per keyword per city | Empty → error. Case-insensitive dedup. **Not re-applied to results** (section 5.6) |
| `excluded_keywords` | list of strings | May be empty | Substring match on title + description; matches are discarded | Applied locally — the provider has no exclusion feature |
| `price_min` / `price_max` | integer or null | ≥ 0 | Price band, enforced after fetch | `null` means genuinely unbounded, not "use a constant". `min > max` → error |
| `year_min` / `year_max` | integer or null | 1900–2100 | Year range against the year parsed from listing text | `null` = unbounded. `min > max` → error. **A listing with no parseable year is kept** |
| `score_threshold` | integer | 0–100 | Threshold used by the measurement harness | Outside range → error. Note the scan path uses `config.SCORE_THRESHOLD` (section 4.3) |
| `limit_per_input` | integer | 1–1000 | Records requested per input record. **The billing lever** | Approximate — the provider returns fewer or more (section 5.7) |
| `run_frequency` | string | `hourly`, `every_6h`, `daily` | Background scan cadence: 24, 4 or 1 runs/day | Anything else → error. Defaults to `daily` |
| `enabled` | boolean | true/false | False = the background worker and Run now both refuse, and say why | Non-boolean → error |
| `equipment_categories` | list of category keys | Keys from `equipment_category.ALL_CATEGORIES` | Which categories to keep **when enforcement is on** | Omitted → all categories. Unknown key → error |
| `require_known_category` | boolean | true/false | Turns category filtering on. **Default false** | True with an empty category list → error (it would discard everything) |
| `cost_per_record` | number | > 0 | Rate used by the cost estimator | ≤ 0 or non-numeric → error. Default is a **list price, not your rate** (section 7) |
| `cost_rate_confirmed` | boolean | true/false | Set once you have checked your actual plan rate; the UI labels the estimate unverified until then | — |

### 4.2 The two geographic concepts

They are separate fields, deliberately, and conflating them is the single
easiest way to break this system.

- **`search_cities` is a seed.** The provider requires a city on every input
  record but treats it as a *bias*, not a filter. It changes what you are more
  likely to get. It does not constrain what you get.
- **`allowed_states` is the filter.** It is enforced locally, after fetch, on
  the state suffix of each listing's own location string. It is what actually
  keeps out-of-market inventory out.

They are separate because seeding from one city while accepting a neighbouring
state is a legitimate setup, and one combined field could not express it.

`SearchConfig.seed_states_outside_market()` warns when a seed city's state is not
in `allowed_states` — that combination fetches, and pays for, records that cannot
survive the filter. It is a warning, not an error: seeding just across a border
to catch listings on your side of it is a real strategy.

### 4.3 Two thresholds — know which one is live

- `config.SCORE_THRESHOLD` (**58**, and **provisional** — section 12.0) is the
  constant the **scan path** uses. One number gates all three downstream
  actions: Telegram alert, drafted message, Odoo push.
- `search_config.score_threshold` is a per-config field used by the
  **measurement harness** (`yield_measure`) so a funnel can be re-cut at
  different thresholds without touching the scan.

They are not currently wired together. If you want the saved config to drive the
scan, change it in `pipeline.process_listing` — and change it in exactly one
place. There used to be two thresholds in the scan path (65 for Telegram, a
hardcoded 70 for drafts and CRM), which created a silent 65–69 dead band where
listings were alerted on but never pushed.

---

## 5. Provider behaviour

**Read this section before changing anything about targeting.** Everything here
was established by measurement, most of it after the corresponding assumption had
already been wrong in production. The provider's published input schema is not a
reliable guide to what the provider does.

All measurements below are against Bright Data's Facebook Marketplace
*discover by keyword* dataset (`gd_lvt9iwuh6fbcwmx1a`) on the dates given.
Dataset and snapshot ids are quoted as evidence citations — they identify which
data a claim came from. They are not credentials.

### 5.1 A state name in the `city` field returns essentially none of that state

**Measured.** A scan configured with `city="Nebraska"` produced **431 listings
containing zero Nebraska records**. 315 of them were Texas.

The provider accepted the value silently, returned HTTP 200, and produced a
plausible-looking result set that was entirely wrong. Nothing in the response
indicated a problem. The defect survived until someone read the locations.

Those 431 listings are still in the store, archived and suppressed — see
section 11.3.

**Guard:** `search_config.looks_like_a_state()` rejects a state name or 2-letter
code in a `city` field at save time. A state in a city field is structurally
impossible to save.

### 5.2 A bare city name can resolve to a different state entirely

**Measured 2026-07-29.** Seeding `city="Hastings"` returned **236 of 300
listings from Washington State** and exactly **1 from Nebraska**. Seeding
`"Grand Island"` returned 203 Nebraska.

Same failure shape as 5.1: accepted, plausible, wrong. And "it worked for Grand
Island" was luck — every city this project has ever seeded exists in several
states (Hastings NE/MN/MI/NY, York NE/PA/SC, Kearney NE/MO, Grand Island NE/NY).

**Guard:** `SearchConfig.provider_city()` is the only place a provider `city`
string is constructed, and it always produces `"City, ST"`. A missing state
raises.

> **Unverified.** That the `"City, ST"` form actually fixes the resolution has
> **not been confirmed against the provider** — the account was inactive when
> this was written, so no trigger could run. The A/B (`"Hastings"` vs
> `"Hastings, NE"`) is queued as the first live test once the account is
> restored. Construction and validation are tested offline. Treat the fix as
> plausible and unproven, and run the A/B before trusting a multi-state
> configuration.

### 5.3 The published input schema is wrong: `radius` does not filter

**Measured 2026-07-28.** `radius` is in the provider's documented input schema
and is accepted — where a nonsense field and a `state` field are both rejected,
so the acceptance is meaningful rather than the API ignoring unknown keys.

It does not filter. `radius=25` around Grand Island returned listings from
**Brainerd, Minnesota** and **Excelsior Springs, Missouri**, and the Nebraska
share of results was unchanged (56% → 57%).

`state` is explicitly rejected: `"This input should not contain a state field"`.

**Consequence:** `radius` is deliberately absent from this system's config. See
section 11.4.

### 5.4 `city` performs no validation at all

**Measured 2026-07-28.** Both `"Nebraska"` and the literal string
`"zzzz not a real place zzzz"` returned HTTP 200.

There is no value validation to lean on. Every guard the operator gets is in
`search_config.py`, which is why that module raises instead of falling back.

### 5.5 `city` is a soft bias, never a hard filter

**Measured.** Even with correct targeting, a substantial fraction of every batch
is out-of-market:

| Seed | In-market | Out-of-market | Source |
|---|---|---|---|
| `Grand Island` | 10 of 18 | 44% | 2026-07-28 |
| `Grand Island` | 13 of 23 | 43% | 2026-07-28 |
| `Grand Island` | 203 of 300 | 32% | 2026-07-29 |

Out-of-market records in the observed runs spread across Iowa, Kansas, South
Dakota, Oklahoma, North Carolina, New York and California.

**Across the runs recorded in this repository, roughly one third to nearly half
of every batch was out-of-market under correct targeting.** You pay for all of
it. This is the single largest driver of cost per usable lead (section 7).

**Consequence:** geographic enforcement is local and post-fetch, in
`in_market.py`. It parses the state suffix of each listing's own location string
— the provider returns well-formed `"City, ST"` values, so no geocoding
dependency is needed. A listing whose state **cannot be parsed is rejected**,
not admitted, and counted separately, so a change in the provider's location
format shows up as a rising `unparseable_location` count rather than silently
readmitting out-of-state inventory.

### 5.6 Re-filtering results on the search keyword destroys yield

**Measured against snapshot `sd_ms5crxb4u76uz4c0v` (2026-07-28).** Requiring the
word "tractor" to appear in the title or description dropped **13 of 19
in-market listings** — including **every single one that cleared the price
band**. Among those discarded: "2012 John Deere 4940" at $50,000, "Case IH
Magnum 340", "2014 Massey Ferguson 1840". Yield was zero.

The reason is obvious in hindsight: **real machines are titled by make and
model**, not by category noun.

**Consequence:** `pipeline.matches_keywords()` applies the **exclusion** list
only. The `keywords` parameter is accepted and deliberately unused — every
record in the batch was already found by searching for one of them. Exclusions
*are* enforced locally, because the provider has no exclusion mechanism at all.

Do not "fix" the unused parameter by using it.

### 5.7 One keyword per input record; arrays are rejected

**Measured 2026-07-28.** `{"keyword": ["tractor", "combine"]}` is rejected with
`["keyword", "This field must be a valid text"]`. `city` is required on every
record.

**Consequence:** the input array is `len(keywords) × len(search_cities)` records,
one provider call each. Spend scales with that product, which is why the
settings page estimates cost live as you type.

### 5.8 `limit_per_input` is approximate

**Measured 2026-07-28.** Requesting 25 returned **18** in one snapshot and **23**
in another. Two 25-record scans from the same seed returned 19 and 22 in-market.

Treat `expected_records_per_scan()` as an **upper bound**, not a prediction, and
treat any single run as a sample rather than a rate.

### 5.9 Account state surfaces as an HTTP 400

**Measured.** An inactive Bright Data account returns HTTP 400
`"Customer is not active"` on trigger. It is indistinguishable from a bad
request unless you read the body. See section 9.

### 5.10 Snapshots can be triggered, billed, and never delivered

**Measured.** During a 12-request measurement run, the process was interrupted
twice — once killed, once crashed on the unhandled 400 above. Both times the
already-billed snapshots survived on the provider's side, but nothing local had
recorded their ids. An ad-hoc recovery script then waited 30 minutes for one
snapshot, gave up, and returned an empty list: **282 already-paid records
silently became "no results."**

**Consequence:** `snapshot_ledger.py`. Every snapshot id is written down at
trigger time, *before* the first poll — closing the window in which the money is
spent but nothing local knows the snapshot exists. A snapshot polled past its
deadline is recorded `stuck`, never treated as empty, and `records: null` means
*unknown*, which is a different fact from zero.

### 5.11 Summary of what is measured and what is not

| Claim | Status |
|---|---|
| State name in `city` returns ~0% of that state (0 of 431) | **Measured** |
| Bare city can resolve to another state (Hastings → 236/300 WA) | **Measured** |
| `radius` is accepted but does not filter | **Measured** |
| `state` is rejected outright | **Measured** |
| `city` accepts any string, including garbage | **Measured** |
| `city` is a soft bias; 32–44% out-of-market observed | **Measured** |
| One keyword per record; arrays rejected | **Measured** |
| Re-filtering on the keyword destroys yield (13 of 19 dropped) | **Measured** |
| `limit_per_input` is approximate | **Measured** |
| Inactive account → HTTP 400 "Customer is not active" | **Measured** |
Every Measured row above is pinned by a test in `tests/` — `test_search_config.py`
for the input-schema and seeding claims, `test_in_market.py` for the geographic
ones, `test_content_filters.py` and `test_equipment_category.py` for the keyword
and category findings.

The Unverified rows, and **exactly what would settle each one**:

| Claim | Status | What would settle it |
|---|---|---|
| That `"City, ST"` fixes city resolution | **Unverified** | `python verification.py ab` — two requests, one variable. Written, tested offline, never run |
| Whether errored records are billed | **Unverified** | Compare an invoice line against `snapshot_ledger.json` record counts for the same period. Needs billing access, not code |
| The account's actual per-record rate | **Unverified** | Read it off the Bright Data plan page and set `cost_rate_confirmed` in the search config. `/customer/balance` returns 403 for the tokens tried, so it cannot be read programmatically |
| Whether a re-fetched snapshot is billed again | **Unverified** | Fetch one consumed snapshot twice and compare invoice lines. `verification.py` relies on this being free |
| Whether out-of-market share improves with more or better seeds | **Never measured** | `python verification.py yield` across two seed strategies. The highest-value open experiment: it determines cost per usable lead |
| New qualifying listings per week | **Never measured** | `python verification.py yield`, then `repeat` at T+7. The repeat run refuses to compute a rate from runs less than 5 days apart |

---

## 6. The scoring model

### 6.1 What the score predicts

> **The score is the likelihood that this seller will consign this machine, and
> how much that consignment is worth if they do.**
>
> **It is not, and must never become, an assessment of whether a machine is a
> bargain.**

Revenue is a capped percentage of hammer price. An underpriced machine earns
*less*, and the discount goes to the buyer, not to the platform. Buy-low
arbitrage scoring is correct for a dealer buying inventory to resell. It is
wrong here.

### 6.2 Why this is stated so emphatically

The previous model awarded **45 of 100 points** for an asking price *below* an
estimated market value. It produced exactly the inversion you would predict.
Measured against real listings on 2026-07-28:

| Listing | Old score |
|---|---|
| $10,000 zero-turn mower | 52 |
| $160,000 Case IH Magnum 340 | 33 — labelled "priced above market" |

The three most valuable machines the system had ever seen all scored 31–34 out
of 100.

The "estimated market value" it compared against was a **16-row hand-typed
make-to-value table with an arithmetic ceiling of $45,000** — it could not
represent a six-figure machine at all. It was deleted rather than repaired;
raising its ceiling would only have invented larger numbers. Worse, its output
was quoted in outreach drafts under a third party's real trademark, implying an
appraisal that had never happened.

**If you are about to reintroduce a valuation-versus-asking-price term, this
section is the reasoning you were looking for.** The business model has to
change first.

### 6.3 Components

**Base — 100 points**

| Component | Weight | What it measures | Why weighted this way |
|---|---|---|---|
| Value | 60 | Expected buyer's premium as a fraction of the cap | It is the revenue. Monotonic and **saturating exactly at the cap**, because above the cap additional machine value earns nothing. Never a penalty |
| Category fit | 30 | How well the detected equipment type matches what the platform moves | Second-largest driver of whether a consignment is worth pursuing. Coarse on purpose — it is a heuristic over a heuristic |
| Engagement | 10 | Description length as a proxy for a seller actually trying to sell | Weakest signal of the three, and honestly labelled as a proxy. **Reduced from 20** — see below |

**Engagement was reweighted from 20 to 10 on 2026-07-31.** Measured against the
431 archived listings: **230 of 431 (53%) scored the full 20/20**, and **107 of
the 118 listings scoring ≥55**. Exactly one listing scored zero. At that
distribution the component was not ranking anything — it was handing almost
every listing the same flat bonus and diluting the two components that do
discriminate. The 10 points moved to value, which is the revenue term.

It was reduced rather than deleted: a seller who wrote 200 characters really is
more engaged than one who wrote 20. The reweight reordered **413 of 431**
listings, so it separates rather than shifting everything uniformly.

The threshold moved from 65 to 58 in the same change, and **is provisional** —
see section 12.0 before relying on it.

Category fit multipliers (`scoring.CATEGORY_FIT`): tractor, combine, planter,
sprayer, tillage, hay = 1.0; skid steer, implement = 0.5; truck, mower = 0.15;
**unknown = 0.4**. Unknown sits mid-range and is labelled unknown in the
reasons — never silently treated as a good match.

Engagement is `min(20, description_length / 200 × 20)` — it maxes out at 200
characters.

**Bonus — up to +25, clipped so the total never exceeds 100**

| Signal | Points |
|---|---|
| Most recent price change was a decrease | +15 |
| Price dropped at some earlier point | +10 |
| Days unsold | up to +10, starting at day 7, maxing at day 52 |

### 6.4 Why motivation is a bonus, not part of the base

Evidence of seller motivation only accrues **after a listing has been seen more
than once**. Folding it into the base made every first sighting score ~0 on that
component, so the threshold measured "how long have we been watching" rather
than "how good is this lead".

**Measured:** on the archived 431-listing set, that put **0 of 431 above
threshold**, with a maximum score of 49.

### 6.5 Missing data is missing

A listing with no asking price does **not** get a neutral or estimated value
score. Its value component is not scored at all, and `basis` records why.
Nothing is substituted.

**And the base is not rescaled.** An earlier draft divided by the components it
could evaluate, so a listing with no asking price but a good category and a full
description scored **100 — the maximum possible, precisely because we knew least
about it.** Rescaling rewards missing data.

Instead the value component simply contributes nothing, capping an unpriced
listing at 30 + 10 + bonus. That keeps "we could not assess this" distinguishable
from "we assessed it and it is weak", without letting an unknown outrank a
known-good lead.

**An implausible price is treated identically to a missing one.** "2026 Agco
dt275b" at $1,234,567 and "ISO grass hay" at $123,456 both scored 100 under the
old weights — keyboard mashes outranking real machines.
`scoring.implausible_price()` flags a price whose digits form a strictly
ascending run, a descending run, or a single repeated digit, of length 5 or more.
Such a price is **not believed**: the value component is not scored, `basis`
records why, and the flag is surfaced in the score reasons.

**The listing is never discarded** — only the price claim is disbelieved. The
record stays in the funnel with the seller's own number visible, so a human can
judge it.

**Why not a price ceiling**, which is the obvious alternative:

| ceiling | would have rejected |
|---|---|
| $250,000 | John Deere S780 combine ($385k), Fendt 1050 Vario ($612k), New Holland CR10.90 ($499k) |
| $500,000 | Fendt 1050 Vario ($612,500) |

Those six-figure machines are exactly the leads this system was rebuilt to
surface. Magnitude cannot separate a fabricated price from a genuinely expensive
one, because expensive machines really exist. The digit *pattern* can: measured
against all 431 archived listings it flags **4, with 0 false positives** — all
four at $12,345, on listings titled "Tractor", "Skid loader" and two dealer
sale-event posts. Placeholder prices, which is precisely the target.

Minimum run length is 5 because short runs are ordinary: $12,000 has a repeated
digit and $4,321 descends, and both are real asking prices.

A flagged price is also **withheld from outreach drafts** — quoting a keyboard
mash back at a seller would be repeating their own garbage to them as though we
had read the listing carefully.

### 6.6 The premium calculation

`premium.py` owns it, and it is a **revenue figure, not a display nicety** — it
feeds Odoo's `expected_revenue`, and downstream of that, referral invoicing. An
error here propagates into money.

It replaced a flat, **uncapped** 5% inlined in two places. At the current
figures, that recorded a $300,000 lot as **$15,000** of expected revenue against
a true **$7,500** — exactly double, in the direction that inflates apparent
revenue.

Rate and cap are configurable (`BUYERS_PREMIUM_RATE`, `BUYERS_PREMIUM_CAP`)
rather than constants, because the published terms have already moved at least
twice. The defaults in code are the figures published at the time of writing;
they are defaults, not truths about the world. **Confirm them against current
commercial terms before going live.**

`buyers_premium()` returns `None` — never `0.0` — when the price is unknown,
because "no sale price known" and "a sale that earns nothing" are different
facts. That `None` is what keeps an unknown out of Odoo's `expected_revenue`
instead of writing a confident zero.

### 6.7 The threshold

`config.SCORE_THRESHOLD = 58`. One number gates the Telegram alert, the drafted
message, and the CRM push. Keep it that way (section 4.3).

**58 is provisional and must be re-set from the first clean in-market yield
run.** It was calibrated against the archived pre-geo-fix listings, none of
which approach the premium cap. **Read section 12.0 before relying on it.**

---

## 7. Cost model

### 7.1 How billing works

Bright Data bills **per record fetched**. Not per request, not per usable
record. You pay for out-of-market listings, excluded categories, and listings
outside your price band, all of which are discarded locally after you have paid
for them.

### 7.2 What drives spend

```
input records   = len(keywords) × len(search_cities)
records/scan    ≤ input records × limit_per_input        (upper bound — 5.8)
cost/scan       = records/scan × cost_per_record
cost/day        = cost/scan × runs_per_day               (24 / 4 / 1)
cost/month      = cost/day × 30
```

The lever with the steepest effect is **keywords × cities**, because it is a
product. Adding one keyword to a five-city configuration adds five provider
calls per scan, permanently.

`SearchConfig.cost_estimate()` computes this and the settings page shows it live.
`seed_states_outside_market` in the estimate flags seeds whose records cannot
survive the in-market filter — money spent on records that are guaranteed to be
discarded.

### 7.3 The number that actually matters

**Cost per *usable* listing**, not cost per record. With one third to nearly half
of every batch out-of-market (section 5.5), the true cost of a usable listing is
substantially above the headline rate. `/api/runs` computes
`cost_per_usable_listing = spend / in_market` for the last run, and the dashboard
displays it.

### 7.4 Open questions that could not be resolved

These need account access to settle. They are listed here so nobody re-derives
them from scratch.

| Question | Status |
|---|---|
| **The account's actual per-record rate** | **Unknown.** `/customer/balance` returns **403** for the token in use, so the plan rate could not be read programmatically. `DEFAULT_COST_PER_RECORD = 0.0015` is Bright Data's **published pay-as-you-go list price** as of 2026-07 — a documented default, **not a confirmed rate**. The settings UI labels it unverified until `cost_rate_confirmed` is set. **Confirm this against your plan before trusting any estimate.** |
| **Whether errored records are billed** | **Unknown.** Snapshot metadata exposes an error count but no cost field. |
| **Whether a re-fetched snapshot is billed again** | **Believed free** — the ledger's `find()` reuses consumed snapshots on that assumption. **Unverified.** |
| **Whether out-of-market share improves with more or better seeds** | **Never measured.** The highest-value experiment available: it directly determines cost per usable lead. `python verification.py yield` runs it; see section 12.3. |

**No leads-per-month figure appears anywhere in this document, and none should
be quoted.** The only two comparable measurements available returned 19 and 22
in-market from identical 25-record scans. One run is a sample, not a rate.

---

## 8. Operations

### 8.1 Running a scan

| Method | Command | Notes |
|---|---|---|
| Background | Automatic on dashboard startup | Cadence from `run_frequency`. Not started if credentials are missing |
| On demand, UI | Dashboard → **Run now** | Refused with a named reason if unconfigured, disabled, or paused |
| On demand, CLI | `python main.py --scan` | Same pipeline, same routing, same CRM writes |
| Credential check | `python main.py --check` | No network, no spend |
| Rescore only | `python main.py --dry-run` | Rescores the store from listing text. No network |
| One record | `python main.py --inspect` | Fetches a single record and pretty-prints it. **Costs money** |
| Prune store | `python main.py --clean` | Removes stored listings outside the current band/category |

Pause and resume: `POST /control/pause`, `POST /control/resume`. A pause takes
effect within a couple of seconds even mid-poll — `poll_status` checks a stop
flag between attempts rather than blocking for the full 10-minute timeout.

### 8.2 Reading run stats

`GET /api/runs` returns the last run and the previous ten. Each entry:

| Field | Meaning |
|---|---|
| `fetched` | Records returned by the provider. **What you paid for** |
| `in_market` | Survived the state filter. **What is usable** |
| `out_of_state` | Rejected: location resolved to a state not in `allowed_states` |
| `unparseable_location` | Rejected: location could not be resolved at all |
| `rejected_states` | Count per rejected state, descending |
| `provider_calls` | Input records issued this scan |
| `kept_after_content_filters` | Survived price band, year, exclusions, category |
| `processed` | Reached the store and the scorer |
| `equipment_categories` | Tag counts — recorded even when enforcement is off |
| `rejected_by_category` | Dropped by category enforcement |
| `error` | Set when the run failed. A failed run and an empty one must never look alike |

### 8.3 Interpreting yield

- **`in_market / fetched`** is the geographic yield. In the three correctly
  targeted runs recorded in this repository it fell between 56% and 68%
  (section 5.5) — three observations, not a rate. **A value far below that
  means the targeting is wrong**, not that the market is thin; check
  `rejected_states` first.
- **`rejected_states`** is the diagnostic. A single dominant foreign state is the
  signature of a mis-resolved seed city (section 5.2). A broad spread is the
  provider's normal soft-bias behaviour.
- **`unparseable_location` rising** means the provider changed its location
  format. Nothing is silently readmitted; the count is the alarm.
- **`kept_after_content_filters / in_market`** is the content yield. A very low
  value usually means the price band or year range is too narrow.
- **`processed`** below `kept_after_content_filters` means listings errored
  individually and were skipped. Check the console for "Skipping listing".

### 8.4 What a healthy run looks like

- `fetched` in the same ballpark as `expected_records_per_scan()`, allowing for
  the ±20% wobble in section 5.8.
- `in_market` a clear majority of `fetched`.
- `rejected_states` a spread of neighbouring states, no single dominant one.
- `unparseable_location` near zero.
- `error` null.
- The snapshot ledger has no new `stuck` entries.

### 8.5 What to check when one looks wrong

1. `GET /api/runs` → is `error` set? The message is the first clue.
2. `data/snapshot_ledger.json` → any `stuck` or unconsumed entries? Those are
   paid-for records that never arrived (section 9.5).
3. `rejected_states` → a dominant foreign state means a seed is resolving
   somewhere unintended.
4. Dashboard → **Setup** → did a credential go missing (a rotated key, a wiped
   environment)?
5. `data/odoo_export.json` → growing means the CRM push is failing and leads are
   being preserved locally for retry.

### 8.6 Deeper measurement

`yield_measure.py` runs the full funnel per (city, keyword) cell and reports
where leads are lost, with price distributions and near-misses. Drive it through
`verification.py` (section 12.3), which adds the run id, snapshot reuse and
result persistence:

```bash
python verification.py yield --dry-run   # plan and cost estimate, spends nothing
python verification.py yield             # the real run
python verification.py yield --run-id <id>   # resume after a crash
```

It deliberately **does not alert, draft, or push to any CRM**. Running it must
never create an opportunity or message a seller. Its `qualifying_rate_per_week`
refuses to compute a rate from runs less than 5 days apart, because a rate from
closer runs is noise dressed as a measurement.

---

## 9. Troubleshooting

### 9.1 `Customer is not active` (HTTP 400 from Bright Data)

**Symptom.** Trigger fails immediately with HTTP 400; the body says
`"Customer is not active"`. Looks like a malformed request.

**Cause.** Account state, not a code fault. The Bright Data account is
suspended, unpaid, or has no payment method.

**Fix.** Reactivate the account. Nothing in this codebase can work around it.

**Do not** interpret this as "the API changed" and start editing the payload.

### 9.2 Empty results

**Symptom.** A scan completes and reports zero records.

**Never assume this means "nothing was listed."** Check in order:

1. **Snapshot ledger** (`data/snapshot_ledger.json`). A `stuck` entry means the
   snapshot was triggered, billed, and never became ready. Those records may
   still arrive. Zero and unknown are different facts.
2. **Search config.** No valid config aborts the run before fetching — the
   console and `REFRESH_STATE` say so explicitly.
3. **`enabled: false`** in the config. The worker reports "Search is disabled in
   settings."
4. **In-market filter.** `fetched > 0` with `in_market == 0` is a *targeting*
   failure, not an empty market. See 9.3.
5. **Content filters.** Check `kept_after_content_filters`. A narrow price band
   is the usual culprit.

### 9.3 Out-of-state results

**Symptom.** Listings from states you never targeted.

**This is expected, up to a point.** The provider's city input is a bias, not a
filter, and one third to nearly half of every batch is out-of-market even when
targeting is correct (section 5.5). Those records are fetched, paid for, and
then rejected by `in_market.py`. They should never reach the store.

**When it is a real fault:**

- Out-of-state listings appear **in the store or in the CRM** → the in-market
  filter is not running. Check that `allowed_states` is populated and that
  `filter_to_market` is still in the pipeline.
- `rejected_states` is dominated by **one** foreign state → a seed city is
  resolving to the wrong state (section 5.2). Confirm every seed carries a state
  qualifier.
- `in_market` is **zero** across a whole scan → a state name in a `city` field
  (section 5.1) or a badly mis-resolved seed. This is the original defect.

### 9.4 A scan runs but nothing reaches Odoo

Check in order:

1. **Did anything clear the threshold?** `config.SCORE_THRESHOLD`, currently 58 — check `score` and `score_reasons` on the stored listings.
2. **Is the listing suppressed?** `crm_push_suppressed` blocks the push
   permanently (section 11.3). Archived legacy records will never push, by
   design.
3. **Already pushed?** `crm_pushed_at` set means it was pushed once and will not
   repeat.
4. **Is `data/odoo_export.json` growing?** That is the push failing and the lead
   being preserved. Console will carry the Odoo error.
5. **Are the records invisible rather than absent?** If `type` was changed to
   `'lead'` on an instance with Leads disabled, records are created successfully
   and cannot be seen (section 3.5). Query `crm.lead` over XML-RPC to check.

### 9.5 Stuck snapshots

**Symptom.** `poll_status` raises `TimeoutError` after 600 seconds; the ledger
shows state `stuck`.

**What it means.** The snapshot was triggered and **billed**. It is not empty; it
is not ready. It may still become available.

**Fix.** The id is in `data/snapshot_ledger.json` — that is the whole point of
the ledger. `snapshot_ledger.unconsumed()` lists everything paid for but unused.
Re-fetch by id via `BrightDataClient.fetch_snapshot(snapshot_id)`; a consumed
snapshot is still reusable and (believed, unverified) not re-billed.

**Never** treat a stuck snapshot as zero results. That mistake has already cost
282 records once.

### 9.6 Odoo authentication failed

**Symptom.** `Odoo authentication failed (bad db/username/api key)`; the lead
falls through to the JSON export.

**Causes, in order of likelihood:** wrong `ODOO_DB` (it is usually not the
hostname); the API key was revoked; `ODOO_URL` has a trailing path; the service
user was deactivated.

Note the client **never raises** on a CRM error — a CRM hiccup must not kill a
scan. It returns `None`, which leaves `crm_pushed_at` unset so the next scan
retries. Failures are visible in the console and in a growing
`data/odoo_export.json`, not as a crash.

### 9.7 Odoo create rolls back with a mail error

**Symptom.** `Fault 2: "Unable to send message, please configure the sender's
email address."` and **no lead is created at all.**

**Cause.** Assigning `user_id` makes Odoo's mail layer send an assignment
notification. On an instance with no outgoing mail sender configured, that
raises — and because the send is in the same transaction, **the entire create
rolls back**. A CRM mail misconfiguration silently blocks every lead.

**Fix.** Already handled: every create is sent with
`mail_auto_subscribe_no_notify` and `mail_create_nolog`. Neither disables field
tracking; the chatter still records changes.

**If your production instance has outgoing mail configured and the team wants
assignment notifications**, remove `mail_auto_subscribe_no_notify` from
`OdooClient.CREATE_CONTEXT`. Verify mail is genuinely configured first — this
failure is silent from the caller's side apart from the logged error.

### 9.8 Leads land in the wrong stage

**Symptom.** Sourced opportunities appear in a stage named "Contacted" or
similar, asserting outreach that never happened.

**Cause.** `ODOO_STAGE_ID` is blank, so Odoo assigned its lowest-sequence stage.

**Fix.** Setup page → *Read stages from Odoo* → put the id of a "new / not yet
worked" stage in `.env` → restart. `OdooClient.verify_stage()` also reports when
a configured id no longer exists — stage ids are per-database and the client can
rename or delete stages at any time.

### 9.9 Leads exist but nobody in sales sees them

**Cause.** `ODOO_USER_ID` and/or `ODOO_TEAM_ID` unset. The record is owned by the
service account and belongs to no team, which hides it behind the CRM's default
"My Pipeline" filter.

### 9.10 A missing credential

**Symptom.** Startup prints a `NOT CONFIGURED — SCANNING IS DISABLED` banner and
names the keys; the background scan does not start; "Run now" returns 400.

**Fix.** Fill the named keys in `.env` and restart. The dashboard still serves
the Setup page in this state deliberately — a server that refuses to start
cannot tell you what is wrong.

### 9.11 Telegram alerts stopped

If **both** keys are blank, alerts are off by design and nothing is wrong. If
**one** is set, startup fails with a named error — that is intentional, because
a half-configured group otherwise fails per-listing inside a scan. Telegram send
failures never raise; they log and return `False`.

---

## 10. Data model and provenance

### 10.1 Listing record

Every record in `data/listings.json`:

| Field | Source | Notes |
|---|---|---|
| `id` | Provider `product_id` / `id` / URL prefix | Dedup key |
| `title`, `description`, `url`, `image_url` | Provider | Verbatim |
| `price` | Provider, parsed to float | `0.0` when unparseable |
| `location` | Provider | `"City, ST"`. Feeds the in-market filter |
| `category` | Provider `root_category` / first breadcrumb | Only ~24% of records carry any |
| `is_sold` | Provider | **Authoritative delisting signal.** `None` = not reported, which is *not* sold |
| `condition`, `brand`, `currency` | Provider | Carried through |
| `source_timestamp` | Provider's own scrape time | Named distinctly so it can't be confused with our bookkeeping |
| `posted_time` | Provider listing date | |
| `first_seen` / `last_seen` | **Ours** | ISO timestamps |
| `price_history` | **Ours** | Append-only. First entry has `old_price: null` (initial sighting) |
| `absent_count` | **Ours** | Staleness signal only. **Never deactivates anything** |
| `active` | **Ours** | False = sold, aged out, or archived |
| `make`, `model`, `hours`, `year` | Parsed from listing text | Facts read from the seller's words. **Not estimates** |
| `equipment_category` | Heuristic tag | `unknown` is a real outcome |
| `score`, `score_reasons` | Scorer | |
| `alerted`, `alerted_at`, `score_at_alert`, `draft_at_alert` | **Ours** | Alert bookkeeping |
| `draft_source_at_alert` | **Ours** | `"model"` or `"template"`. Tells a later reader whether the stored draft was tailored to the machine or is the labelled fallback — section 11.5 |
| `telegram_alerted`, `followup_alerted` | **Ours** | |
| `crm_pushed_at`, `crm_record_id` | **Ours** | Set **only** on a genuinely successful push |
| `alert_suppressed`, `crm_push_suppressed` | **Ours** | Permanent blocks. See 11.3 |
| `superseded`, `superseded_at` | **Ours** | Archive stamps |

**No estimated market value is stored anywhere.** That field and the model behind
it were deleted, not renamed (section 6.2).

### 10.2 CRM record provenance

Every opportunity this system creates carries, in its description:

```
Created by: Tractor Tuesday Marketplace Scanner — <origin>
Created at: <written_at ISO timestamp>
```

- **`origin`** identifies the code path: `crm_routing.push_to_crm/<entry_point>`,
  where entry point is `pipeline.process_listing` or the CLI scan.
- **`written_at`** is when the record was written, distinct from the listing's
  own timestamps.
- **`referred`** carries the Facebook Marketplace listing id as a queryable
  handle. `crm.lead` has no field for a marketplace id, and adding a custom one
  needs Settings access; `referred` is an unused char field standing in until a
  proper `x_listing_id` exists in production.

### 10.3 Tracing a CRM record back to the code that made it

1. Open the opportunity in Odoo, read **Created by** in the description → the
   origin string names the function and entry point.
2. Read **Marketplace listing id** → search `data/listings.json` for that `id`.
3. That listing's `crm_record_id` should match the Odoo record's id, closing the
   loop in both directions.

**A record stamped `UNATTRIBUTED-direct-call`** was created by something calling
`OdooClient.push_lead()` directly, bypassing `crm_routing`. That stamp is
deliberately ugly so it is obvious in the CRM and greppable in the export.

This exists because of a real incident: on 2026-07-24 an ad-hoc script called
`push_lead` directly and created **record 33902** with a hand-written cash-offer
draft and `outreach_status="contacted"`. Nothing on the record said where it came
from, and recovering that took a filesystem-wide search and a session transcript.
**A write with no provenance is a write nobody can audit.** Record 33902 is left
untouched as the historical artefact it is.

### 10.4 Initial outreach status

New records are stamped `outreach_status = "new"`. The previous default was
`"contacted"`, which asserted an outreach event that never happened. **Creation
is not evidence of contact**; only a human marking it so is.

---

## 10.5 Who did what — contact attribution

**Two kinds of provenance, kept separate and both visible.**

| Records | Field | Example |
|---|---|---|
| What **code** wrote a record | `origin`, `written_at` on the Odoo push | `crm_routing.push_to_crm/pipeline.process_listing` |
| What **person** acted on a lead | `contact_status`, `contact_history` on the listing | `{to_state: CONTACTED, user_id: …, username: "dana", at: …, source: "dashboard"}` |

They are deliberately not merged. Code provenance audits the system; contact
attribution audits people, and it is what the referral fee rests on. Merging them
would put a maintenance script's identity and a salesperson's in one field.

### The state machine

```
NEW ──► CONTACTED ──► RESPONDED ──► DEAD
 └──────────────────────────────────►┘
```

**Nothing returns to NEW, from any state.** That is the mechanism behind "a
contacted listing never resurfaces" — a property of the state machine rather than
a filter, so no future filter can undo it. `tests/test_contact_attribution.py`
asserts it for every state.

### History is appended, never overwritten

`contact_status` is the current state, for filtering. `contact_history` is the
record, and it only grows. "Who messaged this seller and when" must be answerable
months later, and a field overwritten on each change cannot answer it.

Each entry stores the user id **and** the username and display name as they were.
The id is the durable key; the names are denormalised so that a renamed or
deactivated account does not decay a year-old trail into unresolvable ids. For
the same reason, **removing a user deactivates the account rather than deleting
it** — and the last active admin cannot be removed or demoted.

### No anonymous transitions

`contact_status.build_entry` requires a `User`. There is no default actor, no
"system" user, and no `None` path. A state change nobody can be held to looks
like accountability without providing any.

### Suppression, in one place

`contact_status.is_actioned()` is the single predicate every outreach path
consults — the Telegram alert, the CRM routing (both gated together above the
branch in `pipeline.process_listing`), and the dashboard's working list
(`store.get_workable_listings`). One predicate rather than three conditions,
because three conditions drift.

**DEAD and RESPONDED suppress too**, not just CONTACTED. A lead someone killed
must not come back either.

### Authentication

Server-side opaque sessions: a 256-bit random token in an `HttpOnly; SameSite=Lax`
cookie, with the record on disk. **Not** signed cookies, for one decisive reason —
**revocation**. A signed cookie stays valid wherever it is until it expires, so
deactivating a user would leave them working the lead list for hours. Deleting a
session row logs them out immediately. `auth.py`'s docstring has the full
reasoning and the trade-off.

Passwords are scrypt with a per-user salt, parameters stored alongside the hash.
No plaintext is stored, logged, echoed to a template, or present in any shape this
system returns — `User.public()` has no password field at all, rather than a
redacted one.

Route protection is an **allowlist** (`auth.PUBLIC_PATHS`) applied by middleware,
so a route added later is protected until someone consciously exempts it. The
failure mode of forgetting is a locked door, not an open one.

There is no public sign-up, so the first administrator is created from the
terminal:

```bash
python main.py --add-user dana --admin     # password prompted, never echoed
python main.py --list-users
```

---

## 10.6 Account requests and roles

**Second scope addition, 2026-08-02.** See §0.

### The request flow

```
  someone submits ──► PENDING ──► admin approves (assigns role) ──► APPROVED
   (public form)         │                                            │
                         │                                    single-use token
                         ▼                                            │
                       DENIED  ── recorded, 30-day cooldown           ▼
                                                            requester sets own
                                                            password ──► REDEEMED
```

**A pending request grants nothing.** No session, no partial view, no read of any
kind. There is deliberately no code path in `account_requests.py` that creates a
`User` — `approve()` returns a token and marks the row; `redeem()` creates the
account and requires the token.

**The requester never picks their own role.** `submit()` has no role parameter at
all, so there is nothing to tamper with rather than something to ignore. The role
is assigned by the approving admin.

### Why a setup token rather than an admin-set password

Both were considered. Neither can be emailed — this system has no mail capability
and "no send path" is a standing principle (§11.5) — so under either scheme the
admin hands something over out of band.

**The deciding argument is attribution.** If an admin sets the initial password,
the admin knows a credential that person logs in with. The entire point of this
feature set is that `contact_history` answers "who messaged this seller"
defensibly. An admin who knows a rep's password makes that answer arguable, and
it stays arguable forever because nobody can prove the rep ever changed it.

The token is 256 bits, **stored as a SHA-256 hash** (so a leaked
`account_requests.json` hands out no accounts), **single use**, and expires in 48
hours. It is shown to the approving admin exactly once and never stored in the
clear — a token that could be re-read would be a password an admin can look up.

SHA-256 rather than scrypt *for the token specifically*: scrypt exists to make
low-entropy human passwords expensive to brute force. A 256-bit random value has
no brute-force surface, and hashing it slowly would only slow the legitimate
redemption.

The hash **is** retained after redemption, deliberately. Erasing it would make a
replayed link indistinguishable from an invented one, and *"this link has already
been used — if that was not you, tell an admin"* is the only signal anyone gets
that a setup link leaked.

### Rate limiting

`/request-account` is the only unauthenticated POST in the system **and** it
writes to storage. That combination is how a public form becomes a
denial-of-service and how a disk fills.

Two limits, because they stop different things: **per-IP** (one person hammering
the form) and **global** (a distributed flood, or one person behind a changing
address — without which per-IP limiting is trivially bypassed). Both are
persisted, so restarting the process does not hand an attacker a fresh budget.

`X-Forwarded-For` is honoured because this sits behind a proxy in any real
deployment, but it is client-supplied and trivially forged. It only ever makes
the per-IP limit finer-grained; the **global** limit, which no header can
influence, is what actually bounds the damage.

### Roles

| Capability | rep | manager | admin |
|---|:--:|:--:|:--:|
| View and work leads, mark status | ✅ | ✅ | ✅ |
| **View everyone's attribution history** | ✅ | ✅ | ✅ |
| Read scan status | ✅ | ✅ | ✅ |
| Run a scan on demand | ❌ | ✅ | ✅ |
| Pause / resume scanning | ❌ | ✅ | ✅ |
| Run stats, yield, cost per usable lead | ❌ | ✅ | ✅ |
| Search settings, Setup, Users | ❌ | ❌ | ✅ |
| Operational settings (threshold, premium) | ❌ | ❌ | ✅ |
| Approve / deny account requests | ❌ | ❌ | ✅ |

Everyone can see and work leads — that is the point of the tool.

**Why attribution history is visible to everyone, including reps.** The
conservative reading would restrict it to managers. That is wrong here: hiding it
makes *"has anyone already contacted this seller?"* invisible to the person most
likely to ask, which is exactly how a farmer gets messaged twice by two different
reps — the embarrassment this whole feature set exists to prevent. There is
nothing sensitive in it; it is a record of work done on shared leads.

**Why scan control is manager-and-up.** Running a scan spends the client's money
at Bright Data, per record, including records the in-market filter then discards.
That is not a rep-level decision. It is also what gives manager a real
distinction rather than a decorative one: **sees the team's work and controls the
scan, cannot change configuration or accounts.**

Three properties, each tested:

1. **Refused, not hidden.** A non-admin who types `/settings` gets **403** — not
   a redirect (which would confirm the page exists and imply they merely need to
   re-authenticate) and not a rendered page with greyed-out controls (which is
   presentation, and would have served them the values anyway).
2. **Server-side enforcement is the control; hiding the nav is courtesy.** Both
   are tested, because they solve different problems: the route check is
   security, and hiding the link stops a rep clicking something that will only
   reject them. The empty-state "Open settings" card is likewise replaced for
   non-admins with a line telling them who can fix it — offering a button that
   403s reads as a broken tool rather than a boundary.
3. **The role is read from the store on every request**, never cached in the
   session. A demotion therefore takes effect on the very next request, exactly
   as deactivation does. `tests/test_auth_acceptance.py` asserts the session
   record contains no role at all.

**Legacy accounts** created before roles existed carry `"user"`, which reads as
`rep` — the least-privileged reading. Widening someone's access during a
migration is not a migration.

### Header identity

Every page carries the signed-in user's **name and role** plus a sign-out
control, rendered **server-side into the first paint**. It is not fetched by
JavaScript: a page that renders while "who am I" is still blank is a page where
someone can act before knowing whose name the action lands under, and that
ambiguity is precisely how one person's work gets attributed to another.

---

## 10.7 Admin-configurable settings, and what is deliberately not

**Second scope addition, 2026-08-02.** Confirmed by the client after a written
proposal; the reasoning for each exclusion is recorded here because their team
will inherit this and someone will eventually ask.

### Editable by an admin

| Setting | Where | Validation |
|---|---|---|
| Search config — cities, states, keywords, price/year bands, categories, frequency, records per request | Settings page | Already strict; see §4 |
| Cost per record | Settings page | Positive number; labelled unverified until confirmed |
| **Buyer's premium rate** | Settings → Operational | `0 < rate ≤ 1.0`; a value above 1 names the likely mistake (5 instead of 0.05) |
| **Buyer's premium cap** | Settings → Operational | `> 0`, or blank for genuinely uncapped |
| **Live score threshold** | Settings → Operational | `0–100`, **and a written reason of ≥10 characters** |

Every one refuses a bad value **naming the field and the bound**, never a silently
broken scan. An admin told only "invalid" tries again with another guess.

### The threshold ships with a warning AND an audit log — never one without the other

The client's instruction, and it is the right shape:

- **The warning without the log** means nobody can reconstruct why the number
  changed.
- **The log without the warning** means they change it unaware that the current
  value is provisional and calibrated against pre-fix data.

So `/api/admin-config` returns the warning alongside the field, the Settings page
renders it directly above the input, and `AdminConfigStore.set()` refuses a
threshold change with no reason. Every change — old value, new value, who, when,
why — lands in `data/config_audit.json` and is shown in the page's history table.

### NOT editable, and why

> Someone will ask why the scoring weights are not a text box. This is the
> answer.

**Scoring weights (60/30/10) and bonus values.** These are a **model, not a
setting**. An admin moving `value` from 60 to 75 changes what the system *means*
by a good lead, with no feedback loop to tell them whether it helped. The last
time this model was tuned without evidence, it ranked a **$10,000 zero-turn mower
above a $160,000 Case IH Magnum** (§6.2) — and nobody noticed until someone read
the scores. They stay in `scoring.py`, where changing them requires someone who
understands the consequence and can run the archived set through the change
first.

**`ENABLE_STALE_AGING`.** Off pending evidence that listings are re-seen across
runs. A toggle invites flipping it before that evidence exists, which is
precisely the mistake it guards against (§11.7).

**Session lifetimes, `OPENAI_MODEL`, HTTP timeouts.** Deployment concerns, not
admin concerns. They stay in `.env`.

**Credentials, of any kind.** Never editable through a web page. `.env` only,
with `/setup` showing configured-or-missing and never a value (§3.3).

### Precedence, stated once

For the premium rate and cap, the **stored value wins** and `.env` is the
bootstrap seed used only until an admin first saves one. Two sources of truth is
the drift problem this project has fought repeatedly, so there is exactly one:
whatever an admin last saved.

The consequence to know about: **after an admin has saved a premium rate, editing
`BUYERS_PREMIUM_RATE` in `.env` does nothing.** The Settings page says so at the
point of editing.

`config.SCORE_THRESHOLD` is kept as the documented default and the fallback for
an unreadable settings file — it carries the provisional warning. Everything
downstream calls `config.active_score_threshold()`, so there is still exactly one
live threshold; it simply now has a UI.

---

## 11. Deliberate design decisions

These look like omissions. They are not. Each was a defect once.

### 11.1 There is no fallback search configuration

`search_config.load_config()` raises when the config is absent, unreadable or
invalid. It does not fall back to defaults, to the last known good config, or to
hardcoded values.

**Why.** The provider validates nothing (section 5.4), so a bad target produces a
plausible-looking wrong scan rather than an error. A run with no valid targeting
must abort. The predecessor behaviour substituted `{"city": "all"}` when
targeting was absent, turning a config error into a **silent nationwide scrape,
billed per record**. `brightdata_client.fetch_listings` now refuses an empty or
city-less `extra_input` outright.

A missing target is a bug, not a scan mode.

### 11.2 Missing data is never substituted

Applied consistently, in every module:

- No asking price → the value component is **not scored**, and `basis` records
  why. Not zero, not neutral, not estimated.
- The base is **not rescaled** to the components that could be evaluated —
  rescaling rewards missing data with a higher score (section 6.5).
- `buyers_premium()` returns `None`, never `0.0`, for an unknown price.
- `is_sold: None` means "not reported", which is not sold. Only an explicit
  `True` deactivates.
- `records: null` in the snapshot ledger means unknown, not zero.
- A listing with an **unparseable location is rejected**; a listing with an
  unparseable year is **kept**. Deliberately asymmetric: an unreadable location
  could hide out-of-state inventory, which is the defect being guarded; an
  unreadable year is common in real listings and dropping those would discard
  genuine leads.
- Equipment category `unknown` is a real outcome, never filed under a real
  category.

### 11.3 Suppression stamps exist and must not be optimised away

`alert_suppressed` and `crm_push_suppressed` are two independent fields on a
listing. They look redundant. They are not.

**Why two.** Alerting and the CRM push are decoupled on purpose, so a push that
failed on an earlier scan can retry **without re-alerting a seller who has
already been contacted**. That means `alerted == True` does *not* gate the push.
Collapse the two flags into one and a suppressed record becomes pushable again.

**What they are protecting.** The 431 listings collected under the broken
targeting are archived, not purged — they are the only surviving evidence of what
the defect produced, and record 33902's provenance traces through them. Under the
old scoring model, **19 of those 431 scored ≥ 65, and every one carried a
fabricated valuation**, so all 19 would have generated an outreach draft
asserting an appraisal that never happened, under a third party's real trademark.
Exactly one such draft was ever produced. **These stamps stopped the other 18.**

`push_to_crm` checks `crm_push_suppressed` **first**, before the already-pushed
check. Keep that order.

Pinned by `tests/test_legacy_import_suppression.py`.

### 11.4 There is no `radius` field

It is in the provider's schema and it is accepted. It does not filter (section
5.3). A stored field that looks like it constrains geography while doing nothing
is worse than no field: it invites someone to set it and believe the problem is
solved.

### 11.4b The Telegram callback receiver is deliberately not built

A "mark contacted" button in the Telegram alert would be convenient. The
**resolution half is built and tested** (`telegram_identity.py`, 13 tests). The
**receiver is not**, and that is a decision rather than an omission.

**Identity is available.** Telegram's `callback_query` carries a `from` object
identifying the presser, correctly, even in a shared group chat. The common
worry — that a shared chat cannot attribute a press — is **false for callback
queries**; it is true for plain messages and for channel posts.

Three cases where identity is genuinely absent or useless, all of which
`resolve_actor()` turns into a **refusal that records nothing**:

| Case | What Telegram sends | Response |
|---|---|---|
| Anonymous group admin | `from.id` = `GroupAnonymousBot` (1087968824) | Refuse; tell them to turn off anonymous posting |
| Channel-origin callback | `sender_chat`, no usable `from` | Refuse; mark it in the dashboard |
| Telegram account not bound to a user | A valid id matching no account | Refuse, **quoting the numeric id** so an admin can bind it |

There is no placeholder actor anywhere. An anonymous state change looks like
accountability and provides none.

**Why the receiver is not built.** Receiving a press needs one of two transports,
and both are decisions about infrastructure this project does not control:

| Option | What it requires | Consequence |
|---|---|---|
| **Webhook** | A public HTTPS URL with a valid certificate, reachable from Telegram's servers. Telegram will not post to a private address or to plain HTTP. Plus `setWebhook`, and a route accepting untrusted POSTs from the internet | The dashboard currently binds `0.0.0.0:8000` on a private network with no TLS and no public name. This means a reverse proxy, a certificate, a DNS name, and a new externally-reachable attack surface on the box holding the lead list |
| **Long polling** | A process calling `getUpdates` continuously and owning the update cursor | Only one consumer may hold the cursor. The dashboard's background thread could, but then a CLI run competes for it and the two silently eat each other's updates. It also means the dashboard must be running for a button to work |

**The decision is the client's team's**, because it is about where this runs and
what they are willing to expose. Until they make it, marking contacted happens in
the dashboard, where the actor is the session user and identity is not in
question — which is the cleaner attribution trail regardless.

`tests/test_telegram_identity.py::test_no_button_is_sent_and_no_receiver_exists`
fails if a button or a receiver appears, so this cannot be half-built by accident.

**To build it later:** pick a transport, add the receiver, call
`telegram_identity.resolve_actor()`, and on `ok` call
`store.record_contact_transition(..., source=SOURCE_TELEGRAM)`. On a refusal,
answer the callback with `result.message` and write nothing. The `SOURCE_TELEGRAM`
constant already exists so a press stays distinguishable from a dashboard action
in the audit trail.

### 11.5 There is no send path, and drafts are validated after generation

The system drafts outreach messages. It never sends them. There is no Facebook
Messenger integration, no email sender, no SMS.

**Why.** A draft is reviewed by a human before a seller sees it. The one time a
message was composed by a machine and acted on directly, it quoted a fabricated
appraisal. The gap between "drafted" and "sent" is where a person checks the
claim, and it is deliberate.

**The prompt is not the control.** `drafting.py` asks the model, in its system
prompt, not to make claims it cannot support. It then **validates every generated
draft anyway** (`validate_draft`), because a model that follows instructions 99%
of the time still writes a fabricated appraisal one message in a hundred — and
these messages go to real farmers under the client's name.

A draft is rejected if it contains:

| Rejected | Because |
|---|---|
| Buying language — cash offers, "we'd pay", "would you consider X", anything naming what the seller receives | The client runs an auction and **does not buy equipment**. A cash-offer draft reached the QA CRM once; `tests/test_drafting.py` pins that exact message as rejected |
| Valuation language — "worth $X", "market value", "appraised", "below market", "great deal" | No valuation exists in this system. The model that produced one was a 16-row hand-typed table quoted under a third party's trademark, and it was deleted |
| A price-change claim the listing does not support | The original bug. A recency word ("recently", "just") additionally requires the *most recent* change to have been a reduction — a listing that fell then rose has dropped historically but has not recently dropped |
| **Any number that is not a fact on the listing** | Generic anti-fabrication. Every digit run in the draft must trace to the price, year, hours, days-listed, or the seller's own title. This catches invented hours, invented horsepower and invented years without maintaining a list of spec words |

A rejected draft is regenerated **once**, with the violation fed back verbatim,
then falls through to the template. Two hard-rule violations with the reason
supplied is not a model that will comply on the third attempt, and each attempt
is billed.

**Missing fields are omitted, not filled.** `collect_facts()` returns only what is
present. The prompt additionally states, explicitly, which fields are unknown —
silence about a missing field is how a model fills it in. The score and the score
reasons are **never** sent to the model: the score is an internal ranking, and the
reason strings are the internal prose that was once mistaken for fact about a
listing.

**Degradation is visible.** No drafting failure fails a scan. A missing key,
missing SDK, API error, timeout, or two failed validations all resolve to a
generic template that carries `[template — not generated; review before sending]`
in its own text and is stamped `draft_source="template"` on the record. A
fallback can never be mistaken for a tailored draft — by a reader of the CRM, or
by a reader of the data six months from now.

### 11.6 `absent_count` never deactivates a listing

A listing is deactivated only on an authoritative signal: provider `is_sold=True`,
or time-based aging.

**Why.** The fetch is a capped discovery slice, not an enumeration of a stable
result set, so "missing from this scan" is dominated by sampling rather than
delisting. At the observed re-match rate, a three-consecutive-miss rule would
have falsely marked **~79% of live listings as sold**. `absent_count` is kept
purely as a staleness signal for the dashboard.

### 11.7 `ENABLE_STALE_AGING` is off

Time-based aging is implemented and tested, and switched **off**. Under the old
targeting, listings were never re-seen, so the staleness clock would have
deactivated live inventory. The targeting defect is fixed, but this stays off
until real in-market scans confirm listings are re-seen across runs — turning it
on unverified would repeat the original mistake in the other direction.

**To enable:** run several correctly targeted scans, confirm listings recur
across runs, then set `ENABLE_STALE_AGING = True` in `config.py`.

### 11.8 The keyword list is not re-applied to results

`pipeline.matches_keywords()` accepts `keywords` and deliberately ignores it.
Section 5.6 has the measurement. The parameter is kept in the signature so the
call site reads honestly about what is configured.

### 11.9 Category enforcement is off by default

Every listing is **tagged**; filtering on the tag is opt-in
(`require_known_category`, default false).

**Why.** The mapping is a heuristic over seller-written free text, and deciding
what "counts" is a business call, not an engineering one. A tractor dealer may
well want skid steers. The operator should see a Bobcat and say "exclude that"
rather than never see it and never learn the system dropped it.

### 11.10 Snapshot ids are written down before polling

Section 5.10. The ledger write happens between trigger and first poll, closing
the window in which money is spent but nothing local knows the snapshot exists.
A ledger write failure prints loudly and carries the id in the log rather than
failing the scan — losing a paid-for id is worse than a noisy log.

---

## 12. Known limitations and what is not built

### 12.0 The score threshold is provisional. Re-set it.

**`SCORE_THRESHOLD = 58` is not a calibrated number.** If you read one thing in
this section, read this one — it is the number most likely to harden into
folklore, and it should not.

It moved from 65 on 2026-07-31 together with the reweight to 60/30/10 (section
6.3). The two are one change: holding 65 while reweighting would have cut the
qualifying population from 12 listings to 1, because the weights and the
threshold were calibrated together. 58 is the value that preserves exactly
today's population under the new weights.

**Why that calibration cannot be trusted.** It was computed against the 431
archived listings, and those were collected under the broken geo-targeting
(section 5.1). Every one is a sub-$25,000 machine, and **not one comes close to
the buyer's premium cap** — value fractions across the whole set run 0.03 to
0.47 of the cap. The value component is now 60% of the base, and every
observation the threshold was derived from sits in the bottom half of its range.

That is not the market this system will scan. A single live Grand Island run
surfaced **$215,000 and $185,000** machines. Both saturate the premium cap and
score the full 60 on value. On real inventory the score distribution shifts
upward and **58 will be too low** — it will qualify listings that should not
clear the bar.

**What to do.** After the first clean in-market yield run (`python
verification.py yield`), look at the score distribution of real qualifying
listings and re-set the threshold deliberately. Record the `run_id` you
calibrated against in the comment above `config.SCORE_THRESHOLD`, replacing the
provisional warning.

`tests/test_score_threshold.py` fails if that warning is deleted without being
replaced by a real calibration. That is intentional: a threshold nobody
remembers choosing is a threshold nobody re-examines.

### 12.1 Not built

| Missing | Detail |
|---|---|
| **Any send path** | Deliberate — section 11.5 |
| **Dashboard authentication** | None. Binds `0.0.0.0:8000`. Put auth in front of it before exposing it anywhere |
| **A real database** | Everything is JSON files under a file lock. Fine at hundreds of records; replace before tens of thousands |
| **An external scheduler** | The background thread lives in the dashboard process. If the process stops, scanning stops |
| **Multi-process safety beyond one lock** | One lock guards the whole store. Concurrent CLI and dashboard scans serialise; they do not scale |
| **A custom `x_listing_id` field in Odoo** | The marketplace id rides in `referred`, an unused char field, pending Settings access |
| **Retry/backoff on Odoo** | A failed push is retried on the *next scan*, not within one |

**Built since the first draft of this document:** real outreach generation
(`drafting.py`, section 11.5) replaced the `MockOpenAI` stub that made no model
call at all. **It has not yet been exercised against a live OpenAI key** — every
test drives it with a scripted model, which proves the validator and the
degradation path but not the quality of real output. Run `python -m drafting`
once a key is configured; it prints the facts, the permitted numbers and the
generated draft for three fixtures (complete listing, no price history, no
year), and exits non-zero if any fell back to the template.

### 12.2 Known-weak

- **Equipment category is a heuristic over free text.** It is not authoritative
  about what a machine is. `unknown` is common and is treated as mid-range.
- **Engagement scoring is description length.** An honest proxy, not a
  measurement of seller intent.
- **Price parsing returns `0.0` for anything unparseable**, which the scorer
  correctly treats as "no asking price" — but it cannot distinguish a genuinely
  free listing from a parse failure.
- **Location parsing has no geocoding.** It reads the state suffix. It works
  because the provider returns well-formed values today; a format change breaks
  it, visibly, via `unparseable_location`.
- **`limit_per_input` is approximate** (section 5.8), so cost estimates are
  bounds rather than forecasts.

### 12.3 Open verification work, in priority order

All three provider experiments are **written and tested offline** in
`verification.py`. None has been run: they need a live, funded Bright Data
account. Every one accepts `--dry-run`, which prints the plan and the cost
estimate and spends nothing. **Do that first.**

| # | Run | Command | Settles |
|---|---|---|---|
| 1 | **The Hastings A/B** | `python verification.py ab` | Section 5.2, the top Unverified claim in the system. Two requests, one variable. Every multi-state configuration depends on it, so it runs first |
| 2 | **Full yield measurement** | `python verification.py yield` | Out-of-market share and cost per usable lead. Resumable: pass `--run-id` after a crash and cells already in the snapshot ledger are re-fetched, not re-bought |
| 3 | **Repeat at T+7** | `python verification.py repeat` | New qualifying listings per week. **Refuses to run** less than 5 days after the baseline — a rate from closer runs is the provider's own variance, not a signal |

The A/B reports `conclusive: false` when the two arms differ by less than 15
points, because a smaller difference is inside the run-to-run variation this
provider already shows. It will also report the fix making things *worse*, if
that is what happens; the experiment exists to settle the question, not to
confirm the answer we expect.

Not code, but still open:

4. **Confirm the per-record rate** against the actual Bright Data plan, then set
   `cost_rate_confirmed`. Every cost figure the system displays is labelled
   unverified until this is done.
5. **Confirm the Leads/opportunity setting** on the production Odoo instance
   (section 3.5) before trusting any change to record `type`.
6. **Establish whether errored records are billed** — invoice against ledger.
7. **Re-seen rate across runs**, which gates `ENABLE_STALE_AGING` (section 11.7).
8. **Exercise the drafter against a live OpenAI key** (section 12.1).

### 12.4 Current data state

`data/listings.json` holds **431 listings, all archived**: `active: false`,
`superseded: "pre-geo-fix targeting"`, and both suppression stamps set. They were
collected under the broken targeting and are worthless as leads, but they are
kept as evidence and as the provenance trail for Odoo record **33902**, which is
left untouched.

Any first real scan starts from an effectively empty active set.
