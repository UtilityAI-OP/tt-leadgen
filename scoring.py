from typing import Dict, List, Tuple, Optional
from datetime import datetime
from parsing import parse_tractor_data
from config import MIN_PRICE, MAX_PRICE

# Brand tier mapping – top tier = 15 points, others scale down
BRAND_TIERS = {
    "John Deere": 15,
    "Case IH": 15,
    "Kubota": 15,
    "New Holland": 15,
    "Massey Ferguson": 15,
    "International Harvester": 12,
    "Ford": 10,
    "Fendt": 10,
    "CLAAS": 10,
    "AGCO": 8,
    "Versatile": 8,
    "Buhler": 8,
    "Steyr": 8,
    "Zetor": 5,
    "SAME": 5,
    "Deutz-Fahr": 5,
    # default fallback: 5
}


def _is_drop(entry) -> bool:
    """True when a price_history entry records a genuine decrease."""
    old = entry.get("old_price")
    new = entry.get("new_price")
    return old is not None and new is not None and new < old


def has_any_price_drop(listing) -> bool:
    """True if this listing's price has EVER dropped.

    The first price_history entry is the initial sighting (old_price is
    None), so only entries after it can represent a change.
    """
    history = listing.get("price_history") or []
    return any(_is_drop(h) for h in history[1:])


def has_recent_price_drop(listing) -> bool:
    """True if the MOST RECENT price change was a decrease.

    This is the one to use before telling a seller "I noticed your price
    recently dropped" — never infer that from the text of a score reason.
    The reason string "No price history for age/drop analysis" contains
    the substring "drop", which is exactly how that false claim got sent.
    """
    history = listing.get("price_history") or []
    if len(history) < 2:
        return False
    return _is_drop(history[-1])


def compute_score(listing: Dict, valuation: Optional[Dict] = None) -> Tuple[int, List[str]]:
    """
    Compute score 0-100 and generate human-readable reasons.

    Valuation should be a dict with keys: 'value' (float), 'approx' (bool).
    'approx' means the estimate had to guess at missing hours/year — a
    wide gap on an approx valuation is lower-confidence than the same gap
    backed by parsed hours+year, so it's weighted down accordingly below.

    Component weights (sum to 100):
      - Valuation gap (asking vs IronValue): 45 pts — the core signal
      - Price drop / motivated seller:        15 pts
      - Listing age:                          10 pts
      - Brand tier:                           15 pts
      - Listing quality (description):        10 pts
      - Price-band fit (config MIN/MAX_PRICE): 5 pts
    """
    reasons = []
    score = 0.0

    # 1. Valuation gap (45 points) — the main signal this tool exists for.
    asking = listing.get("price", 0.0) or 0.0
    if valuation and valuation.get("value"):
        iron_value = valuation["value"]
        is_approx = bool(valuation.get("approx"))
        if iron_value > 0 and asking > 0:
            gap_pct = (iron_value - asking) / iron_value  # positive if underpriced
            gap_dollars = iron_value - asking

            if gap_pct <= 0:
                gap_score = 0.0
            else:
                # Linear up to a 35% gap, capped at full 45 points beyond
                # that. This is deliberately less aggressive than an
                # exponential curve that saturates by ~20% — a real
                # 35%+ discount is rare, and treating 20% and 35% nearly
                # the same understates genuinely exceptional deals.
                gap_score = min(45.0, (gap_pct / 0.35) * 45.0)

            # Approx valuations (no parsed hours/year — we guessed) get
            # their gap contribution discounted, since the gap itself is
            # less trustworthy when the estimate had less to go on.
            if is_approx:
                gap_score *= 0.6

            score += gap_score

            if gap_pct > 0.05:
                confidence = " (approx. estimate — lower confidence)" if is_approx else ""
                reasons.append(
                    f"${gap_dollars:,.0f} under IronValue estimate ({gap_pct:.0%}){confidence}"
                )
            elif gap_pct < -0.05:
                reasons.append(f"${-gap_dollars:,.0f} OVER IronValue estimate ({-gap_pct:.0%}) — priced above market")
            else:
                reasons.append("Priced close to IronValue estimate")
        else:
            reasons.append("Valuation missing — using neutral gap score")
            score += 9  # neutral ~20% of 45
    else:
        reasons.append("Valuation unavailable — neutral scoring applied")
        score += 9

    # 2. Price drop / motivated seller signal (15 points)
    price_history = listing.get("price_history", [])
    if len(price_history) > 1:
        has_drop = has_any_price_drop(listing)
        if has_drop:
            score += 15
            reasons.append("Price dropped — motivated seller signal")
        else:
            reasons.append("No price drops detected")
    else:
        reasons.append("No price history for age/drop analysis")

    # Listing age (time since first_seen) – up to 10 points
    first_seen = listing.get("first_seen")
    if first_seen:
        try:
            first = datetime.fromisoformat(first_seen)
            now = datetime.now()
            age_days = (now - first).total_seconds() / 86400.0
            age_score = min(10, max(0, (age_days - 1) / 29 * 10))
            score += age_score
            if age_days > 7:
                reasons.append(f"Listed for {age_days:.0f} days — longer listings may indicate motivated seller")
            else:
                reasons.append("Relatively new listing")
        except (ValueError, TypeError):
            score += 5
            reasons.append("Listing age unknown")
    else:
        score += 5
        reasons.append("Listing age unknown")

    # 3. Brand tier (15 points)
    parsed = parse_tractor_data((listing.get("title") or "") + " " + (listing.get("description") or ""))
    make = parsed.get("make")
    if make and make in BRAND_TIERS:
        score += BRAND_TIERS[make]
        reasons.append(f"Brand: {make} — top-tier brand")
    else:
        score += 5
        reasons.append("Unknown brand — neutral")

    # 4. Listing quality (10 points) — description completeness as a rough
    # proxy for how much info the seller gave (0 for empty, full at 200+ chars).
    desc = listing.get("description") or ""
    desc_len = len(desc)
    score += min(10, desc_len / 200 * 10)
    if desc_len > 100:
        reasons.append("Good description detail")
    elif desc_len > 30:
        reasons.append("Minimal description")
    else:
        reasons.append("Very short description — may be lower quality")

    # 5. Price-band fit (5 points) — uses the SAME MIN_PRICE/MAX_PRICE as
    # config.py's upstream filter, instead of a separate hardcoded band.
    # Previously this used its own $8k-$120k range while config.py
    # filtered scans to $5k-$70k, so a $6k listing that passed the filter
    # could still lose points here for being "too cheap" against a
    # different, disconnected threshold. Since everything scored has
    # already passed the config band, this now just nudges down listings
    # sitting right at the edges rather than fighting the filter.
    if MIN_PRICE <= asking <= MAX_PRICE:
        score += 5
        reasons.append("Price within target band")
    else:
        reasons.append("Price outside target band")

    score = max(0, min(100, score))
    return int(round(score)), reasons