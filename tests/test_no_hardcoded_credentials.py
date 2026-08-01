"""
Nothing that authenticates, addresses an account, or identifies a
customer's instance may be written into the source tree.

This is a REGRESSION GUARD, not a one-time audit. The tree was swept by
hand at handover; this keeps it swept. Every credential belongs to
whoever owns the accounts, so a value appearing in source is either
someone's key about to be committed, or a default that would let the
system run against the wrong account without saying so.

WHAT IS DELIBERATELY ALLOWED, and why:

  * Provider dataset ids (gd_...) and snapshot ids (sd_...) in COMMENTS
    and DOCS. These are not credentials — a dataset id is a catalog
    entry and a snapshot id is a receipt; neither authenticates anything.
    They appear as evidence citations: "measured against dataset X" is
    what makes a claim about provider behaviour checkable rather than
    remembered. They are banned from CODE, where they would be a default.

  * The literal strings in .env.example, which are key names with nothing
    after the '=' — pinned separately by tests/test_credentials.py.
"""
import os
import re

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache",
             "data", "build", "dist", "logs", "backups"}
SCAN_SUFFIXES = (".py", ".json", ".md", ".txt", ".bat", ".spec", ".html",
                 ".cfg", ".toml", ".yml", ".yaml")

# The local .env is the ONE file that legitimately holds values, and it is
# gitignored. It is never scanned and must never be shipped.
SKIP_FILES = {".env"}


def _files():
    for root, dirs, names in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            if name in SKIP_FILES or not name.endswith(SCAN_SUFFIXES):
                continue
            path = os.path.join(root, name)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    yield os.path.relpath(path, REPO), f.read()
            except (OSError, UnicodeDecodeError):
                continue


def _code_files():
    """Python source with comments and docstrings stripped, so an
    evidence citation in prose is not mistaken for a hardcoded value."""
    for path, text in _files():
        if not path.endswith(".py"):
            continue
        stripped = re.sub(r'"""(?:.|\n)*?"""', "", text)
        stripped = re.sub(r"'''(?:.|\n)*?'''", "", stripped)
        stripped = re.sub(r"(?m)#.*$", "", stripped)
        yield path, stripped


# --- credential-shaped literals ----------------------------------------

# A Bright Data or Odoo dataset/instance identifier used as a VALUE in
# code, rather than read from the environment.
CODE_PATTERNS = [
    (re.compile(r'\bgd_[a-z0-9]{8,}\b'),
     "a Bright Data dataset id is hardcoded — read BRIGHT_DATA_DATASET_ID "
     "from the environment"),
    (re.compile(r'https?://[^\s"\']*:[^\s"\'@/]*@'),
     "a URL with embedded credentials"),
    (re.compile(r'\bxoxb-|\bsk-[A-Za-z0-9]{20,}|\bghp_[A-Za-z0-9]{20,}'),
     "a provider token literal"),
    (re.compile(r'\b\d{8,10}:[A-Za-z0-9_-]{30,}\b'),
     "a Telegram bot token literal"),
]


def test_no_credential_literals_in_code():
    findings = []
    for path, text in _code_files():
        for pattern, why in CODE_PATTERNS:
            for match in pattern.finditer(text):
                findings.append(f"{path}: {why} ({match.group(0)[:12]}...)")
    assert not findings, "hardcoded credential material:\n" + "\n".join(findings)


def test_no_odoo_endpoint_is_hardcoded_in_code():
    """ODOO_URL is per-install. A real instance hostname baked into code
    would point a client's scan at somebody else's CRM."""
    findings = []
    pattern = re.compile(r'https?://[A-Za-z0-9.-]+/xmlrpc/', re.I)
    for path, text in _code_files():
        for match in pattern.finditer(text):
            # Endpoints are legitimately BUILT from settings.ODOO_URL as
            # f"{url}/xmlrpc/2/common"; only a literal host is a defect.
            findings.append(f"{path}: {match.group(0)}")
    assert not findings, "hardcoded Odoo endpoint:\n" + "\n".join(findings)


# --- assignment-shaped defaults ----------------------------------------

CREDENTIAL_NAMES = re.compile(
    r'\b(BRIGHT_DATA_API_KEY|BRIGHT_DATA_DATASET_ID|ODOO_URL|ODOO_DB|'
    r'ODOO_USERNAME|ODOO_API_KEY|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID|'
    r'OPENAI_API_KEY)\s*=\s*["\'][^"\']+["\']'
)


def test_no_credential_is_assigned_a_literal_default():
    """`X = get("X")` is fine. `X = get("X", "something")` or
    `X = "something"` is a default that masks a missing key."""
    findings = []
    for path, text in _code_files():
        if path.startswith("tests" + os.sep):
            continue  # tests plant deliberate fakes; see test_credentials
        for match in CREDENTIAL_NAMES.finditer(text):
            findings.append(f"{path}: {match.group(0)}")
    assert not findings, "credential assigned a literal:\n" + "\n".join(findings)


def test_settings_require_has_no_default_path():
    """settings.require() must raise on a missing key. If it ever grows a
    default parameter, every startup guard in the system stops guarding."""
    import inspect

    import settings

    signature = inspect.signature(settings.require)
    assert list(signature.parameters) == ["names"], (
        "settings.require() grew a parameter — if that is a default value, "
        "a missing credential stops being detectable"
    )


# --- the .env must not be shippable ------------------------------------

def test_gitignore_covers_dotenv():
    with open(os.path.join(REPO, ".gitignore"), "r", encoding="utf-8") as f:
        rules = [line.strip() for line in f]
    assert ".env" in rules, ".gitignore must exclude .env"
    assert ".env.*" in rules, ".gitignore must exclude .env.local and friends"
    assert "!.env.example" in rules, ".env.example must stay tracked"


def test_dotenv_is_not_tracked_by_git():
    """The only file holding real values must not be in the index."""
    import subprocess

    result = subprocess.run(
        ["git", "ls-files", "--error-unmatch", ".env"],
        cwd=REPO, capture_output=True, text=True,
    )
    assert result.returncode != 0, (
        ".env is tracked by git. Remove it from the index and rotate every "
        "value in it — a committed secret stays in history."
    )
