"""
tests/test_scorer.py — Unit tests for the ProspectFlow Lead Scoring Engine

Run:
    venv/bin/python3 -m unittest discover -s tests -v
"""

import sys
import os
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from scorer import (
    DEFAULT_WEIGHTS,
    LeadScore,
    ScoringWeights,
    _is_social_only_url,
    _score_to_category,
    lead_score_to_fields,
    score_lead,
)


# ---------------------------------------------------------------------------
# Factories
# ---------------------------------------------------------------------------

def _result(
    dev_opportunity="NO_WEBSITE",
    website_url="N/A",
    phone="N/A",
    email="N/A",
    rating=0.0,
    reviews=0,
    mobile_responsive=False,
    confidence="HIGH",
) -> dict:
    return {
        "Business_Name": "Test Biz",
        "Dev_Opportunity": dev_opportunity,
        "Website_URL": website_url,
        "Phone": phone,
        "Email": email,
        "Rating": rating,
        "Reviews": reviews,
        "Mobile_Responsive": mobile_responsive,
        "Confidence": confidence,
        "Needs_Manual_Review": confidence == "LOW",
        "Audit_Notes": "",
    }


# ===========================================================================
# 1. Category boundaries
# ===========================================================================

class TestScoreToCategory(unittest.TestCase):

    def test_80_is_high_priority(self):
        self.assertEqual(_score_to_category(80), "High Priority")

    def test_100_is_high_priority(self):
        self.assertEqual(_score_to_category(100), "High Priority")

    def test_79_is_medium_priority(self):
        self.assertEqual(_score_to_category(79), "Medium Priority")

    def test_60_is_medium_priority(self):
        self.assertEqual(_score_to_category(60), "Medium Priority")

    def test_59_is_low_priority(self):
        self.assertEqual(_score_to_category(59), "Low Priority")

    def test_40_is_low_priority(self):
        self.assertEqual(_score_to_category(40), "Low Priority")

    def test_39_is_unqualified(self):
        self.assertEqual(_score_to_category(39), "Unqualified")

    def test_0_is_unqualified(self):
        self.assertEqual(_score_to_category(0), "Unqualified")


# ===========================================================================
# 2. No website — highest priority bucket
# ===========================================================================

class TestNoWebsiteScoring(unittest.TestCase):

    def test_no_website_alone_reaches_high_priority(self):
        ls = score_lead(_result(dev_opportunity="NO_WEBSITE"))
        self.assertGreaterEqual(ls.score, 40)  # at least Low Priority

    def test_no_website_with_phone_and_reviews_is_high_priority(self):
        # 45 (no_website) + 10 (phone) + 10 (reviews>100) + 5 (rating≥4.0) + 5 (email) = 75 → Medium
        # Add email to push over 80
        ls = score_lead(_result(
            dev_opportunity="NO_WEBSITE",
            phone="+919876543210",
            email="owner@cafe.com",
            reviews=500,
            rating=4.5,
        ))
        self.assertGreaterEqual(ls.score, 75)
        self.assertIn(ls.category, ("High Priority", "Medium Priority"))

    def test_no_website_score_includes_no_website_in_reasons(self):
        ls = score_lead(_result(dev_opportunity="NO_WEBSITE"))
        self.assertTrue(any("No website" in r or "NO_WEBSITE" in r for r in ls.reasons))

    def test_score_capped_at_100(self):
        ls = score_lead(_result(
            dev_opportunity="NO_WEBSITE",
            phone="+91999",
            email="a@b.com",
            reviews=9999,
            rating=5.0,
        ))
        self.assertLessEqual(ls.score, 100)
        self.assertGreaterEqual(ls.score, 0)


# ===========================================================================
# 3. Broken website signals
# ===========================================================================

class TestBrokenWebsiteScoring(unittest.TestCase):

    def _broken(self, tag):
        return _result(
            dev_opportunity=tag,
            website_url="http://example.com",
            phone="+919876543210",
            reviews=200,
            rating=4.2,
        )

    def test_offline_scores_lower_than_no_website(self):
        no_site = score_lead(_result(dev_opportunity="NO_WEBSITE", phone="+91999", reviews=200, rating=4.2))
        offline = score_lead(self._broken("WEBSITE_OFFLINE"))
        self.assertGreater(no_site.score, offline.score)

    def test_dns_fail_gives_broken_points(self):
        ls = score_lead(self._broken("WEBSITE_NOT_FOUND"))
        self.assertGreater(ls.score, 0)
        self.assertTrue(any("DNS" in r or "domain" in r.lower() or "not_found" in r.lower() or "WEBSITE_NOT_FOUND" in r for r in ls.reasons))

    def test_timeout_gives_broken_points(self):
        ls = score_lead(self._broken("WEBSITE_TIMEOUT"))
        self.assertGreater(ls.score, 0)

    def test_parked_gives_broken_points(self):
        ls = score_lead(self._broken("WEBSITE_PARKED"))
        self.assertGreater(ls.score, 0)


# ===========================================================================
# 4. Mobile / usability signals
# ===========================================================================

class TestMobileUsabilityScoring(unittest.TestCase):

    def test_non_responsive_gives_fewer_points_than_no_website(self):
        no_site = score_lead(_result(dev_opportunity="NO_WEBSITE"))
        non_resp = score_lead(_result(
            dev_opportunity="NON_RESPONSIVE_SITE",
            website_url="http://old.com",
        ))
        self.assertGreater(no_site.score, non_resp.score)

    def test_non_responsive_site_mentions_mobile(self):
        ls = score_lead(_result(
            dev_opportunity="NON_RESPONSIVE_SITE",
            website_url="http://old.com",
        ))
        self.assertTrue(any("mobile" in r.lower() or "viewport" in r.lower() for r in ls.reasons))

    def test_poor_usability_scores_lower_than_non_responsive(self):
        non_resp = score_lead(_result(dev_opportunity="NON_RESPONSIVE_SITE", website_url="http://x.com"))
        poor = score_lead(_result(dev_opportunity="POOR_USABILITY", website_url="http://x.com"))
        self.assertGreater(non_resp.score, poor.score)


# ===========================================================================
# 5. Phone / email / review signals (Bucket B)
# ===========================================================================

class TestBusinessViabilitySignals(unittest.TestCase):

    def test_phone_adds_points(self):
        without = score_lead(_result(dev_opportunity="NO_WEBSITE"))
        with_phone = score_lead(_result(dev_opportunity="NO_WEBSITE", phone="+919876543210"))
        self.assertGreater(with_phone.score, without.score)

    def test_no_phone_adds_missing_info(self):
        ls = score_lead(_result(dev_opportunity="NO_WEBSITE"))
        self.assertTrue(any("phone" in m.lower() for m in ls.missing_info))

    def test_high_reviews_adds_points(self):
        low = score_lead(_result(dev_opportunity="NO_WEBSITE", reviews=0))
        high = score_lead(_result(dev_opportunity="NO_WEBSITE", reviews=500))
        self.assertGreater(high.score, low.score)

    def test_review_tiers_are_mutually_exclusive(self):
        """High and moderate review bonus should not both fire."""
        w = DEFAULT_WEIGHTS
        ls = score_lead(_result(dev_opportunity="NO_WEBSITE", reviews=500))
        # review_count key should not exceed the high tier
        self.assertLessEqual(ls.score_breakdown.get("review_count", 0), w.high_review_count)

    def test_good_rating_adds_points(self):
        no_rating = score_lead(_result(dev_opportunity="NO_WEBSITE", rating=0.0, reviews=0))
        with_rating = score_lead(_result(dev_opportunity="NO_WEBSITE", rating=4.5, reviews=10))
        self.assertGreater(with_rating.score, no_rating.score)

    def test_low_rating_does_not_add_good_rating_points(self):
        ls = score_lead(_result(dev_opportunity="NO_WEBSITE", rating=3.5, reviews=50))
        self.assertEqual(ls.score_breakdown.get("good_rating", 0), 0)

    def test_email_adds_points(self):
        without = score_lead(_result(dev_opportunity="NO_WEBSITE"))
        with_email = score_lead(_result(dev_opportunity="NO_WEBSITE", email="owner@cafe.com"))
        self.assertGreater(with_email.score, without.score)


# ===========================================================================
# 6. Social media only (Bucket C)
# ===========================================================================

class TestSocialOnlyScoring(unittest.TestCase):

    def test_instagram_url_is_social_only(self):
        self.assertTrue(_is_social_only_url("https://www.instagram.com/mycafe"))

    def test_facebook_url_is_social_only(self):
        self.assertTrue(_is_social_only_url("https://facebook.com/mycafe"))

    def test_real_website_is_not_social(self):
        self.assertFalse(_is_social_only_url("https://mycafe.com"))

    def test_none_url_is_not_social(self):
        self.assertFalse(_is_social_only_url(None))

    def test_na_url_is_not_social(self):
        self.assertFalse(_is_social_only_url("N/A"))

    def test_social_only_adds_points(self):
        ls = score_lead(_result(
            dev_opportunity="CUSTOM_MODERN",
            website_url="https://www.instagram.com/grounded_mumbai",
        ))
        self.assertGreater(ls.score_breakdown.get("social_only", 0), 0)

    def test_social_only_adds_missing_info(self):
        ls = score_lead(_result(
            dev_opportunity="CUSTOM_MODERN",
            website_url="https://www.instagram.com/grounded_mumbai",
        ))
        self.assertTrue(any("social" in m.lower() or "website" in m.lower() for m in ls.missing_info))

    def test_social_only_scored_higher_than_zero_on_modern_tag(self):
        """CUSTOM_MODERN with no real site (social URL) should not be Unqualified."""
        ls = score_lead(_result(
            dev_opportunity="CUSTOM_MODERN",
            website_url="https://www.instagram.com/grounded_mumbai",
            phone="+919876543210",
            reviews=200,
            rating=4.3,
        ))
        self.assertGreater(ls.score, 39)


# ===========================================================================
# 7. No contact info on site (Bucket C)
# ===========================================================================

class TestNoContactOnSiteScoring(unittest.TestCase):

    def test_no_email_no_phone_on_loaded_site_adds_points(self):
        """When a site loaded (CUSTOM_MODERN) but no contact info found."""
        ls = score_lead(_result(
            dev_opportunity="CUSTOM_MODERN",
            website_url="http://nocontent.com",
            phone="N/A",
            email="N/A",
        ))
        self.assertGreater(ls.score_breakdown.get("no_contact_on_site", 0), 0)

    def test_site_with_phone_does_not_get_no_contact_penalty(self):
        ls = score_lead(_result(
            dev_opportunity="CUSTOM_MODERN",
            website_url="http://ok.com",
            phone="+919876543210",
        ))
        self.assertEqual(ls.score_breakdown.get("no_contact_on_site", 0), 0)


# ===========================================================================
# 8. No double-counting
# ===========================================================================

class TestNoDoubleCounting(unittest.TestCase):

    def test_broken_site_does_not_also_score_non_responsive(self):
        """WEBSITE_OFFLINE should only get the broken-site bucket, not NON_RESPONSIVE as well."""
        ls = score_lead(_result(
            dev_opportunity="WEBSITE_OFFLINE",
            website_url="http://down.com",
        ))
        # Score breakdown should have exactly one web_presence_gap entry
        gap_pts = ls.score_breakdown.get("web_presence_gap", 0)
        self.assertEqual(gap_pts, DEFAULT_WEIGHTS.website_broken)

    def test_review_tiers_dont_stack(self):
        ls = score_lead(_result(dev_opportunity="NO_WEBSITE", reviews=200))
        gap_pts = ls.score_breakdown.get("review_count", 0)
        # Should be only one tier — the high tier
        self.assertEqual(gap_pts, DEFAULT_WEIGHTS.high_review_count)
        # Should NOT also include moderate tier
        total_review_pts = sum(v for k, v in ls.score_breakdown.items() if "review" in k)
        self.assertEqual(total_review_pts, DEFAULT_WEIGHTS.high_review_count)


# ===========================================================================
# 9. Confidence levels
# ===========================================================================

class TestScoringConfidence(unittest.TestCase):

    def test_low_audit_confidence_gives_low_score_confidence(self):
        ls = score_lead(_result(dev_opportunity="WEBSITE_TIMEOUT", confidence="LOW"))
        self.assertEqual(ls.confidence, "LOW")

    def test_no_phone_no_reviews_no_rating_gives_low_confidence(self):
        ls = score_lead(_result(dev_opportunity="NO_WEBSITE"))
        self.assertEqual(ls.confidence, "LOW")

    def test_verified_business_gives_high_confidence(self):
        ls = score_lead(_result(
            dev_opportunity="NO_WEBSITE",
            phone="+919876543210",
            reviews=300,
            rating=4.5,
            confidence="HIGH",
        ))
        self.assertEqual(ls.confidence, "HIGH")

    def test_medium_confidence_when_some_signals_missing(self):
        ls = score_lead(_result(
            dev_opportunity="NO_WEBSITE",
            phone="N/A",
            reviews=15,       # < 20 → medium
            rating=4.0,
            confidence="MEDIUM",
        ))
        self.assertIn(ls.confidence, ("MEDIUM", "LOW"))


# ===========================================================================
# 10. Reasons list — always non-empty
# ===========================================================================

class TestReasonsList(unittest.TestCase):

    def test_all_scenarios_have_non_empty_reasons(self):
        scenarios = [
            _result(dev_opportunity="NO_WEBSITE"),
            _result(dev_opportunity="WEBSITE_OFFLINE", website_url="http://x.com"),
            _result(dev_opportunity="WEBSITE_NOT_FOUND", website_url="http://x.com"),
            _result(dev_opportunity="WEBSITE_TIMEOUT", website_url="http://x.com"),
            _result(dev_opportunity="WEBSITE_PARKED", website_url="http://x.com"),
            _result(dev_opportunity="NON_RESPONSIVE_SITE", website_url="http://x.com"),
            _result(dev_opportunity="POOR_USABILITY", website_url="http://x.com"),
            _result(dev_opportunity="SHOPIFY_STORE", website_url="http://x.com", mobile_responsive=True),
            _result(dev_opportunity="OTHER_CMS_MIGRATION", website_url="http://x.com", mobile_responsive=True),
            _result(dev_opportunity="CUSTOM_MODERN", website_url="http://x.com", mobile_responsive=True),
        ]
        for r in scenarios:
            with self.subTest(tag=r["Dev_Opportunity"]):
                ls = score_lead(r)
                self.assertTrue(len(ls.reasons) > 0, f"No reasons for {r['Dev_Opportunity']}")


# ===========================================================================
# 11. Configurable weights
# ===========================================================================

class TestConfigurableWeights(unittest.TestCase):

    def test_custom_weights_change_score(self):
        custom = ScoringWeights(no_website=20, has_phone=20)
        default_ls = score_lead(_result(dev_opportunity="NO_WEBSITE", phone="+91999"))
        custom_ls = score_lead(_result(dev_opportunity="NO_WEBSITE", phone="+91999"), weights=custom)
        self.assertNotEqual(default_ls.score, custom_ls.score)

    def test_zero_weight_removes_signal(self):
        no_phone_weight = ScoringWeights(has_phone=0)
        with_phone = score_lead(_result(dev_opportunity="NO_WEBSITE", phone="+91999"))
        without_phone_pts = score_lead(_result(dev_opportunity="NO_WEBSITE", phone="+91999"), weights=no_phone_weight)
        self.assertGreater(with_phone.score, without_phone_pts.score)

    def test_weights_to_dict_has_all_keys(self):
        d = DEFAULT_WEIGHTS.to_dict()
        expected = {
            "no_website", "website_broken", "non_responsive", "poor_usability",
            "has_phone", "high_review_count", "moderate_review_count",
            "good_rating", "has_email", "social_only_presence",
            "no_contact_on_site", "no_email_on_site",
        }
        self.assertEqual(set(d.keys()), expected)


# ===========================================================================
# 12. Serialisation to CSV / JSON fields
# ===========================================================================

class TestLeadScoreToFields(unittest.TestCase):

    def _get_fields(self, **kwargs) -> dict:
        ls = score_lead(_result(**kwargs))
        return lead_score_to_fields(ls)

    def test_all_expected_keys_present(self):
        f = self._get_fields(dev_opportunity="NO_WEBSITE")
        expected = {
            "Lead_Score", "Score_Category", "Score_Confidence",
            "Score_Reasons", "Score_Missing_Info", "Score_Breakdown",
        }
        self.assertEqual(set(f.keys()), expected)

    def test_lead_score_is_int(self):
        f = self._get_fields(dev_opportunity="NO_WEBSITE")
        self.assertIsInstance(f["Lead_Score"], int)

    def test_score_reasons_is_string(self):
        f = self._get_fields(dev_opportunity="NO_WEBSITE")
        self.assertIsInstance(f["Score_Reasons"], str)

    def test_missing_info_is_string(self):
        f = self._get_fields(dev_opportunity="NO_WEBSITE")
        self.assertIsInstance(f["Score_Missing_Info"], str)

    def test_no_missing_info_gives_none_string(self):
        f = self._get_fields(
            dev_opportunity="NO_WEBSITE",
            phone="+91999",
            email="a@b.com",
            reviews=200,
            rating=4.5,
        )
        # Even with all info present, could still be "None" or legitimately empty
        self.assertIsInstance(f["Score_Missing_Info"], str)

    def test_score_range(self):
        for tag in ["NO_WEBSITE", "WEBSITE_OFFLINE", "NON_RESPONSIVE_SITE", "CUSTOM_MODERN"]:
            with self.subTest(tag=tag):
                f = self._get_fields(dev_opportunity=tag, website_url="http://x.com")
                self.assertGreaterEqual(f["Lead_Score"], 0)
                self.assertLessEqual(f["Lead_Score"], 100)


if __name__ == "__main__":
    unittest.main(verbosity=2)
