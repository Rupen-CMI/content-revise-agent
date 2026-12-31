import copy
import logging

import pytest

import browser_search  # noqa: F401  (imported first: avoids a circular import through market_sheet)
import forecast_period
from topic_gap import market_sheet

LOG = logging.getLogger("test")


def sheet(size="USD 13.00 Bn", forecast="USD 31.34 Bn", cagr="13.4%", years=(2026, 2033)):
    base, end = years
    return {
        "size": {"value": size, "when": str(base), "stale": False} if size else None,
        "forecast": {"value": forecast, "when": str(end), "stale": False} if forecast else None,
        "cagr": {"value": cagr, "when": f"{base}-{end}", "stale": False} if cagr else None,
        "regions": {"leader": None, "fastest": None},
        "us": [], "drivers": [], "opportunities": [], "segment_drivers": [], "variance": [],
    }


def values(fs):
    return [fs[k] and fs[k]["value"] for k in ("size", "forecast", "cagr")]


def test_figures_move_to_the_new_period():
    fs = sheet()
    warnings = forecast_period.roll_forward(fs, LOG)
    assert values(fs) == ["USD 14.74 Bn", "USD 35.54 Bn", "13.4%"]
    assert [fs[k]["when"] for k in ("size", "forecast", "cagr")] == ["2027", "2034", "2027-2034"]
    assert fs["size"]["report_value"] == "USD 13.00 Bn" and fs["size"]["report_when"] == "2026" and fs["size"]["rolled"]
    assert fs["period_rolled"] == {"from": "2026-2033", "to": "2027-2034", "rate": "13.4%"}
    assert "2026-2033" in warnings[0] and "(13.4%)" in warnings[0]


@pytest.mark.parametrize("size,rate,expected", [
    ("USD 1,300 Bn", "9%", "USD 1,417 Bn"),
    ("USD 42 Bn", "27%", "USD 53.3 Bn"),
    ("USD 5 Bn", "3%", "USD 5.15 Bn"),
    ("USD 950 Mn", "10%", "USD 1,045 Mn"),
    ("USD 13 Bn in 2026", "10%", "USD 14.3 Bn in 2027"),
])
def test_number_format(size, rate, expected):
    fs = sheet(size=size, cagr=rate)
    forecast_period.roll_forward(fs, LOG)
    assert fs["size"]["value"] == expected


def test_ratio_of_forecast_to_size_is_kept():
    fs = sheet("USD 175.00 Bn", "USD 300.00 Bn", "8%")
    forecast_period.roll_forward(fs, LOG)
    size, forecast = (float(fs[k]["value"].split()[1]) for k in ("size", "forecast"))
    assert forecast / size == pytest.approx(300 / 175, rel=1e-3)


def test_years_outside_the_sheet_window():
    fs = sheet(years=(2024, 2030))
    forecast_period.roll_forward(fs, LOG)
    assert fs["size"]["when"] == "2027" and fs["forecast"]["when"] == "2034"


def test_end_year_unchanged():
    fs = sheet(years=(2026, 2034))
    forecast_period.roll_forward(fs, LOG)
    assert values(fs)[:2] == ["USD 14.74 Bn", "USD 31.34 Bn"]
    assert "rolled" not in fs["forecast"]


def test_already_on_the_period():
    fs = sheet(years=(2027, 2034))
    before = copy.deepcopy(fs)
    assert forecast_period.roll_forward(fs, LOG) == [] and fs == before


def test_second_call_changes_nothing():
    fs = sheet()
    forecast_period.roll_forward(fs, LOG)
    before = copy.deepcopy(fs)
    assert forecast_period.roll_forward(fs, LOG) == [] and fs == before


@pytest.mark.parametrize("change", [
    lambda fs: fs["size"].update(stale=True),
    lambda fs: fs["cagr"].update(value="5-6%"),
    lambda fs: fs["size"].update(when="", value="USD 13 Bn") or fs["cagr"].update(when=""),
    lambda fs: fs.update(size=None, forecast=None) or fs["cagr"].update(when=""),
])
def test_left_alone_with_a_warning(change):
    fs = sheet()
    change(fs)
    before = copy.deepcopy(fs)
    warnings = forecast_period.roll_forward(fs, LOG)
    assert fs == before and len(warnings) == 1 and "could not be moved to 2027-2034" in warnings[0]


def test_rate_implied_without_cagr():
    fs = sheet("USD 10.00 Bn", "USD 19.49 Bn", None)
    forecast_period.roll_forward(fs, LOG)
    assert values(fs)[:2] == ["USD 11.00 Bn", "USD 21.44 Bn"]


def test_editor_sheet_and_edited_entry_untouched():
    fs = sheet()
    fs["built_by_editor"] = True
    before = copy.deepcopy(fs)
    assert forecast_period.roll_forward(fs, LOG) == [] and fs == before
    fs = sheet()
    fs["forecast"]["edited_by_editor"] = True
    forecast_period.roll_forward(fs, LOG)
    assert fs["forecast"]["value"] == "USD 31.34 Bn" and fs["forecast"]["when"] == "2033"


def test_statements():
    fs = sheet()
    fs["drivers"] = [
        {"text": "Demand grows over 2026-2033."}, {"text": "Growth from 2026 to 2033 is steady."},
        {"text": "Sales rise between 2026 and 2033."}, {"text": "Use grows 2026\u20132033."},
        {"text": "The market is set to reach USD 5 Bn by 2033."}, {"text": "North America held 38% in 2026."},
        {"text": "EU rules require 40% recycled content by 2030."},
        {"text": "EU rules require 40% recycled content by 2033."},
    ]
    fs["regions"]["leader"] = {"name": "Asia", "basis": "38% share by 2033"}
    fs["regions"]["fastest"] = {"name": "Europe", "basis": "fastest growth up to 2033"}
    forecast_period.roll_forward(fs, LOG)
    assert [e["text"] for e in fs["drivers"]] == [
        "Demand grows over 2027-2034.", "Growth from 2027 to 2034 is steady.", "Sales rise between 2027 and 2034.",
        "Use grows 2027\u20132034.", "North America held 38% in 2026.",
        "EU rules require 40% recycled content by 2030.", "EU rules require 40% recycled content by 2033.",
    ]
    assert fs["regions"]["leader"]["basis"] == ""
    assert fs["regions"]["fastest"]["basis"] == "fastest growth up to 2033"


def test_variance_rows_and_reduce_sheet():
    fs = sheet()
    fs["variance"] = [{"field": "size", "shown": "USD 13.00 Bn"}, {"field": "forecast", "shown": "USD 31.34 Bn"}]
    forecast_period.roll_forward(fs, LOG)
    assert [r["shown"] for r in fs["variance"]] == ["USD 14.74 Bn", "USD 35.54 Bn"]
    market_sheet.reduce_sheet(fs)
    assert values(fs) == ["USD 14.74 Bn", "USD 35.54 Bn", "13.4%"] and fs["period_rolled"]
    assert len(fs["variance"]) == 2
    assert forecast_period.roll_forward(fs, LOG) == []
