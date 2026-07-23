import json
import os
import threading
import time
import webbrowser
from datetime import datetime
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
import uvicorn
from listing_provider import ListingProvider
from store import Store
from ironvalue_client import IronValueClient
from telegram_client import TelegramClient
from pipeline import run_fetch_and_score
from exceptions import ScanAborted
from config import SEARCH_KEYWORD, MAX_LISTINGS, REFRESH_INTERVAL_MINUTES
from paths import BASE_DIR, DATA_DIR

app = FastAPI(title="Tractor Tuesday Dashboard")

# Status vocabulary is unified across both workers:
#   idle     — not running, last cycle fine (or never run)
#   running  — a fetch is in progress
#   paused   — user paused
#   error    — 3+ consecutive failures; surfaced visibly in the UI
FAILURE_THRESHOLD = 3
MAX_BACKOFF_MULTIPLIER = 8  # cap exponential backoff at interval * 8

REFRESH_STATE = {
    "status": "idle",
    "message": "No refresh started.",
    "last_run": None,
    "last_success": None,
    "record_count": 0,
    "next_refresh": None,
    "consecutive_failures": 0,
    "last_error": None,
}
refresh_lock = threading.Lock()
refresh_event = threading.Event()
pause_event = threading.Event()
refresh_thread = None

DATA_FILE = os.path.join(DATA_DIR, "listings.json")

_store = Store(data_dir=DATA_DIR)
_valuer = IronValueClient()
_telegram = TelegramClient()

# Embedded sample data (fallback)
SAMPLE_DATA = [
    {
        "id": "sample1",
        "title": "John Deere 4450 Tractor",
        "price": 18500,
        "location": "Grand Island, NE",
        "description": "1985 John Deere 4450, 4200 hours, runs great.",
        "url": "https://facebook.com/marketplace/item/sample1",
        "first_seen": "2026-07-20T14:30:00",
        "last_seen": "2026-07-22T01:00:00",
        "active": True,
        "score": 82,
        "score_reasons": ["Listed 24% under IronValue", "Price dropped", "Top-tier brand"],
        "valuation": {"value": 32500, "approx": False},
        "price_history": [
            {"old_price": None, "new_price": 18500, "timestamp": "2026-07-20T14:30:00"},
            {"old_price": 18500, "new_price": 17500, "timestamp": "2026-07-21T10:00:00"}
        ],
        "draft_at_alert": "Nice John Deere 4450 — that's a solid deal at $18,500 vs market $32,500. Tractor Tuesday — we handle the listing and calls; you pay only when it sells. Call us."
    },
    {
        "id": "sample2",
        "title": "Case IH 7120 Magnum",
        "price": 32000,
        "location": "Hastings, NE",
        "description": "1990 Case IH 7120, 5600 hours, 4x4.",
        "url": "https://facebook.com/marketplace/item/sample2",
        "first_seen": "2026-07-19T09:15:00",
        "last_seen": "2026-07-22T01:00:00",
        "active": True,
        "score": 65,
        "score_reasons": ["Close to valuation", "No price drops", "Top-tier brand"],
        "valuation": {"value": 34000, "approx": False},
        "price_history": [
            {"old_price": None, "new_price": 32000, "timestamp": "2026-07-19T09:15:00"}
        ],
        "draft_at_alert": "Nice Case IH 7120 in Hastings. Tractor Tuesday — we handle the listing and calls; you pay only when it sells. Call us."
    },
    {
        "id": "sample3",
        "title": "Kubota M7060",
        "price": 41500,
        "location": "Kearney, NE",
        "description": "2020 Kubota M7060, 320 hours, like new.",
        "url": "https://facebook.com/marketplace/item/sample3",
        "first_seen": "2026-07-18T16:45:00",
        "last_seen": "2026-07-22T01:00:00",
        "active": True,
        "score": 91,
        "score_reasons": ["Listed 35% under IronValue", "Price dropped", "Top-tier brand", "Low hours"],
        "valuation": {"value": 64000, "approx": False},
        "price_history": [
            {"old_price": None, "new_price": 45000, "timestamp": "2026-07-18T16:45:00"},
            {"old_price": 45000, "new_price": 41500, "timestamp": "2026-07-20T08:30:00"}
        ],
        "draft_at_alert": "Nice Kubota M7060 — that's a solid deal at $41,500 vs market $64,000. Tractor Tuesday — we handle the listing and calls; you pay only when it sells. Call us."
    }
]

@app.get("/data/listings.json")
def get_listings():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return JSONResponse(content=data)
        except Exception as exc:
            return JSONResponse(content={"error": f"Unable to read cached listings: {exc}"}, status_code=500)

    try:
        provider = ListingProvider()
    except Exception:
        return JSONResponse(content={"error": "Unable to initialize Bright Data client."}, status_code=500)

    if provider.use_mock:
        return JSONResponse(content=SAMPLE_DATA)

    return JSONResponse(content={"error": "No cached actual data yet. Call /data/refresh."}, status_code=404)

def _fetch_and_store(keyword: str, limit: int) -> int:
    """Fetch listings and run them through the SAME pipeline main.py's CLI
    scan uses (filter by price band + category, then store -> valuate ->
    score -> Telegram alert), so the dashboard never drifts out of sync
    with the CLI scan's filtering/alerting logic again."""
    provider = ListingProvider()
    return run_fetch_and_score(
        provider, _store, _valuer, keyword, limit, telegram=_telegram,
        stop_check=lambda: pause_event.is_set() or refresh_event.is_set(),
    )

def _record_success(fetched_count: int) -> None:
    with refresh_lock:
        REFRESH_STATE.update({
            "status": "idle",
            "message": "Refresh complete.",
            "last_success": datetime.utcnow().isoformat(),
            "record_count": fetched_count,
            "next_refresh": None,
            "consecutive_failures": 0,
            "last_error": None,
        })


def _record_failure(exc: Exception) -> int:
    """Increment the consecutive-failure counter and surface a visible
    error state once it crosses FAILURE_THRESHOLD. Returns the new count."""
    with refresh_lock:
        count = REFRESH_STATE.get("consecutive_failures", 0) + 1
        REFRESH_STATE["consecutive_failures"] = count
        REFRESH_STATE["last_error"] = str(exc)[:200]
        if count >= FAILURE_THRESHOLD:
            REFRESH_STATE["status"] = "error"
            REFRESH_STATE["message"] = (
                f"Refresh failing — {count} consecutive failures. "
                f"Last error: {str(exc)[:120]}"
            )
        else:
            REFRESH_STATE["status"] = "idle"
            REFRESH_STATE["message"] = f"Fetch failed ({count}/{FAILURE_THRESHOLD}): {str(exc)[:100]}"
        return count


def _periodic_refresh_worker():
    refresh_interval = REFRESH_INTERVAL_MINUTES * 60
    while not refresh_event.is_set():
        if pause_event.is_set():
            with refresh_lock:
                REFRESH_STATE["status"] = "paused"
                REFRESH_STATE["message"] = "Search paused."
            refresh_event.wait(5)
            continue

        print("[Scheduler] Running periodic Bright Data refresh...")
        with refresh_lock:
            REFRESH_STATE["status"] = "running"
            REFRESH_STATE["message"] = "Fetching fresh Bright Data snapshot..."
            REFRESH_STATE["last_run"] = datetime.utcnow().isoformat()

        try:
            fetched_count = _fetch_and_store(SEARCH_KEYWORD, MAX_LISTINGS)
        except ScanAborted:
            # Clean pause during polling — not a failure, don't count it.
            print("[Scheduler] Refresh paused mid-fetch.")
            with refresh_lock:
                REFRESH_STATE["status"] = "paused"
                REFRESH_STATE["message"] = "Search paused."
            continue
        except Exception as e:
            count = _record_failure(e)
            print(f"[Scheduler] Bright Data fetch failed ({count}): {e}")
            # Exponential backoff, capped, so a persistent outage doesn't
            # hammer the API every interval.
            backoff = refresh_interval * min(MAX_BACKOFF_MULTIPLIER, 2 ** (count - 1))
            _interruptible_wait(backoff)
            continue

        _record_success(fetched_count)
        print(f"[Scheduler] Refresh complete: {fetched_count} records fetched")
        _interruptible_wait(refresh_interval)

def _interruptible_wait(total_seconds: int, step: int = 5):
    """Wait in small steps so a pause or shutdown request takes effect
    within `step` seconds instead of blocking for the full interval."""
    elapsed = 0
    while elapsed < total_seconds:
        if refresh_event.is_set() or pause_event.is_set():
            return
        refresh_event.wait(min(step, total_seconds - elapsed))
        elapsed += step

def _start_background_refresh():
    global refresh_thread
    if refresh_thread is None or not refresh_thread.is_alive():
        refresh_event.clear()
        refresh_thread = threading.Thread(target=_periodic_refresh_worker, daemon=True)
        refresh_thread.start()
        print(f"[Dashboard] Background refresh thread started ({REFRESH_INTERVAL_MINUTES}-minute interval)")

def _refresh_worker(keyword: str, limit: int):
    try:
        fetched_count = _fetch_and_store(keyword, limit)
        _record_success(fetched_count)
    except ScanAborted:
        with refresh_lock:
            REFRESH_STATE["status"] = "paused"
            REFRESH_STATE["message"] = "Search paused."
    except Exception as exc:
        _record_failure(exc)

@app.post("/data/refresh")
def refresh_listings(keyword: str = SEARCH_KEYWORD, limit: int = MAX_LISTINGS):
    try:
        provider = ListingProvider()
    except Exception:
        return JSONResponse(content={"status": "error", "message": "Unable to initialize Bright Data client."}, status_code=500)

    if provider.use_mock:
        return JSONResponse(content={"status": "mock", "message": "Mock mode enabled."}, status_code=400)

    if pause_event.is_set():
        return JSONResponse(content={"status": "paused", "message": "Search is paused. Resume to refresh."}, status_code=409)

    with refresh_lock:
        if REFRESH_STATE["status"] == "running":
            return JSONResponse(content={"status": "running", "message": "Refresh already in progress."})
        REFRESH_STATE.update({"status": "running", "message": "Refresh started.", "last_run": datetime.utcnow().isoformat()})

    thread = threading.Thread(target=_refresh_worker, args=(keyword, limit), daemon=True)
    thread.start()
    return JSONResponse(content={"status": "started", "message": "Refresh job started."})

@app.post("/control/pause")
def pause_search():
    pause_event.set()
    with refresh_lock:
        REFRESH_STATE["status"] = "paused"
        REFRESH_STATE["message"] = "Search paused."
    return JSONResponse(content={"status": "paused"})

@app.post("/control/resume")
def resume_search():
    pause_event.clear()
    with refresh_lock:
        REFRESH_STATE["status"] = "idle"
        REFRESH_STATE["message"] = "Search resumed."
    return JSONResponse(content={"status": "resumed"})

@app.get("/control/status")
def control_status():
    return JSONResponse(content={"paused": pause_event.is_set()})

@app.get("/data/refresh_status")
def refresh_status():
    with refresh_lock:
        return JSONResponse(content=dict(REFRESH_STATE))

@app.get("/data/live_listings.json")
def get_live_listings(keyword: str = SEARCH_KEYWORD, limit: int = MAX_LISTINGS):
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return JSONResponse(content=data)
        except Exception as exc:
            return JSONResponse(content={"error": f"Unable to read cached listings: {exc}"}, status_code=500)

    try:
        provider = ListingProvider()
    except Exception:
        return JSONResponse(content={"error": "Unable to initialize Bright Data client."}, status_code=500)

    if provider.use_mock:
        return JSONResponse(content=SAMPLE_DATA)

    return JSONResponse(content={"error": "No cached actual data yet. Call /data/refresh."}, status_code=404)

@app.get("/", response_class=HTMLResponse)
async def dashboard():
    html_content = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>Tractor Tuesday · Dashboard</title>
    <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Public+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600;700&display=swap" />
    <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.0/css/all.min.css" />
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            font-family: 'Public Sans', system-ui, sans-serif;
            background: #ede7da;
            color: #1c1a16;
            min-height: 100vh;
            padding: 0 0 48px;
        }
        .tt-plate { font-family: 'Bebas Neue', sans-serif; letter-spacing: 0.04em; }
        .tt-row:hover { background: #f5f1e6 !important; }
        .tt-input, .tt-select {
            font-family: 'Public Sans', sans-serif;
            border: 1px solid #c9c0a6;
            background: #fbf9f1;
            border-radius: 3px;
            padding: 8px 10px;
            font-size: 13px;
            color: #1c1a16;
        }
        .tt-input:focus, .tt-select:focus { outline: none; border-color: #2f5d34; }
        .tt-btn {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 12px;
            font-weight: 600;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            border-radius: 3px;
            cursor: pointer;
        }
        ::-webkit-scrollbar { width: 8px; height: 8px; }
        ::-webkit-scrollbar-thumb { background: #c9c0a6; border-radius: 4px; }
        .container { max-width: 1180px; margin: 0 auto; padding: 0 28px; }

        /* header plate */
        .header-plate {
            background: #211f1b;
            border-bottom: 4px solid #2f5d34;
            padding: 20px 28px;
        }
        .header-inner {
            max-width: 1180px;
            margin: 0 auto;
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 14px;
        }
        .header-brand {
            display: flex;
            align-items: center;
            gap: 14px;
        }
        .header-brand svg {
            width: 38px;
            height: 38px;
        }
        .header-brand .title {
            font-family: 'Bebas Neue', sans-serif;
            font-size: 26px;
            color: #f5f2e8;
            line-height: 1;
        }
        .header-brand .sub {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 11px;
            color: #9c9483;
            margin-top: 3px;
            letter-spacing: 0.03em;
        }
        .live-badge {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            background: #2f5d34;
            color: #eaf2e7;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 11px;
            font-weight: 600;
            padding: 5px 11px;
            border-radius: 3px;
            letter-spacing: 0.04em;
        }
        .live-badge .dot {
            width: 6px;
            height: 6px;
            border-radius: 50%;
            background: #8ce28a;
            display: inline-block;
        }
        .refresh-btn {
            display: inline-flex;
            align-items: center;
            gap: 7px;
            background: #f5f2e8;
            color: #211f1b;
            border: 1px solid #f5f2e8;
            padding: 7px 13px;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 12px;
            font-weight: 600;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            border-radius: 3px;
            cursor: pointer;
        }
        .refresh-btn:active { transform: scale(0.97); }
        .refresh-status {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 11px;
            color: #9c9483;
            margin-left: 8px;
        }

        /* stats grid */
        .stats-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 1px;
            background: #c9c0a6;
            border: 1px solid #c9c0a6;
            margin-top: 22px;
        }
        .stat-item {
            background: #fbf9f1;
            padding: 16px 20px;
            background-image: repeating-linear-gradient(90deg, transparent, transparent 7px, rgba(28,26,22,0.035) 7px, rgba(28,26,22,0.035) 8px);
            background-position: bottom;
            background-size: 100% 6px;
            background-repeat: no-repeat;
        }
        .stat-label {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            color: #8c8672;
            font-weight: 600;
            letter-spacing: 0.06em;
        }
        .stat-value {
            font-family: 'Bebas Neue', sans-serif;
            font-size: 34px;
            margin-top: 2px;
        }

        /* controls */
        .controls {
            display: flex;
            gap: 10px;
            flex-wrap: wrap;
            align-items: center;
            margin: 18px 0;
            background: #fbf9f1;
            border: 1px solid #ddd6c4;
            padding: 12px 14px;
        }
        .search-wrap {
            position: relative;
            flex: 1 1 220px;
        }
        .search-wrap i {
            position: absolute;
            left: 10px;
            top: 50%;
            transform: translateY(-50%);
            color: #8c8672;
        }
        .search-wrap input {
            width: 100%;
            padding-left: 30px;
        }
        .status-toggle {
            display: flex;
            border: 1px solid #c9c0a6;
            border-radius: 3px;
            overflow: hidden;
        }
        .status-toggle button {
            padding: 8px 14px;
            border: none;
            border-right: 1px solid #c9c0a6;
            background: #fbf9f1;
            color: #3a362c;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 12px;
            font-weight: 600;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            cursor: pointer;
        }
        .status-toggle button:last-child { border-right: none; }
        .status-toggle button.active {
            background: #211f1b;
            color: #f5f2e8;
        }

        /* table */
        .table-wrap {
            border: 1px solid #ddd6c4;
            background: #fbf9f1;
        }
        .table-header {
            display: grid;
            grid-template-columns: 100px minmax(0, 2fr) 1fr 1fr 1fr 128px 90px;
            padding: 10px 16px;
            background: #f0ebdc;
            border-bottom: 1px solid #ddd6c4;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            font-weight: 600;
            color: #8c8672;
            letter-spacing: 0.05em;
        }
        .table-row {
            display: grid;
            grid-template-columns: 100px minmax(0, 2fr) 1fr 1fr 1fr 128px 90px;
            padding: 12px 16px;
            border-bottom: 1px solid #eee9db;
            border-left: 4px solid #8c8672;
            cursor: pointer;
            align-items: center;
            transition: background 0.1s;
        }
        .table-row:last-child { border-bottom: none; }
        .table-row .id-col {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 11px;
            color: #8c8672;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            padding-right: 6px;
        }
        .table-row .equip-title {
            font-weight: 600;
            font-size: 13.5px;
        }
        .table-row .equip-detail {
            font-size: 11.5px;
            color: #8c8672;
            margin-top: 1px;
        }
        .table-row .equip-meta {
            display: flex;
            gap: 10px;
            font-size: 11px;
            color: #8c8672;
            margin-top: 3px;
        }
        .table-row .equip-meta i {
            width: 10px;
            margin-right: 2px;
        }
        .table-row .price-col {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 13px;
            font-weight: 600;
        }
        .table-row .value-col {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 13px;
            color: #5a5647;
        }
        .table-row .delta-col {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 13px;
            font-weight: 700;
        }
        .table-row .delta-col.positive { color: #2f5d34; }
        .table-row .delta-col.negative { color: #8c3222; }
        .table-row .status-badge {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            font-weight: 700;
            letter-spacing: 0.04em;
            padding: 3px 9px;
            border-radius: 3px;
        }
        .status-badge.active { background: #e4ede1; color: #2f5d34; }
        .status-badge.inactive { background: #efead9; color: #8c8672; }

        .empty-state {
            padding: 40px 16px;
            text-align: center;
            color: #8c8672;
            font-size: 13px;
        }

        /* drawer */
        .drawer-overlay {
            display: none;
            position: fixed;
            inset: 0;
            background: rgba(20, 18, 14, 0.45);
            z-index: 40;
        }
        .drawer-overlay.open { display: block; }
        .drawer {
            position: fixed;
            top: 0;
            right: -420px;
            width: min(420px, 100vw);
            height: 100%;
            background: #fbf9f1;
            border-left: 1px solid #c9c0a6;
            z-index: 41;
            overflow-y: auto;
            padding: 22px 24px 40px;
            transition: right 0.25s ease;
        }
        .drawer.open { right: 0; }
        .drawer .drawer-close {
            background: none;
            border: none;
            cursor: pointer;
            color: #8c8672;
            font-size: 18px;
        }
        .drawer .drawer-header {
            display: flex;
            justify-content: space-between;
            align-items: flex-start;
        }
        .drawer .wo-id {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            color: #8c8672;
            letter-spacing: 0.05em;
        }
        .drawer .brand-label {
            display: inline-block;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            font-weight: 700;
            letter-spacing: 0.04em;
            margin-bottom: 4px;
        }
        .drawer .title-large {
            font-family: 'Bebas Neue', sans-serif;
            font-size: 26px;
        }
        .drawer .drawer-thumb {
            display: block;
            width: 100%;
            max-height: 220px;
            object-fit: cover;
            border-radius: 4px;
            margin-top: 10px;
            cursor: zoom-in;
            border: 1px solid #ddd6c4;
        }
        .drawer .listing-link {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            margin-top: 10px;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 12px;
            font-weight: 600;
            color: #2f5d34;
            text-decoration: none;
        }
        .drawer .listing-link:hover { text-decoration: underline; }
        .lightbox-overlay {
            display: none;
            position: fixed;
            inset: 0;
            background: rgba(10, 9, 6, 0.85);
            z-index: 60;
            align-items: center;
            justify-content: center;
            cursor: zoom-out;
        }
        .lightbox-overlay.open { display: flex; }
        .lightbox-overlay img {
            max-width: 90vw;
            max-height: 90vh;
            border-radius: 4px;
            box-shadow: 0 10px 40px rgba(0,0,0,0.5);
        }
        .drawer .sub-detail {
            font-size: 12.5px;
            color: #8c8672;
            margin-top: 2px;
        }
        .drawer .section-title {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 10.5px;
            color: #8c8672;
            letter-spacing: 0.05em;
            border-bottom: 1px solid #ddd6c4;
            padding-bottom: 6px;
            margin-bottom: 8px;
        }
        .drawer .inspection-item {
            display: flex;
            gap: 8px;
            font-size: 13px;
            padding: 5px 0;
        }
        .drawer .inspection-item i {
            margin-top: 2px;
            flex-shrink: 0;
            color: #2f5d34;
        }
        .drawer .history-item {
            display: flex;
            justify-content: space-between;
            font-size: 13px;
            padding: 5px 0;
            font-family: 'IBM Plex Mono', monospace;
        }
        .drawer .history-item .note { color: #8c8672; }
        .drawer .draft-box {
            background: #f0ebdc;
            border: 1px solid #ddd6c4;
            border-radius: 3px;
            padding: 12px 14px;
            font-size: 13px;
            line-height: 1.55;
            font-family: 'IBM Plex Mono', monospace;
            white-space: pre-wrap;
        }
        .drawer .copy-btn {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            font-family: 'IBM Plex Mono', monospace;
            font-size: 11.5px;
            font-weight: 600;
            letter-spacing: 0.03em;
            text-transform: uppercase;
            color: #3a362c;
            background: #efead9;
            border: 1px solid #c9c0a6;
            border-radius: 3px;
            padding: 6px 12px;
            cursor: pointer;
            transition: 0.1s;
        }
        .drawer .copy-btn.copied {
            color: #2f5d34;
            background: #e4ede1;
            border-color: #2f5d34;
        }
        .drawer .copy-btn i { font-size: 12px; }

        /* gauge inline */
        .gauge-wrap {
            display: flex;
            align-items: center;
            gap: 8px;
        }
        .gauge-wrap .score-number {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 20px;
            font-weight: 800;
            line-height: 1;
        }
        .gauge-wrap .score-label {
            font-family: 'IBM Plex Mono', monospace;
            font-size: 9.5px;
            font-weight: 700;
            letter-spacing: 0.06em;
            padding: 1px 7px;
            border-radius: 3px;
            text-transform: uppercase;
            white-space: nowrap;
        }

        @media (max-width: 640px) {
            .container { padding: 0 16px; }
            .header-inner { flex-direction: column; align-items: stretch; }
            .table-header, .table-row {
                grid-template-columns: 60px 1fr 1fr 1fr 1fr 90px 70px;
                font-size: 10px;
                padding: 8px 10px;
            }
            .table-row .equip-meta { flex-wrap: wrap; }
            .drawer { width: 100%; padding: 16px; }
            .stats-grid { grid-template-columns: 1fr 1fr; }
        }
    </style>
</head>
<body>

<div class="header-plate">
    <div class="header-inner">
        <div class="header-brand">
            <svg viewBox="0 0 38 38" fill="none">
                <rect x="1" y="1" width="36" height="36" rx="3" stroke="#7FA377" stroke-width="1.5" />
                <circle cx="12" cy="26" r="6.5" stroke="#EFEAD9" stroke-width="2" />
                <circle cx="27" cy="27.5" r="4" stroke="#EFEAD9" stroke-width="2" />
                <path d="M8 20 L11 12 L20 12 L22 17 L27 17" stroke="#EFEAD9" stroke-width="2" fill="none" stroke-linejoin="round" />
                <path d="M20 12 L20 17" stroke="#EFEAD9" stroke-width="2" />
            </svg>
            <div>
                <div class="title">TRACTOR TUESDAY</div>
                <div class="sub">MARKETPLACE DEAL SCANNER — FACEBOOK MARKETPLACE</div>
            </div>
        </div>
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <span class="live-badge">
                <span class="dot"></span> LIVE
            </span>
            <span id="refreshStatus" class="refresh-status">Ready</span>
            <button class="refresh-btn" id="pauseBtn" onclick="togglePause()">
                <i class="fas fa-pause" id="pauseIcon"></i> <span id="pauseLabel">PAUSE</span>
            </button>
            <button class="refresh-btn" onclick="refreshData()">
                <i class="fas fa-sync-alt" id="refreshIcon"></i> REFRESH
            </button>
        </div>
    </div>
</div>

<div class="container">
    <!-- stats -->
    <div class="stats-grid" id="statsGrid"></div>

    <!-- controls -->
    <div class="controls">
        <div class="search-wrap">
            <i class="fas fa-search"></i>
            <input class="tt-input" id="searchInput" placeholder="Search title, brand, or location" oninput="filterTable()" />
        </div>
        <select class="tt-select" id="scoreFilter" onchange="filterTable()">
            <option value="0">Any score</option>
            <option value="50">Score 50+</option>
            <option value="65">Score 65+</option>
            <option value="80">Score 80+</option>
        </select>
        <div class="status-toggle" id="statusToggle">
            <button class="active" data-status="all" onclick="setStatusFilter('all')">All</button>
            <button data-status="active" onclick="setStatusFilter('active')">Active</button>
            <button data-status="inactive" onclick="setStatusFilter('inactive')">Inactive</button>
        </div>
    </div>

    <!-- table -->
    <div class="table-wrap">
        <div class="table-header">
            <div>ID</div>
            <div>EQUIPMENT</div>
            <div>LISTED</div>
            <div>IRONVALUE</div>
            <div>DELTA</div>
            <div>SCORE</div>
            <div>STATUS</div>
        </div>
        <div id="tableBody">
            <div class="empty-state">Loading listings...</div>
        </div>
    </div>

    <div style="font-family:'IBM Plex Mono',monospace;font-size:10.5px;color:#8c8672;text-align:center;margin-top:18px;letter-spacing:0.03em;">
        DATA FROM CACHED LISTINGS — <span id="recordCount">0</span> RECORDS SHOWN
    </div>
</div>

<!-- Drawer -->
<div class="drawer-overlay" id="drawerOverlay" onclick="closeDrawer()"></div>
<div class="drawer" id="drawer">
    <div class="drawer-header">
        <div class="wo-id" id="drawerId">WORK ORDER · —</div>
        <button class="drawer-close" onclick="closeDrawer()"><i class="fas fa-times"></i></button>
    </div>
    <div id="drawerContent"></div>
</div>

<!-- Image lightbox -->
<div class="lightbox-overlay" id="lightboxOverlay" onclick="closeImageLightbox()">
    <img id="lightboxImage" src="" alt="Listing photo (full size)" />
</div>

<script>
// ----- BRAND COLORS -----
// Keys are the canonical brand names the backend parser/valuation emit,
// so the color/label the UI shows always matches the brand actually used
// to value the machine.
const BRANDS = {
    "John Deere": "#367C2B",
    "Case IH": "#A6192E",
    "International Harvester": "#B01E23",
    "Kubota": "#E4720C",
    "New Holland": "#003DA5",
    "Massey Ferguson": "#8A1538",
    "Ford": "#00529B",
    "Fendt": "#1A7A3D",
    "CLAAS": "#2E6E3A",
    "AGCO": "#C8102E",
    "Versatile": "#D9622B",
    "Buhler": "#8A6414",
    "Steyr": "#B5121B",
    "Zetor": "#1D4E89",
    "SAME": "#6A4E9C",
    "Deutz-Fahr": "#2F6F2F"
};

// Read the brand off the stored valuation (which is what scoring used),
// instead of re-guessing from the title with substring matching. Returns
// null when no brand was identified (valuation is null / has no make).
function brandOf(l) {
    return (l && l.valuation && l.valuation.make) ? l.valuation.make : null;
}

// ----- HELPER FUNCTIONS -----
function currency(n) {
    if (n === undefined || n === null) return '—';
    return '$' + Math.round(n).toLocaleString();
}

function scoreBand(score) {
    if (score >= 75) return { label: 'strong', color: '#2F5D34', bg: '#E4EDE1' };
    if (score >= 55) return { label: 'fair', color: '#8A6414', bg: '#F4EAD1' };
    return { label: 'weak', color: '#8C3222', bg: '#F3E1DB' };
}

function daysAgo(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    const now = new Date();
    const diff = Math.floor((now - d) / (1000 * 60 * 60 * 24));
    if (diff === 0) return 'today';
    if (diff === 1) return '1 day';
    return diff + ' days';
}

// ----- GAUGE SVG -----
function renderGauge(score) {
    const band = scoreBand(score);
    const size = 50;
    const r = size/2 - 6;
    const cx = size/2, cy = size/2;
    const startAngle = -210;
    const sweep = 240;
    const angle = startAngle + (score/100)*sweep;
    const toXY = (deg) => {
        const rad = deg * Math.PI / 180;
        return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)];
    };
    const [sx, sy] = toXY(startAngle);
    const [ex, ey] = toXY(startAngle + sweep);
    const [nx, ny] = toXY(angle);
    const largeArc = (score/100 > 0.75) ? 1 : 0;
    return `
        <div class="gauge-wrap">
            <svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" style="flex-shrink:0;">
                <circle cx="${cx}" cy="${cy}" r="${r+4}" fill="${band.bg}" />
                <path d="M ${sx} ${sy} A ${r} ${r} 0 1 1 ${ex} ${ey}" fill="none" stroke="#C9C0A6" stroke-width="5" stroke-linecap="round" />
                <path d="M ${sx} ${sy} A ${r} ${r} 0 ${largeArc} 1 ${nx} ${ny}" fill="none" stroke="${band.color}" stroke-width="5" stroke-linecap="round" />
                <line x1="${cx}" y1="${cy}" x2="${cx + (r-9)*Math.cos(angle*Math.PI/180)}" y2="${cy + (r-9)*Math.sin(angle*Math.PI/180)}" stroke="#1C1A16" stroke-width="2.5" stroke-linecap="round" />
                <circle cx="${cx}" cy="${cy}" r="3.5" fill="#1C1A16" />
            </svg>
            <div style="display:flex;flex-direction:column;align-items:flex-start;gap:2px;">
                <span class="score-number" style="color:${band.color};">${score}</span>
                <span class="score-label" style="color:${band.color};background:${band.bg};">${band.label}</span>
            </div>
        </div>
    `;
}

// ----- STATE -----
let listings = [];
let currentStatus = 'all';
let currentScoreMin = 0;

// ----- RENDER -----
function renderStats() {
    const total = listings.length;
    const active = listings.filter(l => l.active !== false);
    const pipeline = active.reduce((s, l) => s + (l.price || 0) * 0.05, 0);
    const avg = total ? Math.round(listings.reduce((s,l) => s + (l.score || 0), 0) / total) : 0;
    document.getElementById('statsGrid').innerHTML = `
        <div class="stat-item">
            <div class="stat-label"><i class="fas fa-list"></i> TRACKED</div>
            <div class="stat-value" style="color:#1C1A16;">${total}</div>
        </div>
        <div class="stat-item">
            <div class="stat-label"><i class="fas fa-check-circle"></i> ACTIVE</div>
            <div class="stat-value" style="color:#2F5D34;">${active.length}</div>
        </div>
        <div class="stat-item">
            <div class="stat-label"><i class="fas fa-dollar-sign"></i> PIPELINE @ 5%</div>
            <div class="stat-value" style="color:#2F5D34;">${currency(pipeline)}</div>
        </div>
        <div class="stat-item">
            <div class="stat-label"><i class="fas fa-star"></i> AVG SCORE</div>
            <div class="stat-value" style="color:#8A6414;">${avg}</div>
        </div>
    `;
}

function renderTable() {
    const search = document.getElementById('searchInput').value.toLowerCase();
    const scoreMin = parseInt(document.getElementById('scoreFilter').value) || 0;
    const status = currentStatus;

    let filtered = listings.filter(l => {
        const matchSearch = (l.title || '').toLowerCase().includes(search) ||
                            (l.location || '').toLowerCase().includes(search) ||
                            (l.id || '').toLowerCase().includes(search);
        const matchScore = (l.score || 0) >= scoreMin;
        const matchStatus = status === 'all' ? true :
                            (status === 'active' ? l.active !== false : l.active === false);
        return matchSearch && matchScore && matchStatus;
    });

    // Highest score first, so the strongest deals are always at the top.
    filtered.sort((a, b) => (b.score || 0) - (a.score || 0));

    const tbody = document.getElementById('tableBody');
    if (filtered.length === 0) {
        tbody.innerHTML = `<div class="empty-state">No listings match your filters.</div>`;
        document.getElementById('recordCount').textContent = '0';
        return;
    }
    document.getElementById('recordCount').textContent = filtered.length;

    tbody.innerHTML = filtered.map(l => {
        const brand = brandOf(l) || 'Unknown';
        const brandColor = BRANDS[brand] || '#8c8672';
        const price = l.price || 0;
        const valuation = l.valuation?.value || 0;
        const delta = valuation ? Math.round(((valuation - price) / valuation) * 100) : null;
        const deltaClass = (delta !== null && delta > 0) ? 'positive' : 'negative';
        const deltaDisplay = delta !== null ? (delta > 0 ? '-' : '+') + Math.abs(delta) + '%' : '—';
        const activeStatus = l.active !== false ? 'active' : 'inactive';
        const statusLabel = l.active !== false ? 'ACTIVE' : 'INACTIVE';
        const firstSeen = l.first_seen;
        const posted = daysAgo(firstSeen);
        // build detail line from description or just title
        const detail = l.description ? l.description.substring(0, 60) : (l.title || '');
        return `
        <div class="table-row" style="border-left-color:${brandColor};" onclick="openDrawer('${l.id}')">
            <div class="id-col" title="${l.id || ''}">${l.id ? '#' + String(l.id).slice(-6) : '—'}</div>
            <div>
                <div class="equip-title">${l.title || 'Untitled'}</div>
                <div class="equip-detail">${detail}</div>
                <div class="equip-meta">
                    <span><i class="fas fa-map-pin"></i> ${l.location || '—'}</span>
                    <span><i class="fas fa-clock"></i> ${posted}</span>
                </div>
            </div>
            <div class="price-col">${currency(price)}</div>
            <div class="value-col">${currency(valuation)}</div>
            <div class="delta-col ${deltaClass}">${deltaDisplay}</div>
            <div>${renderGauge(l.score || 0)}</div>
            <div><span class="status-badge ${activeStatus}">${statusLabel}</span></div>
        </div>
        `;
    }).join('');
}

function filterTable() {
    renderTable();
}

function setStatusFilter(status) {
    currentStatus = status;
    document.querySelectorAll('#statusToggle button').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.status === status);
    });
    renderTable();
}

// ----- DRAWER -----
function openDrawer(id) {
    const l = listings.find(item => item.id === id);
    if (!l) return;
    const brand = brandOf(l) || 'Unknown';
    const brandColor = BRANDS[brand] || '#8c8672';
    const reasons = (l.score_reasons || []).map(r => `<div class="inspection-item"><i class="fas fa-check"></i> ${r}</div>`).join('') || '<div>No reasons recorded</div>';
    const history = (l.price_history || []).map(h => {
        const old = h.old_price ? currency(h.old_price) : 'Initial';
        const newP = currency(h.new_price);
        const isDrop = h.old_price && h.new_price < h.old_price;
        return `<div class="history-item"><span class="note">${old} → ${isDrop ? newP + ' ⬇' : newP}</span><span style="color:#8c8672;font-size:12px;">${new Date(h.timestamp).toLocaleString()}</span></div>`;
    }).join('') || '<div class="history-item">No price history</div>';
    const draft = l.draft_at_alert || 'No draft available. Run a scan to generate drafts.';

    document.getElementById('drawerId').textContent = 'WORK ORDER · ' + (l.id || '—');
    document.getElementById('drawerContent').innerHTML = `
        <div style="margin-top:6px;">
            <div class="brand-label" style="color:${brandColor};">${brand.toUpperCase()}</div>
            <div class="title-large">${l.title || 'Untitled'}</div>
            ${l.image_url ? `<img src="${l.image_url}" alt="Listing photo" class="drawer-thumb" onclick="openImageLightbox('${l.image_url.replace(/'/g, "\\'")}')" />` : ''}
            <div class="sub-detail">${l.description || ''} · ${l.location || '—'}</div>
            ${l.url ? `<a href="${l.url}" target="_blank" rel="noopener noreferrer" class="listing-link"><i class="fas fa-external-link-alt"></i> Open Marketplace listing</a>` : ''}
        </div>

        <div style="display:flex;gap:16px;align-items:center;margin:18px 0;">
            <div style="flex-shrink:0;">${renderGauge(l.score || 0)}</div>
            <div style="flex:1;">
                <div style="display:flex;justify-content:space-between;font-size:11.5px;color:#8c8672;">
                    <span>LISTED ${currency(l.price)}</span>
                    <span>VALUE ${currency(l.valuation?.value)}</span>
                </div>
                <div style="height:8px;background:#eee9db;border-radius:2px;margin-top:5px;position:relative;">
                    <div style="position:absolute;left:0;top:0;bottom:0;width:${Math.min(100, ((l.price||0)/(l.valuation?.value||1))*100)}%;background:#2f5d34;border-radius:2px;"></div>
                </div>
            </div>
        </div>

        <div style="margin-bottom:18px;">
            <div class="section-title">INSPECTION NOTES</div>
            ${reasons}
        </div>

        <div style="margin-bottom:18px;">
            <div class="section-title">PRICE HISTORY</div>
            ${history}
        </div>

        <div>
            <div class="section-title">OUTREACH DRAFT</div>
            <div class="draft-box" id="draftText">${draft}</div>
            <div style="display:flex;gap:8px;margin-top:10px;">
                <button class="copy-btn" onclick="copyDraft()"><i class="fas fa-copy"></i> COPY DRAFT</button>
                <button class="copy-btn" onclick="copyUrl('${l.url || ''}')"><i class="fas fa-link"></i> COPY URL</button>
            </div>
        </div>
    `;

    document.getElementById('drawer').classList.add('open');
    document.getElementById('drawerOverlay').classList.add('open');
}

function closeDrawer() {
    document.getElementById('drawer').classList.remove('open');
    document.getElementById('drawerOverlay').classList.remove('open');
}

function openImageLightbox(url) {
    if (!url) return;
    document.getElementById('lightboxImage').src = url;
    document.getElementById('lightboxOverlay').classList.add('open');
}

function closeImageLightbox() {
    document.getElementById('lightboxOverlay').classList.remove('open');
    document.getElementById('lightboxImage').src = '';
}

document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeImageLightbox();
});

function copyDraft() {
    const text = document.getElementById('draftText')?.textContent?.trim() || '';
    copyText(text);
}

function copyUrl(url) {
    copyText(url);
}

function copyText(text) {
    if (!text) { alert('Nothing to copy!'); return; }
    navigator.clipboard?.writeText(text).then(() => {
        alert('✅ Copied to clipboard!');
    }).catch(() => {
        const ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
        alert('✅ Copied to clipboard!');
    });
}

// ----- LOAD / REFRESH -----
async function loadData() {
    try {
        const resp = await fetch('/data/listings.json');
        const data = await resp.json();
        if (resp.ok && Array.isArray(data)) {
            listings = data;
            setStatus(`Loaded ${data.length} cached listings.`);
        } else if (data?.status) {
            setStatus(`${data.status}: ${data.message || 'Starting live refresh...'}`);
            if (data.status === 'started' || data.status === 'running') {
                pollRefreshStatus();
            }
        } else {
            throw new Error(data?.error || 'Unexpected response');
        }
    } catch (e) {
        console.warn('Load failed:', e);
        setStatus('Unable to load cached listings. Click Refresh to try again.');
    }
    renderStats();
    renderTable();
}

async function refreshData() {
    const btn = document.getElementById('refreshIcon');
    btn.classList.add('fa-spin');
    setStatus('Starting live refresh...');
    try {
        const resp = await fetch('/data/refresh', { method: 'POST' });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.message || 'Refresh failed');
        if (data.status === 'started' || data.status === 'running') {
            pollRefreshStatus();
        } else {
            setStatus(data.message || 'Refresh started.');
        }
    } catch (e) {
        console.warn('Refresh failed:', e);
        setStatus('Refresh failed: ' + e.message);
    } finally {
        btn.classList.remove('fa-spin');
    }
}

let isPaused = false;

function setPauseButton(paused) {
    isPaused = paused;
    const icon = document.getElementById('pauseIcon');
    const label = document.getElementById('pauseLabel');
    if (paused) {
        icon.classList.remove('fa-pause');
        icon.classList.add('fa-play');
        label.textContent = 'RESUME';
        setStatus('Search paused.');
    } else {
        icon.classList.remove('fa-play');
        icon.classList.add('fa-pause');
        label.textContent = 'PAUSE';
    }
}

async function togglePause() {
    try {
        const resp = await fetch(isPaused ? '/control/resume' : '/control/pause', { method: 'POST' });
        const data = await resp.json();
        setPauseButton(data.status === 'paused');
    } catch (e) {
        console.warn('Pause/resume failed:', e);
    }
}

async function checkPauseState() {
    try {
        const resp = await fetch('/control/status');
        const data = await resp.json();
        setPauseButton(!!data.paused);
    } catch (e) {
        console.warn('Unable to check pause state:', e);
    }
}

async function pollRefreshStatus() {
    try {
        const resp = await fetch('/data/refresh_status');
        const data = await resp.json();
        setStatus(`${data.status}: ${data.message}`, data.status === 'error');
        if (data.status === 'running') {
            setTimeout(pollRefreshStatus, 1500);
        } else if (data.status === 'idle') {
            // terminal success state
            loadData();
        }
        // 'error' and 'paused' are terminal — stop polling, leave the
        // message visible.
    } catch (e) {
        console.warn('Status check failed:', e);
        setStatus('Unable to check refresh status.', true);
    }
}

function setStatus(message, isError) {
    const el = document.getElementById('refreshStatus');
    if (el) {
        el.textContent = message;
        el.style.color = isError ? '#d1493a' : '#9c9483';
        el.style.fontWeight = isError ? '700' : '400';
    }
}

// ----- KEYBOARD SHORTCUTS -----
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeDrawer();
});

// Lightweight background health check so a persistent refresh failure
// (3+ consecutive) surfaces in the badge even when the user isn't actively
// refreshing.
async function updateStatusBadge() {
    try {
        const resp = await fetch('/data/refresh_status');
        const data = await resp.json();
        if (data.status === 'error') {
            setStatus(`error: ${data.message}`, true);
        }
    } catch (e) {
        // ignore transient status-endpoint hiccups
    }
}

// ----- INIT -----
window.onload = () => { loadData(); checkPauseState(); updateStatusBadge(); };
// auto-poll every 15 seconds
setInterval(loadData, 15000);
setInterval(updateStatusBadge, 15000);
</script>
</body>
</html>
    """
    return HTMLResponse(content=html_content)

@app.on_event("startup")
async def startup_event():
    print("[Dashboard] Application startup hook: starting background refresh scheduler...")
    _start_background_refresh()

@app.on_event("shutdown")
async def shutdown_event():
    print("[Dashboard] Application shutdown hook: stopping background refresh scheduler...")
    refresh_event.set()

def start_server():
    print("=" * 50)
    print("  Tractor Tuesday Dashboard")
    print("=" * 50)
    print("Starting at http://localhost:8000")
    print(f"Background Bright Data refresh every {REFRESH_INTERVAL_MINUTES} minutes")
    print("Close this window to stop the app.")
    print()
    # Open the dashboard in the default browser shortly after the server
    # binds, so double-clicking the .exe feels like launching an app
    # instead of a server you have to know to browse to manually.
    threading.Timer(1.5, lambda: webbrowser.open("http://localhost:8000")).start()
    uvicorn.run(app, host="0.0.0.0", port=8000)

if __name__ == "__main__":
    start_server()