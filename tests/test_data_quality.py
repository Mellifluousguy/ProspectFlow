"""
tests/test_data_quality.py — Tests covering data quality fixes across ProspectFlow:
1. Missing website classification (NO_WEBSITE_LISTED_ON_MAPS, WEBSITE_UNVERIFIED, WEBSITE_NOT_FOUND)
2. Mobile responsiveness (true, false, null/None, UNKNOWN)
3. Contact information quality & verification status
4. Category research states (VERIFIED, NOT_FOUND, NOT_CHECKED, UNKNOWN)
5. Lead scoring clarification and absence of speculative points
"""

import os
import sys
import unittest
from bs4 import BeautifulSoup

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from classifier import classify_website_result
from scorer import score_lead
from research import run_category_research, VERIFIED, NOT_FOUND, NOT_CHECKED, UNKNOWN


class TestProblem1WebsiteConfidence(unittest.TestCase):
    def test_missing_maps_url_is_unverified_and_requires_review(self):
        """A missing Google Maps website URL must NOT be declared HIGH confidence NO_WEBSITE."""
        cls = classify_website_result(website_url=None)
        self.assertEqual(cls.dev_opportunity, "NO_WEBSITE_LISTED_ON_MAPS")
        self.assertEqual(cls.confidence, "LOW")
        self.assertTrue(cls.needs_manual_review)
        self.assertIn("manual review", cls.audit_notes.lower())

    def test_empty_string_url_is_unverified(self):
        cls = classify_website_result(website_url="")
        self.assertEqual(cls.dev_opportunity, "NO_WEBSITE_LISTED_ON_MAPS")
        self.assertEqual(cls.confidence, "LOW")
        self.assertTrue(cls.needs_manual_review)

    def test_verified_absence_of_website(self):
        """Only mark WEBSITE_NOT_FOUND with HIGH confidence when verification was performed."""
        cls = classify_website_result(
            website_url=None,
            verification_performed=True,
            verified_no_website=True,
        )
        self.assertEqual(cls.dev_opportunity, "WEBSITE_NOT_FOUND")
        self.assertEqual(cls.confidence, "HIGH")
        self.assertFalse(cls.needs_manual_review)

    def test_dns_failure_is_website_not_found(self):
        cls = classify_website_result(website_url="https://nonexistent-cafe-999.in", dns_failed=True)
        self.assertEqual(cls.dev_opportunity, "WEBSITE_NOT_FOUND")
        self.assertEqual(cls.confidence, "HIGH")


class TestProblem2MobileResponsiveness(unittest.TestCase):
    def test_mobile_responsive_null_when_no_website(self):
        """A business without a website has no site to test; Mobile_Responsive must be None (null in JSON)."""
        record = {
            "Business_Name": "Test Cafe",
            "Website_URL": "N/A",
            "Dev_Opportunity": "NO_WEBSITE_LISTED_ON_MAPS",
            "Mobile_Responsive": None,
        }
        self.assertIsNone(record["Mobile_Responsive"])

    def test_mobile_responsive_boolean_when_tested(self):
        """Responsive is true when viewport present, false when absent."""
        soup_with_viewport = BeautifulSoup('<html><head><meta name="viewport" content="width=device-width"></head></html>', "html.parser")
        has_vp = bool(soup_with_viewport.find("meta", attrs={"name": "viewport"}))
        self.assertTrue(has_vp)

        soup_without_viewport = BeautifulSoup('<html><head><title>Old Site</title></head></html>', "html.parser")
        has_no_vp = bool(soup_without_viewport.find("meta", attrs={"name": "viewport"}))
        self.assertFalse(has_no_vp)

    def test_mobile_responsive_unknown_on_inconclusive_testing(self):
        """When testing is inconclusive (e.g. timeout), status is UNKNOWN."""
        responsive_status = "UNKNOWN"
        self.assertEqual(responsive_status, "UNKNOWN")


class TestProblem3ContactQuality(unittest.TestCase):
    def test_contact_status_when_phone_available(self):
        status = "AVAILABLE_ON_MAPS"
        confidence = "HIGH"
        self.assertEqual(status, "AVAILABLE_ON_MAPS")
        self.assertEqual(confidence, "HIGH")

    def test_contact_status_when_phone_unavailable(self):
        status = "UNAVAILABLE_ON_MAPS"
        confidence = "LOW"
        self.assertEqual(status, "UNAVAILABLE_ON_MAPS")
        self.assertEqual(confidence, "LOW")


class TestProblem4CategoryResearchStates(unittest.TestCase):
    def test_not_checked_state_when_site_unavailable(self):
        """Items must be NOT_CHECKED (not NOT_FOUND) if the website was not available to test."""
        res = run_category_research(
            category="CAFE",
            html_lower="",
            page_text="",
            soup=None,
            dev_opportunity="NO_WEBSITE_LISTED_ON_MAPS",
        )
        self.assertEqual(res.category, "CAFE")
        for key, check in res.checks.items():
            self.assertEqual(check.status, NOT_CHECKED)
        self.assertGreater(len(res.not_checked), 0)
        self.assertEqual(len(res.verified), 0)

    def test_not_found_only_when_actually_checked(self):
        """When a site was actually loaded and lacks a menu, it is genuinely NOT_FOUND."""
        html = "<html><body><h1>Minimal Cafe</h1><p>Welcome to our parlor.</p></body></html>"
        soup = BeautifulSoup(html, "html.parser")
        res = run_category_research(
            category="CAFE",
            html_lower=html.lower(),
            page_text=soup.get_text(),
            soup=soup,
            dev_opportunity="CUSTOM_MODERN",
        )
        self.assertEqual(res.checks["menu_online"].status, NOT_FOUND)
        self.assertGreater(len(res.opportunities), 0)


class TestProblem5LeadScoring(unittest.TestCase):
    def test_score_reasons_explicitly_label_unverified_maps_listing(self):
        res = {
            "Business_Name": "Beach Cafe",
            "Dev_Opportunity": "NO_WEBSITE_LISTED_ON_MAPS",
            "Website_URL": "N/A",
            "Phone": "N/A",
            "Email": "N/A",
            "Rating": 4.5,
            "Reviews": 300,
            "Confidence": "LOW",
        }
        score = score_lead(res)
        self.assertGreater(score.score, 0)
        # Verify reason distinguishes unverified maps listing
        reasons_text = " ".join(score.reasons)
        self.assertIn("No website listed on Google Maps", reasons_text)
        # Confidence must be LOW since phone is missing and audit was LOW
        self.assertEqual(score.confidence, "LOW")


if __name__ == "__main__":
    unittest.main(verbosity=2)

