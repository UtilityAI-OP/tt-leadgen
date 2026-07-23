# PyInstaller spec for Tractor Tuesday.
#
# Build with:  pyinstaller tractor_tuesday.spec
#
# Run this ON WINDOWS — PyInstaller builds for whatever OS it's run on,
# it cannot cross-compile a .exe from Mac/Linux.

import sys
from PyInstaller.utils.hooks import collect_submodules


def safe_collect(pkg):
    """collect_submodules, but don't fail the whole build if an optional
    package (e.g. email_validator, python-multipart) isn't installed."""
    try:
        return collect_submodules(pkg)
    except Exception:
        return []


# uvicorn (and its dependency tree: anyio, h11, click, websockets, etc.)
# load a lot of their implementation dynamically via import strings
# rather than top-level imports, so PyInstaller's static analysis
# misses them unless listed explicitly here. Missing even one of these
# is the #1 cause of a built .exe that launches, shows a console
# window, and never actually serves anything at localhost — so this
# list is intentionally generous.
hidden_imports = (
    safe_collect("uvicorn")
    + safe_collect("fastapi")
    + safe_collect("starlette")
    + safe_collect("anyio")
    + safe_collect("h11")
    + safe_collect("click")
    + safe_collect("websockets")
    + safe_collect("sniffio")
    + safe_collect("pydantic")
    + safe_collect("pydantic_core")
    + safe_collect("multipart")
    + safe_collect("email_validator")
    + [
        "uvicorn.logging",
        "uvicorn.loops",
        "uvicorn.loops.auto",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
    ]
)

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=[],
    # Bundle the mock-listings fallback data if present; the real
    # data/ folder (listings.json, alerts.json, .env) is intentionally
    # NOT bundled here — see the accompanying build.bat, which copies
    # them next to the finished .exe instead, so the client can edit
    # .env and keep their scraped data without rebuilding.
    datas=[],
    hiddenimports=hidden_imports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="TractorTuesday",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,  # keep a console window so you can see refresh logs / errors
    onefile=True,
)
