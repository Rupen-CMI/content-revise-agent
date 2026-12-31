import pytest

import browser_search  # noqa: F401  (imported first: avoids a circular import through market_sheet)
from topic_gap.write import _estimate_figures, as_estimates

FIGURES = ["25.7", "151.6"]
TAIL = " the Electric Vehicle Charger Market at USD 25.7 Bn in 2027 and forecasts USD 151.6 Bn by 2034, reflecting a CAGR of 28.9%."


def one(text):
    return as_estimates([text], FIGURES)[0]


@pytest.mark.parametrize("credit", ["CMI's report values", "CMI’s latest market research sizes", "CMI sizes", "CMI values",
                                    "The CMI report puts", "CMI estimates"])
def test_credit_becomes_estimate(credit):
    assert one(credit + TAIL) == "CMI estimates" + TAIL


def test_full_name_kept():
    assert one("Coherent Market Insights values" + TAIL) == "Coherent Market Insights estimates" + TAIL


@pytest.mark.parametrize("lead", ["According to CMI's report", "According to CMI"])
def test_according_to(lead):
    assert one(lead + ", the market is USD 25.7 Bn.") == "According to CMI estimates, the market is USD 25.7 Bn."


def test_only_sentences_with_figures():
    other = "CMI's report places these developments in context.  CMI shows 125.7 units and 25.75 GW."
    text = other + "\nCMI values it at USD 25.7 Bn."
    assert one(text) == other + "\nCMI estimates it at USD 25.7 Bn."


def test_marker_unharmed():
    assert (one("CMI values the [[CMI_LINK:CMI Values Market]] at USD 25.7 Bn.")
            == "CMI estimates the [[CMI_LINK:CMI Values Market]] at USD 25.7 Bn.")


def test_figures_from_items():
    class Inp:
        items = {"a": {"kind": "size", "text": "Market size: USD 7,700.8 Mn (2027)"},
                 "b": {"kind": "forecast", "text": "Market forecast: USD 151.6 Bn (2034)"},
                 "c": {"kind": "cagr", "text": "Growth rate (CAGR): 28.9%"}}
    assert _estimate_figures(Inp()) == ["7,700.8", "151.6"]
