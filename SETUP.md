# Setup

**This file has been superseded by [`docs/HANDOVER_SOURCE.md`](docs/HANDOVER_SOURCE.md).**

Its previous contents described a configuration model that no longer exists
(search targeting as module constants in `config.py`), quoted a per-record rate
that was never confirmed against an account, and named record ids belonging to
one specific Odoo database. Keeping a stale setup guide next to a current one is
how the stale one gets followed.

Go to `docs/HANDOVER_SOURCE.md`:

| You want | Section |
|---|---|
| Install and first run | 4 — Setup from zero |
| Every credential, where to get it, what breaks without it | 4.2, and `.env.example` |
| Odoo specifics: service user, permissions, stage id, `type='opportunity'` | 4.3, 4.4 |
| Every configuration field and its bounds | 7 |
| How the provider actually behaves, with evidence | 5 |
| Failure modes and fixes | 11 |
| What has and has not been proven | 13 |

Quick check that this machine is configured, with no network calls and no spend:

```bash
python main.py --check
```
