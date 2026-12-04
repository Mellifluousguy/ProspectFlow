"""
Google Maps Prospecting & Technical Website Auditor
Designed for Web Developers (MERN & Shopify Opportunity Prospecting)

Quick MERN Developer Analogy Guide:
- async def / await       ->  async function / await in Node.js
- Playwright async_api    ->  Same as Playwright / Puppeteer in JS (page.goto, page.locator)
- BeautifulSoup (soup)   ->  Cheerio (soup.find, soup.select)
- dict / list             ->  Objects { } / Arrays [ ]
- pandas.DataFrame.to_csv ->  json2csv (takes array of objects and exports to CSV)
- try / except            ->  try / catch
"""

import argparse
import asyncio
import csv
import datetime
import glob
import json
import os
import random
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from typing import Dict, List, Optional, Set, Tuple

# Automatically re-execute inside local ./venv if user didn't activate it!
script_dir = os.path.dirname(os.path.abspath(__file__))
venv_python = os.path.join(script_dir, "venv", "bin", "python3")
if os.path.exists(venv_python) and sys.executable != venv_python and "venv" not in sys.prefix:
    os.execv(venv_python, [venv_python] + sys.argv)

from bs4 import BeautifulSoup
import pandas as pd
from playwright.async_api import Browser, BrowserContext, Page, async_playwright

try:
    import pyautogui
except ImportError:
    pyautogui = None

# Import the new, testable lead qualification engine.
# classifier.py lives next to main.py inside the same project folder.
from classifier import (
    LeadClassification,
    classify_website_result,
    count_usability_flags,
    detect_cms,
    is_parked_domain,
)
from scorer import DEFAULT_WEIGHTS, ScoringWeights, lead_score_to_fields, score_lead
from research import (
    CategoryResearchResult,
    detect_category,
    research_to_fields,
    run_category_research,
)
from crm import CRM_STATUSES, ProspectCRM


# ==============================================================================
# 1. HELPER REGEX & UTILITIES
# ==============================================================================

# Regex to detect international and local phone numbers
PHONE_REGEX = re.compile(
    r'(?:(?:\+|00)[1-9]\d{0,2}[ -]?)?(?:\(?\d{2,5}\)?[- ]?)?\d{3,5}[- ]?\d{4,5}'
)

# Robust email extraction regex (avoids image extensions and junk assets)
EMAIL_REGEX = re.compile(
    r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b'
)

# Common binary / media extensions to ignore when extracting emails
IGNORED_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp', '.ico', '.css', '.js')


def clean_url(raw_url: Optional[str]) -> Optional[str]:
    """
    Cleans Google redirect links like:
    https://www.google.com/url?q=https://example.com/&sa=...
    and returns the direct website URL.
    """
    if not raw_url:
        return None
    
    if "google.com/url?" in raw_url:
        parsed = urllib.parse.urlparse(raw_url)
        params = urllib.parse.parse_qs(parsed.query)
        target = params.get("q", [raw_url])[0]
        return target
    return raw_url


def extract_emails_from_text(html_text: str) -> List[str]:
    """
    Finds all valid emails inside raw HTML / text, filtering out media false positives.
    """
    candidates = EMAIL_REGEX.findall(html_text)
    valid_emails = []
    for email in candidates:
        email_clean = email.lower().strip()
        # Filter false-positive image file names (e.g. user@2x.png)
        if any(email_clean.endswith(ext) for ext in IGNORED_EXTENSIONS):
            continue
        # Filter fake/placeholder example domains
        if any(domain in email_clean for domain in ['example.com', 'domain.com', 'sentry.io']):
            continue
        if email_clean not in valid_emails:
            valid_emails.append(email_clean)
    return valid_emails


def get_query_folder_name(query: str) -> str:
    """
    Creates a safe, clean folder name from the search query placed inside the 'leads/' directory.
    e.g., 'boutique clothing stores in Pune' -> 'leads/boutique_clothing_stores_in_pune'
    """
    clean = re.sub(r'[^\w\s-]', '', query).strip()
    clean = re.sub(r'[-\s]+', '_', clean).lower()
    folder_name = clean or "leads_output"
    return os.path.join(script_dir, "leads", folder_name)


def format_phone_number(raw_phone: Optional[str], default_country_code: str = "91") -> Optional[str]:
    """
    Cleans scraped phone strings (removing spaces, dashes, brackets, and Unicode icons)
    and normalizes them into E.164 format (e.g. '+917666309752'). Returns None if invalid.
    """
    if not raw_phone:
        return None

    raw_str = str(raw_phone).strip()
    if not raw_str or raw_str.upper() in ("N/A", "NONE", "NULL", "NAN"):
        return None

    # Drop trailing extension numbers before stripping symbols
    raw_str = re.split(r'(?:\bext\.?|\bx)\s*\d+', raw_str, maxsplit=1, flags=re.IGNORECASE)[0]
    cleaned = re.sub(r'[^\d+]', '', raw_str)
    cc = re.sub(r'\D', '', default_country_code) or "91"

    if cleaned.startswith("+"):
        digits = cleaned[1:].replace("+", "")
    elif cleaned.startswith("00"):
        digits = cleaned[2:].replace("+", "")
    else:
        cleaned = cleaned.replace("+", "")
        if cleaned.startswith("0"):
            # Strip domestic trunk '0' (e.g. '076663 09752' -> '7666309752')
            national = cleaned.lstrip("0")
            if len(national) < 10:
                return None
            digits = f"{cc}{national}" if len(national) == 10 else national
        elif len(cleaned) == 10:
            digits = f"{cc}{cleaned}"
        elif len(cleaned) == len(cc) + 10 and cleaned.startswith(cc):
            digits = cleaned
        elif 11 <= len(cleaned) <= 15:
            digits = cleaned
        else:
            return None

    if not (10 <= len(digits) <= 15):
        return None

    return f"+{digits}"


# ==============================================================================
# 1.5 PERMANENT COMPANY DEDUPLICATION REGISTRY
# ==============================================================================

SEEN_COMPANIES_FILE = os.path.join(script_dir, "seen_companies.json")

# Multi-tenant social/directory hosts where the domain alone is shared by many businesses
SHARED_PLATFORM_HOSTS = {
    "instagram.com", "facebook.com", "fb.com", "linkedin.com", "youtube.com",
    "youtu.be", "twitter.com", "x.com", "linktr.ee", "wa.me", "whatsapp.com",
    "zomato.com", "swiggy.com", "justdial.com", "indiamart.com", "sulekha.com",
    "urbancompany.com", "sites.google.com", "google.com", "business.site",
}


def extract_place_key(maps_link: Optional[str]) -> Optional[str]:
    """Extracts a stable canonical Google Maps Place/CID key independent of query parameters."""
    if not maps_link:
        return None
    link = str(maps_link).strip()
    if not link or link.upper() in ("N/A", "NONE", "NAN"):
        return None

    cid_match = re.search(r'!1s(0x[0-9a-fA-F]+:0x[0-9a-fA-F]+)', link)
    if cid_match:
        return cid_match.group(1).lower()

    place_id_match = re.search(r'!19s(ChIJ[A-Za-z0-9_-]+)', link)
    if place_id_match:
        return place_id_match.group(1)

    if "/maps/place/" in link:
        return link.split("?")[0].rstrip("/").lower()
    return None


def normalize_business_name(name: Optional[str]) -> Optional[str]:
    """Normalizes business titles so casing/spacing/punctuation variants match consistently."""
    if not name:
        return None
    text = str(name).strip()
    if not text or text.upper() in ("N/A", "NONE", "NAN"):
        return None
    norm = re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', text.lower())).strip()
    return norm if len(norm) >= 2 else None


def extract_domain_key(website_url: Optional[str]) -> Optional[str]:
    """
    Extracts a canonical website identifier (custom domain, or platform/handle for social links)
    without causing false collisions between unrelated companies on Instagram/Canva/Google Sites.
    """
    if not website_url:
        return None
    raw = str(website_url).strip()
    if not raw or raw.upper() in ("N/A", "NONE", "NAN"):
        return None

    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urllib.parse.urlparse(raw)
    host = parsed.netloc.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host:
        return None

    is_shared = host in SHARED_PLATFORM_HOSTS or any(
        host.endswith("." + shared) for shared in ("instagram.com", "facebook.com", "google.com")
    )
    if is_shared:
        clean_path = parsed.path.strip("/").lower()
        # Invite/root links without a stable handle should not dedup unrelated businesses
        if not clean_path or clean_path.startswith("invites"):
            return None
        subpath = "/".join(clean_path.split("/")[:2])
        return f"{host}/{subpath}"

    return host


class SeenCompanyStore:
    """
    Persistent registry (seen_companies.json) that tracks every company ever scraped across runs
    by Google Maps Place ID/CID, normalized Business Name, E.164 Phone, and Website Domain.
    """

    def __init__(
        self,
        filepath: Optional[str] = SEEN_COMPANIES_FILE,
        default_country_code: str = "91",
        load_existing: bool = True,
        reset: bool = False,
    ):
        self.filepath = filepath
        self.default_country_code = default_country_code
        self.place_keys: Set[str] = set()
        self.name_keys: Set[str] = set()
        self.phone_keys: Set[str] = set()
        self.domain_keys: Set[str] = set()
        self.companies: List[Dict] = []

        if not load_existing or not filepath:
            return

        if reset:
            self.save()
            print(f"🧹 Cleared company history registry: '{os.path.basename(filepath)}'")
            return

        if os.path.exists(filepath):
            self._load_file(filepath)
        else:
            imported = self._bootstrap_from_workspace()
            self.save()
            if imported > 0:
                print(
                    f"📚 Initialized '{os.path.basename(filepath)}' from existing folders "
                    f"({len(self.companies)} unique historical companies locked out from repeats)."
                )

    def _load_file(self, filepath: str) -> None:
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.place_keys = set(data.get("place_keys", []))
            self.name_keys = set(data.get("name_keys", []))
            self.phone_keys = set(data.get("phone_keys", []))
            self.domain_keys = set(data.get("domain_keys", []))
            self.companies = list(data.get("companies", []))
        except Exception as err:
            print(f"⚠️ Could not load '{filepath}' ({err}). Starting with empty history.")

    def _ingest_rows(self, rows, source_label: str) -> int:
        added = 0
        for row in rows:
            if isinstance(row, dict) and not self.is_seen_record(row):
                self.mark_seen(row, query=source_label)
                added += 1
        return added

    def _bootstrap_from_workspace(self) -> int:
        """Backfills registry from previously scraped leads/*/{leads.json,leads.csv}, */{leads.json,leads.csv}, and leads_output.csv."""
        imported = 0
        json_files = sorted(set(
            glob.glob(os.path.join(script_dir, "leads", "*", "leads.json")) +
            glob.glob(os.path.join(script_dir, "*", "leads.json"))
        ))
        csv_files = sorted(set(
            glob.glob(os.path.join(script_dir, "leads", "*", "leads.csv")) +
            glob.glob(os.path.join(script_dir, "*", "leads.csv"))
        ))
        root_csv = os.path.join(script_dir, "leads_output.csv")
        if os.path.exists(root_csv):
            csv_files.append(root_csv)

        for jpath in json_files:
            try:
                rel = os.path.relpath(jpath, script_dir)
                with open(jpath, "r", encoding="utf-8") as f:
                    rows = json.load(f)
                if isinstance(rows, list):
                    imported += self._ingest_rows(rows, rel)
            except Exception:
                pass

        for cpath in csv_files:
            try:
                rel = os.path.relpath(cpath, script_dir)
                with open(cpath, "r", encoding="utf-8", newline="") as f:
                    imported += self._ingest_rows(csv.DictReader(f), rel)
            except Exception:
                pass

        return imported

    def clone_in_memory(self) -> "SeenCompanyStore":
        """Creates an in-memory snapshot so scrape retries don't mutate disk before export."""
        clone = SeenCompanyStore(
            filepath=None,
            default_country_code=self.default_country_code,
            load_existing=False,
        )
        clone.place_keys = set(self.place_keys)
        clone.name_keys = set(self.name_keys)
        clone.phone_keys = set(self.phone_keys)
        clone.domain_keys = set(self.domain_keys)
        return clone

    def get_fingerprints(
        self,
        name: Optional[str] = None,
        phone: Optional[str] = None,
        website_url: Optional[str] = None,
        maps_link: Optional[str] = None,
    ) -> Dict[str, Optional[str]]:
        return {
            "place_key": extract_place_key(maps_link),
            "name_key": normalize_business_name(name),
            "phone_key": format_phone_number(phone, default_country_code=self.default_country_code),
            "domain_key": extract_domain_key(website_url),
        }

    def duplicate_reason(
        self,
        name: Optional[str] = None,
        phone: Optional[str] = None,
        website_url: Optional[str] = None,
        maps_link: Optional[str] = None,
    ) -> Optional[str]:
        fp = self.get_fingerprints(name=name, phone=phone, website_url=website_url, maps_link=maps_link)
        if fp["place_key"] and fp["place_key"] in self.place_keys:
            return "place_id"
        if fp["name_key"] and fp["name_key"] in self.name_keys:
            return "business_name"
        if fp["phone_key"] and fp["phone_key"] in self.phone_keys:
            return "phone"
        if fp["domain_key"] and fp["domain_key"] in self.domain_keys:
            return "website_domain"
        return None

    def is_seen(
        self,
        name: Optional[str] = None,
        phone: Optional[str] = None,
        website_url: Optional[str] = None,
        maps_link: Optional[str] = None,
    ) -> bool:
        return self.duplicate_reason(name=name, phone=phone, website_url=website_url, maps_link=maps_link) is not None

    def is_seen_record(self, record: Dict) -> bool:
        return self.is_seen(
            name=record.get("Business_Name"),
            phone=record.get("Phone"),
            website_url=record.get("Website_URL"),
            maps_link=record.get("Maps_Link"),
        )

    def mark_seen(self, record: Dict, query: str = "") -> None:
        fp = self.get_fingerprints(
            name=record.get("Business_Name"),
            phone=record.get("Phone"),
            website_url=record.get("Website_URL"),
            maps_link=record.get("Maps_Link"),
        )
        if fp["place_key"]:
            self.place_keys.add(fp["place_key"])
        if fp["name_key"]:
            self.name_keys.add(fp["name_key"])
        if fp["phone_key"]:
            self.phone_keys.add(fp["phone_key"])
        if fp["domain_key"]:
            self.domain_keys.add(fp["domain_key"])

        if self.filepath is not None:
            self.companies.append({
                "Business_Name": (record.get("Business_Name") or "").strip(),
                "Phone": fp["phone_key"] or "N/A",
                "Website_Domain": fp["domain_key"] or "N/A",
                "Place_Key": fp["place_key"] or "N/A",
                "Source_Query": query,
                "First_Seen": datetime.datetime.now().isoformat(timespec="seconds"),
            })

    def add_many(self, records: List[Dict], query: str = "") -> int:
        added = 0
        for rec in records:
            if not self.is_seen_record(rec):
                self.mark_seen(rec, query=query)
                added += 1
        return added

    def save(self) -> None:
        if not self.filepath:
            return
        payload = {
            "total_unique_companies": len(self.companies),
            "place_keys": sorted(self.place_keys),
            "name_keys": sorted(self.name_keys),
            "phone_keys": sorted(self.phone_keys),
            "domain_keys": sorted(self.domain_keys),
            "companies": self.companies,
        }
        tmp_path = f"{self.filepath}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, self.filepath)


# ==============================================================================
# 2. GOOGLE MAPS SCRAPER
# ==============================================================================

async def scrape_google_maps(
    context: BrowserContext,
    query: str,
    max_results: int = 10,
    headed: bool = False,
    seen_store: Optional[SeenCompanyStore] = None,
) -> List[Dict]:
    """
    Navigates Google Maps, handles cookie popups, scrolls past already-seen businesses,
    and extracts unique, never-before-seen business listings.
    """
    session_seen = seen_store.clone_in_memory() if seen_store else SeenCompanyStore(filepath=None, load_existing=False)
    print(f"\n🔍 [1/3] Searching Google Maps for: '{query}' (Target: {max_results} new unique leads)...")
    page: Page = await context.new_page()

    # Encode query for Google Maps search URL
    search_url = f"https://www.google.com/maps/search/{urllib.parse.quote_plus(query)}"
    
    loaded = False
    for attempt in range(1, 4):
        try:
            await page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
            loaded = True
            break
        except Exception as e:
            if attempt < 3:
                print(f"⚠️ Network hiccup loading Google Maps (attempt {attempt}/3). Retrying in 2s...")
                await asyncio.sleep(2)
            else:
                print(f"⚠️ Error loading Google Maps after 3 attempts: {e}")
                await page.close()
                return []

    # Handle Google Cookie Consent Banner if present (common in Europe/India/various regions)
    consent_selectors = [
        "button:has-text('Accept all')",
        "button:has-text('I agree')",
        "form:has-text('Accept') button",
        "button[aria-label='Accept all']"
    ]
    for selector in consent_selectors:
        try:
            consent_btn = page.locator(selector).first
            if await consent_btn.is_visible(timeout=2500):
                await consent_btn.click()
                await page.wait_for_timeout(1000)
                break
        except Exception:
            pass

    # Wait for the scrollable feed container ('div[role="feed"]')
    feed_selector = 'div[role="feed"]'
    try:
        await page.wait_for_selector(feed_selector, timeout=15000)
    except Exception:
        print("⚠️ Could not locate 'div[role=\"feed\"]'. Google Maps may have rendered a single place or alternative view.")
        # If Google jumped directly to a single business result
        if "google.com/maps/place" in page.url:
            name = await page.title()
            name = name.replace(" - Google Maps", "").strip()
            await page.close()
            single_record = {
                "Business_Name": name,
                "Phone": None,
                "Rating": None,
                "Reviews": 0,
                "Website_URL": None,
                "Maps_Link": page.url,
            }
            dup = session_seen.duplicate_reason(name=name, maps_link=page.url)
            if dup:
                print(f"⏭️  Skipping '{name}' — already in permanent company history ({dup}).")
                return []
            return [single_record]
        await page.close()
        return []

    feed = page.locator(feed_selector)

    # Scroll smoothly until we discover max_results BRAND-NEW companies
    print("📜 Scrolling Google Maps feed to discover new unseen listings...")
    new_candidate_keys = set()
    scroll_attempts = 0
    max_scrolls = 80
    stagnant_scrolls = 0
    prev_anchor_count = 0

    while scroll_attempts < max_scrolls:
        # Each business listing card has an anchor with '/maps/place/'
        place_anchors = await page.locator('div[role="feed"] a.hfpxzc').all()

        for anchor in place_anchors:
            try:
                href = await anchor.get_attribute("href")
                label = await anchor.get_attribute("aria-label")
                if href and "/maps/place/" in href:
                    if not session_seen.is_seen(name=label, maps_link=href):
                        dedup_key = extract_place_key(href) or normalize_business_name(label) or href
                        new_candidate_keys.add(dedup_key)
            except Exception:
                pass

        if len(new_candidate_keys) >= max_results:
            break

        # Check if Google reached end of list
        end_text_visible = await page.locator("text=\"You've reached the end of the list\"").is_visible()
        if end_text_visible:
            break

        if len(place_anchors) == prev_anchor_count:
            stagnant_scrolls += 1
            if stagnant_scrolls >= 4:
                break
        else:
            stagnant_scrolls = 0
            prev_anchor_count = len(place_anchors)

        # Scroll the feed element down (similar to element.scrollBy in JavaScript)
        await feed.evaluate("el => el.scrollBy({ top: 1400, behavior: 'smooth' })")
        await page.wait_for_timeout(1200)
        scroll_attempts += 1

    # Extract detailed listing information from cards
    cards = await page.locator('div[role="feed"] > div > div[jsaction]').all()
    if not cards:
        cards = await page.locator('div[role="feed"] div.Nv2PK').all()

    print(f"📦 Found {len(cards)} visible listing cards. Filtering out already-seen companies...")
    raw_listings = []
    skipped_duplicates = 0

    for index, card in enumerate(cards):
        if len(raw_listings) >= max_results:
            break

        try:
            # 1. Business Name & Google Maps URL
            anchor = card.locator("a.hfpxzc").first
            if not await anchor.count():
                continue

            maps_link = await anchor.get_attribute("href") or ""
            name = await anchor.get_attribute("aria-label") or ""

            if not name:
                # Fallback to headline text
                headline = card.locator(".qBF1Pd, div.fontHeadlineSmall").first
                if await headline.count():
                    name = (await headline.text_content() or "").strip()

            if not name:
                continue

            # Fast pre-click duplicate check by Maps Place ID / Name
            pre_dup = session_seen.duplicate_reason(name=name, maps_link=maps_link)
            if pre_dup:
                skipped_duplicates += 1
                continue

            card_text = (await card.inner_text()) or ""

            # 2. Rating & Reviews
            rating = None
            reviews = 0
            rating_el = card.locator("span.MW4etd").first
            if await rating_el.count():
                try:
                    rating = float((await rating_el.text_content() or "0").strip())
                except ValueError:
                    pass

            reviews_el = card.locator("span.UY7F9").first
            if await reviews_el.count():
                rev_text = (await reviews_el.text_content() or "").strip()
                rev_match = re.search(r'([\d,]+)', rev_text)
                if rev_match:
                    reviews = int(rev_match.group(1).replace(",", ""))

            # 3. Official Website URL
            website_url = None
            # Check for direct 'Website' button inside card
            website_btn = card.locator('a[data-item-id="authority"], a[aria-label*="Website" i], a[aria-label*="website"]').first
            if await website_btn.count():
                raw_href = await website_btn.get_attribute("href")
                website_url = clean_url(raw_href)

            # 4. Phone Number (via regex from card text)
            phone = None
            # Match standard phone numbers (at least 7 digits)
            for line in card_text.split("\n"):
                clean_line = line.strip()
                # Check for explicit phone patterns
                phone_match = PHONE_REGEX.search(clean_line)
                if phone_match:
                    candidate = phone_match.group(0).strip()
                    # Filter out ratings or year numbers like '4.5' or '2024'
                    digit_count = sum(c.isdigit() for c in candidate)
                    if digit_count >= 8:
                        phone = candidate
                        break

            # If website or phone was not on the preview card, click card to open details pane
            if not website_url or not phone:
                try:
                    await anchor.scroll_into_view_if_needed()
                    await anchor.click()
                    await page.wait_for_timeout(1400)

                    # Inspect side details pane (div[role="main"]) for website & phone
                    if not website_url:
                        pane_web = page.locator(
                            'div[role="main"] a[data-item-id="authority"], div[role="main"] a[aria-label*="Website" i]'
                        ).first
                        if await pane_web.count():
                            website_url = clean_url(await pane_web.get_attribute("href"))

                    if not phone:
                        # 1. Check data-item-id containing phone
                        pane_phone = page.locator('div[role="main"] button[data-item-id*="phone"]').first
                        if await pane_phone.count():
                            phone_aria = await pane_phone.get_attribute("aria-label") or ""
                            phone_text = await pane_phone.text_content() or ""
                            phone = phone_text.strip() or phone_aria.replace("Phone:", "").strip()

                        # 2. Check tel: links in main details pane
                        if not phone:
                            tel_el = page.locator('div[role="main"] a[href^="tel:"]').first
                            if await tel_el.count():
                                raw_tel = (await tel_el.get_attribute("href") or "").replace("tel:", "").strip()
                                if raw_tel:
                                    phone = raw_tel

                        # 3. Check any button/element with aria-label containing phone number pattern
                        if not phone:
                            phone_aria_el = page.locator('div[role="main"] [aria-label*="Phone" i], div[role="main"] [data-tooltip*="phone" i]').first
                            if await phone_aria_el.count():
                                aria_val = await phone_aria_el.get_attribute("aria-label") or ""
                                match = PHONE_REGEX.search(aria_val)
                                if match:
                                    phone = match.group(0).strip()
                except Exception:
                    pass

            # Post-enrichment duplicate check by Phone / Website Domain too
            post_dup = session_seen.duplicate_reason(
                name=name,
                phone=phone,
                website_url=website_url,
                maps_link=maps_link,
            )
            if post_dup:
                skipped_duplicates += 1
                print(f"   ⏭️  Skipped duplicate/seen company '{name}' (matched by {post_dup}).")
                continue

            record = {
                "Business_Name": name,
                "Phone": phone or "N/A",
                "Rating": rating,
                "Reviews": reviews,
                "Website_URL": website_url,
                "Maps_Link": maps_link
            }
            session_seen.mark_seen(record, query=query)
            raw_listings.append(record)

        except Exception as e:
            continue

    await page.close()
    print(f"✅ Collected {len(raw_listings)} new unique listings (skipped {skipped_duplicates} already-seen/duplicate cards).")
    return raw_listings


# ==============================================================================
# 3. TECHNICAL WEBSITE AUDITOR & TECH STACK DETECTOR
# ==============================================================================

async def audit_single_website(
    context: BrowserContext,
    listing: Dict,
    current_index: int,
    total_count: int,
    business_category: str = "GENERIC",
) -> Dict:
    """
    Audits a single business website using a structured three-stage probe:

    Stage 1 — DNS pre-check (socket.getaddrinfo, 3 s)
        Distinguishes NXDOMAIN / network errors from other failures.

    Stage 2 — HTTP probe via Playwright (15 s, one retry on timeout)
        Separates persistent timeouts from transient ones, checks HTTP status,
        and detects parked / redirect domains.

    Stage 3 — Content analysis (unchanged logic + usability red-flag scan)
        Checks mobile responsiveness, CMS fingerprints, email extraction, and
        new usability flags.

    The result dict preserves all original fields and adds three new ones:
        Confidence         – "HIGH" / "MEDIUM" / "LOW"
        Needs_Manual_Review – True when confidence is LOW
        Audit_Notes        – Pipe-separated human-readable explanation
    """
    name = listing.get("Business_Name", "Unknown")
    website = listing.get("Website_URL")

    # ------------------------------------------------------------------
    # Base result structure — all original fields preserved
    # ------------------------------------------------------------------
    result: Dict = {
        "Business_Name": name,
        "Phone": listing.get("Phone", "N/A"),
        "Email": "N/A",
        "Rating": listing.get("Rating"),
        "Reviews": listing.get("Reviews", 0),
        "Website_URL": website or "N/A",
        "Is_Shopify": False,
        "Mobile_Responsive": None,  # null: No website available to test initially
        "Dev_Opportunity": "NO_WEBSITE_LISTED_ON_MAPS",
        "Maps_Link": listing.get("Maps_Link", "N/A"),
        # --- Contact Verification Fields ---
        "Phone_Verification_Status": "AVAILABLE_ON_MAPS" if (listing.get("Phone") and listing.get("Phone") != "N/A") else "UNAVAILABLE_ON_MAPS",
        "Email_Verification_Status": "UNCHECKED",
        "Contact_Confidence": "HIGH" if (listing.get("Phone") and listing.get("Phone") != "N/A") else "LOW",
        # --- Qualification fields ---
        "Confidence": "LOW",
        "Needs_Manual_Review": True,
        "Audit_Notes": "",
    }

    def _apply_classification(cls: LeadClassification) -> None:
        """Stamp a LeadClassification onto the result dict in-place."""
        result["Dev_Opportunity"] = cls.dev_opportunity
        result["Confidence"] = cls.confidence
        result["Needs_Manual_Review"] = cls.needs_manual_review
        result["Audit_Notes"] = cls.audit_notes

    # ==================================================================
    # Case 1 — No website listed on Google Maps
    # ==================================================================
    if not website or str(website).strip().upper() in ("", "N/A", "NONE", "NULL", "NAN"):
        cls = classify_website_result(website_url=None)
        _apply_classification(cls)
        result["Mobile_Responsive"] = None  # null: No website available to test
        result["Email_Verification_Status"] = "NOT_AVAILABLE_WITHOUT_WEBSITE"
        print(f"[{current_index}/{total_count}] 🏷️  '{name}' -> NO_WEBSITE_LISTED_ON_MAPS (Unverified)")
        lead_score = score_lead(result)
        result.update(lead_score_to_fields(lead_score))
        print(f"             🎯 Score: {lead_score.score}/100 [{lead_score.category}]")
        result.update(research_to_fields(run_category_research(
            category=business_category, dev_opportunity="NO_WEBSITE_LISTED_ON_MAPS")))
        return result

    # ==================================================================
    # Stage 1 — DNS pre-check
    # ==================================================================
    dns_failed = False
    try:
        parsed_for_dns = urllib.parse.urlparse(website if "://" in website else f"https://{website}")
        hostname = parsed_for_dns.hostname or ""
        if hostname:
            # Run the blocking DNS call in a thread so the event loop is not blocked
            await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM),
            )
    except (socket.gaierror, OSError):
        dns_failed = True
    except Exception:
        pass  # Unexpected error — let the HTTP probe surface it

    if dns_failed:
        cls = classify_website_result(website_url=website, dns_failed=True)
        _apply_classification(cls)
        result["Mobile_Responsive"] = None  # null: No responsive test possible
        result["Email_Verification_Status"] = "DOMAIN_NOT_RESOLVED"
        print(f"[{current_index}/{total_count}] 🔴 '{name}' -> WEBSITE_NOT_FOUND (DNS lookup failed)")
        lead_score = score_lead(result)
        result.update(lead_score_to_fields(lead_score))
        print(f"             🎯 Score: {lead_score.score}/100 [{lead_score.category}]")
        result.update(research_to_fields(run_category_research(
            category=business_category, dev_opportunity="WEBSITE_NOT_FOUND")))
        return result

    # ==================================================================
    # Stage 2 — HTTP probe via Playwright (with one retry on timeout)
    # ==================================================================
    page: Page = await context.new_page()

    # PERFORMANCE BOOST: Abort heavy media requests (images, fonts, stylesheets).
    # This keeps memory usage tiny and audits websites in ~1-2 seconds instead of 15 seconds!
    await page.route(
        "**/*",
        lambda route: route.abort()
        if route.request.resource_type in ["image", "media", "font"]
        else route.continue_()
    )

    response = None
    timed_out = False
    timed_out_on_retry = False
    exception_name = ""
    http_status: Optional[int] = None
    final_url: str = website

    try:
        response = await page.goto(website, timeout=15000, wait_until="domcontentloaded")
    except Exception as e:
        exc = type(e).__name__
        # Playwright timeout names vary by version
        if "Timeout" in exc or "timeout" in str(e).lower():
            timed_out = True
            print(f"[{current_index}/{total_count}] ⏳ '{name}' -> First load timed out, retrying…")
            await asyncio.sleep(2)
            try:
                response = await page.goto(website, timeout=15000, wait_until="domcontentloaded")
                timed_out_on_retry = False  # retry succeeded
            except Exception as e2:
                exc2 = type(e2).__name__
                if "Timeout" in exc2 or "timeout" in str(e2).lower():
                    timed_out_on_retry = True
                else:
                    exception_name = exc2
        else:
            exception_name = exc

    # Capture final URL (after all browser-side redirects)
    try:
        final_url = page.url or website
    except Exception:
        final_url = website

    # Capture HTTP status if we got a response
    if response is not None:
        try:
            http_status = response.status
        except Exception:
            http_status = None

    # Early-exit for persistent timeout or unrecoverable exception before reading DOM
    if (timed_out and timed_out_on_retry) or (exception_name and response is None):
        await page.close()
        cls = classify_website_result(
            website_url=website,
            timed_out=timed_out,
            timed_out_on_retry=timed_out_on_retry,
            exception_name=exception_name,
        )
        _apply_classification(cls)
        tag = cls.dev_opportunity
        result["Mobile_Responsive"] = "UNKNOWN"  # Inconclusive / unverified
        result["Email_Verification_Status"] = "UNREACHABLE_TIMEOUT"
        print(f"[{current_index}/{total_count}] ⚠️  '{name}' -> {tag} ({exception_name or 'persistent timeout'})")
        lead_score = score_lead(result)
        result.update(lead_score_to_fields(lead_score))
        print(f"             🎯 Score: {lead_score.score}/100 [{lead_score.category}]")
        result.update(research_to_fields(run_category_research(
            category=business_category, dev_opportunity=tag)))
        return result

    # HTTP error (4xx / 5xx) — confirmed broken
    if http_status is not None and http_status >= 400:
        await page.close()
        cls = classify_website_result(
            website_url=website,
            timed_out=timed_out,
            http_status=http_status,
        )
        _apply_classification(cls)
        result["Mobile_Responsive"] = None  # null: broken page, not testable
        result["Email_Verification_Status"] = f"HTTP_{http_status}_ERROR"
        print(f"[{current_index}/{total_count}] ⚠️  '{name}' -> WEBSITE_OFFLINE (HTTP {http_status})")
        lead_score = score_lead(result)
        result.update(lead_score_to_fields(lead_score))
        print(f"             🎯 Score: {lead_score.score}/100 [{lead_score.category}]")
        result.update(research_to_fields(run_category_research(
            category=business_category, dev_opportunity="WEBSITE_OFFLINE")))
        return result

    # ==================================================================
    # Stage 3 — Content analysis (page loaded successfully)
    # ==================================================================
    try:
        html_content = await page.content()
    except Exception:
        html_content = ""

    soup = BeautifulSoup(html_content, "html.parser")
    html_lower = html_content.lower()

    # Extract visible text for parked-domain and usability checks
    page_text = soup.get_text(separator=" ", strip=True) if soup else ""
    page_title = (soup.title.string or "") if (soup and soup.title) else ""

    # ------------------------------------------------------------------
    # A. Parked / Redirect detection (new)
    # ------------------------------------------------------------------
    is_parked, parked_reason = is_parked_domain(
        page_text_lower=page_text.lower(),
        page_title_lower=page_title.lower(),
        final_url=final_url,
        original_url=website,
    )

    # ------------------------------------------------------------------
    # B. Mobile Responsiveness Check (<meta name="viewport">)
    # ------------------------------------------------------------------
    has_viewport = bool(soup.find("meta", attrs={"name": re.compile(r"^viewport$", re.I)}))
    result["Mobile_Responsive"] = has_viewport

    # ------------------------------------------------------------------
    # C. Tech Stack Detection via classifier module (Shopify, CMS, etc.)
    # ------------------------------------------------------------------
    is_shopify = False
    detected_cms_name: Optional[str] = detect_cms(html_lower)

    if detected_cms_name == "Shopify":
        is_shopify = True
        detected_cms_name = None  # Is_Shopify flag carries this
    else:
        # Double-check Shopify via browser JS environment (unchanged from original)
        try:
            has_shopify_obj = await page.evaluate("() => Boolean(window.Shopify)")
            if has_shopify_obj:
                is_shopify = True
                detected_cms_name = None
        except Exception:
            pass

    result["Is_Shopify"] = is_shopify

    # ------------------------------------------------------------------
    # D. Contact Info Extraction (Email) — identical to original logic
    # ------------------------------------------------------------------
    found_emails = extract_emails_from_text(html_content)

    for mailto in soup.select('a[href^="mailto:"]'):
        href = mailto.get("href", "")
        clean_email = href.replace("mailto:", "").split("?")[0].strip()
        if clean_email and clean_email not in found_emails:
            found_emails.append(clean_email)

    if not found_emails:
        contact_href = None
        for a_tag in soup.find_all("a", href=True):
            href = a_tag["href"]
            text = (a_tag.get_text() or "").lower()
            href_lower = href.lower()
            if any(k in href_lower or k in text for k in ["contact", "about", "reach-us"]):
                contact_href = href
                break

        if contact_href:
            try:
                full_contact_url = urllib.parse.urljoin(website, contact_href)
                await page.goto(full_contact_url, timeout=8000, wait_until="domcontentloaded")
                contact_html = await page.content()
                found_emails = extract_emails_from_text(contact_html)
            except Exception:
                pass

    result["Email"] = found_emails[0] if found_emails else "N/A"
    result["Email_Verification_Status"] = "EXTRACTED_FROM_WEBSITE" if found_emails else "NONE_FOUND_ON_WEBSITE"
    result["Contact_Confidence"] = "HIGH" if (result.get("Phone") != "N/A" and found_emails) else ("MEDIUM" if (result.get("Phone") != "N/A" or found_emails) else "LOW")

    # ------------------------------------------------------------------
    # E. Usability red-flag scan (new)
    # ------------------------------------------------------------------
    usability_flag_count, usability_flags = count_usability_flags(
        html_lower=html_lower,
        soup=soup,
        final_url=final_url,
        page_text=page_text,
    )

    # ------------------------------------------------------------------
    # F. Final classification via pure classifier function
    # ------------------------------------------------------------------
    cls = classify_website_result(
        website_url=website,
        dns_failed=False,
        timed_out=timed_out,
        timed_out_on_retry=False,       # retry succeeded if we're here
        http_status=http_status,
        has_viewport=has_viewport,
        is_shopify=is_shopify,
        detected_cms=detected_cms_name,
        is_parked=is_parked,
        parked_reason=parked_reason,
        usability_flag_count=usability_flag_count,
        usability_flags=usability_flags,
    )
    _apply_classification(cls)

    await page.close()

    # Print concise audit line
    conf_badge = {"HIGH": "🟢", "MEDIUM": "🟡", "LOW": "🔴"}.get(cls.confidence, "⚪")
    review_badge = " ⚑ REVIEW" if cls.needs_manual_review else ""
    email_msg = f" | Email: {result['Email']}" if result["Email"] != "N/A" else ""
    print(
        f"[{current_index}/{total_count}] {conf_badge} '{name}' -> "
        f"{cls.dev_opportunity} [{cls.confidence}]{review_badge}{email_msg}"
    )

    # Stamp lead score fields onto result
    lead_score = score_lead(result)
    result.update(lead_score_to_fields(lead_score))
    print(
        f"             🎯 Score: {lead_score.score}/100 [{lead_score.category}] "
        f"(confidence: {lead_score.confidence})"
    )

    # G. Category-specific business research
    # ------------------------------------------------------------------
    research = run_category_research(
        category=business_category,
        html_lower=html_lower,
        page_text=page_text,
        soup=soup,
        dev_opportunity=cls.dev_opportunity,
    )
    result.update(research_to_fields(research))

    return result


# ==============================================================================
# 4. WHATSAPP DESKTOP OUTREACH AUTOMATION
# ==============================================================================

_CMS_STORE_TEMPLATE = (
    "Hi {business_name}, I checked out your online store/website. I specialize in web "
    "development and speed optimization—let me know if you'd like to scale up your store performance."
)

WHATSAPP_MESSAGE_TEMPLATES: Dict[str, str] = {
    "NO_WEBSITE": (
        "Hi {business_name}, I noticed your business doesn't have a website listed on "
        "Google Maps. Having an online presence can help you get way more local customers. "
        "Are you open to discussing a quick, affordable website setup?"
    ),
    "WEBSITE_OFFLINE": (
        "Hi {business_name}, I tried visiting your website today but noticed it appears to be "
        "offline or broken. This might be costing you customers! Would you like help getting it fixed?"
    ),
    "NON_RESPONSIVE_SITE": (
        "Hi {business_name}, I checked out your website on mobile and noticed it isn't fully "
        "mobile-optimized. Let me know if you'd like a modern mobile-friendly redesign."
    ),
    "SHOPIFY_STORE": _CMS_STORE_TEMPLATE,
    "OTHER_CMS_MIGRATION": _CMS_STORE_TEMPLATE,
}

DEFAULT_WHATSAPP_TEMPLATE = (
    "Hi {business_name}, came across your listing on Google Maps and wanted to connect about "
    "your web presence!"
)


def build_whatsapp_message(business_name: str, dev_opportunity: Optional[str]) -> str:
    """Builds a personalized outreach message based on the business's Dev_Opportunity tag."""
    safe_name = (business_name or "there").strip()
    tag = (dev_opportunity or "").strip().upper()
    template = WHATSAPP_MESSAGE_TEMPLATES.get(tag, DEFAULT_WHATSAPP_TEMPLATE)
    return template.format(business_name=safe_name)


def _open_whatsapp_desktop(whatsapp_url: str) -> None:
    """Opens a whatsapp:// deep link directly in the installed WhatsApp Desktop application."""
    if sys.platform == "darwin":
        subprocess.run(["open", whatsapp_url], check=True)
    else:
        webbrowser.open(whatsapp_url)


def _submit_whatsapp_message() -> None:
    """Focuses WhatsApp Desktop and presses Enter to send the pre-filled message."""
    if sys.platform == "darwin":
        # Guarantee WhatsApp Desktop holds foreground focus before sending the Enter keystroke
        subprocess.run(
            ["osascript", "-e", 'tell application "WhatsApp" to activate'],
            check=False,
        )
        time.sleep(0.5)

    if pyautogui is not None:
        pyautogui.press("enter")
    elif sys.platform == "darwin":
        subprocess.run(
            ["osascript", "-e", 'tell application "System Events" to key code 36'],
            check=True,
        )
    else:
        raise RuntimeError(
            "PyAutoGUI is required to submit messages on non-macOS systems. "
            "Install it with: pip install pyautogui"
        )


def send_whatsapp_outreach(
    phone: Optional[str],
    business_name: str,
    dev_opportunity: Optional[str],
    country_code: str = "91",
) -> bool:
    """
    Sends a personalized WhatsApp message via installed WhatsApp Desktop using
    the whatsapp:// URL scheme + Enter keystroke. Returns True if sent, False if skipped/failed.
    """
    formatted_phone = format_phone_number(phone, default_country_code=country_code)
    if not formatted_phone:
        print(f"   ⏭️  Skipping '{business_name}' — invalid or missing phone ({phone!r}).")
        return False

    message = build_whatsapp_message(business_name, dev_opportunity)
    # Deep-link schemes use international digits without a leading '+'
    phone_digits = formatted_phone.lstrip("+")
    encoded_text = urllib.parse.quote(message, safe="")
    whatsapp_url = f"whatsapp://send?phone={phone_digits}&text={encoded_text}"

    try:
        print(f"   💬 Messaging '{business_name}' ({formatted_phone}) [{dev_opportunity}]...")
        _open_whatsapp_desktop(whatsapp_url)
        # Wait for WhatsApp Desktop to resolve the contact chat and pre-fill the input box
        time.sleep(4.0)
        _submit_whatsapp_message()
        time.sleep(1.0)
        print(f"   ✅ Dispatched to '{business_name}' ({formatted_phone}).")
        return True
    except Exception as err:
        print(
            f"   ⚠️  WhatsApp outreach failed for '{business_name}' ({formatted_phone}): {err}\n"
            "      (Ensure WhatsApp Desktop is signed in and Terminal has Accessibility permission.)"
        )
        return False


OUTREACH_TARGET_TAGS: Dict[str, Set[str]] = {
    # Only businesses with zero web presence
    "no-website": {"NO_WEBSITE"},
    # Businesses whose site is missing, broken, DNS-dead, or parked
    "offline-or-none": {
        "NO_WEBSITE",
        "WEBSITE_OFFLINE",
        "WEBSITE_NOT_FOUND",   # new: DNS failure
        "WEBSITE_TIMEOUT",     # new: persistent timeout
        "WEBSITE_PARKED",      # new: parked / redirected domain
    },
    # Above + non-mobile-friendly and poor-usability sites
    "non-responsive": {
        "NO_WEBSITE",
        "WEBSITE_OFFLINE",
        "WEBSITE_NOT_FOUND",
        "WEBSITE_TIMEOUT",
        "WEBSITE_PARKED",
        "NON_RESPONSIVE_SITE",
        "POOR_USABILITY",      # new: responsive but poor UX
    },
    # Every audited lead regardless of status
    "all": {
        "NO_WEBSITE",
        "WEBSITE_OFFLINE",
        "WEBSITE_NOT_FOUND",
        "WEBSITE_TIMEOUT",
        "WEBSITE_PARKED",
        "NON_RESPONSIVE_SITE",
        "POOR_USABILITY",
        "SHOPIFY_STORE",
        "OTHER_CMS_MIGRATION",
        "CUSTOM_MODERN",
    },
}


def has_existing_website(lead: Dict) -> bool:
    """Returns True if the lead already has a website URL recorded."""
    raw = lead.get("Website_URL")
    if not raw:
        return False
    return str(raw).strip().upper() not in ("", "N/A", "NONE", "NULL", "NAN")


def run_whatsapp_outreach_batch(
    leads: List[Dict],
    country_code: str = "91",
    delay_range: Tuple[int, int] = (10, 15),
    outreach_targets: str = "no-website",
) -> None:
    """
    Filters audited leads according to outreach_targets (default: 'no-website' ONLY so
    companies that already have websites are never messaged), deduplicates phone numbers,
    and dispatches personalized WhatsApp messages with a 10-15s safety delay.
    """
    allowed_tags = OUTREACH_TARGET_TAGS.get(outreach_targets, {"NO_WEBSITE"})
    strict_no_website = outreach_targets == "no-website"

    print("\n" + "=" * 70)
    print(f"📲 [4/4] STARTING WHATSAPP DESKTOP OUTREACH AUTOMATION (Filter: {outreach_targets})")
    print("=" * 70)

    seen_phones = set()
    eligible_leads = []

    for lead in leads:
        biz_name = lead.get("Business_Name", "Unknown")
        opp = (lead.get("Dev_Opportunity") or "").strip().upper()

        # Hard safety check: never message businesses that already have a website by default
        if strict_no_website and has_existing_website(lead):
            print(f"   ⏭️  Skipping '{biz_name}' — already has website ({lead.get('Website_URL')}).")
            continue

        if opp not in allowed_tags:
            print(f"   ⏭️  Skipping '{biz_name}' — status [{opp}] excluded by filter '{outreach_targets}'.")
            continue

        normalized = format_phone_number(lead.get("Phone"), default_country_code=country_code)
        if not normalized:
            print(f"   ⏭️  Skipping '{biz_name}' — unusable phone ({lead.get('Phone')!r}).")
            continue
        if normalized in seen_phones:
            print(f"   ⏭️  Skipping duplicate phone {normalized} for '{biz_name}'.")
            continue
        seen_phones.add(normalized)
        eligible_leads.append((lead, normalized))

    if not eligible_leads:
        print(f"❌ No eligible leads matched WhatsApp outreach filter '{outreach_targets}' with a valid phone.")
        return

    print(f"🎯 Found {len(eligible_leads)} eligible unique leads (filter='{outreach_targets}') to message.")
    sent_count = 0

    try:
        for idx, (lead, _) in enumerate(eligible_leads, start=1):
            print(f"\n[{idx}/{len(eligible_leads)}]")
            ok = send_whatsapp_outreach(
                lead.get("Phone"),
                lead.get("Business_Name", "Business Owner"),
                lead.get("Dev_Opportunity"),
                country_code=country_code,
            )
            if ok:
                sent_count += 1

            if idx < len(eligible_leads):
                wait_sec = random.randint(delay_range[0], delay_range[1])
                print(f"   ⏳ Safety delay: waiting {wait_sec}s before next contact...")
                time.sleep(wait_sec)
    except KeyboardInterrupt:
        print("\n🛑 Outreach paused/stopped by user.")

    print("=" * 70)
    print(f"📨 WhatsApp Outreach Finished: {sent_count}/{len(eligible_leads)} messages dispatched.")
    print("=" * 70)


# ==============================================================================
# 5. MAIN PIPELINE ORCHESTRATION & EXPORT
# ==============================================================================

async def run_pipeline(
    query: str,
    max_results: int,
    output_dir: Optional[str] = None,
    csv_filename: str = "leads.csv",
    headed: bool = False,
    whatsapp_enabled: bool = False,
    country_code: str = "91",
    allow_duplicates: bool = False,
    reset_history: bool = False,
    outreach_targets: str = "no-website",
    min_score: Optional[int] = None,
):
    """
    Main asynchronous pipeline:
    1. Loads permanent SeenCompanyStore so previously scraped companies never repeat
    2. Launches Playwright Chromium with realistic user-agent & viewport
    3. Scrapes Google Maps listings (scrolling past any already-seen companies)
    4. Runs lightweight website audit & lead scoring & category analysis
    5. Filters leads by min_score if specified (e.g. high-priority leads)
    6. Exports CSV, JSON, and summary text (merging with existing folder history)
       and commits new companies permanently to seen_companies.json
    7. Optionally sends customized WhatsApp outreach via WhatsApp Desktop (only when explicitly requested)
    """
    # Create specific folder named after the query (e.g., 'boutique_clothing_stores_in_pune')
    target_folder = output_dir or get_query_folder_name(query)
    os.makedirs(target_folder, exist_ok=True)

    csv_path = os.path.join(target_folder, csv_filename)
    json_path = os.path.join(target_folder, "leads.json")
    summary_path = os.path.join(target_folder, "summary.txt")

    seen_store = SeenCompanyStore(
        default_country_code=country_code,
        reset=reset_history,
    )
    active_seen_filter = None if allow_duplicates else seen_store

    print("=" * 70)
    print("🚀 PROSPECTFLOW: Google Maps Lead Finder & Tech Auditor")
    print(f"🎯 Target Query : '{query}'")
    print(f"🔢 Target Leads : {max_results}")
    if min_score is not None:
        print(f"⭐ Min Score    : {min_score} (filtering for high-priority leads)")
    print(f"📁 Output Folder: '{target_folder}/'")
    print(
        f"📲 WhatsApp Auto: {f'ENABLED (targets={outreach_targets})' if whatsapp_enabled else 'Disabled (pass --whatsapp to enable)'}"
    )
    if allow_duplicates:
        print("♻️  Company Dedup: BYPASSED (--allow-duplicates)")
    else:
        print(f"🛡️  Company Dedup: ACTIVE ({len(seen_store.companies)} companies locked out permanently)")
    print("=" * 70)

    async with async_playwright() as p:
        # Launch Chromium with anti-bot / standard user agent
        browser: Browser = await p.chromium.launch(
            headless=not headed,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox"
            ]
        )

        context: BrowserContext = await browser.new_context(
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 850},
            locale="en-US"
        )

        # Step 1: Scrape listings from Google Maps (skipping already-seen companies)
        listings = await scrape_google_maps(
            context,
            query,
            max_results,
            headed,
            seen_store=active_seen_filter,
        )

        if not listings:
            print("ℹ️ No new unseen listings found for this query.")
            await browser.close()
            return

        # Step 2: Audit each business website
        detected_category = detect_category(query)
        print(f"\n🔬 [2/3] Auditing {len(listings)} new businesses for web dev opportunities (Category: {detected_category})...")
        audited_results = []
        for idx, listing in enumerate(listings, start=1):
            audited = await audit_single_website(
                context, listing, idx, len(listings), business_category=detected_category
            )
            audited_results.append(audited)

        await browser.close()

    # Step 2.5: Optional filtering by minimum lead score
    if min_score is not None:
        before_count = len(audited_results)
        audited_results = [r for r in audited_results if int(r.get("Lead_Score", 0) or 0) >= min_score]
        print(f"🎯 Filtered for high-priority leads (score >= {min_score}): {len(audited_results)}/{before_count} qualified.")

    # Step 3: Export to CSV and JSON inside the query folder (merge with prior folder leads if present)
    print(f"\n📊 [3/3] Exporting {len(audited_results)} new leads into folder '{target_folder}/'...")
    merged_results = list(audited_results)
    if os.path.exists(json_path) and not allow_duplicates:
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                prior_rows = json.load(f)
            if isinstance(prior_rows, list):
                folder_seen = SeenCompanyStore(filepath=None, default_country_code=country_code, load_existing=False)
                deduped = []
                for row in prior_rows + audited_results:
                    if isinstance(row, dict) and not folder_seen.is_seen_record(row):
                        folder_seen.mark_seen(row)
                        deduped.append(row)
                merged_results = deduped
        except Exception:
            pass

    df = pd.DataFrame(merged_results)

    # Reorder columns explicitly as requested.
    # New fields (Confidence, Needs_Manual_Review, Audit_Notes) are appended after
    # the original ten so that existing consumers reading only the first ten columns
    # see identical data with no changes to column positions.
    columns_order = [
        "Business_Name",
        "Phone",
        "Email",
        "Rating",
        "Reviews",
        "Website_URL",
        "Is_Shopify",
        "Mobile_Responsive",
        "Dev_Opportunity",
        "Maps_Link",
        # --- Contact Verification Fields ---
        "Phone_Verification_Status",
        "Email_Verification_Status",
        "Contact_Confidence",
        # --- New qualification fields ---
        "Confidence",
        "Needs_Manual_Review",
        "Audit_Notes",
        # --- Lead scoring fields ---
        "Lead_Score",
        "Score_Category",
        "Score_Confidence",
        "Score_Reasons",
        "Score_Missing_Info",
        "Score_Breakdown",
        # --- Category research fields ---
        "Business_Category",
        "Category_Checks",
        "Verified_Info",
        "Website_Opportunities",
        "Unknown_Fields",
    ]
    # Only keep columns that actually exist in the DataFrame (handles legacy rows
    # merged from older leads.json files that pre-date the new fields).
    columns_order = [c for c in columns_order if c in df.columns]
    df = df[columns_order]

    # 1. Save CSV
    df.to_csv(csv_path, index=False, encoding="utf-8")

    # 2. Save JSON (super easy to import in React/Node)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(merged_results, f, indent=2, ensure_ascii=False)

    # 3. Save Summary Text Report (cumulative folder breakdown)
    counts = df["Dev_Opportunity"].value_counts().to_dict()
    with open(summary_path, "w", encoding="utf-8") as f:
        f.write(f"Query: {query}\n")
        f.write(f"Total Leads: {len(df)}\n")
        f.write("=" * 40 + "\n")
        f.write("OPPORTUNITY BREAKDOWN:\n")
        for opp, count in counts.items():
            f.write(f"- {opp.ljust(22)}: {count} leads\n")
        # Confidence breakdown (only present when new fields exist)
        if "Confidence" in df.columns:
            f.write("\n" + "=" * 40 + "\n")
            f.write("CONFIDENCE BREAKDOWN:\n")
            conf_counts = df["Confidence"].value_counts().to_dict()
            for level in ["HIGH", "MEDIUM", "LOW"]:
                cnt = conf_counts.get(level, 0)
                f.write(f"- {level.ljust(10)}: {cnt} leads\n")
            needs_review = int(df["Needs_Manual_Review"].sum()) if "Needs_Manual_Review" in df.columns else 0
            f.write(f"\nManual Review Required: {needs_review} leads\n")
        # Lead score breakdown
        if "Lead_Score" in df.columns:
            f.write("\n" + "=" * 40 + "\n")
            f.write("LEAD SCORE BREAKDOWN:\n")
            score_cats = df["Score_Category"].value_counts().to_dict()
            for cat in ["High Priority", "Medium Priority", "Low Priority", "Unqualified"]:
                cnt = score_cats.get(cat, 0)
                f.write(f"- {cat.ljust(18)}: {cnt} leads\n")
            avg_score = df["Lead_Score"].mean()
            top_leads = df.nlargest(5, "Lead_Score")[["Business_Name", "Lead_Score", "Score_Category"]]
            f.write(f"\nAverage Score : {avg_score:.1f}/100\n")
            f.write("\nTOP 5 LEADS BY SCORE:\n")
            for _, row in top_leads.iterrows():
                f.write(f"  {row['Lead_Score']:>3}/100  {row['Score_Category'].ljust(18)}  {row['Business_Name']}\n")
        # Category opportunities breakdown
        if "Business_Category" in df.columns and "Website_Opportunities" in df.columns:
            f.write("\n" + "=" * 40 + "\n")
            f.write("CATEGORY RESEARCH OPPORTUNITIES:\n")
            cat_val = df["Business_Category"].iloc[0] if len(df) > 0 else "GENERIC"
            f.write(f"Detected Category: {cat_val}\n")
            opp_counts = {}
            for opps in df["Website_Opportunities"]:
                if opps and opps != "None":
                    for item in opps.split(" | "):
                        item = item.strip()
                        if item:
                            opp_counts[item] = opp_counts.get(item, 0) + 1
            if opp_counts:
                for opp_name, count in sorted(opp_counts.items(), key=lambda x: x[1], reverse=True):
                    f.write(f"- [{count} leads] {opp_name}\n")
            else:
                f.write("No missing category checklist items identified across audited sites.\n")

    # 4. Permanently record newly audited companies so they never appear again
    if not allow_duplicates:
        newly_locked = seen_store.add_many(audited_results, query=query)
        seen_store.save()
        print(
            f"🛡️  Permanently locked {newly_locked} new companies into '{os.path.basename(seen_store.filepath)}' "
            f"(Total tracked: {len(seen_store.companies)})."
        )

    # 5. Persist to SQLite CRM (auto-syncing new leads)
    try:
        crm = ProspectCRM()
        sync_stats = crm.import_leads(
            audited_results,
            fingerprints_fn=lambda r: seen_store.get_fingerprints(
                name=r.get("Business_Name"),
                phone=r.get("Phone"),
                website_url=r.get("Website_URL"),
                maps_link=r.get("Maps_Link"),
            )
        )
        print(f"🗃️  CRM Sync: {sync_stats['imported']} new leads added to SQLite CRM ({sync_stats['skipped']} existing).")
    except Exception as e:
        print(f"⚠️  CRM Sync Warning: {e}")

    # Print summary report
    print("\n" + "=" * 70)
    print(f"🎉 SCRAPING & AUDITING COMPLETE! (+{len(audited_results)} new | {len(df)} total in folder)")
    print("=" * 70)
    for opp, count in counts.items():
        print(f" • {opp.ljust(22)} : {count} leads")
    # Confidence breakdown
    if "Confidence" in df.columns:
        print()
        conf_counts = df["Confidence"].value_counts().to_dict()
        for level, badge in [("HIGH", "🟢"), ("MEDIUM", "🟡"), ("LOW", "🔴")]:
            cnt = conf_counts.get(level, 0)
            if cnt:
                print(f" {badge} {level.ljust(8)}: {cnt} leads")
        needs_review = int(df["Needs_Manual_Review"].sum()) if "Needs_Manual_Review" in df.columns else 0
        if needs_review:
            print(f" ⚑  Manual review needed : {needs_review} leads")
    # Lead score summary
    if "Lead_Score" in df.columns:
        print()
        score_cats = df["Score_Category"].value_counts().to_dict()
        for cat, badge in [("High Priority","🔥"),("Medium Priority","⭐"),("Low Priority","💡"),("Unqualified","⬜")]:
            cnt = score_cats.get(cat, 0)
            if cnt:
                print(f" {badge} {cat.ljust(18)}: {cnt} leads")
        print(f" 📊 Avg score: {df['Lead_Score'].mean():.1f}/100")
    print(f"\n📁 All files saved inside folder: '{target_folder}/'")
    print(f"   ├── 📄 CSV File    : {csv_path}")
    print(f"   ├── 📜 JSON File   : {json_path} (Ready for React/Node)")
    print(f"   └── 📝 Summary     : {summary_path}")
    print("=" * 70)

    # Step 4: Optional WhatsApp Desktop Outreach (only messages newly discovered leads matching outreach_targets)
    if whatsapp_enabled:
        run_whatsapp_outreach_batch(
            audited_results,
            country_code=country_code,
            outreach_targets=outreach_targets,
        )


# ==============================================================================
# 6. CLI ENTRY POINT (Like index.js in Node.js)
# ==============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="ProspectFlow: Intelligent Google Maps Lead Prospector, Website Auditor & CRM",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
WORKFLOW EXAMPLES:
  1. Discovery:
     python3 main.py --query "cafes in Nalasopara" --limit 20

  2. Category Specific Discovery:
     python3 main.py --query "gyms in Vasai" --limit 20

  3. High-Priority Leads:
     python3 main.py --query "cafes in Virar" --limit 30 --min-score 70

  4. CRM Management:
     python3 main.py --crm
     python3 main.py --crm --status INTERESTED
     python3 main.py --crm-update-status 1 CONTACTED
     python3 main.py --crm-note 1 "Followed up with owner regarding redesign"
     python3 main.py --crm-quote 1 25000
     python3 main.py --crm-payment 1 25000

  5. Export CRM Records:
     python3 main.py --export csv
     python3 main.py --export csv --status WON
     python3 main.py --crm-export crm_leads.csv
        """
    )
    # Discovery & Scraping Arguments
    parser.add_argument(
        "--query", "-q",
        type=str,
        default=None,
        help="Google Maps search query (e.g., 'cafes in Nalasopara', 'gyms in Vasai')"
    )
    parser.add_argument(
        "--limit", "-l",
        type=int,
        default=10,
        help="Maximum number of NEW unique listings to scrape (default: 10)"
    )
    parser.add_argument(
        "--min-score",
        type=int,
        default=None,
        help="Minimum lead priority score (0-100) to qualify leads (e.g. --min-score 70)"
    )
    parser.add_argument(
        "--folder", "-f",
        type=str,
        default=None,
        help="Custom output folder name (default: auto-named from search query)"
    )
    parser.add_argument(
        "--output", "-o",
        type=str,
        default="leads.csv",
        help="CSV filename inside the query folder (default: leads.csv)"
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run browser in visible mode (default: headless)"
    )
    parser.add_argument(
        "--country-code", "-c",
        type=str,
        default="91",
        help="Default country calling code when scraped numbers lack one (default: 91)"
    )
    parser.add_argument(
        "--allow-duplicates",
        action="store_true",
        help="Bypass the permanent seen_companies.json filter for this run"
    )
    parser.add_argument(
        "--reset-history",
        action="store_true",
        help="Clear seen_companies.json history before running"
    )

    # CRM CLI Subcommands and flags
    parser.add_argument(
        "--crm",
        action="store_true",
        help="Open or view the CRM (lists leads; can be combined with --status)"
    )
    parser.add_argument(
        "--crm-list",
        action="store_true",
        help="Alias for --crm to list leads stored in the SQLite CRM"
    )
    parser.add_argument(
        "--status",
        type=str,
        default=None,
        help="Filter leads by CRM status (e.g. NEW, REVIEWED, CONTACTED, INTERESTED, WON, etc.)"
    )
    parser.add_argument(
        "--crm-status",
        type=str,
        default=None,
        help="Alias for --status to filter leads by CRM status"
    )
    parser.add_argument(
        "--export",
        type=str,
        choices=["csv", "json"],
        default=None,
        help="Export CRM records (e.g. --export csv, optionally filtered with --status)"
    )
    parser.add_argument(
        "--crm-export",
        type=str,
        default=None,
        metavar="CSV_PATH",
        help="Export CRM records to a custom CSV file path (e.g. --crm-export crm_leads.csv)"
    )
    parser.add_argument(
        "--crm-update-status",
        nargs=2,
        metavar=("LEAD_ID", "STATUS"),
        help="Update status of a lead in CRM (e.g. --crm-update-status 1 INTERESTED)"
    )
    parser.add_argument(
        "--crm-note",
        nargs=2,
        metavar=("LEAD_ID", "NOTE"),
        help="Add a note to a CRM lead (e.g. --crm-note 1 'Requested modern MERN redesign')"
    )
    parser.add_argument(
        "--crm-quote",
        nargs=2,
        metavar=("LEAD_ID", "AMOUNT"),
        help="Record quotation amount for lead (e.g. --crm-quote 1 25000)"
    )
    parser.add_argument(
        "--crm-payment",
        nargs=2,
        metavar=("LEAD_ID", "AMOUNT"),
        help="Record a received payment / deal amount (e.g. --crm-payment 1 25000)"
    )

    # Compliant, permission-based outreach flags (retained for backward compatibility)
    parser.add_argument(
        "--whatsapp", "-w",
        action="store_true",
        help="Send personalized outreach messages via WhatsApp Desktop (never active by default; requires explicit flag)"
    )
    parser.add_argument(
        "--outreach-targets",
        type=str,
        choices=["no-website", "offline-or-none", "non-responsive", "all"],
        default="no-website",
        help="Audited lead qualification filter required for --whatsapp (default: no-website ONLY)"
    )

    args = parser.parse_args()

    # Unified status filter from either --status or --crm-status
    active_status = (args.status or args.crm_status)
    if active_status:
        active_status = active_status.upper().strip()

    # Initialize CRM
    crm = ProspectCRM()

    # 1. CRM Lead Status Update
    if args.crm_update_status:
        try:
            lead_id = int(args.crm_update_status[0])
            st = args.crm_update_status[1]
            ok = crm.update_status(lead_id, st)
            if ok:
                print(f"✅ Lead #{lead_id} status updated to '{st.upper()}'.")
            else:
                print(f"❌ Lead #{lead_id} not found in CRM.")
        except Exception as err:
            print(f"⚠️  CRM Status Update Error: {err}")
        return

    # 2. Add CRM Note
    if args.crm_note:
        try:
            lead_id = int(args.crm_note[0])
            txt = args.crm_note[1]
            note_id = crm.add_note(lead_id, txt)
            print(f"✅ Note added to Lead #{lead_id} (Note ID: {note_id}).")
        except Exception as err:
            print(f"⚠️  CRM Note Error: {err}")
        return

    # 3. Record Quotation
    if args.crm_quote:
        try:
            lead_id = int(args.crm_quote[0])
            amt = float(args.crm_quote[1])
            crm.record_quote(lead_id, amt)
            print(f"✅ Recorded quote of ₹{amt:,.2f} for Lead #{lead_id} (Status set to QUOTATION_SENT).")
        except Exception as err:
            print(f"⚠️  CRM Quote Error: {err}")
        return

    # 4. Record Payment
    if args.crm_payment:
        try:
            lead_id = int(args.crm_payment[0])
            amt = float(args.crm_payment[1])
            crm.record_payment(lead_id, amt)
            print(f"✅ Recorded payment of ₹{amt:,.2f} for Lead #{lead_id} (Status set to WON).")
        except Exception as err:
            print(f"⚠️  CRM Payment Error: {err}")
        return

    # 5. Export CRM Records (via --export csv/json or --crm-export <path>)
    if args.export or args.crm_export:
        export_format = (args.export or "csv").lower()
        export_file = args.crm_export or f"crm_export_{active_status.lower() if active_status else 'all'}.{export_format}"
        try:
            if export_format == "csv":
                count = crm.export_to_csv(export_file, status=active_status)
                print(f"📁 Exported {count} CRM records to '{export_file}'.")
            elif export_format == "json":
                leads = crm.list_leads(status=active_status, limit=100000)
                with open(export_file, "w", encoding="utf-8") as f:
                    json.dump(leads, f, indent=2, ensure_ascii=False)
                print(f"📁 Exported {len(leads)} CRM records to '{export_file}'.")
        except Exception as err:
            print(f"⚠️  CRM Export Error: {err}")
        return

    # 6. CRM Listing (via --crm or --crm-list)
    if args.crm or args.crm_list:
        try:
            leads = crm.list_leads(status=active_status, limit=100)
            print("=" * 80)
            print(f"🗃️  PROSPECTFLOW CRM LEADS (Filter: {active_status or 'ALL'}) — Found {len(leads)}")
            print("=" * 80)
            if not leads:
                print("No matching leads found in CRM.")
            else:
                for l in leads:
                    cat = l.get("client_category") or "GENERIC"
                    print(
                        f"#{l['id']:<3} | [{l['status']:<14}] | Score: {l['lead_score']:>3} | "
                        f"{cat:<12} | {l['business_name']:<25} | {l['phone']:<15} | Quoted: ₹{l['quoted_amount']:,.0f}"
                    )
            print("=" * 80)
        except Exception as err:
            print(f"⚠️  CRM Error: {err}")
        return

    # 7. Lead Discovery & Scraping Workflow
    query = args.query or "boutique clothing stores in Pune"
    try:
        asyncio.run(
            run_pipeline(
                query=query,
                max_results=args.limit,
                output_dir=args.folder,
                csv_filename=args.output,
                headed=args.headed,
                whatsapp_enabled=args.whatsapp,
                country_code=args.country_code,
                allow_duplicates=args.allow_duplicates,
                reset_history=args.reset_history,
                outreach_targets=args.outreach_targets,
                min_score=args.min_score,
            )
        )
    except KeyboardInterrupt:
        print("\n🛑 Pipeline interrupted by user.")
    except Exception as e:
        print(f"\n❌ Pipeline Error: {e}")


if __name__ == "__main__":
    main()

