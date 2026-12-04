"""
tests/test_research.py — Unit tests for ProspectFlow category business research engine

Run:
    venv/bin/python3 -m unittest discover -s tests -v
"""

import os
import sys
import unittest
from bs4 import BeautifulSoup

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from research import (
    CATEGORY_REGISTRY,
    NOT_FOUND,
    UNKNOWN,
    VERIFIED,
    detect_category,
    research_to_fields,
    run_category_research,
)


class TestCategoryDetection(unittest.TestCase):
    def test_detect_cafe(self):
        self.assertEqual(detect_category("best cafes in mumbai"), "CAFE")
        self.assertEqual(detect_category("artisan coffee shop pune"), "CAFE")
        self.assertEqual(detect_category("french bakery and bistro"), "CAFE")

    def test_detect_gym(self):
        self.assertEqual(detect_category("crossfit gym in bandra"), "GYM")
        self.assertEqual(detect_category("fitness centre and yoga studio"), "GYM")
        self.assertEqual(detect_category("powerlifting workout club"), "GYM")

    def test_detect_restaurant(self):
        self.assertEqual(detect_category("fine dining restaurant colaba"), "RESTAURANT")
        self.assertEqual(detect_category("punjabi dhaba highway"), "RESTAURANT")

    def test_detect_cloud_kitchen(self):
        self.assertEqual(detect_category("cloud kitchen delivery indiranagar"), "CLOUD_KITCHEN")
        self.assertEqual(detect_category("best ghost kitchen meals"), "CLOUD_KITCHEN")

    def test_detect_generic(self):
        self.assertEqual(detect_category("boutique clothing stores pune"), "GENERIC")
        self.assertEqual(detect_category("dental clinics and surgeons"), "GENERIC")


class TestCafeResearch(unittest.TestCase):
    def setUp(self):
        self.sample_html = """
        <html>
        <head><title>Artisan Brews Cafe</title></head>
        <body>
            <h1>Welcome to Artisan Brews</h1>
            <p>Our timings: open Mon-Sun from 8:00 AM to 11:00 PM.</p>
            <section id="menu">
                <h2>Our Food & Beverage Menu</h2>
                <p>Cappuccino - ₹180 | Blueberry Cheesecake - ₹250</p>
            </section>
            <section id="gallery">
                <img src="/assets/coffee-latte-art.jpg" alt="Artisan espresso and coffee brew" />
                <img src="/assets/pastry.png" alt="Fresh blueberry cheesecake" />
            </section>
            <div class="delivery">
                <p>Order online on Zomato and Swiggy now!</p>
            </div>
            <div class="location">
                <p>Address: 12 Waterfield Road, Bandra West, Mumbai 400050</p>
                <iframe src="https://www.google.com/maps/embed?pb=xxx"></iframe>
            </div>
            <form action="/contact" method="post">
                <input type="text" name="name" placeholder="Name" />
                <button type="submit">Book a Table</button>
            </form>
        </body>
        </html>
        """
        self.soup = BeautifulSoup(self.sample_html, "html.parser")
        self.page_text = self.soup.get_text(separator=" ", strip=True)

    def test_cafe_all_verified(self):
        res = run_category_research(
            category="CAFE",
            html_lower=self.sample_html.lower(),
            page_text=self.page_text,
            soup=self.soup,
            dev_opportunity="CUSTOM_MODERN",
        )
        self.assertEqual(res.category, "CAFE")
        self.assertEqual(res.checks["menu_online"].status, VERIFIED)
        self.assertEqual(res.checks["food_images"].status, VERIFIED)
        self.assertEqual(res.checks["opening_hours"].status, VERIFIED)
        self.assertEqual(res.checks["online_ordering"].status, VERIFIED)
        self.assertEqual(res.checks["location_info"].status, VERIFIED)
        self.assertEqual(res.checks["enquiry_option"].status, VERIFIED)
        self.assertEqual(len(res.opportunities), 0)
        self.assertGreaterEqual(len(res.verified), 6)

    def test_cafe_missing_items_generate_opportunities(self):
        bare_html = "<html><body><h1>Minimal Cafe</h1><p>Welcome to our small shop.</p></body></html>"
        soup = BeautifulSoup(bare_html, "html.parser")
        page_text = soup.get_text(separator=" ", strip=True)

        res = run_category_research(
            category="CAFE",
            html_lower=bare_html.lower(),
            page_text=page_text,
            soup=soup,
            dev_opportunity="CUSTOM_MODERN",
        )
        self.assertEqual(res.checks["menu_online"].status, NOT_FOUND)
        self.assertEqual(res.checks["food_images"].status, NOT_FOUND)
        self.assertEqual(res.checks["online_ordering"].status, NOT_FOUND)
        self.assertGreater(len(res.opportunities), 0)
        # Verify opportunities describe the missing features
        opp_str = " ".join(res.opportunities).lower()
        self.assertIn("menu", opp_str)
        self.assertIn("photos", opp_str)


class TestGymResearch(unittest.TestCase):
    def test_gym_verified_signals(self):
        gym_html = """
        <html>
        <body>
            <h1>Iron Peak Fitness</h1>
            <p>Hours of operation: Mon to Sat 6:00 AM - 10:00 PM</p>
            <div class="pricing">
                <h2>Membership Plans</h2>
                <p>Monthly plan: ₹2,500 | Annual subscription: ₹20,000</p>
            </div>
            <div class="facilities">
                <p>Facilities: cardio machines, free weights, steam bath, and locker room</p>
            </div>
            <div class="team">
                <p>Meet our certified personal trainer and fitness coach</p>
            </div>
            <form action="/join">
                <button type="submit">Join Now & Free Trial</button>
            </form>
            <p>Location: 45 Park Avenue, near Metro Station</p>
        </body>
        </html>
        """
        soup = BeautifulSoup(gym_html, "html.parser")
        res = run_category_research(
            category="GYM",
            html_lower=gym_html.lower(),
            page_text=soup.get_text(separator=" ", strip=True),
            soup=soup,
            dev_opportunity="CUSTOM_MODERN",
        )
        self.assertEqual(res.category, "GYM")
        self.assertEqual(res.checks["membership_plans"].status, VERIFIED)
        self.assertEqual(res.checks["facilities_listed"].status, VERIFIED)
        self.assertEqual(res.checks["trainer_details"].status, VERIFIED)
        self.assertEqual(res.checks["opening_hours"].status, VERIFIED)
        self.assertEqual(res.checks["registration_option"].status, VERIFIED)
        self.assertEqual(res.checks["location_info"].status, VERIFIED)


class TestDownAndUnknownSites(unittest.TestCase):
    def test_site_offline_marks_checks_not_checked(self):
        res = run_category_research(
            category="CAFE",
            html_lower="",
            page_text="",
            soup=None,
            dev_opportunity="NO_WEBSITE_LISTED_ON_MAPS",
        )
        self.assertEqual(res.category, "CAFE")
        for key, check in res.checks.items():
            self.assertEqual(check.status, "NOT_CHECKED")
        self.assertEqual(len(res.verified), 0)
        self.assertGreater(len(res.not_checked), 0)

    def test_generic_category_returns_clean_result(self):
        res = run_category_research(
            category="GENERIC",
            html_lower="<html><body>Some Store</body></html>",
            page_text="Some Store",
            soup=None,
            dev_opportunity="CUSTOM_MODERN",
        )
        self.assertEqual(res.category, "GENERIC")
        self.assertEqual(len(res.checks), 0)


class TestResearchFieldsExport(unittest.TestCase):
    def test_export_fields_structure(self):
        res = run_category_research(
            category="CAFE",
            html_lower="<html><body><h1>Cafe</h1><p>Open daily 9am to 9pm</p></body></html>",
            page_text="Cafe Open daily 9am to 9pm",
            soup=BeautifulSoup("<html><body><h1>Cafe</h1><p>Open daily 9am to 9pm</p></body></html>", "html.parser"),
            dev_opportunity="CUSTOM_MODERN",
        )
        fields = research_to_fields(res)
        expected_keys = {
            "Business_Category",
            "Category_Checks",
            "Verified_Info",
            "Website_Opportunities",
            "Unknown_Fields",
        }
        self.assertEqual(set(fields.keys()), expected_keys)
        self.assertIn("CAFE", fields["Business_Category"])
        self.assertIn("menu_online", fields["Category_Checks"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

