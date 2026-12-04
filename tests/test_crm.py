"""
tests/test_crm.py — Unit tests for the ProspectFlow SQLite CRM

Run:
    venv/bin/python3 -m unittest discover -s tests -v
"""

import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from crm import CRM_STATUSES, ProspectCRM


class TestProspectCRM(unittest.TestCase):
    def setUp(self):
        self.temp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.temp_db.close()
        self.crm = ProspectCRM(db_path=self.temp_db.name)

    def tearDown(self):
        if os.path.exists(self.temp_db.name):
            os.remove(self.temp_db.name)

    def test_upsert_lead_and_retrieve(self):
        lead_id, is_new = self.crm.upsert_lead({
            "Business_Name": "Blue Tokai Cafe",
            "Phone": "+919876543210",
            "Email": "info@bluetokai.com",
            "Website_URL": "https://bluetokai.com",
            "Maps_Link": "https://maps.google.com/?cid=12345",
            "place_key": "0x123:0x456",
            "name_key": "blue tokai cafe",
            "phone_key": "+919876543210",
            "domain_key": "bluetokai.com",
            "Dev_Opportunity": "CUSTOM_MODERN",
            "Lead_Score": 65,
            "Score_Category": "Medium Priority",
            "Business_Category": "CAFE",
        })
        self.assertTrue(is_new)
        self.assertGreater(lead_id, 0)

        fetched = self.crm.get_lead(lead_id)
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched["business_name"], "Blue Tokai Cafe")
        self.assertEqual(fetched["status"], "NEW")
        self.assertEqual(fetched["client_category"], "CAFE")

    def test_prevent_duplicate_businesses(self):
        # Insert first
        id1, new1 = self.crm.upsert_lead({
            "Business_Name": "Blue Tokai",
            "place_key": "0xabc:0xdef",
            "phone_key": "+919876543210",
        })
        self.assertTrue(new1)

        # Duplicate by place_key
        id2, new2 = self.crm.upsert_lead({
            "Business_Name": "Blue Tokai Different Title",
            "place_key": "0xabc:0xdef",
        })
        self.assertFalse(new2)
        self.assertEqual(id1, id2)

        # Duplicate by phone_key
        id3, new3 = self.crm.upsert_lead({
            "Business_Name": "Another Name",
            "phone_key": "+919876543210",
        })
        self.assertFalse(new3)
        self.assertEqual(id1, id3)

    def test_update_status(self):
        lead_id, _ = self.crm.upsert_lead({"Business_Name": "Zen Cafe"})
        self.assertEqual(self.crm.get_lead(lead_id)["status"], "NEW")

        for status in CRM_STATUSES:
            ok = self.crm.update_status(lead_id, status)
            self.assertTrue(ok)
            self.assertEqual(self.crm.get_lead(lead_id)["status"], status)

        with self.assertRaises(ValueError):
            self.crm.update_status(lead_id, "INVALID_STATUS_XYZ")

    def test_add_notes(self):
        lead_id, _ = self.crm.upsert_lead({"Business_Name": "Subko Coffee"})
        n1 = self.crm.add_note(lead_id, "First call scheduled for Monday.")
        n2 = self.crm.add_note(lead_id, "Owner interested in Shopify integration.")

        fetched = self.crm.get_lead(lead_id)
        self.assertEqual(len(fetched["notes"]), 2)
        self.assertEqual(fetched["notes"][0]["note"], "Owner interested in Shopify integration.")

    def test_contact_history(self):
        lead_id, _ = self.crm.upsert_lead({"Business_Name": "Subko Coffee"})
        self.crm.log_contact(lead_id, channel="CALL", summary="Spoke with manager", next_follow_up="2026-11-20")

        lead = self.crm.get_lead(lead_id)
        self.assertEqual(len(lead["contact_history"]), 1)
        self.assertEqual(lead["contact_history"][0]["channel"], "CALL")
        self.assertEqual(lead["next_follow_up_date"], "2026-11-20")
        self.assertIsNotNone(lead["last_contact_date"])

    def test_record_quotation_and_payment(self):
        lead_id, _ = self.crm.upsert_lead({"Business_Name": "Kala Ghoda Cafe"})

        # Record quote
        self.crm.record_quote(lead_id, 35000)
        lead = self.crm.get_lead(lead_id)
        self.assertEqual(lead["quoted_amount"], 35000.0)
        self.assertEqual(lead["status"], "QUOTATION_SENT")

        # Record partial payment
        self.crm.record_payment(lead_id, 15000, mark_won=False)
        lead = self.crm.get_lead(lead_id)
        self.assertEqual(lead["deal_amount"], 15000.0)
        self.assertEqual(lead["status"], "QUOTATION_SENT")

        # Record final payment -> WON
        self.crm.record_payment(lead_id, 20000, mark_won=True)
        lead = self.crm.get_lead(lead_id)
        self.assertEqual(lead["deal_amount"], 35000.0)
        self.assertEqual(lead["status"], "WON")

    def test_export_to_csv(self):
        self.crm.upsert_lead({"Business_Name": "Cafe One", "status": "NEW"})
        self.crm.upsert_lead({"Business_Name": "Cafe Two", "status": "INTERESTED"})

        export_path = os.path.join(os.path.dirname(self.temp_db.name), "test_crm_export.csv")
        try:
            count = self.crm.export_to_csv(export_path)
            self.assertEqual(count, 2)
            self.assertTrue(os.path.exists(export_path))

            # Filtered export
            count_interested = self.crm.export_to_csv(export_path, status="INTERESTED")
            self.assertEqual(count_interested, 1)
        finally:
            if os.path.exists(export_path):
                os.remove(export_path)


if __name__ == "__main__":
    unittest.main(verbosity=2)

