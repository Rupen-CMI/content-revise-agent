import os
import sys

os.environ["MONITOR_URL"] = ""
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import reports

URL = "https://www.coherentmarketinsights.com/industry-reports/custom-software-development-services-market"
EXPECTED = "Custom Software Development Services Market"

html = ("<html><head><title>Custom Software Development Services Market Forecast, 2026-2033</title></head><body>"
        "<h1>CUSTOM SOFTWARE DEVELOPMENT SERVICES MARKET SIZE AND SHARE ANALYSIS - GROWTH TRENDS AND FORECASTS (2026-2033)</h1>"
        "</body></html>")
assert reports.page_market_name(html, "https://example.com/x") == EXPECTED
assert reports.page_market_name("<html><body><p>x</p></body></html>", URL) == EXPECTED
assert reports._market_name_in("Flat 45% off this market research report") == ""

banner = ("Flat 45% off this market research report\n"
          "Dec 1 – 31 · Direct purchase only · Not applicable to customized reports\n"
          "Global Custom Software Development Services Market Size and Forecast – 2026 To 2033\n"
          "The global custom software ...")
assert reports._cut_site_chrome(banner, EXPECTED) == "\n".join(banner.split("\n")[2:])

assert reports._market_name_in("5G Infrastructure Market Size") == "5G Infrastructure Market"
assert reports.page_market_name("", "https://www.coherentmarketinsights.com/industry-reports/3d-printing-market") == "3D Printing Market"
late = "\n".join(["Real content line"] * 6 + ["The " + EXPECTED + " is growing."])
assert reports._cut_site_chrome(late, EXPECTED) == late

report = reports.fetch_report_page(URL, "X Market")
text = report.sections["live_report_page"]
print("name:", report.name)
print("text starts:", text[:200].encode("ascii", "replace").decode())
assert report.name == EXPECTED, report.name
assert "Flat 45%" not in text
print("OK")
