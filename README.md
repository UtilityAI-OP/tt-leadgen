# Tractor Tuesday Marketplace Scanner

Finds used farm equipment listed for private sale, scores each listing for
how likely the seller is to consign it to auction, and writes the good ones
into Odoo CRM as opportunities for a salesperson to work.

**Full documentation: [`docs/HANDOVER_SOURCE.md`](docs/HANDOVER_SOURCE.md).**
Read section 5 (provider behaviour) before changing anything about targeting.

## Requirements

- **Python 3.10 or newer** — set by the dependencies, not by our code.
- Accounts you own and pay for: **Bright Data** (required), **Odoo**
  (required), **OpenAI** (optional), **Telegram** (optional).

## Setup

```bash
git clone https://github.com/UtilityAI-OP/tt-leadgen.git
cd tt-leadgen                      # or whatever you named the directory
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then fill it in
```

`.env.example` documents every key: what it is, where to obtain it, and what
stops working without it. Nothing has a working default.

## First run

```bash
python main.py --check             # which credentials are missing. No network, no spend
python main.py --add-user you --admin   # the first account; password prompted, never echoed
python main.py --dashboard         # http://localhost:8000
```

Then sign in, open **Settings**, and save a search configuration. There is no
default configuration and no fallback — until one is saved, every scan path
refuses to run. That is deliberate (section 12).

## Everyday commands

| Command | Does |
|---|---|
| `python main.py --check` | Credential status. No network calls |
| `python main.py --dashboard` | Start the web dashboard |
| `python main.py --scan` | One scan from the command line |
| `python main.py --dry-run` | Re-score the stored listings. No network |
| `python main.py --list-users` | List accounts. No hashes, no tokens |
| `python write_manifest.py` | **What a live scan would write, and where.** Read-only |
| `python verification.py ab --dry-run` | Plan the Hastings A/B without spending |
| `python frontend_audit.py` | Static audit of every page's HTML and JavaScript |
| `python repo_audit.py` | **Run before any delivery.** Does the repository contain the system? |
| `python -m pytest -q` | The test suite. No network access required |

## Configuration

| Where | What |
|---|---|
| `.env` | Credentials and deployment settings. Never committed |
| Settings page | Search targeting, thresholds, commercial terms — anything an admin should own |
| `config.py` / `scoring.py` | The scoring model. Deliberately **not** editable through the UI; see section 12 |

Optional deployment settings: `TT_HOST` (default `0.0.0.0`), `TT_PORT`
(default `8000`), `TT_OPEN_BROWSER`.

## Before the first live scan

1. `python write_manifest.py` — confirms the exact Odoo instance, database and
   user that would be written to, and every field of the record created.
2. `python verification.py ab` — the Hastings A/B. **The top unverified claim
   in the system.** Run it first.

## Before delivering a change

```bash
python repo_audit.py       # exits non-zero on any finding
```

The test suite runs against your **working tree**. Nothing about a green suite
tells you what a `git clone` contains. This asks the other question, in both
directions: is anything on disk missing from the repository (their clone would
lack it), and is anything in the repository missing from disk (their clone would
*resurrect* it). Both have happened here — see `repo_audit.py` for the specifics.

## Licence

Work for hire. All rights assigned to the client — see [`LICENSE`](LICENSE).
