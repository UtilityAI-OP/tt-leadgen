"""
Archive listings collected under the broken geo targeting.

The 431 listings in the store were all fetched with city="Nebraska",
which the provider accepted silently and which returned ZERO Nebraska
records (315 were Texas). They are worthless as leads.

They are NOT purged. They are the only surviving evidence of what the
defect produced, and Odoo record 33902's provenance traces through them.
So each is stamped:

    active: False                          -> excluded from dashboard counts
    superseded: "pre-geo-fix targeting"    -> why, permanently on the record
    alert_suppressed / crm_push_suppressed -> can never alert or push

The two suppression stamps are independent on purpose: alerting and the
CRM push are decoupled so a failed push can retry without re-alerting a
seller, which means `alerted` alone would not stop a push. See
tests/test_legacy_import_suppression.py.

Idempotent — re-running stamps nothing new.
"""
import json
import os
import shutil
from datetime import datetime
from typing import Dict, Optional

from paths import DATA_DIR

SUPERSEDED_REASON = "pre-geo-fix targeting"


def archive_legacy_listings(data_dir: Optional[str] = None,
                            reason: str = SUPERSEDED_REASON,
                            backup: bool = True) -> Dict:
    """Stamp every un-superseded listing as archived. Returns a summary."""
    data_dir = data_dir or DATA_DIR
    path = os.path.join(data_dir, "listings.json")
    if not os.path.exists(path):
        return {"listings": 0, "archived": 0, "already": 0, "backup": None}

    with open(path, "r", encoding="utf-8") as f:
        listings = json.load(f)

    backup_path = None
    if backup and listings:
        os.makedirs(os.path.join(data_dir, "backups"), exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        backup_path = os.path.join(data_dir, "backups", f"listings.json.{stamp}.pre-archive.bak")
        shutil.copy2(path, backup_path)

    archived = already = 0
    crm_provenance = []
    for listing in listings:
        if listing.get("superseded"):
            already += 1
            continue
        listing["active"] = False
        listing["superseded"] = reason
        listing["superseded_at"] = datetime.now().isoformat()
        # Both stamps, because the two gates are independent.
        listing.setdefault("alert_suppressed", reason)
        listing.setdefault("crm_push_suppressed", reason)
        archived += 1
        # Provenance for anything that reached the CRM must stay legible.
        if listing.get("crm_record_id"):
            crm_provenance.append({
                "listing_id": listing.get("id"),
                "crm_record_id": listing.get("crm_record_id"),
                "location": listing.get("location"),
            })

    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(listings, f, indent=2)
    os.replace(tmp, path)

    return {
        "listings": len(listings),
        "archived": archived,
        "already": already,
        "backup": backup_path,
        "crm_provenance": crm_provenance,
    }


if __name__ == "__main__":
    result = archive_legacy_listings()
    print(json.dumps(result, indent=2))
