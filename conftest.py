"""Ensures the repo root is importable when running pytest, and keeps all
tests off the real data/ directory (they use the tmp_path fixture)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


# Every required credential, filled with an obviously-fake value. Values
# are deliberately non-functional: a test that reached a real service
# would be a test that spends the operator's money.
FAKE_CREDENTIALS = {
    "BRIGHT_DATA_API_KEY": "test-key-not-a-real-secret",
    "BRIGHT_DATA_DATASET_ID": "test-dataset-not-a-real-id",
    "ODOO_URL": "https://odoo.invalid",
    "ODOO_DB": "testdb",
    "ODOO_USERNAME": "tester",
    "ODOO_API_KEY": "test-key-not-a-real-secret",
    "ODOO_STAGE_ID": "1",
}


@pytest.fixture
def configured_credentials(monkeypatch):
    """Satisfy the startup credential gate for tests that exercise a scan
    entry point.

    Used INSTEAD of stubbing out credentials.enforce(). Patching the gate
    away would let a test pass while the gate itself was broken, which
    defeats the purpose of having one — tests/test_credentials.py owns
    proving the gate works, and this fixture just gets past it.
    """
    for key, value in FAKE_CREDENTIALS.items():
        monkeypatch.setenv(key, value)
    return FAKE_CREDENTIALS


class StubOdoo:
    """Stands in for OdooClient in scan tests.

    Implements assert_stage_ok() because run_scan verifies the entry
    stage against the live instance before scanning, and a test must not
    reach a real Odoo to do it.
    """

    stage_id = 1

    def assert_stage_ok(self):
        return {"ok": True, "stage_id": 1, "name": "Sourced — Unworked",
                "message": "Entry stage: 'Sourced — Unworked' (id 1)."}

    def push_lead(self, *a, **kw):
        return None


@pytest.fixture
def stub_odoo():
    return StubOdoo


@pytest.fixture(autouse=True)
def _reset_admin_config_store():
    """Undo any per-test rebinding of the shared admin-config store.

    `admin_config.set_store()` mutates module-level state. Without this,
    a test pointing it at a tmp_path leaves later tests reading a
    directory that has been deleted — and the failure surfaces somewhere
    unrelated, which is the worst kind of test pollution.
    """
    import admin_config

    original = admin_config._store
    yield
    admin_config._store = original
