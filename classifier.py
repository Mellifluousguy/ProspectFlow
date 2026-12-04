"""
classifier.py — Lead Qualification Engine for ProspectFlow
===========================================================

Pure, I/O-free classification logic.  Every public function in this
module is fully deterministic and unit-testable without a browser or
network connection.

Dev_Opportunity tag taxonomy (backward-compatible superset):
------------------------------------------------------------
  NO_WEBSITE_LISTED_ON_MAPS – No URL listed on Google Maps listing (or NO_WEBSITE legacy)
  WEBSITE_UNVERIFIED        – Missing Maps URL / inconclusive, requires manual review
  WEBSITE_NOT_FOUND         – Verified absence after additional check / DNS lookup fails
  WEBSITE_TIMEOUT           – URL present but consistently unreachable within timeout
  WEBSITE_OFFLINE           – Confirmed HTTP 4xx / 5xx on the homepage
  WEBSITE_PARKED            – Redirects to a registrar parking page or unrelated root domain
  NON_RESPONSIVE_SITE       – Site loads but lacks <meta name="viewport">
  POOR_USABILITY            – Responsive but exhibits ≥ 2 usability red flags
  SHOPIFY_STORE             – Shopify CMS detected
  OTHER_CMS_MIGRATION       – WordPress / Wix / Squarespace detected
  CUSTOM_MODERN             – Custom responsive site with no significant red flags

Confidence levels:
  HIGH   – Classification based on unambiguous, confirmed signals
  MEDIUM – Based on indirect or single signals; likely correct
  LOW    – Uncertain; manual review is recommended
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional


# ==============================================================================
# 1. CONSTANTS
# ==============================================================================

# Phrases that strongly indicate a registrar parking page or for-sale page.
# Checked against page title + visible body text (lowercase).
PARKED_DOMAIN_SIGNALS: List[str] = [
    # Explicit sale / parking language
    "this domain is for sale",
    "domain for sale",
    "buy this domain",
    "domain parking",
    "parked by",
    "parked domain",
    "this domain has been registered",
    # Known parking / registrar hostnames (matched against final URL host)
    "sedoparking.com",
    "sedo.com",
    "hugedomains.com",
    "dan.com",
    "afternic.com",
    "undeveloped.com",
    "bodis.com",
    "parkingcrew.net",
    "above.com",
    "domainsponsor.com",
    # Construction / placeholder language
    "this site is under construction",
    "coming soon",
    "website coming soon",
    "site coming soon",
    "under maintenance",
    "we are launching soon",
    "launching soon",
    "placeholder page",
]

# Hostnames of known domain registrar / parking providers.
# Matched against the *final* URL after all redirects.
PARKED_HOSTNAMES: List[str] = [
    "sedoparking.com",
    "sedo.com",
    "hugedomains.com",
    "dan.com",
    "afternic.com",
    "undeveloped.com",
    "bodis.com",
    "parkingcrew.net",
    "above.com",
    "domainsponsor.com",
    "godaddy.com",
    "namecheap.com",
    "bluehost.com",
]

# HTML / content patterns that count as usability red flags.
# When ≥ POOR_USABILITY_THRESHOLD flags are present, the site is tagged POOR_USABILITY.
POOR_USABILITY_THRESHOLD = 2

# How many years behind a copyright year must be to count as a usability flag.
STALE_COPYRIGHT_AGE_YEARS = 3

# Shopify HTML fingerprints (checked on lowercased full HTML).
SHOPIFY_INDICATORS: List[str] = [
    "cdn.shopify.com",
    "myshopify.com",
    "shopify.theme",
    "/cart.js",
    "shopify-section",
    "window.shopify",
    "shopifyanalytics",
]

# CMS signatures mapped to a human-readable label.
OTHER_CMS_SIGNATURES: dict = {
    "WordPress": ["wp-content", "wp-includes", "/wp-json/", "wordpress"],
    "Wix":       ["wix.com", "wixstatic.com", "_wix_", "wixcode"],
    "Squarespace": ["squarespace.com", "sqsp.net"],
    "Joomla":    ["joomla", "/components/com_", "option=com_"],
    "Drupal":    ["drupal", "sites/default/files"],
    "Blogger":   ["blogger.com", "blogspot.com"],
    "Webflow":   ["webflow.io", "webflow.com/css"],
}


# ==============================================================================
# 2. DATA CLASS
# ==============================================================================

@dataclass
class LeadClassification:
    """
    Immutable result of classifying a single audited website.

    Fields
    ------
    dev_opportunity : str
        The primary tag written to the Dev_Opportunity CSV column.
    confidence : str
        "HIGH", "MEDIUM", or "LOW".
    needs_manual_review : bool
        True when confidence is LOW — signals that a human should verify.
    audit_notes : str
        Human-readable, pipe-separated explanation for the classification.
    """

    dev_opportunity: str = "CUSTOM_MODERN"
    confidence: str = "HIGH"
    needs_manual_review: bool = False
    audit_notes: str = ""
    _notes_parts: List[str] = field(default_factory=list, repr=False, compare=False)

    # ------------------------------------------------------------------
    # Convenience builder helpers
    # ------------------------------------------------------------------

    def _set(
        self,
        dev_opportunity: str,
        confidence: str,
        *note_parts: str,
    ) -> "LeadClassification":
        """Return a new LeadClassification with the given values."""
        all_notes = list(self._notes_parts) + list(note_parts)
        audit_notes = " | ".join(p for p in all_notes if p)
        return LeadClassification(
            dev_opportunity=dev_opportunity,
            confidence=confidence,
            needs_manual_review=(confidence == "LOW"),
            audit_notes=audit_notes,
            _notes_parts=all_notes,
        )

    def add_note(self, note: str) -> "LeadClassification":
        """Append an informational note without changing the classification."""
        new_parts = list(self._notes_parts) + [note]
        return LeadClassification(
            dev_opportunity=self.dev_opportunity,
            confidence=self.confidence,
            needs_manual_review=self.needs_manual_review,
            audit_notes=" | ".join(p for p in new_parts if p),
            _notes_parts=new_parts,
        )


# ==============================================================================
# 3. PARKED DOMAIN DETECTION
# ==============================================================================

def is_parked_domain(
    page_text_lower: str,
    page_title_lower: str,
    final_url: str,
    original_url: str,
) -> tuple[bool, str]:
    """
    Detect whether a website is a registrar parking page or an unrelated redirect.

    Parameters
    ----------
    page_text_lower : str
        Visible body text of the loaded page, lowercased.
    page_title_lower : str
        <title> tag content, lowercased.
    final_url : str
        The URL that Playwright actually landed on after all redirects.
    original_url : str
        The URL scraped from Google Maps.

    Returns
    -------
    (is_parked: bool, reason: str)
    """
    combined = page_title_lower + " " + page_text_lower

    matched_signals: List[str] = [
        sig for sig in PARKED_DOMAIN_SIGNALS if sig in combined
    ]

    # Check if final hostname belongs to a known parking provider
    final_host = _extract_host(final_url)
    parking_host_hit = any(
        parked in final_host for parked in PARKED_HOSTNAMES
    )

    # Check for domain hijack: redirect to a completely different root domain
    redirect_to_unrelated = _is_unrelated_redirect(original_url, final_url)

    if len(matched_signals) >= 2 or parking_host_hit:
        return True, f"parking signals: {matched_signals[:3]} | final_host={final_host}"

    if len(matched_signals) == 1:
        # Single weak signal — still mark as parked but with note
        return True, f"weak parking signal: {matched_signals[0]} | final_host={final_host}"

    if redirect_to_unrelated:
        return True, f"redirected to unrelated domain: {final_host} (original: {_extract_host(original_url)})"
    return False, ""


def _extract_host(url: str) -> str:
    """Return the bare hostname (no www, no port) from a URL string."""
    if not url:
        return ""
    try:
        import urllib.parse
        parsed = urllib.parse.urlparse(url if "://" in url else f"https://{url}")
        host = parsed.netloc.lower().split(":")[0]
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return url.lower()


def _is_unrelated_redirect(original_url: str, final_url: str) -> bool:
    """
    Return True if the final URL's root domain is completely different from the
    original URL's root domain and the final URL is not on a known CDN / proxy.
    """
    orig_host = _extract_host(original_url)
    final_host = _extract_host(final_url)

    if not orig_host or not final_host:
        return False
    if orig_host == final_host:
        return False

    # Allow www-only or subdomain differences on the same root
    orig_root = _root_domain(orig_host)
    final_root = _root_domain(final_host)

    # If roots match, it's just a subdomain redirect — that's fine
    if orig_root == final_root:
        return False

    # Ignore well-known CDN / redirect intermediaries
    passthrough_hosts = {"bit.ly", "t.co", "goo.gl", "ow.ly", "tinyurl.com"}
    if final_root in passthrough_hosts:
        return False

    return True


def _root_domain(host: str) -> str:
    """Extract the registrable root domain (last two labels)."""
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


# ==============================================================================
# 4. USABILITY RED-FLAG DETECTION
# ==============================================================================

def count_usability_flags(
    html_lower: str,
    soup,  # BeautifulSoup object — typed as Any to avoid import at module level
    final_url: str,
    page_text: str,
) -> tuple[int, List[str]]:
    """
    Count usability red flags present on a fully loaded page.

    Returns
    -------
    (flag_count: int, flag_descriptions: List[str])
    """
    flags: List[str] = []

    # Flag 1 — Flash / ActiveX / legacy plugins
    if any(sig in html_lower for sig in ["<object", "<embed", "swfobject", "activexobject"]):
        flags.append("legacy plugin (Flash/ActiveX)")

    # Flag 2 — Table-based layout (table as top-level layout container, not data tables)
    if _has_table_layout(soup):
        flags.append("table-based layout")

    # Flag 3 — No HTTPS
    if final_url.startswith("http://"):
        flags.append("no HTTPS")

    # Flag 4 — Stale copyright year
    stale_year = _detect_stale_copyright(page_text)
    if stale_year:
        flags.append(f"stale copyright year ({stale_year})")

    # Flag 5 — No contact info on homepage
    if _has_no_contact_info(html_lower, soup):
        flags.append("no contact info on homepage")

    # Flag 6 — Very small page (likely a placeholder / stub)
    text_stripped = page_text.strip()
    if len(text_stripped) < 200:
        flags.append("very thin content (<200 chars)")

    return len(flags), flags


def _has_table_layout(soup) -> bool:
    """
    Heuristic: page likely uses tables for layout if the body's direct or
    second-level children contain a <table> (and there are few semantic tags).
    """
    if soup is None:
        return False
    body = soup.find("body")
    if not body:
        return False
    # Look for tables that are direct or near-direct children of body
    top_tables = body.find_all("table", recursive=True)
    semantic_tags = body.find_all(["header", "nav", "main", "section", "article", "aside", "footer"])
    if top_tables and not semantic_tags:
        return True
    return False


def _detect_stale_copyright(page_text: str) -> Optional[int]:
    """
    Return the copyright year if it is STALE_COPYRIGHT_AGE_YEARS or more
    behind the current year, otherwise None.
    """
    import datetime
    current_year = datetime.datetime.now().year
    matches = re.findall(r'(?:©|copyright)\s*(?:&copy;)?\s*(\d{4})', page_text, re.IGNORECASE)
    for m in matches:
        year = int(m)
        if 1990 < year <= current_year and (current_year - year) >= STALE_COPYRIGHT_AGE_YEARS:
            return year
    return None


def _has_no_contact_info(html_lower: str, soup) -> bool:
    """
    Return True if the homepage contains no detectable phone, email, or contact link.
    """
    # Phone-like digit sequences
    if re.search(r'\b\d{5,}\b', html_lower):
        return False
    # Email pattern
    if re.search(r'[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}', html_lower):
        return False
    # Contact / WhatsApp links
    if re.search(r'href=["\'](?:mailto:|tel:|whatsapp:)', html_lower):
        return False
    # Text cues
    contact_cues = ["contact us", "get in touch", "reach us", "write to us", "call us"]
    if any(cue in html_lower for cue in contact_cues):
        return False
    return True


# ==============================================================================
# 5. CMS DETECTION (pure — reused from main.py logic, now testable)
# ==============================================================================

def detect_cms(html_lower: str) -> Optional[str]:
    """
    Detect the CMS / framework from lowercased HTML.
    Returns the CMS name string or None.
    Priority: Shopify > others in alphabetical order of definition.
    """
    if any(sig in html_lower for sig in SHOPIFY_INDICATORS):
        return "Shopify"
    for cms_name, signatures in OTHER_CMS_SIGNATURES.items():
        if any(sig in html_lower for sig in signatures):
            return cms_name
    return None


# ==============================================================================
# 6. MAIN CLASSIFIER — classify_website_result()
# ==============================================================================

def classify_website_result(
    *,
    website_url: Optional[str],
    # --- Verification & DNS probe results ---
    verification_performed: bool = False,
    verified_no_website: bool = False,
    dns_failed: bool = False,
    timed_out: bool = False,
    timed_out_on_retry: bool = False,
    http_status: Optional[int] = None,
    # --- Content analysis ---
    has_viewport: Optional[bool] = None,
    is_shopify: bool = False,
    detected_cms: Optional[str] = None,
    is_parked: bool = False,
    parked_reason: str = "",
    usability_flag_count: int = 0,
    usability_flags: Optional[List[str]] = None,
    # --- Extra context ---
    exception_name: str = "",
) -> LeadClassification:
    """
    Classify a single website audit result into a ``LeadClassification``.

    This function is **pure** — no I/O, no side effects. Pass in the
    structured probe results gathered by ``audit_single_website()`` and
    get back a fully populated ``LeadClassification``.
    """
    flags = usability_flags or []
    base = LeadClassification()  # default: CUSTOM_MODERN / HIGH

    # ------------------------------------------------------------------
    # Case 1 — No URL listed on Google Maps
    # ------------------------------------------------------------------
    if not website_url or str(website_url).strip().upper() in ("", "N/A", "NONE", "NULL", "NAN"):
        if verification_performed and verified_no_website:
            return base._set(
                "WEBSITE_NOT_FOUND", "HIGH",
                "Verified no website exists after additional verification",
            )
        # Missing on Maps is NOT proof of non-existence -> LOW confidence, manual review required
        return LeadClassification(
            dev_opportunity="NO_WEBSITE_LISTED_ON_MAPS",
            confidence="LOW",
            needs_manual_review=True,
            audit_notes="No website listed on Google Maps; existence unverified (manual review required)",
            _notes_parts=["No website listed on Google Maps; existence unverified (manual review required)"],
        )

    # ------------------------------------------------------------------
    # Case 2 — DNS resolution failure (NXDOMAIN / network unreachable)
    # ------------------------------------------------------------------
    if dns_failed:
        return base._set(
            "WEBSITE_NOT_FOUND", "HIGH",
            f"DNS lookup failed for {website_url} — domain does not resolve",
        )

    # ------------------------------------------------------------------
    # Case 3 — Persistent timeout (both attempts)
    # ------------------------------------------------------------------
    if timed_out and timed_out_on_retry:
        return base._set(
            "WEBSITE_TIMEOUT", "MEDIUM",
            f"Page timed out on both attempts ({website_url}). May be temporarily slow or blocked.",
        )

    # ------------------------------------------------------------------
    # Case 4 — Single timeout only (transient)
    # ------------------------------------------------------------------
    if timed_out and not timed_out_on_retry:
        # Retry succeeded — carry on with content analysis below.
        # We add a note but do not change the final classification.
        base = base.add_note("First load attempt timed out; retry succeeded")

    # ------------------------------------------------------------------
    # Case 5 — HTTP error (4xx / 5xx) confirmed
    # ------------------------------------------------------------------
    if http_status is not None and http_status >= 400:
        confidence = "HIGH" if http_status in (404, 410, 500, 503) else "MEDIUM"
        return base._set(
            "WEBSITE_OFFLINE", confidence,
            f"HTTP {http_status} returned by server — site is broken or down",
        )

    # ------------------------------------------------------------------
    # Case 6 — Unhandled exception but no structured info
    # ------------------------------------------------------------------
    if exception_name and http_status is None and not timed_out:
        # Unknown error — classify conservatively
        return base._set(
            "WEBSITE_TIMEOUT", "LOW",
            f"Unexpected error during audit ({exception_name}) — manual verification needed",
        )

    # ------------------------------------------------------------------
    # Case 7 — Parked / redirect to unrelated domain
    # ------------------------------------------------------------------
    if is_parked:
        # "parking signals:" prefix → multiple strong signals confirmed → HIGH
        # "redirected to unrelated" → structural redirect confirmed → HIGH
        # "weak parking signal:" prefix → single soft signal → MEDIUM
        if parked_reason.startswith("parking signals") or parked_reason.startswith("redirected"):
            confidence = "HIGH"
        else:
            confidence = "MEDIUM"
        return base._set(
            "WEBSITE_PARKED", confidence,
            f"Site appears to be parked or redirected: {parked_reason}",
        )

    # ------------------------------------------------------------------
    # From here on the page loaded successfully (HTTP 2xx / 3xx→2xx)
    # ------------------------------------------------------------------

    # Case 8 — No <meta viewport>  →  not mobile-friendly
    if not has_viewport:
        return base._set(
            "NON_RESPONSIVE_SITE", "HIGH",
            "Missing <meta name='viewport'> — not mobile-optimized",
        )

    # Case 9 — Shopify store
    if is_shopify:
        cls = base._set("SHOPIFY_STORE", "HIGH", "Shopify CMS detected in HTML/JS")
        if flags:
            cls = cls.add_note(f"usability flags: {', '.join(flags)}")
        return cls

    # Case 10 — Other CMS (WordPress, Wix, etc.)
    if detected_cms:
        cls = base._set(
            "OTHER_CMS_MIGRATION", "HIGH",
            f"{detected_cms} CMS detected — migration/rebuild opportunity",
        )
        if flags:
            cls = cls.add_note(f"usability flags: {', '.join(flags)}")
        return cls

    # Case 11 — Responsive but poor usability
    if usability_flag_count >= POOR_USABILITY_THRESHOLD:
        return base._set(
            "POOR_USABILITY", "MEDIUM",
            f"{usability_flag_count} usability issues: {', '.join(flags)}",
        )

    # Case 12 — Single usability flag (not enough to downgrade, but note it)
    if usability_flag_count == 1:
        base = base.add_note(f"minor usability flag: {flags[0]}")

    # Case 13 — All good
    return base._set("CUSTOM_MODERN", "HIGH", "Modern responsive site — no major issues detected")


# ==============================================================================
# 7. BACKWARD-COMPAT HELPERS
# ==============================================================================

# Maps new fine-grained tags back to the original two-bucket groups so that
# existing outreach filters and downstream tools are not broken.
LEGACY_TAG_MAP: dict = {
    "NO_WEBSITE_LISTED_ON_MAPS": "NO_WEBSITE",
    "WEBSITE_UNVERIFIED":        "NO_WEBSITE",
    "WEBSITE_NOT_FOUND":         "WEBSITE_OFFLINE",
    "WEBSITE_TIMEOUT":           "WEBSITE_OFFLINE",
    "WEBSITE_PARKED":            "WEBSITE_OFFLINE",
    "POOR_USABILITY":            "NON_RESPONSIVE_SITE",
}


def to_legacy_tag(dev_opportunity: str) -> str:
    """
    Map a new fine-grained tag to its closest legacy equivalent.
    Returns the tag unchanged if it was already a legacy tag.
    """
    return LEGACY_TAG_MAP.get(dev_opportunity, dev_opportunity)
