"""
IronValue client — currently a mock. Replace `valuate()` with a real API
call when you have IronValue credentials; every caller (CLI scan, dashboard
refresh) goes through this one class, so swapping the mock for a real
implementation only needs to happen in one place.
"""
from datetime import datetime
from typing import Dict, Optional

# Rough new/late-model retail base value by brand. Extend as needed.
BASE_VALUES = {
    "John Deere": 42000.0,
    "Case IH": 38000.0,
    "Kubota": 32000.0,
    "New Holland": 36000.0,
    "Massey Ferguson": 34000.0,
    "International Harvester": 24000.0,
    "Ford": 20000.0,
    "Fendt": 45000.0,
    "CLAAS": 40000.0,
    "AGCO": 30000.0,
    "Versatile": 30000.0,
    "Buhler": 28000.0,
    "Steyr": 28000.0,
    "Zetor": 18000.0,
    "SAME": 18000.0,
    "Deutz-Fahr": 20000.0,
}
DEFAULT_BASE_VALUE = 22000.0


class IronValueClient:
    def valuate(self, make: str, model: str, hours: int, year: Optional[int] = None) -> Dict:
        base_value = BASE_VALUES.get(make, DEFAULT_BASE_VALUE)

        # Age depreciation: ~6%/year compounding, floored at 20% of base
        # (a 40-year-old tractor is still worth something, just not much).
        if year:
            age_years = max(0, datetime.now().year - year)
        else:
            age_years = 10  # unknown year: assume a decade-old mid-life machine
        age_factor = max(0.20, 0.94 ** age_years)

        # Usage depreciation: heavier hours knock more off, in bands rather
        # than a smooth curve since that's roughly how buyers actually
        # price used equipment (a machine just over a threshold isn't
        # worth much less than one just under it).
        hours = hours or 0
        if hours <= 500:
            hours_factor = 1.00
        elif hours <= 2000:
            hours_factor = 0.90
        elif hours <= 5000:
            hours_factor = 0.78
        elif hours <= 8000:
            hours_factor = 0.65
        else:
            hours_factor = 0.55

        value = base_value * age_factor * hours_factor
        return {
            "value": round(value, 2),
            # "approx" flags whenever we're guessing due to missing data —
            # the dashboard can surface this so a wide gap on an approx
            # valuation is understood as lower-confidence than one where
            # we actually parsed hours+year from the listing.
            "approx": year is None or hours == 0,
            "make": make,
            "model": model,
            "hours": hours,
            "year": year,
        }