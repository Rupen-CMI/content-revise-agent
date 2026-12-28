"""Offline test for the market-report page filter on topic evidence (no network, no LLM calls).

Run from backend/: python devtools/test_report_page_filter.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from external_reports import is_market_report_page

BLOCKED = [
    ("https://pmarketresearch.com/worldwide-self-dumping-hopper-market-report/", ""),
    ("https://dataintelo.com/report/global-self-dumping-hopper-market", ""),
    ("https://www.sphericalinsights.com/blogs/top-20-companies", "Top 20 Companies in Global Self-Dumping Hopper Market Size 2025"),
    ("https://straitsresearch.com/report/x", ""),
    ("https://news.example.com/a", "Self-Dumping Hopper Market Size, Share & Forecast to 2033"),
]
ALLOWED = [
    ("https://www.mmh.com/article/centro_us_duct_partnership", "Centro and US Duct form partnership for dust collection"),
    ("https://www.vestil.com/product.php?FID=95", "Hydraulic Dumping Hoppers | Vestil"),
    ("https://www.osha.gov/powered-industrial-trucks", "Powered Industrial Trucks - Overview"),
    ("https://www.reuters.com/markets/commodities/steel-prices-rise-2026", "Steel prices rise as mills cut output"),
    ("https://www.supermarketnews.com/x", "Grocers add self-checkout"),
    ("https://www.osha.gov/reports/forklift-2025", "Forklift injury report 2025"),
    ("https://news.example.com/b", "Toyota gains market share in forklifts"),
]

for url, title in BLOCKED:
    assert is_market_report_page(url, title), f"should be blocked: {url} | {title}"
for url, title in ALLOWED:
    assert not is_market_report_page(url, title), f"should be allowed: {url} | {title}"
print("OK")
