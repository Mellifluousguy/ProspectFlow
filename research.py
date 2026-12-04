"""
research.py — Category-Specific Business Research Engine for ProspectFlow
=========================================================================

Analyses the HTML content of a loaded business website and produces
structured, evidence-based observations per category checklist.

Design rules
------------
- Pure functions only: no I/O, no browser.
- Never invent data: missing = NOT_FOUND, unverifiable = UNKNOWN.
- Verified observations are only written when real signals exist in the HTML.
- Extensible: add a new category by defining a CategoryProfile + its checks.

Supported categories (auto-detected from the search query)
-------------------
  CAFE            Cafés, coffee shops, bakeries, bistros
  RESTAURANT      Restaurants, dhabas, dine-in eateries
  CLOUD_KITCHEN   Online-only / delivery kitchens
  GYM             Gyms, fitness centres, yoga studios
  GENERIC         Fallback when no specific category matches

Output per business
-------------------
  CategoryResearchResult
    .category           str
    .checks             Dict[str, CheckResult]   – one entry per checklist item
    .verified           List[str]                – observed positive signals
    .opportunities      List[str]                – NOT_FOUND improvement areas
    .unknown_fields     List[str]                – items that could not be determined
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Check status constants
# ---------------------------------------------------------------------------
VERIFIED    = "VERIFIED"
NOT_FOUND   = "NOT_FOUND"
NOT_CHECKED = "NOT_CHECKED"
UNKNOWN     = "UNKNOWN"


# ===========================================================================
# 1. CHECK RESULT
# ===========================================================================

@dataclass
class CheckResult:
    """
    Outcome of a single checklist item for one business.

    status      : VERIFIED | NOT_FOUND | UNKNOWN
    observation : What was actually found in the HTML (non-empty only for VERIFIED).
    opportunity : What the business is missing / could improve (non-empty for NOT_FOUND).
    """
    status: str = UNKNOWN
    observation: str = ""
    opportunity: str = ""


# ===========================================================================
# 2. CATEGORY RESEARCH RESULT
# ===========================================================================

@dataclass
class CategoryResearchResult:
    """
    Complete research output for one audited business.

    category       : Detected or inferred category name.
    checks         : Dict mapping check_key → CheckResult for every item.
    verified       : List of human-readable confirmed positive observations.
    opportunities  : List of actionable improvement descriptions (NOT_FOUND items).
    not_checked    : Items that were not evaluated (e.g. site unavailable).
    unknown_fields : Items where evaluation was inconclusive.
    """
    category: str = "GENERIC"
    checks: Dict[str, CheckResult] = field(default_factory=dict)
    verified: List[str] = field(default_factory=list)
    opportunities: List[str] = field(default_factory=list)
    not_checked: List[str] = field(default_factory=list)
    unknown_fields: List[str] = field(default_factory=list)


# ===========================================================================
# 3. CHECK FUNCTION TYPE
# ===========================================================================

# A check function receives (html_lower, page_text, soup) and returns CheckResult.
CheckFn = Callable[[str, str, object], CheckResult]


# ===========================================================================
# 4. SHARED UTILITY DETECTORS
# ===========================================================================

def _contains_any(text: str, keywords: List[str]) -> bool:
    return any(kw in text for kw in keywords)


def _has_link_to(html_lower: str, href_fragments: List[str]) -> bool:
    return any(f'href' in html_lower and frag in html_lower for frag in href_fragments)


_TIME_PATTERN = re.compile(
    r'\b(?:[01]?\d|2[0-3])[:\.][0-5]\d\s*(?:am|pm)?\b'
    r'|\b(?:1[0-2]|\d)\s*(?:am|pm)\b',
    re.IGNORECASE,
)
_HOUR_RANGE_PATTERN = re.compile(
    r'(?:open|hours?|timing|timings?|schedule)[^.]{0,60}(?:\d{1,2}[:\.]?\d{0,2}\s*(?:am|pm)?)',
    re.IGNORECASE,
)
_DAYS_PATTERN = re.compile(
    r'\b(?:mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|'
    r'sat(?:urday)?|sun(?:day)?|weekday|weekend|daily|everyday)\b',
    re.IGNORECASE,
)


# ===========================================================================
# 5. SHARED CHECK IMPLEMENTATIONS
# ===========================================================================

def _check_opening_hours(html_lower: str, page_text: str, soup) -> CheckResult:
    """Shared: detect opening hours / timings displayed on the page."""
    hour_kws = ["opening hours", "open hours", "timings", "hours of operation",
                 "we are open", "open daily", "open from", "closed on"]

    has_hour_kw = _contains_any(html_lower, hour_kws)
    has_time = bool(_TIME_PATTERN.search(page_text))
    has_days = bool(_DAYS_PATTERN.search(page_text))
    has_hour_range = bool(_HOUR_RANGE_PATTERN.search(page_text))

    signals = sum([has_hour_kw, has_time, has_days, has_hour_range])

    if signals >= 2:
        return CheckResult(
            status=VERIFIED,
            observation="Opening hours or timings found on page",
        )
    if signals == 1:
        # Weak signal — could be a time reference in content, not hours
        return CheckResult(
            status=VERIFIED,
            observation="Partial timing information detected (verify manually)",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Add opening hours / timings — customers need to know when you are open",
    )


def _check_location_info(html_lower: str, page_text: str, soup) -> CheckResult:
    """Shared: detect address, map embed, or directions link."""
    # Map embed
    has_map = any(sig in html_lower for sig in [
        "google.com/maps", "maps.googleapis", "openstreetmap",
        "iframe", "embed/maps", "mapmyindia",
    ])
    # Address patterns
    address_kws = ["address", "location", "find us", "directions", "how to reach",
                    "get directions", "near", "landmark"]
    has_address_kw = _contains_any(html_lower, address_kws)
    # Pin code / area code pattern (Indian 6-digit or generic 5+)
    has_pincode = bool(re.search(r'\b\d{5,6}\b', page_text))

    if has_map:
        return CheckResult(
            status=VERIFIED,
            observation="Map or location embed found on website",
        )
    if has_address_kw and has_pincode:
        return CheckResult(
            status=VERIFIED,
            observation="Address or location information present on page",
        )
    if has_address_kw:
        return CheckResult(
            status=VERIFIED,
            observation="Location/directions section found (address text may need verification)",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Add a map embed or clear address — makes it easy for customers to find you",
    )


def _check_enquiry_option(html_lower: str, page_text: str, soup) -> CheckResult:
    """Shared: detect contact form, booking, or enquiry flow."""
    form_present = "<form" in html_lower
    enquiry_kws = [
        "contact us", "enquire", "enquiry", "get in touch", "reach us",
        "book a table", "book now", "make a reservation", "reserve", "order now",
        "order online", "book online", "whatsapp", "call us", "chat with us",
    ]
    has_enquiry_kw = _contains_any(html_lower, enquiry_kws)
    has_mailto = "mailto:" in html_lower
    has_tel = "tel:" in html_lower

    if form_present and has_enquiry_kw:
        return CheckResult(
            status=VERIFIED,
            observation="Contact form or booking form detected on website",
        )
    if has_mailto or has_tel:
        return CheckResult(
            status=VERIFIED,
            observation="Direct contact link (email/phone) found for enquiries",
        )
    if has_enquiry_kw:
        return CheckResult(
            status=VERIFIED,
            observation="Enquiry or booking section present (form may not be functional)",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Add an enquiry form or booking option — reduces friction for new customers",
    )


# ===========================================================================
# 6. CAFE-SPECIFIC CHECKS
# ===========================================================================

def _cafe_check_menu(html_lower: str, page_text: str, soup) -> CheckResult:
    menu_kws = ["menu", "our menu", "food menu", "drinks menu", "beverage menu",
                 "see menu", "view menu", "download menu", "full menu"]
    has_menu_kw = _contains_any(html_lower, menu_kws)
    # PDF menu link
    has_pdf = ".pdf" in html_lower and "menu" in html_lower
    # Structured menu items (prices next to food names)
    has_price_list = bool(re.search(r'(?:₹|rs\.?|inr)\s*\d+', page_text, re.IGNORECASE))

    if has_pdf:
        return CheckResult(
            status=VERIFIED,
            observation="Downloadable menu (PDF) found on website",
        )
    if has_menu_kw and has_price_list:
        return CheckResult(
            status=VERIFIED,
            observation="Online menu with pricing found on website",
        )
    if has_menu_kw:
        return CheckResult(
            status=VERIFIED,
            observation="Menu section found (pricing may not be listed)",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Add an online menu — most customers check menus before visiting a café",
    )


def _cafe_check_food_images(html_lower: str, page_text: str, soup) -> CheckResult:
    img_tags = soup.find_all("img") if soup else []
    if not img_tags:
        return CheckResult(
            status=NOT_FOUND,
            opportunity="Add high-quality food and café photos — visual content drives footfall",
        )
    # Check alt text or src paths for food-related terms
    food_terms = ["food", "coffee", "cake", "pastry", "dish", "meal", "drink",
                   "menu", "cafe", "restaurant", "breakfast", "lunch", "dinner",
                   "brew", "espresso", "latte", "sandwich", "salad"]
    gallery_kws = ["gallery", "our food", "photos", "images", "lightbox"]

    for img in img_tags:
        alt = (img.get("alt") or "").lower()
        src = (img.get("src") or "").lower()
        if any(t in alt or t in src for t in food_terms):
            return CheckResult(
                status=VERIFIED,
                observation=f"Food or beverage images found ({len(img_tags)} image(s) on page)",
            )

    has_gallery = _contains_any(html_lower, gallery_kws)
    if has_gallery:
        return CheckResult(
            status=VERIFIED,
            observation="Gallery or photo section found on website",
        )
    if len(img_tags) >= 3:
        return CheckResult(
            status=VERIFIED,
            observation=f"{len(img_tags)} images found on page (food content not confirmed from metadata)",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Add high-quality food and café photos — visual content drives footfall",
    )


def _cafe_check_online_ordering(html_lower: str, page_text: str, soup) -> CheckResult:
    order_kws = [
        "order online", "order now", "order food", "place order",
        "zomato", "swiggy", "magicpin", "dineout", "eatsure",
        "uber eats", "food delivery", "home delivery",
    ]
    if _contains_any(html_lower, order_kws):
        matched = [k for k in order_kws if k in html_lower]
        return CheckResult(
            status=VERIFIED,
            observation=f"Online ordering / delivery option found: {', '.join(matched[:3])}",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Add an online ordering option or link to delivery platforms (Zomato, Swiggy)",
    )


# ===========================================================================
# 7. GYM-SPECIFIC CHECKS
# ===========================================================================

def _gym_check_membership_plans(html_lower: str, page_text: str, soup) -> CheckResult:
    plan_kws = ["membership", "plans", "pricing", "monthly", "annual", "quarterly",
                 "join now", "enroll", "enrol", "subscription", "package"]
    has_plan_kw = _contains_any(html_lower, plan_kws)
    has_price = bool(re.search(r'(?:₹|rs\.?|inr)\s*\d+', page_text, re.IGNORECASE))

    if has_plan_kw and has_price:
        return CheckResult(
            status=VERIFIED,
            observation="Membership plans with pricing found on website",
        )
    if has_plan_kw:
        return CheckResult(
            status=VERIFIED,
            observation="Membership or plans section present (pricing may not be listed)",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Display membership plans and pricing — clarity converts visitors to members",
    )


def _gym_check_facilities(html_lower: str, page_text: str, soup) -> CheckResult:
    facility_kws = [
        "facilities", "equipment", "amenities", "infrastructure",
        "cardio", "weights", "treadmill", "cycling", "yoga", "pilates",
        "swimming pool", "steam", "sauna", "locker", "changing room",
        "air conditioned", "air-conditioned", "ac gym",
    ]
    matched = [k for k in facility_kws if k in html_lower]
    if len(matched) >= 2:
        return CheckResult(
            status=VERIFIED,
            observation=f"Facilities listed: {', '.join(matched[:4])}",
        )
    if len(matched) == 1:
        return CheckResult(
            status=VERIFIED,
            observation=f"Some facility information found: {matched[0]}",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="List facilities and equipment — helps prospects choose your gym over competitors",
    )


def _gym_check_trainer_details(html_lower: str, page_text: str, soup) -> CheckResult:
    trainer_kws = ["trainer", "coach", "instructor", "our team", "meet the team",
                    "certified", "expert", "personal trainer", "pt session"]
    has_trainer_kw = _contains_any(html_lower, trainer_kws)
    # Look for profile cards (img + name pattern near trainer keywords)
    has_profile = bool(re.search(r'trainer|coach|instructor', html_lower))

    if has_trainer_kw:
        return CheckResult(
            status=VERIFIED,
            observation="Trainer or coaching team information found on website",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Showcase trainer profiles and certifications — builds trust with potential members",
    )


def _gym_check_registration(html_lower: str, page_text: str, soup) -> CheckResult:
    reg_kws = [
        "register", "sign up", "join now", "enroll", "enrol", "free trial",
        "trial class", "first class free", "book a session", "enquire now",
        "get started", "start today",
    ]
    has_reg_kw = _contains_any(html_lower, reg_kws)
    form_present = "<form" in html_lower

    if has_reg_kw and form_present:
        return CheckResult(
            status=VERIFIED,
            observation="Registration or sign-up form found on website",
        )
    if has_reg_kw:
        return CheckResult(
            status=VERIFIED,
            observation="Registration or enquiry call-to-action found (form status unconfirmed)",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Add a registration or free-trial sign-up — reduces the barrier to joining",
    )


# ===========================================================================
# 8. RESTAURANT-SPECIFIC CHECKS
# ===========================================================================

def _restaurant_check_menu(html_lower: str, page_text: str, soup) -> CheckResult:
    menu_kws = ["menu", "our menu", "food menu", "starters", "mains", "desserts",
                 "see menu", "view menu", "download menu", "full menu", "à la carte"]
    has_menu_kw = _contains_any(html_lower, menu_kws)
    has_price_list = bool(re.search(r'(?:₹|rs\.?|inr)\s*\d+', page_text, re.IGNORECASE))
    has_pdf = ".pdf" in html_lower and "menu" in html_lower

    if has_pdf:
        return CheckResult(status=VERIFIED, observation="Downloadable menu (PDF) found")
    if has_menu_kw and has_price_list:
        return CheckResult(status=VERIFIED, observation="Online menu with pricing found")
    if has_menu_kw:
        return CheckResult(status=VERIFIED, observation="Menu section found (pricing details may be missing)")
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Add an online menu — diners decide where to eat based on the menu",
    )


def _restaurant_check_food_images(html_lower: str, page_text: str, soup) -> CheckResult:
    # Reuse cafe logic
    return _cafe_check_food_images(html_lower, page_text, soup)


def _restaurant_check_reservations(html_lower: str, page_text: str, soup) -> CheckResult:
    res_kws = ["reservation", "book a table", "table booking", "reserve a table",
                "dineout", "eazydiner", "book now", "seating", "walk-in"]
    if _contains_any(html_lower, res_kws):
        matched = [k for k in res_kws if k in html_lower]
        return CheckResult(
            status=VERIFIED,
            observation=f"Table reservation or booking option found: {', '.join(matched[:3])}",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Add a table reservation option — reduces no-shows and improves customer experience",
    )


def _restaurant_check_cuisine_info(html_lower: str, page_text: str, soup) -> CheckResult:
    cuisine_kws = [
        "cuisine", "speciality", "specialty", "north indian", "south indian",
        "chinese", "italian", "continental", "mughlai", "punjabi", "gujarati",
        "maharashtrian", "bengali", "kerala", "thai", "japanese", "mexican",
        "veg", "non-veg", "vegetarian", "vegan", "jain",
    ]
    matched = [k for k in cuisine_kws if k in html_lower]
    if matched:
        return CheckResult(
            status=VERIFIED,
            observation=f"Cuisine type/speciality information found: {', '.join(matched[:4])}",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Mention your cuisine type clearly — helps customers find you in category searches",
    )


# ===========================================================================
# 9. CLOUD KITCHEN-SPECIFIC CHECKS
# ===========================================================================

def _cloud_check_delivery_platforms(html_lower: str, page_text: str, soup) -> CheckResult:
    platform_kws = ["zomato", "swiggy", "eatsure", "magicpin", "uber eats",
                     "dunzo", "blinkit", "order online", "food delivery"]
    matched = [k for k in platform_kws if k in html_lower]
    if matched:
        return CheckResult(
            status=VERIFIED,
            observation=f"Delivery platform links found: {', '.join(matched[:4])}",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Link to delivery platforms (Zomato, Swiggy) — the primary ordering channel for cloud kitchens",
    )


def _cloud_check_menu(html_lower: str, page_text: str, soup) -> CheckResult:
    return _restaurant_check_menu(html_lower, page_text, soup)


def _cloud_check_operating_area(html_lower: str, page_text: str, soup) -> CheckResult:
    area_kws = ["delivery area", "we deliver to", "delivery zones", "serviceable",
                 "pin codes", "pincodes", "delivery radius", "areas we serve",
                 "delivery locations", "serving"]
    if _contains_any(html_lower, area_kws):
        return CheckResult(
            status=VERIFIED,
            observation="Delivery area or serviceable zone information found",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Specify your delivery area / serviceable pin codes — sets clear customer expectations",
    )


def _cloud_check_turnaround_time(html_lower: str, page_text: str, soup) -> CheckResult:
    time_kws = ["delivery time", "estimated delivery", "avg delivery", "30 min",
                 "45 min", "60 min", "within the hour", "quick delivery", "fast delivery"]
    if _contains_any(html_lower, time_kws):
        return CheckResult(
            status=VERIFIED,
            observation="Delivery time or turnaround information found",
        )
    return CheckResult(
        status=NOT_FOUND,
        opportunity="Mention estimated delivery time — builds confidence for first-time customers",
    )


# ===========================================================================
# 10. CATEGORY PROFILES (registry of all check functions per category)
# ===========================================================================

@dataclass
class CategoryProfile:
    """
    Defines a business category and its ordered list of website checks.

    name        : Human-readable category name (used in output).
    check_keys  : Ordered list of unique check identifiers.
    check_fns   : Matching list of check functions (same order as check_keys).
    """
    name: str
    check_keys: List[str]
    check_fns: List[CheckFn]

    def __post_init__(self):
        assert len(self.check_keys) == len(self.check_fns), (
            f"CategoryProfile '{self.name}': check_keys and check_fns must have the same length"
        )


CAFE_PROFILE = CategoryProfile(
    name="CAFE",
    check_keys=[
        "menu_online",
        "food_images",
        "opening_hours",
        "online_ordering",
        "location_info",
        "enquiry_option",
    ],
    check_fns=[
        _cafe_check_menu,
        _cafe_check_food_images,
        _check_opening_hours,
        _cafe_check_online_ordering,
        _check_location_info,
        _check_enquiry_option,
    ],
)

RESTAURANT_PROFILE = CategoryProfile(
    name="RESTAURANT",
    check_keys=[
        "menu_online",
        "food_images",
        "opening_hours",
        "reservation_option",
        "cuisine_info",
        "location_info",
        "enquiry_option",
    ],
    check_fns=[
        _restaurant_check_menu,
        _restaurant_check_food_images,
        _check_opening_hours,
        _restaurant_check_reservations,
        _restaurant_check_cuisine_info,
        _check_location_info,
        _check_enquiry_option,
    ],
)

CLOUD_KITCHEN_PROFILE = CategoryProfile(
    name="CLOUD_KITCHEN",
    check_keys=[
        "menu_online",
        "delivery_platforms",
        "operating_area",
        "turnaround_time",
        "opening_hours",
        "enquiry_option",
    ],
    check_fns=[
        _cloud_check_menu,
        _cloud_check_delivery_platforms,
        _cloud_check_operating_area,
        _cloud_check_turnaround_time,
        _check_opening_hours,
        _check_enquiry_option,
    ],
)

GYM_PROFILE = CategoryProfile(
    name="GYM",
    check_keys=[
        "membership_plans",
        "facilities_listed",
        "trainer_details",
        "opening_hours",
        "registration_option",
        "location_info",
    ],
    check_fns=[
        _gym_check_membership_plans,
        _gym_check_facilities,
        _gym_check_trainer_details,
        _check_opening_hours,
        _gym_check_registration,
        _check_location_info,
    ],
)

# ---------------------------------------------------------------------------
# Registry — add new categories here; nothing else needs to change.
# ---------------------------------------------------------------------------
CATEGORY_REGISTRY: Dict[str, CategoryProfile] = {
    "CAFE":           CAFE_PROFILE,
    "RESTAURANT":     RESTAURANT_PROFILE,
    "CLOUD_KITCHEN":  CLOUD_KITCHEN_PROFILE,
    "GYM":            GYM_PROFILE,
}

# Keywords used to auto-detect category from a search query string.
CATEGORY_KEYWORDS: Dict[str, List[str]] = {
    "CAFE": [
        "cafe", "coffee", "bakery", "tea house", "tea shop", "bistro",
        "patisserie", "brew", "coffee shop", "bakers",
    ],
    "RESTAURANT": [
        "restaurant", "dhaba", "eatery", "diner", "dining", "food court",
        "hotel restaurant", "mess", "tiffin", "canteen",
    ],
    "CLOUD_KITCHEN": [
        "cloud kitchen", "dark kitchen", "ghost kitchen", "online kitchen",
        "virtual kitchen", "delivery kitchen",
    ],
    "GYM": [
        "gym", "fitness", "crossfit", "yoga", "pilates", "workout", "health club",
        "sports centre", "sports center", "aerobics", "zumba", "boxing",
    ],
}


def detect_category(query: str) -> str:
    """
    Infer a business category from a free-text search query.

    Returns one of: CAFE | RESTAURANT | CLOUD_KITCHEN | GYM | GENERIC
    """
    q = query.lower()
    # Longer / more specific terms first to avoid false matches
    for category in ["CLOUD_KITCHEN", "CAFE", "RESTAURANT", "GYM"]:
        if any(kw in q for kw in CATEGORY_KEYWORDS[category]):
            return category
    return "GENERIC"


# ===========================================================================
# 11. MAIN RESEARCH RUNNER
# ===========================================================================

_SITE_DOWN_TAGS = {
    "NO_WEBSITE", "NO_WEBSITE_LISTED_ON_MAPS", "WEBSITE_UNVERIFIED",
    "WEBSITE_NOT_FOUND", "WEBSITE_TIMEOUT", "WEBSITE_OFFLINE", "WEBSITE_PARKED",
}


def run_category_research(
    *,
    category: str,
    html_lower: str = "",
    page_text: str = "",
    soup=None,
    dev_opportunity: str = "",
) -> CategoryResearchResult:
    """
    Run all checks for a given category against a loaded page's content.

    Parameters
    ----------
    category        : Category key (e.g. "CAFE") — use detect_category() first.
    html_lower      : Full HTML content lowercased.
    page_text       : Visible text extracted by BeautifulSoup.
    soup            : BeautifulSoup object (may be None for offline sites).
    dev_opportunity : The Dev_Opportunity tag from the classifier.

    Returns
    -------
    CategoryResearchResult
    """
    result = CategoryResearchResult(category=category)
    profile = CATEGORY_REGISTRY.get(category)

    # No profile defined yet for this category — return empty result
    if profile is None:
        return result

    site_is_down = dev_opportunity.upper() in _SITE_DOWN_TAGS or not html_lower.strip()

    for key, fn in zip(profile.check_keys, profile.check_fns):
        if site_is_down:
            # If the site was not available to test, it was NOT_CHECKED.
            # Do NOT mark something NOT_FOUND unless it was actually checked.
            check = CheckResult(
                status=NOT_CHECKED,
                observation="",
                opportunity="Website unavailable for direct audit; pending public source / social verification",
            )
        else:
            try:
                check = fn(html_lower, page_text, soup)
            except Exception:
                check = CheckResult(
                    status=UNKNOWN,
                    observation="",
                    opportunity="Inconclusive audit check",
                )

        result.checks[key] = check

        label = key.replace("_", " ").title()
        if check.status == VERIFIED:
            result.verified.append(f"{label}: {check.observation}")
        elif check.status == NOT_FOUND:
            result.opportunities.append(check.opportunity)
        elif check.status == NOT_CHECKED:
            result.not_checked.append(label)
        else:  # UNKNOWN
            result.unknown_fields.append(label)

    return result


# ===========================================================================
# 12. SERIALISATION HELPERS
# ===========================================================================

def research_to_fields(res: CategoryResearchResult) -> Dict:
    """
    Flatten a CategoryResearchResult into columns for CSV / JSON export.

    Keys added
    ----------
    Business_Category     : str   detected category
    Category_Checks       : str   JSON-like key:status pairs  
    Verified_Info         : str   pipe-separated verified observations
    Website_Opportunities : str   pipe-separated improvement areas
    Unknown_Fields        : str   pipe-separated items that could not be verified
    """
    import json

    checks_summary = {k: v.status for k, v in res.checks.items()}

    # Include NOT_CHECKED note in opportunities if applicable so user sees status
    opps = list(res.opportunities)

    return {
        "Business_Category": res.category,
        "Category_Checks": json.dumps(checks_summary, ensure_ascii=False),
        "Verified_Info": " | ".join(res.verified) if res.verified else "None",
        "Website_Opportunities": " | ".join(opps) if opps else "None",
        "Unknown_Fields": " | ".join(res.unknown_fields + [f"Not Checked: {nc}" for nc in res.not_checked]) if (res.unknown_fields or res.not_checked) else "None",
    }

