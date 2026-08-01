# Setup

**This file has been superseded by [`docs/HANDOVER.md`](docs/HANDOVER.md).**

Its previous contents described a configuration model that no longer exists
(search targeting as module constants in `config.py`), quoted a per-record rate
that was never confirmed against an account, and named record ids belonging to
one specific Odoo database. Keeping a stale setup guide next to a current one is
how the stale one gets followed.

Go to `docs/HANDOVER.md`:

| You want | Section |
|---|---|
| Install and first run | 3 — Setup from zero |
| Every credential, where to get it, what breaks without it | 3.3, and `.env.example` |
| Odoo specifics: service user, permissions, stage id, `type='opportunity'` | 3.5 |
| Every search config field and its boundaries | 4 |
| How the provider actually behaves, with evidence | 5 |
| Failure modes and fixes | 9 |

Quick check that this machine is configured, with no network calls and no spend:

```bash
python main.py --check
```
