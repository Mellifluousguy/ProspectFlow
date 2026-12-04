"""
crm.py — Lightweight SQLite CRM for ProspectFlow
=================================================

Stores and manages leads discovered by ProspectFlow.
Tracks statuses, notes, contact history, quotes, deals, follow-ups,
and deduplicates businesses using Place ID, phone, domain, and name.

Supported Statuses:
  NEW
  REVIEWED
  CONTACTED
  INTERESTED
  NOT_INTERESTED
  QUOTATION_SENT
  WON
  LOST
  DO_NOT_CONTACT
"""

from __future__ import annotations

import csv
import datetime
import os
import sqlite3
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

CRM_STATUSES = [
    "NEW",
    "REVIEWED",
    "CONTACTED",
    "INTERESTED",
    "NOT_INTERESTED",
    "QUOTATION_SENT",
    "WON",
    "LOST",
    "DO_NOT_CONTACT",
]

DEFAULT_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prospectflow_crm.db")


class ProspectCRM:
    """SQLite-backed CRM manager for ProspectFlow."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            # Leads Table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS leads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    business_name TEXT NOT NULL,
                    phone TEXT,
                    email TEXT,
                    website_url TEXT,
                    maps_link TEXT,
                    place_key TEXT UNIQUE,
                    name_key TEXT,
                    phone_key TEXT,
                    domain_key TEXT,
                    dev_opportunity TEXT,
                    lead_score INTEGER DEFAULT 0,
                    score_category TEXT,
                    client_category TEXT,
                    status TEXT DEFAULT 'NEW',
                    last_contact_date TEXT,
                    next_follow_up_date TEXT,
                    quoted_amount REAL DEFAULT 0.0,
                    deal_amount REAL DEFAULT 0.0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

            # Notes Table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lead_id INTEGER NOT NULL,
                    note TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (lead_id) REFERENCES leads (id) ON DELETE CASCADE
                )
            """)

            # Contact History Table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS contact_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lead_id INTEGER NOT NULL,
                    channel TEXT NOT NULL,
                    direction TEXT DEFAULT 'OUTBOUND',
                    summary TEXT,
                    timestamp TEXT NOT NULL,
                    FOREIGN KEY (lead_id) REFERENCES leads (id) ON DELETE CASCADE
                )
            """)

            # Indices for deduplication and status lookup
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_place_key ON leads (place_key)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_name_key ON leads (name_key)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_phone_key ON leads (phone_key)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_domain_key ON leads (domain_key)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_leads_status ON leads (status)")
            conn.commit()

    def find_duplicate_lead_id(
        self,
        place_key: Optional[str] = None,
        name_key: Optional[str] = None,
        phone_key: Optional[str] = None,
        domain_key: Optional[str] = None,
    ) -> Optional[int]:
        """Check if business already exists in CRM by place_key, name, phone, or domain."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            if place_key:
                cursor.execute("SELECT id FROM leads WHERE place_key = ?", (place_key,))
                row = cursor.fetchone()
                if row:
                    return row["id"]

            if phone_key:
                cursor.execute("SELECT id FROM leads WHERE phone_key = ?", (phone_key,))
                row = cursor.fetchone()
                if row:
                    return row["id"]

            if domain_key:
                cursor.execute("SELECT id FROM leads WHERE domain_key = ?", (domain_key,))
                row = cursor.fetchone()
                if row:
                    return row["id"]

            if name_key:
                cursor.execute("SELECT id FROM leads WHERE name_key = ?", (name_key,))
                row = cursor.fetchone()
                if row:
                    return row["id"]

        return None

    def upsert_lead(self, lead_data: Dict[str, Any], update_existing: bool = False) -> Tuple[int, bool]:
        """
        Inserts or optionally updates a lead using deduplication fingerprints.
        Returns (lead_id, is_new).
        """
        now = datetime.datetime.now().isoformat(timespec="seconds")

        # Extract / compute fingerprints if missing
        place_key = lead_data.get("place_key")
        name_key = lead_data.get("name_key")
        phone_key = lead_data.get("phone_key")
        domain_key = lead_data.get("domain_key")

        dup_id = self.find_duplicate_lead_id(
            place_key=place_key,
            name_key=name_key,
            phone_key=phone_key,
            domain_key=domain_key,
        )

        with self._get_connection() as conn:
            cursor = conn.cursor()
            if dup_id:
                if update_existing:
                    cursor.execute("""
                        UPDATE leads SET
                            business_name = COALESCE(?, business_name),
                            phone = COALESCE(?, phone),
                            email = COALESCE(?, email),
                            website_url = COALESCE(?, website_url),
                            maps_link = COALESCE(?, maps_link),
                            dev_opportunity = COALESCE(?, dev_opportunity),
                            lead_score = COALESCE(?, lead_score),
                            score_category = COALESCE(?, score_category),
                            client_category = COALESCE(?, client_category),
                            updated_at = ?
                        WHERE id = ?
                    """, (
                        lead_data.get("Business_Name") or lead_data.get("business_name"),
                        lead_data.get("Phone") or lead_data.get("phone"),
                        lead_data.get("Email") or lead_data.get("email"),
                        lead_data.get("Website_URL") or lead_data.get("website_url"),
                        lead_data.get("Maps_Link") or lead_data.get("maps_link"),
                        lead_data.get("Dev_Opportunity") or lead_data.get("dev_opportunity"),
                        lead_data.get("Lead_Score") or lead_data.get("lead_score"),
                        lead_data.get("Score_Category") or lead_data.get("score_category"),
                        lead_data.get("Business_Category") or lead_data.get("client_category"),
                        now,
                        dup_id,
                    ))
                    conn.commit()
                return dup_id, False

            # Insert brand new lead
            status = lead_data.get("status", "NEW").upper()
            if status not in CRM_STATUSES:
                status = "NEW"

            cursor.execute("""
                INSERT INTO leads (
                    business_name, phone, email, website_url, maps_link,
                    place_key, name_key, phone_key, domain_key,
                    dev_opportunity, lead_score, score_category, client_category,
                    status, last_contact_date, next_follow_up_date,
                    quoted_amount, deal_amount, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                lead_data.get("Business_Name") or lead_data.get("business_name") or "Unknown",
                lead_data.get("Phone") or lead_data.get("phone") or "N/A",
                lead_data.get("Email") or lead_data.get("email") or "N/A",
                lead_data.get("Website_URL") or lead_data.get("website_url") or "N/A",
                lead_data.get("Maps_Link") or lead_data.get("maps_link") or "N/A",
                place_key,
                name_key,
                phone_key,
                domain_key,
                lead_data.get("Dev_Opportunity") or lead_data.get("dev_opportunity") or "N/A",
                lead_data.get("Lead_Score") or lead_data.get("lead_score") or 0,
                lead_data.get("Score_Category") or lead_data.get("score_category") or "Unqualified",
                lead_data.get("Business_Category") or lead_data.get("client_category") or "GENERIC",
                status,
                lead_data.get("last_contact_date"),
                lead_data.get("next_follow_up_date"),
                float(lead_data.get("quoted_amount", 0.0) or 0.0),
                float(lead_data.get("deal_amount", 0.0) or 0.0),
                now,
                now,
            ))
            new_id = cursor.lastrowid
            conn.commit()
            return new_id, True

    def import_leads(self, records: List[Dict[str, Any]], fingerprints_fn=None) -> Dict[str, int]:
        """
        Bulk import audited leads into CRM using optional fingerprints generator.
        """
        imported = 0
        skipped = 0
        for rec in records:
            fp = fingerprints_fn(rec) if fingerprints_fn else {}
            data = dict(rec)
            data["place_key"] = fp.get("place_key")
            data["name_key"] = fp.get("name_key")
            data["phone_key"] = fp.get("phone_key")
            data["domain_key"] = fp.get("domain_key")
            _, is_new = self.upsert_lead(data, update_existing=False)
            if is_new:
                imported += 1
            else:
                skipped += 1
        return {"imported": imported, "skipped": skipped, "total": len(records)}

    def get_lead(self, lead_id: int) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM leads WHERE id = ?", (lead_id,))
            row = cursor.fetchone()
            if not row:
                return None
            data = dict(row)

            # Fetch notes
            cursor.execute("SELECT id, note, created_at FROM notes WHERE lead_id = ? ORDER BY id DESC", (lead_id,))
            data["notes"] = [dict(r) for r in cursor.fetchall()]

            # Fetch contact history
            cursor.execute("SELECT id, channel, direction, summary, timestamp FROM contact_history WHERE lead_id = ? ORDER BY id DESC", (lead_id,))
            data["contact_history"] = [dict(r) for r in cursor.fetchall()]

            return data

    def list_leads(
        self,
        status: Optional[str] = None,
        client_category: Optional[str] = None,
        min_score: Optional[int] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """List leads with optional filtering."""
        query = "SELECT * FROM leads WHERE 1=1"
        params: List[Any] = []

        if status:
            query += " AND status = ?"
            params.append(status.upper())

        if client_category:
            query += " AND client_category = ?"
            params.append(client_category.upper())

        if min_score is not None:
            query += " AND lead_score >= ?"
            params.append(min_score)

        query += " ORDER BY lead_score DESC, id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query, params)
            return [dict(r) for r in cursor.fetchall()]

    def update_status(self, lead_id: int, new_status: str) -> bool:
        new_status = new_status.upper().strip()
        if new_status not in CRM_STATUSES:
            raise ValueError(f"Invalid status '{new_status}'. Allowed: {', '.join(CRM_STATUSES)}")

        now = datetime.datetime.now().isoformat(timespec="seconds")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE leads
                SET status = ?, updated_at = ?
                WHERE id = ?
            """, (new_status, now, lead_id))
            conn.commit()
            return cursor.rowcount > 0

    def add_note(self, lead_id: int, note: str) -> int:
        if not note.strip():
            raise ValueError("Note cannot be empty.")
        now = datetime.datetime.now().isoformat(timespec="seconds")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM leads WHERE id = ?", (lead_id,))
            if not cursor.fetchone():
                raise KeyError(f"Lead ID {lead_id} does not exist.")

            cursor.execute("""
                INSERT INTO notes (lead_id, note, created_at)
                VALUES (?, ?, ?)
            """, (lead_id, note.strip(), now))
            cursor.execute("UPDATE leads SET updated_at = ? WHERE id = ?", (now, lead_id))
            note_id = cursor.lastrowid
            conn.commit()
            return note_id

    def log_contact(
        self,
        lead_id: int,
        channel: str,
        summary: str = "",
        direction: str = "OUTBOUND",
        next_follow_up: Optional[str] = None,
    ) -> int:
        now = datetime.datetime.now().isoformat(timespec="seconds")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM leads WHERE id = ?", (lead_id,))
            if not cursor.fetchone():
                raise KeyError(f"Lead ID {lead_id} does not exist.")

            cursor.execute("""
                INSERT INTO contact_history (lead_id, channel, direction, summary, timestamp)
                VALUES (?, ?, ?, ?, ?)
            """, (lead_id, channel.strip(), direction.upper(), summary.strip(), now))
            history_id = cursor.lastrowid

            # Update last_contact_date and optional next_follow_up
            if next_follow_up:
                cursor.execute("""
                    UPDATE leads
                    SET last_contact_date = ?, next_follow_up_date = ?, updated_at = ?
                    WHERE id = ?
                """, (now, next_follow_up, now, lead_id))
            else:
                cursor.execute("""
                    UPDATE leads
                    SET last_contact_date = ?, updated_at = ?
                    WHERE id = ?
                """, (now, now, lead_id))

            conn.commit()
            return history_id

    def record_quote(self, lead_id: int, amount: float, set_status: bool = True) -> bool:
        if amount < 0:
            raise ValueError("Quoted amount cannot be negative.")
        now = datetime.datetime.now().isoformat(timespec="seconds")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, status FROM leads WHERE id = ?", (lead_id,))
            row = cursor.fetchone()
            if not row:
                raise KeyError(f"Lead ID {lead_id} does not exist.")

            new_status = "QUOTATION_SENT" if set_status else row["status"]
            cursor.execute("""
                UPDATE leads
                SET quoted_amount = ?, status = ?, updated_at = ?
                WHERE id = ?
            """, (float(amount), new_status, now, lead_id))
            conn.commit()
            return cursor.rowcount > 0

    def record_payment(self, lead_id: int, amount: float, mark_won: bool = True) -> bool:
        if amount < 0:
            raise ValueError("Payment amount cannot be negative.")
        now = datetime.datetime.now().isoformat(timespec="seconds")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, status FROM leads WHERE id = ?", (lead_id,))
            row = cursor.fetchone()
            if not row:
                raise KeyError(f"Lead ID {lead_id} does not exist.")

            new_status = "WON" if mark_won else row["status"]
            cursor.execute("""
                UPDATE leads
                SET deal_amount = deal_amount + ?, status = ?, updated_at = ?
                WHERE id = ?
            """, (float(amount), new_status, now, lead_id))
            conn.commit()
            return cursor.rowcount > 0

    def set_follow_up(self, lead_id: int, follow_up_date: str) -> bool:
        now = datetime.datetime.now().isoformat(timespec="seconds")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE leads
                SET next_follow_up_date = ?, updated_at = ?
                WHERE id = ?
            """, (follow_up_date.strip(), now, lead_id))
            conn.commit()
            return cursor.rowcount > 0

    def export_to_csv(self, filepath: str, status: Optional[str] = None) -> int:
        """Export CRM records to CSV."""
        leads = self.list_leads(status=status, limit=100000)
        if not leads:
            return 0

        keys = [
            "id", "business_name", "phone", "email", "website_url",
            "client_category", "status", "lead_score", "score_category",
            "dev_opportunity", "last_contact_date", "next_follow_up_date",
            "quoted_amount", "deal_amount", "created_at", "updated_at",
            "maps_link"
        ]

        os.makedirs(os.path.dirname(os.path.abspath(filepath)) or ".", exist_ok=True)
        with open(filepath, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
            writer.writeheader()
            for lead in leads:
                writer.writerow(lead)

        return len(leads)

