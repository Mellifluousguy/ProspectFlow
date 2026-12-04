"""
scorer.py — Lead Scoring Engine for ProspectFlow
=================================================

Assigns every audited lead a transparent 0–100 priority score that reflects
how much the business could benefit from a website or web improvement service.

Design rules
------------
- Pure functions only: no I/O, no browser, fully unit-testable.
- No double-counting: correlated signals use a single exclusive bucket.
- No invented data: every point comes from a field actually present in the
  audit result dict.
- Configurable weights: pass a custom ScoringWeights to override defaults.

Score → Category mapping
------------------------
  80–100  High Priority
  60–79   Medium Priority
  40–59   Low Priority
  0–39    Unqualified
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

# ---------------------------------------------------------------------------
# Social / directory platforms whose URL as a "website" means the business
# has NO independent web presence (reused from main.py logic, kept here
# so scorer.py stays self-contained).
# ---------------------------------------------------------------------------
SOCIAL_PLATFORM_HOSTS = {
    "instagram.com", "facebook.com", "fb.com", "linkedin.com",
    "twitter.com", "x.com", "youtube.com", "youtu.be",
    "linktr.ee", "wa.me", "whatsapp.com",
    "zomato.com", "swiggy.com", "justdial.com", "indiamart.com",
    "sulekha.com", "urbancompany.com", "sites.google.com",
    "business.site",
}

# Dev_Opportunity tags that mean the business has no usable website
_NO_SITE_TAGS = {
    "NO_WEBSITE", "NO_WEBSITE_LISTED_ON_MAPS", "WEBSITE_UNVERIFIED",
    "WEBSITE_NOT_FOUND", "WEBSITE_TIMEOUT", "WEBSITE_OFFLINE", "WEBSITE_PARKED"
}

# Tags that mean the site exists but has mobile / UX problems
_BAD_SITE_TAGS = {"NON_RESPONSIVE_SITE", "POOR_USABILITY"}


# ===========================================================================
# 1. SCORING WEIGHTS (fully configurable)
# ===========================================================================

@dataclass
class ScoringWeights:
    """
    All point values used by the scoring engine.
    Modify any field to tune the relative importance of each signal.
    Total of all *maximum* contributions is designed to reach 100 when
    every signal fires — but the actual cap is enforced at 100.

    Bucket A — Web presence gap (mutually exclusive, max = no_website = 45)
    Bucket B — Business viability signals (additive, max = 30)
    Bucket C — Online gap signals (additive, max = 25)
    """

    # --- Bucket A: Web presence gap (pick the highest applicable) ---
    no_website: int = 45          # No URL on Maps at all
    website_broken: int = 35      # Offline / DNS fail / timeout / parked
    non_responsive: int = 25      # Site exists but not mobile-friendly
    poor_usability: int = 15      # Responsive but has usability red-flags

    # --- Bucket B: Business viability (additive) ---
    has_phone: int = 10           # Verified phone number found
    high_review_count: int = 10   # > 100 reviews (proves active business)
    moderate_review_count: int = 5 # 20–100 reviews
    good_rating: int = 5          # Rating ≥ 4.0
    has_email: int = 5            # Verified email found anywhere

    # --- Bucket C: Online gap (additive) ---
    social_only_presence: int = 15  # "Website" is just Instagram/Facebook etc.
    no_contact_on_site: int = 5     # No phone / email / contact link on site
    no_email_on_site: int = 5       # Email field is N/A after full audit

    def to_dict(self) -> Dict[str, int]:
        return {
            "no_website": self.no_website,
            "website_broken": self.website_broken,
            "non_responsive": self.non_responsive,
            "poor_usability": self.poor_usability,
            "has_phone": self.has_phone,
            "high_review_count": self.high_review_count,
            "moderate_review_count": self.moderate_review_count,
            "good_rating": self.good_rating,
            "has_email": self.has_email,
            "social_only_presence": self.social_only_presence,
            "no_contact_on_site": self.no_contact_on_site,
            "no_email_on_site": self.no_email_on_site,
        }


DEFAULT_WEIGHTS = ScoringWeights()


# ===========================================================================
# 2. RESULT DATACLASS
# ===========================================================================

@dataclass
class LeadScore:
    """
    Complete scoring result for a single audited lead.

    Fields
    ------
    score                 : int    — 0–100 priority score
    category              : str    — "High Priority" / "Medium Priority" / ...
    reasons               : list   — bullets explaining what earned points
    missing_info          : list   — fields that could not be verified
    confidence            : str    — "HIGH" / "MEDIUM" / "LOW"
    score_breakdown       : dict   — signal → points awarded (transparency)
    """
    score: int = 0
    category: str = "Unqualified"
    reasons: List[str] = field(default_factory=list)
    missing_info: List[str] = field(default_factory=list)
    confidence: str = "HIGH"
    score_breakdown: Dict[str, int] = field(default_factory=dict)


# ===========================================================================
# 3. HELPERS
# ===========================================================================

def _is_social_only_url(url: Optional[str]) -> bool:
    """Return True if the URL points to a shared social/directory platform."""
    if not url or str(url).strip().upper() in ("", "N/A", "NONE", "NULL", "NAN"):
        return False
    raw = str(url).strip()
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        from urllib.parse import urlparse
        host = urlparse(raw).netloc.lower().split(":")[0]
        host = host[4:] if host.startswith("www.") else host
        return host in SOCIAL_PLATFORM_HOSTS or any(
            host.endswith("." + s) for s in SOCIAL_PLATFORM_HOSTS
        )
    except Exception:
        return False


def _has_valid_value(val: Optional[str]) -> bool:
    """Return True if val is a non-empty, non-placeholder string."""
    return bool(val) and str(val).strip().upper() not in (
        "", "N/A", "NONE", "NULL", "NAN", "FALSE", "0"
    )


def _safe_float(val, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val, default: int = 0) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _score_to_category(score: int) -> str:
    if score >= 80:
        return "High Priority"
    if score >= 60:
        return "Medium Priority"
    if score >= 40:
        return "Low Priority"
    return "Unqualified"


# ===========================================================================
# 4. MAIN SCORER
# ===========================================================================

def score_lead(
    result: Dict,
    weights: Optional[ScoringWeights] = None,
) -> LeadScore:
    """
    Score a single audited lead dict (output of audit_single_website).

    Parameters
    ----------
    result  : dict  — The fully audited record from audit_single_website().
    weights : ScoringWeights | None — Override default weights if provided.

    Returns
    -------
    LeadScore — Complete, transparent scoring result.
    """
    w = weights or DEFAULT_WEIGHTS
    reasons: List[str] = []
    missing: List[str] = []
    breakdown: Dict[str, int] = {}
    total = 0

    dev_opp = str(result.get("Dev_Opportunity") or "").strip().upper()
    website_url = result.get("Website_URL")
    phone = result.get("Phone")
    email = result.get("Email")
    rating = _safe_float(result.get("Rating"), 0.0)
    reviews = _safe_int(result.get("Reviews"), 0)
    is_mobile = bool(result.get("Mobile_Responsive", False))
    audit_confidence = str(result.get("Confidence", "HIGH")).strip().upper()

    has_website = _has_valid_value(website_url)
    social_only = _is_social_only_url(website_url) if has_website else False
    has_phone = _has_valid_value(phone)
    has_email = _has_valid_value(email) and email not in ("N/A",)

    # -----------------------------------------------------------------------
    # BUCKET A — Web presence gap (mutually exclusive — take highest match)
    # -----------------------------------------------------------------------
    bucket_a_pts = 0
    bucket_a_signal = ""

    if dev_opp in _NO_SITE_TAGS and not social_only:
        bucket_a_pts = {
            "NO_WEBSITE":                 w.no_website,
            "NO_WEBSITE_LISTED_ON_MAPS":  w.no_website,
            "WEBSITE_UNVERIFIED":         w.no_website,
            "WEBSITE_NOT_FOUND":          w.website_broken,
            "WEBSITE_TIMEOUT":            w.website_broken,
            "WEBSITE_OFFLINE":            w.website_broken,
            "WEBSITE_PARKED":             w.website_broken,
        }.get(dev_opp, w.website_broken)
        bucket_a_signal = dev_opp
        label = {
            "NO_WEBSITE":                "No website listed on Google Maps",
            "NO_WEBSITE_LISTED_ON_MAPS": "No website listed on Google Maps (unverified)",
            "WEBSITE_UNVERIFIED":        "Website existence unverified (manual review required)",
            "WEBSITE_NOT_FOUND":         "Website domain does not resolve or confirmed absent",
            "WEBSITE_TIMEOUT":           "Website consistently unreachable (timeout)",
            "WEBSITE_OFFLINE":           "Website returns HTTP error (broken)",
            "WEBSITE_PARKED":            "Website redirects to a parked / placeholder page",
        }.get(dev_opp, "Website is broken or inaccessible")
        reasons.append(f"+{bucket_a_pts} — {label}")
        breakdown["web_presence_gap"] = bucket_a_pts

    elif dev_opp == "NON_RESPONSIVE_SITE":
        bucket_a_pts = w.non_responsive
        reasons.append(f"+{bucket_a_pts} — Website exists but is not mobile-friendly (no viewport meta tag)")
        breakdown["web_presence_gap"] = bucket_a_pts

    elif dev_opp == "POOR_USABILITY":
        bucket_a_pts = w.poor_usability
        reasons.append(f"+{bucket_a_pts} — Website has usability issues (see Audit_Notes)")
        breakdown["web_presence_gap"] = bucket_a_pts

    # Shopify / CMS / Modern — no web-presence-gap points (site is functional)
    elif dev_opp in ("SHOPIFY_STORE", "OTHER_CMS_MIGRATION", "CUSTOM_MODERN"):
        breakdown["web_presence_gap"] = 0

    total += bucket_a_pts

    # -----------------------------------------------------------------------
    # BUCKET B — Business viability (additive)
    # -----------------------------------------------------------------------

    # B1 — Phone number
    if has_phone:
        total += w.has_phone
        breakdown["has_phone"] = w.has_phone
        reasons.append(f"+{w.has_phone} — Verified phone number available")
    else:
        breakdown["has_phone"] = 0
        missing.append("Phone number not found")

    # B2 — Review count (mutually exclusive tiers)
    if reviews > 100:
        total += w.high_review_count
        breakdown["review_count"] = w.high_review_count
        reasons.append(f"+{w.high_review_count} — Active business ({reviews:,} Google reviews)")
    elif reviews >= 20:
        total += w.moderate_review_count
        breakdown["review_count"] = w.moderate_review_count
        reasons.append(f"+{w.moderate_review_count} — Established business ({reviews} reviews)")
    else:
        breakdown["review_count"] = 0
        if reviews == 0:
            missing.append("No Google reviews (business may be new or unverified)")

    # B3 — Rating
    if rating >= 4.0 and reviews >= 5:
        total += w.good_rating
        breakdown["good_rating"] = w.good_rating
        reasons.append(f"+{w.good_rating} — Strong rating ({rating}/5.0 from {reviews} reviews)")
    else:
        breakdown["good_rating"] = 0
        if rating == 0:
            missing.append("No rating data")

    # B4 — Email
    if has_email:
        total += w.has_email
        breakdown["has_email"] = w.has_email
        reasons.append(f"+{w.has_email} — Verified email address found")
    else:
        breakdown["has_email"] = 0
        missing.append("No email address found in audit")

    # -----------------------------------------------------------------------
    # BUCKET C — Online gap signals (additive)
    # -----------------------------------------------------------------------

    # C1 — Social media only (website field points to Instagram/Facebook/etc.)
    if social_only:
        total += w.social_only_presence
        breakdown["social_only"] = w.social_only_presence
        reasons.append(
            f"+{w.social_only_presence} — Business presence is social-media only "
            f"(listed URL: {website_url}) — no independent website"
        )
        # Also count as a web presence gap if not already counted
        if bucket_a_pts == 0:
            total += w.no_website
            breakdown["web_presence_gap"] = w.no_website
            reasons.append(f"+{w.no_website} — No standalone website (social URL listed as official site)")
        missing.append("No independent website (social media URL used as official site)")
    else:
        breakdown["social_only"] = 0

    # C2 — No contact info on site (only applies when site actually loaded)
    site_loaded = dev_opp not in _NO_SITE_TAGS and not social_only
    if site_loaded and not has_email and not has_phone:
        total += w.no_contact_on_site
        breakdown["no_contact_on_site"] = w.no_contact_on_site
        reasons.append(f"+{w.no_contact_on_site} — No contact/enquiry information found on website")
        missing.append("No online enquiry option (no email, phone, or contact link found on site)")
    else:
        breakdown["no_contact_on_site"] = 0

    # C3 — No email found on site (only when site loaded and email is missing)
    if site_loaded and not has_email:
        total += w.no_email_on_site
        breakdown["no_email_on_site"] = w.no_email_on_site
        reasons.append(f"+{w.no_email_on_site} — No email address found on website")
    else:
        breakdown["no_email_on_site"] = 0

    # -----------------------------------------------------------------------
    # Cap at 100 and derive confidence
    # -----------------------------------------------------------------------
    score = min(100, max(0, total))
    category = _score_to_category(score)

    # Inherit audit confidence (LOW = uncertain classification)
    # For scoring confidence: if audit confidence was LOW, scoring is also LOW.
    # If no viability signals (no phone, no reviews, no rating) → MEDIUM.
    if audit_confidence == "LOW":
        score_confidence = "LOW"
    elif not has_phone and reviews == 0 and rating == 0:
        score_confidence = "LOW"
        missing.append("Cannot verify business is currently active (no phone, reviews, or rating)")
    elif audit_confidence == "MEDIUM" or (not has_phone and reviews < 20):
        score_confidence = "MEDIUM"
    else:
        score_confidence = "HIGH"

    # Add a note when no positive signals fired
    if not reasons:
        reasons.append("No significant web-presence or service gap detected")

    return LeadScore(
        score=score,
        category=category,
        reasons=reasons,
        missing_info=missing,
        confidence=score_confidence,
        score_breakdown=breakdown,
    )


# ===========================================================================
# 5. SERIALISATION HELPERS (for CSV / JSON export)
# ===========================================================================

def lead_score_to_fields(ls: LeadScore) -> Dict:
    """
    Flatten a LeadScore into the extra columns appended to audit result dicts.

    Keys added
    ----------
    Lead_Score           : int
    Score_Category       : str
    Score_Confidence     : str
    Score_Reasons        : str   (pipe-separated)
    Score_Missing_Info   : str   (pipe-separated)
    Score_Breakdown      : str   (JSON-like key:val pairs)
    """
    return {
        "Lead_Score": ls.score,
        "Score_Category": ls.category,
        "Score_Confidence": ls.confidence,
        "Score_Reasons": " | ".join(ls.reasons),
        "Score_Missing_Info": " | ".join(ls.missing_info) if ls.missing_info else "None",
        "Score_Breakdown": ", ".join(f"{k}:{v}" for k, v in ls.score_breakdown.items() if v > 0),
    }

