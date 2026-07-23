"""
Shared path resolution — safe for both normal `python main.py` runs and
a PyInstaller-bundled .exe.

Why this exists: `os.path.dirname(os.path.abspath(__file__))` (used
throughout the project) breaks under PyInstaller's --onefile mode. A
onefile .exe unpacks itself into a temporary folder (sys._MEIPASS) on
every launch and deletes it on exit — so anything written there
(data/listings.json, alerts, etc.) is silently lost the moment the app
closes. `sys.executable` is the fix: when frozen, it points at the
actual .exe on disk, which is stable across runs.
"""
import os
import sys


def get_base_dir() -> str:
    """Return the folder the app should treat as 'home' for data/.env —
    the folder containing the .exe when frozen, or this file's folder
    otherwise."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


BASE_DIR = get_base_dir()
DATA_DIR = os.path.join(BASE_DIR, "data")
ENV_FILE = os.path.join(BASE_DIR, ".env")
