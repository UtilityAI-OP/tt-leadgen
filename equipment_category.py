"""
Equipment category tagging.

WHAT THIS IS: a HEURISTIC over listing text. It is not truth, and it is
not authoritative about what a machine actually is. Facebook Marketplace
listings are free text written by sellers; there is no category field
worth trusting (only ~24% of records carry any breadcrumb at all, and
those are Facebook's own coarse buckets like "Garden & Outdoor").

WHY IT IS NOT A RULE: the client is a tractor dealer, but a tractor
dealer may well want skid steers. Deciding what "counts" is a business
call, not an engineering one. So this module only TAGS; enforcement is
opt-in via the config record's `require_known_category`, which defaults
to OFF. The client should see a Bobcat and say "exclude that" rather than
never see it and never learn the system dropped it.

UNKNOWN IS A REAL OUTCOME. A listing that matches nothing is tagged
UNKNOWN, never quietly filed under a real category. Anything else would
manufacture a classification the text does not support — and inventing
data the source does not contain is the exact failure class this project
has been unpicking.

Every mapping below is pinned by tests/test_equipment_category.py, using
real listing titles returned by the provider on 2026-07-28.
"""
import re
from typing import Dict, List, Optional

TRACTOR = "tractor"
SKID_STEER = "skid_steer"
COMBINE = "combine"
PLANTER = "planter"
SPRAYER = "sprayer"
TILLAGE = "tillage"
HAY = "hay"
IMPLEMENT = "implement"
TRUCK = "truck"
MOWER = "mower"
UNKNOWN = "unknown"

# Ordered: the FIRST category whose patterns match wins, so specific
# machine types are tested before the broad tractor-brand fallback.
# Order is load-bearing — "John Deere S680 combine" must resolve to
# combine, not tractor, even though John Deere is a tractor brand. HAY
# precedes MOWER so "mower conditioner" is hay equipment, and precedes
# IMPLEMENT so "hay rake" beats the generic "rake".
CATEGORY_ORDER = [SKID_STEER, COMBINE, HAY, PLANTER, SPRAYER, TILLAGE,
                  TRUCK, MOWER, IMPLEMENT, TRACTOR]

CATEGORY_LABELS = {
    TRACTOR: "Tractor",
    COMBINE: "Combine / harvester",
    PLANTER: "Planter / seeder",
    SPRAYER: "Sprayer / applicator",
    TILLAGE: "Tillage",
    HAY: "Hay / forage",
    SKID_STEER: "Skid steer / loader",
    IMPLEMENT: "Implement / attachment",
    TRUCK: "Truck / vehicle",
    MOWER: "Mower / turf",
    UNKNOWN: "Unknown",
}

ALL_CATEGORIES = CATEGORY_ORDER + [UNKNOWN]

# Patterns are matched against lowercased "title + description".
_PATTERNS = {
    SKID_STEER: [
        r"\bskid[\s-]?steer\b", r"\bskidsteer\b", r"\btrack\s+loader\b",
        r"\bcompact\s+track\s+loader\b", r"\bctl\b",
        # Bobcat is overwhelmingly skid steers, but it also makes compact
        # tractors — so the bare brand is NOT enough on its own; it needs
        # a skid-steer-shaped model number or an explicit term.
        # Bobcat model numbers routinely carry a trailing letter (440B,
        # 773G, S250), so the digits must not be anchored by a word
        # boundary — \b fails between "440" and "b".
        r"\bbobcat\s+\d{3}[a-z]?\b", r"\bbobcat\s+s\d{2,3}[a-z]?\b",
        r"\bbobcat\s+t\d{2,3}[a-z]?\b",
    ],
    COMBINE: [
        r"\bcombine\b", r"\bharvester\b", r"\bheader\b", r"\bcorn\s+head\b",
        r"\bgrain\s+head\b", r"\bdraper\b", r"\bflex\s+head\b",
        r"\bgrain\s+cart\b", r"\bauger\s+wagon\b",
    ],
    HAY: [
        r"\bbaler\b", r"\bround\s+bale[rs]?\b", r"\bsquare\s+bale[rs]?\b",
        r"\bmower\s+conditioner\b", r"\bmoco\b", r"\bwindrower\b",
        r"\bswather\b", r"\bhay\s+rake\b", r"\btedder\b", r"\bhaybine\b",
        r"\bforage\s+harvester\b", r"\bsilage\b", r"\bsilo\b",
    ],
    PLANTER: [
        r"\bplanter\b", r"\bair\s+seeder\b", r"\bgrain\s+drill\b",
        r"\bno[\s-]?till\s+drill\b", r"\bseed\s+tender\b", r"\bseeder\b",
    ],
    SPRAYER: [
        r"\bsprayer\b", r"\bself[\s-]?propelled\s+sprayer\b",
        r"\bapplicator\b", r"\banhydrous\b", r"\bfloater\b",
        r"\bspray\s+coupe\b", r"\bnurse\s+tank\b",
    ],
    TILLAGE: [
        r"\bdisc\b", r"\bdisk\b", r"\bplow\b", r"\bplough\b", r"\bripper\b",
        r"\bchisel\b", r"\bfield\s+cultivator\b", r"\bcultivator\b",
        r"\bstrip[\s-]?till\b", r"\bvertical\s+tillage\b", r"\bharrow\b",
        r"\bsubsoiler\b", r"\bland\s+plane\b",
    ],
    TRUCK: [
        r"\bbox\s+truck\b", r"\bflatbed\b", r"\bsemi\b", r"\bsemi[\s-]?truck\b",
        r"\bpickup\b", r"\bdump\s+truck\b", r"\bf[\s-]?\d{3}\b",
        r"\bsilverado\b", r"\bram\s+\d{4}\b", r"\bfreightliner\b",
        r"\bpeterbilt\b", r"\bkenworth\b", r"\btrailer\b",
    ],
    MOWER: [
        r"\bzero[\s-]?turn\b", r"\bmower\b", r"\bmowing\b", r"\blawn\s+tractor\b",
        r"\briding\s+mower\b", r"\bhustler\b", r"\bexmark\b", r"\bscag\b",
        r"\bsnow\s+thrower\b", r"\bsnowblower\b",
    ],
    IMPLEMENT: [
        r"\bbale\s+spear\b", r"\bbale\s+transporter\b", r"\bbale\s+fork\b",
        r"\bpost\s+hole\s+digger\b", r"\bauger\b", r"\bblade\b", r"\bbucket\b",
        r"\brake\b", r"\bspreader\b", r"\bmanure\s+spreader\b",
        r"\bloader\s+attachment\b", r"\bthree\s+point\b", r"\b3\s?pt\b",
        r"\bquick\s+attach\b", r"\bhay\s+fork\b", r"\bseat\b",
        r"\btires?\s+and\s+rims?\b", r"\bgrapple\b", r"\bpallet\s+fork\b",
    ],
    TRACTOR: [
        r"\btractor\b", r"\bmfwd\b", r"\bfwa\b", r"\bpto\b", r"\bthree\s+point\s+hitch\b",
        r"\bjohn\s+deere\b", r"\bcase\s+ih\b", r"\bmagnum\b", r"\bkubota\b",
        r"\bnew\s+holland\b", r"\bmassey\s+ferguson\b", r"\bfendt\b", r"\bclaas\b",
        r"\bagco\b", r"\bversatile\b", r"\bzetor\b", r"\bdeutz\b", r"\bmahindra\b",
        r"\binternational\s+harvester\b", r"\bfarmall\b", r"\ballis\s+chalmers\b",
        r"\boliver\b", r"\bminneapolis\s+moline\b",
    ],
}

_COMPILED = {cat: [re.compile(p) for p in pats] for cat, pats in _PATTERNS.items()}


def _match(text: str) -> Optional[str]:
    for category in CATEGORY_ORDER:
        for pattern in _COMPILED[category]:
            if pattern.search(text):
                return category
    return None


def detect_category(listing: Dict) -> str:
    """Best-effort category for one listing. UNKNOWN when nothing matches.

    TITLE FIRST, description only as a fallback. This is not a stylistic
    choice — matching on title+description together misclassified the
    three highest-value machines in the live Nebraska snapshots:

        "Case IH Magnum 340"   ($160,000) -> implement, because the spec
                                             list mentions "Leather Seat"
        "2012 John Deere 7260R" ($112,000) -> implement, because the
                                             description says "3pt"

    A tractor's own description names its attachments and features, so
    reading the description at the same weight as the title lets a
    $160,000 tractor be filed as an attachment. The title is what the
    seller says the machine IS.

    Order within each pass matters too: CATEGORY_ORDER puts specific
    machine types ahead of the broad tractor-brand fallback, so
    "John Deere S680 combine" is a combine rather than a tractor.
    """
    title = (listing.get("title") or "").lower().strip()
    if title:
        hit = _match(title)
        if hit:
            return hit

    description = (listing.get("description") or "").lower().strip()
    if description:
        hit = _match(description)
        if hit:
            return hit

    return UNKNOWN


def tag_listing(listing: Dict) -> str:
    """Tag a listing in place and return the category."""
    category = detect_category(listing)
    listing["equipment_category"] = category
    return category


def is_enabled(category: str, enabled_categories: Optional[List[str]],
               require_known: bool) -> bool:
    """Should a listing of `category` be kept?

    When require_known is False (the default) EVERYTHING passes — the
    category is informational only. This is deliberate: the client should
    see what the system found before deciding what to exclude.
    """
    if not require_known:
        return True
    if not enabled_categories:
        # Enforcement on with nothing enabled would silently discard every
        # listing. Treat it as "no restriction" rather than a black hole;
        # the config layer also rejects this combination up front.
        return True
    return category in enabled_categories


def summarize(listings) -> Dict[str, int]:
    """Category counts for a batch, for the run stats display."""
    counts = {}
    for listing in listings:
        cat = listing.get("equipment_category") or detect_category(listing)
        counts[cat] = counts.get(cat, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))
