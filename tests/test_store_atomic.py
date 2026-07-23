"""Regression test: an interrupted write must not corrupt the store
(audit claim / fix 4 — atomic write). Uses tmp_path only."""
import json
import os
import pytest

import store as store_mod
from store import Store


def _load(path):
    with open(path) as f:
        return json.load(f)


def test_atomic_write_survives_interrupted_write(tmp_path, monkeypatch):
    store = Store(data_dir=str(tmp_path))
    store.save_listing({
        "id": "keep1",
        "title": "John Deere 4450 1985",
        "description": "4200 hours",
        "price": "$10,000",
    })
    before = _load(store.listings_file)
    assert len(before) == 1

    # Simulate a crash at the moment of the atomic swap.
    def boom(src, dst):
        raise OSError("simulated crash during os.replace")

    monkeypatch.setattr(store_mod.os, "replace", boom)
    with pytest.raises(OSError):
        store.save_listing({
            "id": "lost2",
            "title": "Kubota M7060",
            "price": "$20,000",
        })
    monkeypatch.undo()

    # The store file is still valid JSON and unchanged — no torn/partial file.
    after = _load(store.listings_file)
    assert after == before

    # No orphaned temp files left behind.
    leftovers = [f for f in os.listdir(tmp_path) if f.startswith(".tmp-")]
    assert leftovers == []


def test_concurrent_saves_do_not_lose_records(tmp_path):
    """Two Store instances (simulating CLI + dashboard processes) writing
    under the shared lock must both persist — no lost update."""
    a = Store(data_dir=str(tmp_path))
    b = Store(data_dir=str(tmp_path))
    a.save_listing({"id": "one", "title": "John Deere 4450 1985", "price": "$10,000"})
    b.save_listing({"id": "two", "title": "Kubota M7060 2020", "price": "$20,000"})
    ids = {l["id"] for l in _load(a.listings_file)}
    assert ids == {"one", "two"}
