# ProspectFlow — Local Business Discovery, Website Auditor & Lightweight CRM

ProspectFlow is a modular Python CLI application built with **Playwright**, **BeautifulSoup**, **Pandas**, and **SQLite** to discover local businesses on Google Maps, audit their web presence, perform category-specific opportunity research, calculate transparent heuristic priority scores, and manage follow-ups in a local CRM.

---

## Key Features

- **Google Maps Discovery & Smart Extraction** (`main.py`)
  - Headless/headed Chromium automation via Playwright with request interception (blocks images, media, and fonts during website audits for fast, low-memory checks).
  - Multi-tier locator fallback for business phone numbers, Google redirect URL cleaning, and Place ID deduplication.
- **Website Classification & Data-Quality Guardrails** (`classifier.py`)
  - Classifies sites into actionable technical categories (`NO_WEBSITE_LISTED_ON_MAPS`, `WEBSITE_UNVERIFIED`, `WEBSITE_OFFLINE`, `NON_RESPONSIVE_SITE`, `POOR_USABILITY`, `SHOPIFY_STORE`, `OTHER_CMS_MIGRATION`, `CUSTOM_MODERN`).
  - Assigns explicit confidence levels (`HIGH`, `MEDIUM`, `LOW`) and `Needs_Manual_Review` flags when website existence or mobile responsiveness (`true` / `false` / `null` / `UNKNOWN`) is uncertain.
- **Transparent Heuristic Lead Scoring Engine** (`scorer.py`)
  - Computes a configurable `0–100` **website opportunity research score** (explicitly not a purchase probability prediction) with qualification tiers (`High priority`, `Medium priority`, `Low priority`, `Unqualified`), human-readable reasons, missing information, and confidence levels.
  - Prevents double-counting correlated signals and avoids awarding points for unverified or missing data.
- **Category-Specific Business Research** (`research.py`)
  - Modular research analyzers for **Cafés / Restaurants / Cloud Kitchens** (menu availability, food imagery, opening hours, online ordering/enquiry, location clarity) and **Gyms** (membership plans, facilities, trainer details, opening hours, enquiry/registration).
  - Strictly distinguishes `VERIFIED`, `NOT_FOUND`, `NOT_CHECKED`, and `UNKNOWN`, separating verified observations from recommendations.
- **Lightweight SQLite CRM** (`crm.py`)
  - Persistent local SQLite storage (`prospectflow_crm.db`) with Place ID deduplication, lead lifecycle statuses (`NEW`, `REVIEWED`, `CONTACTED`, `INTERESTED`, `NOT_INTERESTED`, `QUOTATION_SENT`, `WON`, `LOST`, `DO_NOT_CONTACT`), notes, contact history, follow-up dates, quoted/final deal amounts, and CSV export.
- **Automated Unit Test Suite** (`tests/`)
  - Comprehensive `unittest` suite covering classification, scoring, category research, CRM persistence, and data-quality edge cases.

---

## Project Structure

```text
ProspectFlow/
├── main.py              # CLI entry point, Playwright Maps scraper, website auditor & pipeline
├── classifier.py        # Website technical classification & confidence scoring
├── scorer.py            # Configurable 0-100 heuristic lead scoring engine
├── research.py          # Extensible category-specific business research module
├── crm.py               # SQLite-backed lightweight CRM & CSV exporter
├── tests/               # Unit tests (classifier, scorer, research, crm, data quality)
├── requirements.txt     # Python dependencies
└── .gitignore           # Excludes venv, local DBs, scraped outputs, and OS files
```

---

## Quickstart

### 1. Create a Virtual Environment & Install Dependencies
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

### 2. Run Discovery & Website Audits
```bash
# Discover and audit local businesses
python3 main.py --query "cafes in Pune" --limit 20

# Filter high-priority leads (score >= 70)
python3 main.py --query "gyms in Mumbai" --limit 30 --min-score 70

# Run with visible browser window
python3 main.py --query "restaurants in Austin" --limit 10 --headed
```

Outputs are organized under `leads/<query_slug>/` (`leads.csv`, `leads.json`, `summary.txt`).

### 3. Manage Leads in the CRM
```bash
# Filter CRM leads by status
python3 main.py --crm --status INTERESTED

# Export CRM records to CSV
python3 main.py --export csv
```

Run `python3 main.py --help` to view all CLI options.

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## Responsible Use

- Discovery and auditing never trigger automatic outreach.
- Scraped business data, local SQLite databases, and CSV/JSON exports are excluded via `.gitignore` so personal or third-party contact records are not committed to version control.
