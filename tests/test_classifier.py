"""
tests/test_classifier.py
========================

Unit tests for the ProspectFlow lead qualification engine (classifier.py).

Run from the project root:
    python -m pytest tests/ -v
  or without pytest:
    python -m unittest discover -s tests -v
"""

import sys
import os
import unittest

# ---------------------------------------------------------------------------
# Make the project root importable regardless of how the tests are invoked.
# ---------------------------------------------------------------------------
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from classifier import (
    LeadClassification,
    classify_website_result,
    count_usability_flags,
    detect_cms,
    is_parked_domain,
    to_legacy_tag,
    POOR_USABILITY_THRESHOLD,
)


# ===========================================================================
# Helper
# ===========================================================================

def _classify(**kwargs) -> LeadClassification:
    """Thin wrapper so tests are concise."""
    return classify_website_result(**kwargs)


# ===========================================================================
# 1. NO_WEBSITE & MISSING MAPS LISTING
# ===========================================================================

class TestNoWebsite(unittest.TestCase):

    def test_none_url_gives_unverified_maps_listing(self):
        cls = _classify(website_url=None)
        self.assertEqual(cls.dev_opportunity, "NO_WEBSITE_LISTED_ON_MAPS")
        self.assertEqual(cls.confidence, "LOW")
        self.assertTrue(cls.needs_manual_review)

    def test_empty_string_url(self):
        cls = _classify(website_url="")
        self.assertEqual(cls.dev_opportunity, "NO_WEBSITE_LISTED_ON_MAPS")
        self.assertEqual(cls.confidence, "LOW")
        self.assertTrue(cls.needs_manual_review)

    def test_na_placeholder(self):
        for placeholder in ("N/A", "n/a", "NONE", "NULL", "NAN"):
            with self.subTest(placeholder=placeholder):
                cls = _classify(website_url=placeholder)
                self.assertEqual(cls.dev_opportunity, "NO_WEBSITE_LISTED_ON_MAPS")
                self.assertEqual(cls.confidence, "LOW")
                self.assertTrue(cls.needs_manual_review)

    def test_verified_no_website(self):
        cls = _classify(website_url=None, verification_performed=True, verified_no_website=True)
        self.assertEqual(cls.dev_opportunity, "WEBSITE_NOT_FOUND")
        self.assertEqual(cls.confidence, "HIGH")
        self.assertFalse(cls.needs_manual_review)


# ===========================================================================
# 2. WEBSITE_NOT_FOUND (DNS failure)
# ===========================================================================

class TestWebsiteNotFound(unittest.TestCase):

    def test_dns_failure_gives_not_found(self):
        cls = _classify(website_url="http://nonexistent-domain-xyz.com", dns_failed=True)
        self.assertEqual(cls.dev_opportunity, "WEBSITE_NOT_FOUND")
        self.assertEqual(cls.confidence, "HIGH")
        self.assertFalse(cls.needs_manual_review)

    def test_dns_failure_note_mentions_dns(self):
        cls = _classify(website_url="http://dead-domain.in", dns_failed=True)
        self.assertIn("DNS", cls.audit_notes)

    def test_dns_failure_takes_priority_over_timeout(self):
        """DNS failure is more specific than a timeout; it should win."""
        cls = _classify(website_url="http://dead.example.com", dns_failed=True, timed_out=True)
        self.assertEqual(cls.dev_opportunity, "WEBSITE_NOT_FOUND")


# ===========================================================================
# 3. WEBSITE_TIMEOUT (persistent)
# ===========================================================================

class TestWebsiteTimeout(unittest.TestCase):

    def test_both_timeouts_gives_timeout_tag(self):
        cls = _classify(website_url="http://slow-site.com", timed_out=True, timed_out_on_retry=True)
        self.assertEqual(cls.dev_opportunity, "WEBSITE_TIMEOUT")
        self.assertEqual(cls.confidence, "MEDIUM")

    def test_single_timeout_then_success_adds_note(self):
        """When only the first attempt times out but retry succeeds, the site is NOT tagged TIMEOUT."""
        cls = _classify(
            website_url="http://intermittent-site.com",
            timed_out=True,
            timed_out_on_retry=False,
            has_viewport=True,
        )
        # Should fall through to content-based classification
        self.assertNotEqual(cls.dev_opportunity, "WEBSITE_TIMEOUT")
        # The note should mention the first timeout
        self.assertIn("timed out", cls.audit_notes.lower())


# ===========================================================================
# 4. WEBSITE_OFFLINE (confirmed HTTP error)
# ===========================================================================

class TestWebsiteOffline(unittest.TestCase):

    def test_404_gives_offline_high(self):
        cls = _classify(website_url="http://example.com", http_status=404)
        self.assertEqual(cls.dev_opportunity, "WEBSITE_OFFLINE")
        self.assertEqual(cls.confidence, "HIGH")

    def test_500_gives_offline_high(self):
        cls = _classify(website_url="http://example.com", http_status=500)
        self.assertEqual(cls.dev_opportunity, "WEBSITE_OFFLINE")
        self.assertEqual(cls.confidence, "HIGH")

    def test_503_gives_offline_high(self):
        cls = _classify(website_url="http://example.com", http_status=503)
        self.assertEqual(cls.dev_opportunity, "WEBSITE_OFFLINE")
        self.assertEqual(cls.confidence, "HIGH")

    def test_401_gives_offline_medium(self):
        """401 is an HTTP error but not a "site is broken" signal — medium confidence."""
        cls = _classify(website_url="http://example.com", http_status=401)
        self.assertEqual(cls.dev_opportunity, "WEBSITE_OFFLINE")
        self.assertEqual(cls.confidence, "MEDIUM")

    def test_200_does_not_give_offline(self):
        cls = _classify(website_url="http://example.com", http_status=200, has_viewport=True)
        self.assertNotEqual(cls.dev_opportunity, "WEBSITE_OFFLINE")

    def test_timeout_does_not_give_offline(self):
        """A timeout alone must NOT produce WEBSITE_OFFLINE."""
        cls = _classify(website_url="http://example.com", timed_out=True, timed_out_on_retry=True)
        self.assertNotEqual(cls.dev_opportunity, "WEBSITE_OFFLINE")


# ===========================================================================
# 5. WEBSITE_PARKED
# ===========================================================================

class TestWebsiteParked(unittest.TestCase):

    def test_parked_flag_gives_parked_tag(self):
        cls = _classify(
            website_url="http://example.com",
            is_parked=True,
            parked_reason="parking signals: ['domain for sale'] | final_host=sedoparking.com",
        )
        self.assertEqual(cls.dev_opportunity, "WEBSITE_PARKED")

    def test_parked_takes_priority_over_viewport(self):
        """A parked domain with a viewport tag is still parked, not NON_RESPONSIVE_SITE."""
        cls = _classify(
            website_url="http://example.com",
            is_parked=True,
            parked_reason="parking signals: ['buy this domain']",
            has_viewport=False,
        )
        self.assertEqual(cls.dev_opportunity, "WEBSITE_PARKED")

    def test_parked_confidence_high_on_strong_signal(self):
        cls = _classify(
            website_url="http://example.com",
            is_parked=True,
            parked_reason="parking signals: ['domain for sale', 'parked by'] | final_host=sedo.com",
        )
        self.assertEqual(cls.confidence, "HIGH")

    def test_parked_confidence_medium_on_weak_signal(self):
        cls = _classify(
            website_url="http://example.com",
            is_parked=True,
            parked_reason="weak parking signal: coming soon | final_host=example.com",
        )
        self.assertEqual(cls.confidence, "MEDIUM")

    def test_is_parked_domain_detects_parked_page(self):
        is_p, reason = is_parked_domain(
            page_text_lower="this domain is for sale buy this domain",
            page_title_lower="domain for sale",
            final_url="http://sedoparking.com/example",
            original_url="http://example.com",
        )
        self.assertTrue(is_p)
        self.assertGreater(len(reason), 0)

    def test_is_parked_domain_no_false_positive_on_normal_site(self):
        is_p, _ = is_parked_domain(
            page_text_lower="welcome to our cafe. best coffee in mumbai.",
            page_title_lower="the best cafe in mumbai",
            final_url="http://bestcafe.com/",
            original_url="http://bestcafe.com/",
        )
        self.assertFalse(is_p)

    def test_is_parked_domain_detects_unrelated_redirect(self):
        """Final URL redirected to a completely different root domain."""
        is_p, reason = is_parked_domain(
            page_text_lower="welcome to our shopping platform",
            page_title_lower="online shopping",
            final_url="http://completelyunrelated.net/landing",
            original_url="http://mycafe.in/",
        )
        self.assertTrue(is_p)
        self.assertIn("unrelated", reason)

    def test_subdomain_redirect_not_flagged(self):
        """Redirect from bare domain to www subdomain is NOT an unrelated redirect."""
        is_p, _ = is_parked_domain(
            page_text_lower="welcome to our cafe",
            page_title_lower="the cafe",
            final_url="http://www.mycafe.in/home",
            original_url="http://mycafe.in/",
        )
        self.assertFalse(is_p)


# ===========================================================================
# 6. NON_RESPONSIVE_SITE
# ===========================================================================

class TestNonResponsiveSite(unittest.TestCase):

    def test_no_viewport_gives_non_responsive(self):
        cls = _classify(website_url="http://old-site.com", has_viewport=False, http_status=200)
        self.assertEqual(cls.dev_opportunity, "NON_RESPONSIVE_SITE")
        self.assertEqual(cls.confidence, "HIGH")

    def test_has_viewport_does_not_give_non_responsive(self):
        cls = _classify(website_url="http://modern-site.com", has_viewport=True, http_status=200)
        self.assertNotEqual(cls.dev_opportunity, "NON_RESPONSIVE_SITE")


# ===========================================================================
# 7. POOR_USABILITY
# ===========================================================================

class TestPoorUsability(unittest.TestCase):

    def test_enough_flags_gives_poor_usability(self):
        cls = _classify(
            website_url="http://old-site.com",
            has_viewport=True,
            usability_flag_count=POOR_USABILITY_THRESHOLD,
            usability_flags=["no HTTPS", "table-based layout"],
        )
        self.assertEqual(cls.dev_opportunity, "POOR_USABILITY")
        self.assertEqual(cls.confidence, "MEDIUM")
        self.assertFalse(cls.needs_manual_review)

    def test_one_flag_does_not_give_poor_usability(self):
        cls = _classify(
            website_url="http://ok-site.com",
            has_viewport=True,
            usability_flag_count=1,
            usability_flags=["no HTTPS"],
        )
        self.assertNotEqual(cls.dev_opportunity, "POOR_USABILITY")
        # The note should mention the flag
        self.assertIn("no HTTPS", cls.audit_notes)

    def test_zero_flags_gives_custom_modern(self):
        cls = _classify(
            website_url="http://great-site.com",
            has_viewport=True,
            usability_flag_count=0,
        )
        self.assertEqual(cls.dev_opportunity, "CUSTOM_MODERN")

    def test_poor_usability_precedence_over_custom_modern(self):
        """POOR_USABILITY must win over CUSTOM_MODERN when flags ≥ threshold."""
        cls = _classify(
            website_url="http://old-site.com",
            has_viewport=True,
            is_shopify=False,
            detected_cms=None,
            usability_flag_count=3,
            usability_flags=["no HTTPS", "table-based layout", "stale copyright year (2018)"],
        )
        self.assertEqual(cls.dev_opportunity, "POOR_USABILITY")


# ===========================================================================
# 8. SHOPIFY_STORE
# ===========================================================================

class TestShopifyStore(unittest.TestCase):

    def test_shopify_flag_gives_shopify_tag(self):
        cls = _classify(website_url="http://mystore.myshopify.com", has_viewport=True, is_shopify=True)
        self.assertEqual(cls.dev_opportunity, "SHOPIFY_STORE")
        self.assertEqual(cls.confidence, "HIGH")

    def test_shopify_takes_priority_over_poor_usability(self):
        cls = _classify(
            website_url="http://store.myshopify.com",
            has_viewport=True,
            is_shopify=True,
            usability_flag_count=3,
            usability_flags=["no HTTPS", "table-based layout", "thin content"],
        )
        self.assertEqual(cls.dev_opportunity, "SHOPIFY_STORE")


# ===========================================================================
# 9. OTHER_CMS_MIGRATION
# ===========================================================================

class TestOtherCmsMigration(unittest.TestCase):

    def test_wordpress_gives_cms_migration(self):
        cls = _classify(
            website_url="http://wordpress-site.com",
            has_viewport=True,
            is_shopify=False,
            detected_cms="WordPress",
        )
        self.assertEqual(cls.dev_opportunity, "OTHER_CMS_MIGRATION")
        self.assertEqual(cls.confidence, "HIGH")
        self.assertIn("WordPress", cls.audit_notes)

    def test_wix_gives_cms_migration(self):
        cls = _classify(
            website_url="http://wix-site.com",
            has_viewport=True,
            is_shopify=False,
            detected_cms="Wix",
        )
        self.assertEqual(cls.dev_opportunity, "OTHER_CMS_MIGRATION")

    def test_squarespace_gives_cms_migration(self):
        cls = _classify(
            website_url="http://squarespace-site.com",
            has_viewport=True,
            is_shopify=False,
            detected_cms="Squarespace",
        )
        self.assertEqual(cls.dev_opportunity, "OTHER_CMS_MIGRATION")


# ===========================================================================
# 10. CUSTOM_MODERN
# ===========================================================================

class TestCustomModern(unittest.TestCase):

    def test_clean_responsive_site_gives_custom_modern(self):
        cls = _classify(
            website_url="http://great-cafe.com",
            has_viewport=True,
            is_shopify=False,
            detected_cms=None,
            usability_flag_count=0,
        )
        self.assertEqual(cls.dev_opportunity, "CUSTOM_MODERN")
        self.assertEqual(cls.confidence, "HIGH")
        self.assertFalse(cls.needs_manual_review)


# ===========================================================================
# 11. Confidence levels
# ===========================================================================

class TestConfidenceLevels(unittest.TestCase):

    def test_dns_failure_is_high(self):
        cls = _classify(website_url="http://dead.com", dns_failed=True)
        self.assertEqual(cls.confidence, "HIGH")

    def test_double_timeout_is_medium(self):
        cls = _classify(website_url="http://slow.com", timed_out=True, timed_out_on_retry=True)
        self.assertEqual(cls.confidence, "MEDIUM")

    def test_unknown_exception_is_low(self):
        cls = _classify(website_url="http://weird.com", exception_name="SomeWeirdError")
        self.assertEqual(cls.confidence, "LOW")
        self.assertTrue(cls.needs_manual_review)

    def test_no_website_is_low_unverified(self):
        cls = _classify(website_url=None)
        self.assertEqual(cls.confidence, "LOW")
        self.assertTrue(cls.needs_manual_review)

    def test_poor_usability_is_medium(self):
        cls = _classify(
            website_url="http://old.com",
            has_viewport=True,
            usability_flag_count=3,
            usability_flags=["flag1", "flag2", "flag3"],
        )
        self.assertEqual(cls.confidence, "MEDIUM")

    def test_parked_strong_signal_is_high(self):
        cls = _classify(
            website_url="http://parked.com",
            is_parked=True,
            parked_reason="parking signals: ['domain for sale'] | final_host=sedo.com",
        )
        self.assertEqual(cls.confidence, "HIGH")

    def test_parked_weak_signal_is_medium(self):
        cls = _classify(
            website_url="http://maybe-parked.com",
            is_parked=True,
            parked_reason="weak parking signal: coming soon | final_host=mightbereal.com",
        )
        self.assertEqual(cls.confidence, "MEDIUM")


# ===========================================================================
# 12. Needs_Manual_Review flag
# ===========================================================================

class TestNeedsManualReview(unittest.TestCase):

    def test_low_confidence_sets_manual_review(self):
        cls = _classify(website_url="http://weird.com", exception_name="SomeWeirdError")
        self.assertTrue(cls.needs_manual_review)

    def test_high_confidence_does_not_set_manual_review(self):
        cls = _classify(website_url="http://ok-site.com", has_viewport=True)
        self.assertFalse(cls.needs_manual_review)

    def test_medium_confidence_does_not_set_manual_review(self):
        cls = _classify(website_url="http://slow.com", timed_out=True, timed_out_on_retry=True)
        self.assertFalse(cls.needs_manual_review)


# ===========================================================================
# 13. CMS Detection (pure function)
# ===========================================================================

class TestDetectCms(unittest.TestCase):

    def test_shopify_via_cdn(self):
        self.assertEqual(detect_cms("script src='cdn.shopify.com/shop.js'"), "Shopify")

    def test_shopify_via_myshopify(self):
        self.assertEqual(detect_cms("<link href='https://myshopify.com/assets/app.css'>"), "Shopify")

    def test_wordpress_via_wp_content(self):
        self.assertEqual(detect_cms("<link href='/wp-content/themes/theme.css'>"), "WordPress")

    def test_wix_via_wixstatic(self):
        self.assertEqual(detect_cms("<img src='https://static.wixstatic.com/logo.png'>"), "Wix")

    def test_squarespace_detected(self):
        self.assertEqual(detect_cms("<link href='https://squarespace.com/static/app.css'>"), "Squarespace")

    def test_no_cms_returns_none(self):
        self.assertIsNone(detect_cms("<html><body><p>Hello</p></body></html>"))

    def test_case_insensitive(self):
        # html_lower is passed as already-lowercased
        self.assertEqual(detect_cms("cdn.shopify.com"), "Shopify")


# ===========================================================================
# 14. Usability flag counting (pure function)
# ===========================================================================

class TestCountUsabilityFlags(unittest.TestCase):

    def _make_soup(self, html: str):
        from bs4 import BeautifulSoup
        return BeautifulSoup(html, "html.parser")

    def test_https_flag(self):
        soup = self._make_soup("<html><body><p>Hello</p></body></html>")
        count, flags = count_usability_flags(
            html_lower="<html><body><p>hello</p></body></html>",
            soup=soup,
            final_url="http://insecure.com/",   # HTTP, not HTTPS
            page_text="Hello",
        )
        self.assertIn("no HTTPS", flags)

    def test_flash_flag(self):
        html = "<html><body><object data='movie.swf'></object></body></html>"
        soup = self._make_soup(html)
        count, flags = count_usability_flags(
            html_lower=html.lower(),
            soup=soup,
            final_url="https://site.com/",
            page_text="old site",
        )
        self.assertIn("legacy plugin (Flash/ActiveX)", flags)

    def test_thin_content_flag(self):
        html = "<html><body><p>Hi</p></body></html>"
        soup = self._make_soup(html)
        count, flags = count_usability_flags(
            html_lower=html.lower(),
            soup=soup,
            final_url="https://site.com/",
            page_text="Hi",   # < 200 chars
        )
        self.assertIn("very thin content (<200 chars)", flags)

    def test_no_flags_on_clean_site(self):
        html = (
            "<html><head><title>Cafe</title></head>"
            "<body><header></header><main><p>Welcome to our cafe! Call us at 9876543210. "
            "Copyright 2024.</p></main></body></html>"
        )
        soup = self._make_soup(html)
        # Pad page_text to > 200 chars
        page_text = "Welcome to our cafe! " * 15
        count, flags = count_usability_flags(
            html_lower=html.lower(),
            soup=soup,
            final_url="https://greatcafe.com/",
            page_text=page_text,
        )
        self.assertEqual(count, 0, f"Expected 0 flags, got: {flags}")

    def test_stale_copyright_detected(self):
        import datetime
        stale_year = datetime.datetime.now().year - 5
        page_text = f"© {stale_year} My Company. All rights reserved. " * 15
        html = f"<html><body><p>{page_text}</p></body></html>"
        soup = self._make_soup(html)
        count, flags = count_usability_flags(
            html_lower=html.lower(),
            soup=soup,
            final_url="https://site.com/",
            page_text=page_text,
        )
        self.assertTrue(any("stale copyright" in f for f in flags))


# ===========================================================================
# 15. Backward Compatibility — to_legacy_tag()
# ===========================================================================

class TestLegacyTagMap(unittest.TestCase):

    def test_new_not_found_maps_to_offline(self):
        self.assertEqual(to_legacy_tag("WEBSITE_NOT_FOUND"), "WEBSITE_OFFLINE")

    def test_new_timeout_maps_to_offline(self):
        self.assertEqual(to_legacy_tag("WEBSITE_TIMEOUT"), "WEBSITE_OFFLINE")

    def test_new_parked_maps_to_offline(self):
        self.assertEqual(to_legacy_tag("WEBSITE_PARKED"), "WEBSITE_OFFLINE")

    def test_poor_usability_maps_to_non_responsive(self):
        self.assertEqual(to_legacy_tag("POOR_USABILITY"), "NON_RESPONSIVE_SITE")

    def test_original_tags_unchanged(self):
        for tag in ("NO_WEBSITE", "WEBSITE_OFFLINE", "NON_RESPONSIVE_SITE",
                    "SHOPIFY_STORE", "OTHER_CMS_MIGRATION", "CUSTOM_MODERN"):
            with self.subTest(tag=tag):
                self.assertEqual(to_legacy_tag(tag), tag)


# ===========================================================================
# 16. Priority / precedence ordering
# ===========================================================================

class TestClassificationPrecedence(unittest.TestCase):
    """
    Verify the classification waterfall respects the intended priority order:
    NO_WEBSITE > WEBSITE_NOT_FOUND > WEBSITE_TIMEOUT > WEBSITE_OFFLINE
    > WEBSITE_PARKED > NON_RESPONSIVE_SITE > SHOPIFY_STORE
    > OTHER_CMS_MIGRATION > POOR_USABILITY > CUSTOM_MODERN
    """

    def test_offline_wins_over_no_viewport(self):
        """HTTP error should produce WEBSITE_OFFLINE, not NON_RESPONSIVE_SITE."""
        cls = _classify(website_url="http://down.com", http_status=404, has_viewport=False)
        self.assertEqual(cls.dev_opportunity, "WEBSITE_OFFLINE")

    def test_parked_wins_over_cms(self):
        cls = _classify(
            website_url="http://parked-wp.com",
            has_viewport=True,
            is_parked=True,
            parked_reason="parking signals: ['domain for sale']",
            detected_cms="WordPress",
        )
        self.assertEqual(cls.dev_opportunity, "WEBSITE_PARKED")

    def test_shopify_wins_over_poor_usability(self):
        cls = _classify(
            website_url="http://store.myshopify.com",
            has_viewport=True,
            is_shopify=True,
            usability_flag_count=4,
            usability_flags=["no HTTPS", "thin", "flash", "stale"],
        )
        self.assertEqual(cls.dev_opportunity, "SHOPIFY_STORE")

    def test_cms_wins_over_poor_usability(self):
        cls = _classify(
            website_url="http://old-wp.com",
            has_viewport=True,
            detected_cms="WordPress",
            usability_flag_count=3,
            usability_flags=["no HTTPS", "table-based layout", "thin content"],
        )
        self.assertEqual(cls.dev_opportunity, "OTHER_CMS_MIGRATION")

    def test_no_viewport_wins_over_shopify(self):
        """NON_RESPONSIVE_SITE is checked before Shopify — older sites often lack viewport."""
        cls = _classify(
            website_url="http://old-shopify.com",
            has_viewport=False,
            is_shopify=True,
        )
        self.assertEqual(cls.dev_opportunity, "NON_RESPONSIVE_SITE")


# ===========================================================================
# 17. Audit notes
# ===========================================================================

class TestAuditNotes(unittest.TestCase):

    def test_notes_non_empty_for_every_tag(self):
        scenarios = [
            dict(website_url=None),
            dict(website_url="http://dead.com", dns_failed=True),
            dict(website_url="http://slow.com", timed_out=True, timed_out_on_retry=True),
            dict(website_url="http://down.com", http_status=500),
            dict(website_url="http://parked.com", is_parked=True, parked_reason="x"),
            dict(website_url="http://old.com", has_viewport=False),
            dict(website_url="http://shopify.com", has_viewport=True, is_shopify=True),
            dict(website_url="http://wp.com", has_viewport=True, detected_cms="WordPress"),
            dict(website_url="http://ok.com", has_viewport=True, usability_flag_count=3,
                 usability_flags=["a", "b", "c"]),
            dict(website_url="http://great.com", has_viewport=True),
        ]
        for kwargs in scenarios:
            with self.subTest(kwargs=kwargs):
                cls = _classify(**kwargs)
                self.assertTrue(
                    len(cls.audit_notes) > 0,
                    f"Empty audit_notes for {cls.dev_opportunity}",
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
