# Manual Click-Test Checklist

**Why this exists.** `tests/test_frontend.py` parses every script, validates every
page's structure, and hits every route over real HTTP. It cannot see layout, it
cannot click, and it does not execute the JavaScript. **A button wired to the
wrong handler, a control hidden by CSS, or a logic error inside a function all
pass the automated checks.** This is the list of things only a human can confirm.

**Bias toward the ugly paths.** The happy path gets exercised by accident. The
failure paths are where a tool embarrasses you in front of a client, and they are
the majority of this document.

---

## 0. Setup

```bash
python main.py --check                       # expect: ODOO_STAGE_ID missing
python main.py --add-user you --admin        # password prompted, min 12 chars
python main.py --dashboard
```

Open `http://localhost:8000`. Have the browser console open (F12) for the whole
session — **a red console error is a failure even if the page looks right.**

---

## 1. Authentication

| # | Action | Expected | ✓ |
|---|---|---|---|
| 1.1 | Visit `/` while signed out | Redirects to `/login?next=%2F` | ☐ |
| 1.2 | Visit `/settings`, `/setup`, `/users` signed out | Each redirects to `/login` with the right `next` | ☐ |
| 1.3 | Visit `/docs` signed out | Redirects to login — the API docs are not public | ☐ |
| 1.4 | Sign in with a **wrong password** | Returns to login, "Incorrect username or password." Password field is **empty** | ☐ |
| 1.5 | Sign in with a **nonexistent username** | **Identical** message and timing to 1.4 — no hint the user does not exist | ☐ |
| 1.6 | Sign in correctly | Lands on `/`, not on `/login` | ☐ |
| 1.7 | Sign in from `/login?next=/settings` | Lands on **`/settings`**, not `/` | ☐ |
| 1.8 | Submit login with both fields empty | Browser blocks it (`required`); no request sent | ☐ |
| 1.9 | Click Sign out | Returns to `/login`; pressing Back does **not** restore the dashboard | ☐ |
| 1.10 | After sign-out, visit `/api/me` directly | 401 JSON, not an HTML login page | ☐ |
| 1.11 | Sign in, then delete the `tt_session` cookie in devtools, then reload | Redirects to login | ☐ |

### Ugly: session revocation

| # | Action | Expected | ✓ |
|---|---|---|---|
| 1.12 | Sign in as user B in a second browser. As admin, deactivate B. Reload B's tab | B is bounced to login **immediately**, not at cookie expiry | ☐ |
| 1.13 | B tries to sign in again | Refused, same generic message | ☐ |
| 1.14 | Reactivate B; B signs in | Works again | ☐ |

---

## 2. User management (`/users`)

| # | Action | Expected | ✓ |
|---|---|---|---|
| 2.1 | Open `/users` as an **admin** | Table lists every account | ☐ |
| 2.2 | Open `/users` as a **non-admin** | 403, not a blank page or a traceback | ☐ |
| 2.3 | Add a user with a **7-character password** | Rejected: "at least 12 characters". No user created | ☐ |
| 2.4 | Add a user with an **existing username** | Rejected: "already exists" | ☐ |
| 2.5 | Add a user named `Bad Name!` | Rejected with the character rule stated | ☐ |
| 2.6 | Add a valid user | Appears in the table; password box clears | ☐ |
| 2.7 | Sign in as that new user | Works | ☐ |
| 2.8 | **Deactivate the only admin** (yourself) | Refused: "last active admin" | ☐ |
| 2.9 | **Demote the only admin** | Refused with the same reasoning | ☐ |
| 2.10 | Promote a second admin, then deactivate the first | Allowed | ☐ |
| 2.11 | Deactivate a user, then look at the table | Shown as **Deactivated**, still listed — never deleted | ☐ |
| 2.12 | Set a Telegram id of `123456789` on one user | Saves; banner confirms | ☐ |
| 2.13 | Set the **same** Telegram id on a second user | Refused: "already bound to …" | ☐ |
| 2.14 | Set a Telegram id of `@dana` | Refused, and the message says how to find the numeric id | ☐ |
| 2.15 | Clear a Telegram id (empty the box, tab out) | Saves as unlinked | ☐ |
| 2.16 | Anywhere on this page | **No password, hash, salt or session token is visible in the HTML source** (View Source, Ctrl-F) | ☐ |

---

## 3. Setup page (`/setup`)

| # | Action | Expected | ✓ |
|---|---|---|---|
| 3.1 | Open `/setup` | Every credential listed as Configured or Missing | ☐ |
| 3.2 | View source, search for any real key value | **Nothing found.** Not even a partial or masked value | ☐ |
| 3.3 | With `ODOO_STAGE_ID` blank | Red banner: not ready, key named, "scanning is disabled" | ☐ |
| 3.4 | Click **Read stages from Odoo** with Odoo unreachable | Amber banner with the error. **Not a spinner forever, not a 500** | ☐ |
| 3.5 | Click it with Odoo reachable | Table of stages with ids; the configured one is marked | ☐ |
| 3.6 | Fill every required key, restart, reload | Green banner: "Ready to run" | ☐ |
| 3.7 | Read the "Whose accounts these are" panel | States plainly that the client pays all API costs | ☐ |
| 3.8 | Leave the page open 30+ seconds | Auto-refreshes without flicker or duplicated content | ☐ |

---

## 4. Search settings (`/settings`)

Where the client's staff will actually cause problems.

| # | Action | Expected | ✓ |
|---|---|---|---|
| 4.1 | Open with no config saved | Loads with empty/default fields, no error spew | ☐ |
| 4.2 | Save with **no cities** | Rejected: "must be a non-empty list" | ☐ |
| 4.3 | Enter city **`Nebraska`**, state NE, save | **Rejected**, and the message explains 0 of 431. *This is the original defect — confirm the guard by hand.* | ☐ |
| 4.4 | Enter city `NE` (the code) | Rejected the same way | ☐ |
| 4.5 | Enter city `Grand Island, NE` (comma) | Rejected: the state belongs in its own field | ☐ |
| 4.6 | Enter a city with **no state** | Rejected, message cites the Hastings 236/300 result | ☐ |
| 4.7 | Enter state `XX` | Rejected: not a US state code | ☐ |
| 4.8 | Set **price_min 90000, price_max 5000** | Rejected: inverted range, field named | ☐ |
| 4.9 | Set **year_min 1800** | Rejected: out of range | ☐ |
| 4.10 | Set `limit_per_input` to **0**, then **5000** | Both rejected with the bound stated | ☐ |
| 4.11 | Empty the keywords box, save | Rejected: at least one keyword | ☐ |
| 4.12 | Turn category filtering **on** with **no categories ticked** | Rejected: it would discard everything | ☐ |
| 4.13 | Save a valid config | Green banner; reload shows it persisted | ☐ |
| 4.14 | Watch the cost estimate while adding a second keyword | Doubles. Labelled **UNVERIFIED rate** | ☐ |
| 4.15 | Add a seed city in a state **not** in allowed_states | Saves, but warns that those records cannot survive the filter | ☐ |
| 4.16 | Set frequency to hourly | Estimate shows 24 runs/day | ☐ |

---

## 5. Dashboard (`/`)

| # | Action | Expected | ✓ |
|---|---|---|---|
| 5.1 | Open with an empty store | Renders an empty state, **not** a broken table or a JS error | ☐ |
| 5.2 | Click **Refresh / Run now** with no search config | Clear message naming the problem. Not a spinner forever | ☐ |
| 5.3 | Click Run now with a missing credential | Names the exact key and points to `/setup` | ☐ |
| 5.4 | Click Run now with Bright Data unreachable | Fails visibly; status shows an error, not "running" forever | ☐ |
| 5.5 | Click **Pause**, then Run now | Refused: search is paused | ☐ |
| 5.6 | Click **Resume** | Status returns to idle | ☐ |
| 5.7 | Click a listing row | Detail drawer opens with title, price, reasons, history, draft | ☐ |
| 5.8 | In the drawer, click **Copy draft** | Clipboard holds the draft text | ☐ |
| 5.9 | Click **Copy URL** | Clipboard holds the marketplace URL | ☐ |
| 5.10 | Open a listing whose draft fell back to the template | Shows `[template — not generated]` — a fallback is never mistakable for a tailored draft | ☐ |
| 5.11 | Open a listing with **no price** | Shows "unknown", not `$0` | ☐ |
| 5.12 | Open a listing with a **flagged junk price** | Shows the flag and the reason; the listing is still there | ☐ |
| 5.13 | Click a listing image | Lightbox opens; **Esc** closes it | ☐ |
| 5.14 | Press Esc with no lightbox open | Nothing breaks; no console error | ☐ |
| 5.15 | Navigate Dashboard → Settings → Setup → Users → Dashboard | Every link works; no 404 | ☐ |
| 5.16 | Resize to a narrow window | Header and cards wrap; no horizontal scroll or overlap | ☐ |
| 5.17 | Leave the page open through a scheduled refresh | Status badge updates; no duplicated rows | ☐ |

---

## 6. Contact attribution — the feature that matters

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6.1 | Mark a lead **Contacted** | Records your name and the time | ☐ |
| 6.2 | Reload | It is **gone from the working list** | ☐ |
| 6.3 | Sign in as a **different user** | It is gone for them too | ☐ |
| 6.4 | As that second user, try to mark it Contacted again | Refused, **naming who got there first and when** | ☐ |
| 6.5 | Move it Contacted → Responded → Dead | Each step allowed, each stamped with the actor | ☐ |
| 6.6 | Try to move a Dead lead back to Contacted | Refused: Dead is final | ☐ |
| 6.7 | View the lead's history | **Every** transition listed, oldest first — not just the latest | ☐ |
| 6.8 | Check who is shown as first contact after step 6.5 | The person from 6.1, **not** whoever made the last change | ☐ |
| 6.9 | Deactivate the user from 6.1, then reopen the history | Their **name still appears** — the trail did not decay | ☐ |
| 6.10 | Run a scan that re-finds a contacted listing at a new price | **No Telegram alert, no CRM push**, still absent from the working list | ☐ |

---

## 6b. Account requests (`/request-account`, `/setup-password`)

The only unauthenticated pages in the system. Test them **signed out** — open a
private window.

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6b.1 | Signed out, click **Request an account** from `/login` | Form loads. No session is created | ☐ |
| 6b.2 | Submit with a blank name | Refused, name named | ☐ |
| 6b.3 | Submit `not-an-email` | Refused | ☐ |
| 6b.4 | Submit with a blank reason | Refused: an admin has to decide and will not guess | ☐ |
| 6b.5 | Submit a valid request | Green confirmation. **Explicitly says you cannot sign in yet** | ☐ |
| 6b.6 | Try to visit `/` immediately after | Redirected to login — a pending request grants nothing | ☐ |
| 6b.7 | **Submit the same email again** | Refused: already waiting for review | ☐ |
| 6b.8 | Submit with an email that **already has an account** | Refused. Confirm the wording does not confirm the account exists to a stranger | ☐ |
| 6b.9 | Submit 4+ times quickly from one browser | Rate limited (429) with a message telling you what to do instead | ☐ |

### Approval, as an admin

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6b.10 | Open `/users` | The request appears in **Account requests**, above Accounts | ☐ |
| 6b.11 | Approve as **rep** | Amber panel with the setup link. **Read it — it says shown once** | ☐ |
| 6b.12 | Reload the page | The link is **gone**. It cannot be re-read | ☐ |
| 6b.13 | **Approve the same request again** | Refused, naming who approved it and when | ☐ |
| 6b.14 | Click **Reissue link** | A new link appears. **The old one must now fail** — test it | ☐ |
| 6b.15 | Deny a different request, with a reason | Recorded, shown as denied with your name | ☐ |
| 6b.16 | Submit again from that denied email | Refused — cooldown | ☐ |

### Redeeming, signed out

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6b.17 | Open the setup link in a private window | Shows the name and the role the admin assigned | ☐ |
| 6b.18 | Open `/setup-password` with **no token** | Refused with an explanation, not a blank form | ☐ |
| 6b.19 | Open it with a **made-up token** | "not valid" | ☐ |
| 6b.20 | Enter mismatched passwords | Refused — **and the link still works afterwards** (a typo must not burn it) | ☐ |
| 6b.21 | Enter an 8-character password | Refused, minimum stated | ☐ |
| 6b.22 | Set a valid username and password | Account created, with a link to sign in | ☐ |
| 6b.23 | **Open the same setup link again** | "already been used… tell an admin" — the wording matters, it is the only signal a link leaked | ☐ |
| 6b.24 | Sign in as the new account | Works | ☐ |

---

## 6c. Roles

Sign in as a **rep** (an account approved as rep, or one created on `/users`).

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6c.1 | Look at the dashboard header | **No** Settings, Setup or Users links | ☐ |
| 6c.2 | Type `/settings` into the address bar | **403.** Not a redirect, not a rendered page with greyed-out buttons | ☐ |
| 6c.3 | Type `/users` directly | 403 | ☐ |
| 6c.4 | Type `/setup` directly | 403 | ☐ |
| 6c.5 | View source on the 403 | No settings values in the HTML — it was refused, not rendered and hidden | ☐ |
| 6c.6 | Work a lead: open it, mark it Contacted | **Works.** Everyone can work leads; that is the point of the tool | ☐ |
| 6c.7 | Check the header | Your name **and** the role `REP` are visible | ☐ |
| 6c.8 | Sign in as a **manager** | Same as rep for admin pages: 403 | ☐ |
| 6c.9 | Sign in as an **admin** | All three links present and working; role shows `ADMIN` | ☐ |

### Ugly: demotion mid-session

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6c.10 | As admin A, open `/users` in one browser. In another, sign in as admin B | Both work | ☐ |
| 6c.11 | A demotes B to rep. **B reloads `/users` without signing out** | **403 immediately** — not at session expiry | ☐ |
| 6c.12 | B reloads `/` | Still signed in, still works leads, admin links now gone | ☐ |
| 6c.13 | B's header | Now shows `REP` | ☐ |
| 6c.14 | Try to demote the **last** admin | Refused: last active admin | ☐ |
| 6c.15 | Promote a second admin, then demote the first | Allowed | ☐ |

---

---

## 6d. Operational settings (`/settings` → Operational settings)

Admin only. The values here feed the score, the CRM's `expected_revenue`, and
therefore the referral fee.

### The two thresholds are not the same field

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6d.1 | Find **Analysis threshold** (Filters card) and **Live qualification threshold** (Operational card) | Two distinct fields. The hint explains that only the second gates alerts, drafts and CRM pushes | ☐ |
| 6d.2 | Change the analysis threshold and save | No effect on what a scan does — it is for the yield harness | ☐ |

### Live threshold — the warning and the log ship together

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6d.3 | Look above the live threshold input | **Amber warning is visible without scrolling or clicking.** Says PROVISIONAL, names the 431 archived listings and the $215,000 machines | ☐ |
| 6d.4 | Change it, leave the reason blank, save | **Refused** — reason required, and the message explains why | ☐ |
| 6d.5 | Change it with the reason `x` | Refused — a token reason is not a reason | ☐ |
| 6d.6 | Change it to **101**, then **-5** | Both refused, bound stated, field named | ☐ |
| 6d.7 | Type `abc` into it and save | Refused, not saved as 0 | ☐ |
| 6d.8 | Change to `62` with a real reason | Saved. Source flips from "default" to "set by an admin" | ☐ |
| 6d.9 | Check the **Change history** table | Your name, the time, 58 → 62, and your reason verbatim | ☐ |
| 6d.10 | Reload the page | The new value persists; the history is still there | ☐ |
| 6d.11 | Run a scan | The new threshold is what gates it — no restart needed | ☐ |

### Premium terms

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6d.12 | Set rate to **5** (instead of 0.05) | Refused, and the message names the likely mistake: "5% is 0.05, not 5" | ☐ |
| 6d.13 | Set rate to **-0.05**, then **0** | Both refused: must be greater than 0 | ☐ |
| 6d.14 | Set cap to **-100**, then **0** | Both refused; blank is the way to say uncapped | ☐ |
| 6d.15 | Set cap **blank** and save | Accepted as uncapped. The "Current terms" line updates to say uncapped | ☐ |
| 6d.16 | Set rate `0.06`, cap `9000` | Saved. Current terms line reads 6.0% capped at $9,000 | ☐ |
| 6d.17 | Open a listing over $150,000 in the dashboard | Its estimated premium reflects the **new** cap, not the old one | ☐ |
| 6d.18 | Read the hint under the premium fields | States plainly that saving here **overrides `.env`** and the file is no longer consulted | ☐ |
| 6d.19 | Now edit `BUYERS_PREMIUM_RATE` in `.env`, restart, reload | **Nothing changes** — as documented. Confirm the hint prepared you for this | ☐ |

### Category enforcement

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6d.20 | Turn category filtering **on**, untick every category, save | **Refused**: it would discard every listing | ☐ |
| 6d.21 | Turn it on with one category ticked | Accepted | ☐ |

### Non-admins, by URL

| # | Action | Expected | ✓ |
|---|---|---|---|
| 6d.22 | As a **rep**, open `/settings` | 403 | ☐ |
| 6d.23 | As a **manager**, open `/settings` | 403 — managers control the scan, not the configuration | ☐ |
| 6d.24 | As a rep or manager, `POST /api/admin-config` (devtools console or curl) | 403. **The route refuses; hiding the page is not the control** | ☐ |
| 6d.25 | As a manager, open `/api/runs` | **200** — run stats are manager-and-up | ☐ |
| 6d.26 | As a rep, open `/api/runs` | 403 | ☐ |
| 6d.27 | As a rep, click **Run now** | Not present in the nav; by URL, `POST /data/refresh` returns 403 | ☐ |
| 6d.28 | As a manager, click **Pause**, then **Resume** | Both work | ☐ |
| 6d.29 | As a rep, check the scan status badge | Visible — reading status is not controlling the scan | ☐ |
| 6d.30 | As a rep, open a lead's attribution history | **Visible.** Everyone sees who contacted whom; that is how a seller avoids being messaged twice | ☐ |

---

## 7. Failure paths worth forcing

Do these deliberately. Each is a real state the client will hit.

| # | How to force it | Expected | ✓ |
|---|---|---|---|
| 7.1 | Stop the server mid-scan, restart | No corrupt `listings.json`; dashboard loads | ☐ |
| 7.2 | Blank `ODOO_URL` in `.env`, restart | Startup names it; scanning disabled; `/setup` still reachable | ☐ |
| 7.3 | Point `ODOO_URL` at an unreachable host, run a scan | Lead preserved in `data/odoo_export.json`, not lost. Scan completes | ☐ |
| 7.4 | Set `ODOO_STAGE_ID` to `999999`, restart, scan | Refuses at startup, **lists the real stages** | ☐ |
| 7.5 | Set an invalid `TELEGRAM_BOT_TOKEN`, run a scan | Alert fails, logged; **the CRM push still happens** | ☐ |
| 7.6 | Set `TELEGRAM_BOT_TOKEN` but blank `TELEGRAM_CHAT_ID` | **Startup error** — half-configured is refused up front | ☐ |
| 7.7 | Corrupt `data/search_config.json` (add a stray `{`) | Refuses to scan, names the file. Does not fall back to defaults | ☐ |
| 7.8 | Corrupt `data/sessions.json` | Everyone is logged out; the app still starts | ☐ |
| 7.9 | Corrupt `data/users.json` | **Refuses to start** rather than looking like a fresh install | ☐ |
| 7.10 | Delete `OPENAI_API_KEY`, run a scan that qualifies a lead | Draft falls back, labelled; scan completes; lead still reaches the CRM | ☐ |
| 7.11 | Run the CLI scan and the dashboard at the same time | No interleaved writes; no lost updates in `listings.json` | ☐ |
| 7.12 | Fill the disk (or make `data/` read-only), run a scan | Fails with a clear error, no silent data loss | ☐ |
| 7.13 | Corrupt `data/admin_config.json` | **Refuses** rather than silently reverting the premium rate to a built-in value — a silent revert would change the revenue figure written to the CRM with nothing to show it | ☐ |
| 7.14 | Delete `data/config_audit.json`, change the threshold | Change still saved; a fresh audit file is created. History is not required for the write to succeed | ☐ |
| 7.15 | Corrupt `data/account_requests.json` | Refuses rather than reading as "no pending requests" — pending people must not silently vanish | ☐ |

---

## 8. Before signing off

- [ ] Browser console is **clean** on every page — zero red errors.
- [ ] No page shows a Python traceback under any of the above.
- [ ] No page renders a credential, hash, salt or session token (View Source).
- [ ] Every "Refused" message says **what to do next**, not just what went wrong.
- [ ] `python frontend_audit.py` exits 0.
- [ ] `python -m pytest -q` is green.

**Record anything that fails here, then re-run `python frontend_audit.py` — if the
audit could have caught it and did not, that is a gap in the audit as well as a
bug.**
