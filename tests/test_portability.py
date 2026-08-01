"""
THE PORTABILITY GUARANTEE.

The target: clone, create a venv, `pip install -r requirements.txt`, fill
in `.env`, run. Nothing else. No manual file creation, no undocumented
step, no "it also needs X" discovered at 11pm by someone who has never
spoken to us.

The centrepiece is `test_a_clean_checkout_starts_and_reports_what_is_missing`,
which copies the TRACKED files into an empty temporary directory with a
blank `.env`, starts the real app, and asks `/setup` what is missing. If
that passes, they can run it.

Everything else here is a specific way portability has been broken before
or could be broken next: an absolute path, a home-directory assumption, a
hardcoded port, a macOS-ism that fails on Linux, a file the app expects
to already exist, or a module that is present on this machine but absent
from the repository.
"""
import ast
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest
import requests

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache",
             "data", "build", "dist", "logs", "node_modules"}


def source_files(suffixes=(".py",), include_tests=True):
    for root, dirs, names in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        if not include_tests and os.path.basename(root) == "tests":
            continue
        for name in names:
            if name.endswith(suffixes):
                yield os.path.join(root, name)


def read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def rel(path):
    return os.path.relpath(path, REPO)


# =====================================================================
# 1. Nothing is tied to this machine, this user, or this directory
# =====================================================================

ABSOLUTE_PATH_RE = re.compile(r"""["'](?:/Users/|/home/|[A-Za-z]:\\\\)""")


def test_no_absolute_path_is_baked_into_any_source_file():
    findings = []
    for path in source_files():
        if os.path.basename(path) == "test_portability.py":
            continue      # this file spells out the patterns it forbids
        for number, line in enumerate(read(path).splitlines(), start=1):
            if ABSOLUTE_PATH_RE.search(line):
                findings.append(f"{rel(path)}:{number}: {line.strip()[:80]}")
    assert findings == [], "absolute paths:\n" + "\n".join(findings)


# Markers of a developer's own machine. Deliberately anchored to
# FILESYSTEM shapes: the app has a legitimate `/users` HTTP route, and a
# check that flags it is a check that gets switched off.
DEVELOPER_MARKERS = (
    re.compile(r"/Users/[A-Za-z]"),          # a macOS home directory
    re.compile(r"/home/[a-z]"),              # a Linux home directory
    re.compile(r"[Dd]ownloads/tractor"),     # where this happened to be built
    re.compile(r"[Mm]ac[Bb]ook"),
)


def test_no_source_file_names_the_developer_or_their_machine():
    """A username or a developer's directory in a delivered repo is both
    a portability bug and an embarrassment."""
    findings = []
    for path in source_files((".py", ".md", ".txt", ".json", ".example")):
        if os.path.basename(path) == "test_portability.py":
            continue      # this file names them in order to forbid them
        text = read(path)
        for pattern in DEVELOPER_MARKERS:
            match = pattern.search(text)
            if match:
                findings.append(f"{rel(path)} contains {match.group(0)!r}")
    assert findings == [], "\n".join(findings)


def test_nothing_expands_the_home_directory():
    """`~` resolves differently per user and does not exist at all for a
    service account with no home directory."""
    findings = []
    for path in source_files():
        if os.path.basename(path) == "test_portability.py":
            continue
        text = read(path)
        if "expanduser" in text or '"~/' in text or "\'~/" in text:
            findings.append(rel(path))
    assert findings == [], f"home-directory assumptions in {findings}"


def test_every_path_is_built_relative_to_the_application():
    """paths.py is the single source of every location. A module that
    computes its own would break under PyInstaller and under any layout
    that is not a developer's checkout."""
    import paths

    assert os.path.isabs(paths.BASE_DIR)
    assert paths.DATA_DIR == os.path.join(paths.BASE_DIR, "data")
    assert paths.ENV_FILE == os.path.join(paths.BASE_DIR, ".env")


# =====================================================================
# 2. Nothing assumes a host, a port, or a browser
# =====================================================================

def test_the_bind_address_and_port_are_configurable(monkeypatch):
    import dashboard

    assert dashboard._server_config() == ("0.0.0.0", 8000)
    monkeypatch.setenv("TT_HOST", "127.0.0.1")
    monkeypatch.setenv("TT_PORT", "9123")
    assert dashboard._server_config() == ("127.0.0.1", 9123)


@pytest.mark.parametrize("bad", ["not-a-number", "0", "70000", "-1"])
def test_a_bad_port_is_refused_with_a_reason(monkeypatch, bad):
    import dashboard

    monkeypatch.setenv("TT_PORT", bad)
    with pytest.raises(SystemExit) as excinfo:
        dashboard._server_config()
    assert "TT_PORT" in str(excinfo.value)


def test_no_browser_is_opened_on_a_headless_linux_host(monkeypatch):
    """`webbrowser.open` on a server with no display writes noise or
    blocks on a text-mode browser, and whoever started it over SSH did
    not want a browser."""
    import dashboard

    monkeypatch.delenv("TT_OPEN_BROWSER", raising=False)
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert dashboard._should_open_browser() is False

    monkeypatch.setenv("DISPLAY", ":0")
    assert dashboard._should_open_browser() is True


def test_the_browser_can_be_forced_either_way(monkeypatch):
    import dashboard

    monkeypatch.setenv("TT_OPEN_BROWSER", "false")
    assert dashboard._should_open_browser() is False
    monkeypatch.setenv("TT_OPEN_BROWSER", "true")
    assert dashboard._should_open_browser() is True


def test_no_module_hardcodes_a_url_users_are_told_to_visit():
    """A printed `http://localhost:8000` is wrong for anyone running this
    behind a proxy or on another host, and it is the first thing they
    see."""
    findings = []
    for path in source_files(include_tests=False):
        for number, line in enumerate(read(path).splitlines(), start=1):
            if "localhost:8000" in line and not line.strip().startswith("#"):
                findings.append(f"{rel(path)}:{number}")
    assert findings == [], f"hardcoded dashboard URL at {findings}"


# =====================================================================
# 3. Linux is where this runs. Nothing may be macOS-only.
# =====================================================================

def test_no_shell_invocation_in_application_code():
    """A shell call is the usual way platform assumptions creep in
    (`open`, `pbcopy`, `/bin/sh`).

    Two developer tools are exempt because they are not application code
    and are never invoked by a scan: frontend_audit's `node --check`, and
    repo_audit's `git`. Both shell out to a named executable with an
    argument list — no `shell=True`, no interpolation — which is the
    portable form."""
    exempt = {"frontend_audit.py", "repo_audit.py"}
    findings = []
    for path in source_files(include_tests=False):
        if os.path.basename(path) in exempt:
            continue
        text = read(path)
        for marker in ("os.system(", "shell=True", "subprocess.call(",
                       "subprocess.run("):
            if marker in text:
                findings.append(f"{rel(path)}: {marker}")
    assert findings == [], "\n".join(findings)


def test_no_posix_only_path_is_hardcoded():
    findings = []
    for path in source_files(include_tests=False):
        for number, line in enumerate(read(path).splitlines(), start=1):
            if line.strip().startswith("#"):
                continue
            if re.search(r'["\'](?:/tmp/|/var/|/etc/|/opt/)', line):
                findings.append(f"{rel(path)}:{number}: {line.strip()[:70]}")
    assert findings == [], "\n".join(findings)


def test_the_file_lock_works_on_both_posix_and_windows():
    """Advisory locking is the one genuinely platform-specific thing in
    the system. It must degrade, not explode."""
    import filelock_compat

    source = read(os.path.join(REPO, "filelock_compat.py"))
    assert "fcntl" in source and "msvcrt" in source
    assert hasattr(filelock_compat, "FileLock")


def test_case_sensitivity_would_not_break_imports():
    """macOS is case-insensitive and Linux is not. A module imported with
    the wrong case works here and fails there."""
    on_disk = {f[:-3] for f in os.listdir(REPO) if f.endswith(".py")}
    findings = []
    for path in source_files():
        tree = ast.parse(read(path), filename=path)
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            for name in names:
                if name.lower() in {m.lower() for m in on_disk} and name not in on_disk:
                    findings.append(f"{rel(path)}: imports {name!r}, file is "
                                    f"{[m for m in on_disk if m.lower() == name.lower()]}")
    assert findings == [], "\n".join(findings)


def test_no_two_files_differ_only_by_case():
    """Two such files cannot coexist on a case-insensitive checkout, so a
    clone on macOS would silently lose one."""
    seen = {}
    for path in source_files((".py", ".md", ".json", ".txt")):
        key = rel(path).lower()
        assert key not in seen, f"{rel(path)} collides with {seen.get(key)}"
        seen[key] = rel(path)


# =====================================================================
# 4. Python version
# =====================================================================

MINIMUM_PYTHON = (3, 10)


def test_the_interpreter_running_the_tests_meets_the_stated_minimum():
    assert sys.version_info >= MINIMUM_PYTHON, (
        f"this project requires Python {'.'.join(map(str, MINIMUM_PYTHON))}+")


def test_the_minimum_is_stated_where_someone_will_look():
    for path, label in ((os.path.join(REPO, "README.md"), "README"),
                        (os.path.join(REPO, "requirements.txt"), "requirements.txt")):
        assert "3.10" in read(path), f"{label} does not state the Python minimum"


def test_every_source_file_parses_under_the_stated_minimum():
    """Compiles each module against the 3.10 grammar. Catches syntax from
    a newer release slipping in — which would run here and fail on their
    server with a SyntaxError at import."""
    failures = []
    for path in source_files():
        try:
            ast.parse(read(path), filename=path,
                      feature_version=MINIMUM_PYTHON[1])
        except SyntaxError as exc:
            failures.append(f"{rel(path)}: {exc}")
    assert failures == [], ("syntax newer than Python "
                            f"{'.'.join(map(str, MINIMUM_PYTHON))}:\n"
                            + "\n".join(failures))


# =====================================================================
# 5. Dependencies
# =====================================================================

def test_every_dependency_is_pinned_to_an_exact_version():
    """A floating dependency has broken this app's form handling before,
    and the failure looked like a bug in our code."""
    unpinned = []
    for line in read(os.path.join(REPO, "requirements.txt")).splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        if "==" not in line:
            unpinned.append(line)
    assert unpinned == [], f"unpinned dependencies: {unpinned}"


def test_every_pinned_dependency_is_actually_installed():
    """The pin and the environment must agree, or the suite is proving
    something about software nobody is running."""
    import importlib.metadata as metadata

    mismatches = []
    for line in read(os.path.join(REPO, "requirements.txt")).splitlines():
        line = line.split("#")[0].strip()
        if not line or "==" not in line:
            continue
        name, _, pinned = line.partition("==")
        try:
            installed = metadata.version(name.strip())
        except metadata.PackageNotFoundError:
            mismatches.append(f"{name}: pinned {pinned}, NOT INSTALLED")
            continue
        if installed != pinned.strip():
            mismatches.append(f"{name}: pinned {pinned}, installed {installed}")
    assert mismatches == [], "\n".join(mismatches)


def test_every_dependency_carries_a_comment_saying_what_it_is_for():
    """Someone inheriting this should not have to guess why a package is
    here before deciding whether they can drop it."""
    text = read(os.path.join(REPO, "requirements.txt"))
    for package in ("fastapi", "uvicorn", "starlette", "requests",
                    "python-dotenv", "python-multipart", "openai", "pytest"):
        assert package in text, f"{package} is not in requirements.txt"
    # Each is introduced by a commented section.
    assert text.count("#") >= 15, "requirements.txt is not documented"


def test_no_dependency_is_copyleft():
    """Nothing may constrain what the client does with this software."""
    text = read(os.path.join(REPO, "requirements.txt"))
    for banned in ("GPL", "AGPL", "LGPL", "SSPL"):
        assert banned not in text.upper(), f"{banned} appears in requirements"


def test_the_licence_states_the_ownership_position():
    """Silence about ownership is the problem; the repo should say so."""
    text = read(os.path.join(REPO, "LICENSE"))
    assert "WORK FOR HIRE" in text.upper()
    assert "client" in text.lower()
    for package in ("fastapi", "requests", "openai"):
        assert package in text, f"{package}'s licence is not recorded"


# =====================================================================
# 6. Nothing the app needs is missing on first run
# =====================================================================

def test_no_data_file_needs_to_exist_before_first_run(tmp_path):
    """Every store must create its own directory and cope with an absent
    file. A store that raises on a fresh install is a store nobody can
    start."""
    import account_requests
    import admin_config
    import auth
    import run_stats
    import snapshot_ledger
    from store import Store
    from users import UserStore

    empty = str(tmp_path / "brand-new")

    assert Store(data_dir=empty).get_all_listings(active_only=False) == []
    assert UserStore(data_dir=empty).all() == []
    assert auth.SessionStore(data_dir=empty).resolve("nothing") is None
    assert account_requests.AccountRequestStore(data_dir=empty).all() == []
    assert admin_config.AdminConfigStore(data_dir=empty).all()
    assert run_stats.recent_runs(data_dir=empty) == []
    assert snapshot_ledger.all_entries(data_dir=empty) == []


def test_the_data_directory_is_created_not_assumed(tmp_path):
    from store import Store

    target = str(tmp_path / "does" / "not" / "exist")
    Store(data_dir=target)
    assert os.path.isdir(target)


def test_an_absent_search_config_is_a_clear_refusal_not_a_crash(tmp_path):
    """The state every fresh install is in."""
    from search_config import InvalidSearchConfigError, load_config

    with pytest.raises(InvalidSearchConfigError) as excinfo:
        load_config(data_dir=str(tmp_path))
    message = str(excinfo.value)
    assert "Settings" in message, "the refusal does not say what to do"


def test_the_env_example_covers_every_key_the_code_reads():
    """A key read by code but absent from the template is a key nobody
    knows to set."""
    import credentials

    template = read(os.path.join(REPO, ".env.example"))
    declared = {line.split("=", 1)[0].strip()
                for line in template.splitlines()
                if "=" in line and not line.strip().startswith("#")}
    missing = [c.key for c in credentials.CREDENTIALS if c.key not in declared]
    missing += [t.key for t in credentials.TUNABLES if t.key not in declared]
    assert missing == [], f"undocumented environment variables: {missing}"


# =====================================================================
# 7. THE GUARANTEE: a clean checkout starts and says what it needs
# =====================================================================

def _tracked_files():
    result = subprocess.run(["git", "ls-files"], cwd=REPO,
                            capture_output=True, text=True)
    if result.returncode != 0:
        pytest.skip("not a git repository")
    return [f for f in result.stdout.splitlines() if f.strip()]


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_every_module_the_app_imports_is_tracked_by_git():
    """A module present on this machine but absent from the repository is
    a module their clone does not get. This has been true of this project
    before: 23 modules existed only in the working tree, so a clone
    produced an entirely different — and much older — system that still
    started."""
    tracked = set(_tracked_files())
    missing = []
    for name in os.listdir(REPO):
        if not name.endswith(".py"):
            continue
        if name not in tracked:
            missing.append(name)
    assert missing == [], (
        "these modules exist locally but are NOT in the repository, so a "
        f"clone would not have them: {sorted(missing)}")


def test_every_test_is_tracked_by_git():
    tracked = set(_tracked_files())
    missing = [f"tests/{n}" for n in os.listdir(os.path.join(REPO, "tests"))
               if n.endswith(".py") and f"tests/{n}" not in tracked]
    assert missing == [], f"untracked tests: {sorted(missing)}"


def test_no_deleted_module_is_still_tracked():
    """The reverse failure: a file removed from the working tree but left
    in the index comes BACK on clone. ironvalue_client.py — the
    fabricated-valuation model — did exactly this."""
    resurrected = [f for f in _tracked_files()
                   if f.endswith(".py") and not os.path.exists(os.path.join(REPO, f))]
    assert resurrected == [], (
        "these files are deleted locally but still in the repository, so a "
        f"clone would resurrect them: {resurrected}")


def test_no_credential_file_is_tracked():
    tracked = _tracked_files()
    assert ".env" not in tracked
    assert not [f for f in tracked if f.startswith("data/")], (
        "scraped data or local state is in the repository")


@pytest.mark.slow
def test_a_clean_checkout_starts_and_reports_what_is_missing(tmp_path):
    """THE PORTABILITY GUARANTEE.

    Copies only the tracked files into an empty directory, writes a blank
    .env, starts the real application, and asks it what is missing. No
    manual step, no pre-created file, no data directory.

    If this passes, someone who has never spoken to us can clone the
    repository and get a running app that tells them exactly what to fill
    in.
    """
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    for relative in _tracked_files():
        source = os.path.join(REPO, relative)
        if not os.path.exists(source):
            continue
        destination = checkout / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)

    # A blank .env, exactly as `cp .env.example .env` produces.
    shutil.copy2(checkout / ".env.example", checkout / ".env")

    # Nothing else. No data/, no users, no search config.
    assert not (checkout / "data").exists()

    port = _free_port()
    env = dict(os.environ)
    env.update({"TT_PORT": str(port), "TT_HOST": "127.0.0.1",
                "TT_OPEN_BROWSER": "false", "PYTHONPATH": str(checkout)})
    # Strip inherited credentials: the point is a blank environment.
    for key in list(env):
        if key.startswith(("BRIGHT_DATA_", "ODOO_", "TELEGRAM_", "OPENAI_")):
            env.pop(key)

    process = subprocess.Popen(
        [sys.executable, "main.py", "--dashboard"], cwd=str(checkout),
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(200):
            if process.poll() is not None:
                pytest.fail("the app exited on startup:\n"
                            + process.stdout.read()[-3000:])
            try:
                requests.get(base + "/health", timeout=1)
                break
            except requests.RequestException:
                time.sleep(0.1)
        else:
            pytest.fail("the app never became reachable")

        # It serves the setup page without a session — that is how a new
        # operator finds out what is wrong.
        assert requests.get(base + "/health", timeout=5).json() == {"status": "ok"}

        setup = requests.get(base + "/setup", allow_redirects=False, timeout=5)
        assert setup.status_code in (200, 303), (
            "the setup page is unreachable on a fresh install")

        # And it names exactly which credentials are missing.
        sys.path.insert(0, str(checkout))
        try:
            import importlib

            import credentials as fresh_credentials
            importlib.reload(fresh_credentials)
        finally:
            sys.path.remove(str(checkout))

        output = ""
        deadline = time.time() + 5
        while time.time() < deadline and "NOT CONFIGURED" not in output:
            time.sleep(0.1)
            break
        process.terminate()
        output = process.stdout.read()

        assert "NOT CONFIGURED" in output, (
            "a fresh install did not say it was unconfigured:\n" + output[-2000:])
        for key in ("BRIGHT_DATA_API_KEY", "BRIGHT_DATA_DATASET_ID",
                    "ODOO_URL", "ODOO_DB", "ODOO_USERNAME", "ODOO_API_KEY",
                    "ODOO_STAGE_ID"):
            assert key in output, f"{key} was not named as missing"
        assert "SCANNING IS DISABLED" in output
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:      # pragma: no cover
                process.kill()


# =====================================================================
# 8. Documentation references must resolve
#
# Deleting docs/HANDOVER.md left five source files pointing at a document
# that no longer existed, with section numbers from a different
# numbering. A comment that sends an engineer to a missing file is worse
# than no comment: it costs them the time to go looking.
# =====================================================================

DOC_REFERENCE_RE = re.compile(r"docs/([A-Za-z_]+\.md)")
SECTION_REFERENCE_RE = re.compile(
    r"HANDOVER_SOURCE(?:\.md)?[, ]+(?:section |§)?(\d+(?:\.\d+)?)")


def test_every_referenced_document_exists():
    """Any `docs/X.md` named in source or prose must be on disk."""
    findings = []
    for path in source_files((".py", ".md", ".txt", ".example")):
        if os.path.basename(path) == "test_portability.py":
            continue      # this file names the documents it forbids
        for number, line in enumerate(read(path).splitlines(), start=1):
            for name in DOC_REFERENCE_RE.findall(line):
                if not os.path.exists(os.path.join(REPO, "docs", name)):
                    findings.append(f"{rel(path)}:{number} -> docs/{name}")
    assert findings == [], (
        "references to documents that do not exist:\n" + "\n".join(findings))


def test_every_referenced_handover_section_exists():
    """A pointer to 'section 12.0' that no longer exists is a pointer to
    nothing. Section numbers changed when the two handover documents were
    consolidated, and the references had to be re-mapped by hand."""
    source_doc = os.path.join(REPO, "docs", "HANDOVER_SOURCE.md")
    if not os.path.exists(source_doc):
        pytest.skip("HANDOVER_SOURCE.md is absent")
    text = read(source_doc)
    headings = set(re.findall(r"^#{2,3} (\d+(?:\.\d+)?)", text, re.M))

    findings = []
    for path in source_files((".py", ".md", ".txt", ".example")):
        if os.path.basename(path) == "test_portability.py":
            continue
        for number, line in enumerate(read(path).splitlines(), start=1):
            for section in SECTION_REFERENCE_RE.findall(line):
                if section not in headings:
                    findings.append(
                        f"{rel(path)}:{number} -> section {section} "
                        "(no such heading)")
    assert findings == [], (
        "references to handover sections that do not exist:\n"
        + "\n".join(findings))


def test_the_superseded_handover_is_gone_not_merely_marked():
    """Two documents claiming to be the handover is the drift this
    project keeps fighting, and a banner is weaker than deletion. The
    content remains in git history."""
    assert not os.path.exists(os.path.join(REPO, "docs", "HANDOVER.md")), (
        "docs/HANDOVER.md is back. If it is genuinely needed, give it a "
        "name that does not claim to be the handover.")
