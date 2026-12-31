"""Moves a fact sheet's market figures to the forecast period the articles state (config.FORECAST_START to FORECAST_END)
with the report's own growth rate, so a relabelled year is never false. Pure: no network, no model."""
import logging
import re

import config
import variance

_HEADLINES = ("size", "forecast", "cagr")
_STATEMENTS = ("us", "drivers", "opportunities", "segment_drivers")
_MARKET_RE = re.compile(r"\b(?:markets?|cagr|industry)\b", re.I)


def _years(text) -> list[int]:
    return [int(y) for y in variance._YEAR_RE.findall(text or "")]


def _year_re(year: int) -> re.Pattern:
    """The year on its own, not part of a longer or comma-grouped number."""
    return re.compile(rf"(?<!\d)(?<!\d[,.]){year}(?![,.]?\d)")


def _rate(size, forecast, cagr, base, end) -> tuple[float | None, str]:
    """(growth rate as a fraction, why there is none)."""
    numbers = [n for n in variance._NUM_RE.findall((cagr or {}).get("value") or "") if not variance._YEAR_RE.fullmatch(n)]
    if len(numbers) == 1:
        return float(numbers[0].replace(",", "")) / 100, ""
    if numbers:
        return None, "the growth rate is not a single number"
    first = variance._amount(size["value"]) if size else None
    last = variance._amount(forecast["value"]) if forecast else None
    if first and last and base and end and end > base:
        return (last / first) ** (1 / (end - base)) - 1, ""
    return None, "there is no growth rate to move them with"


def _moved(value: str, factor: float, years: dict[int, int]) -> str | None:
    """`value` with its amount multiplied by `factor` and any of `years` named in it replaced; None with no amount."""
    match = next((m for m in variance._NUM_RE.finditer(value) if not variance._YEAR_RE.fullmatch(m.group(0))), None)
    if not match:
        return None
    token = match.group(0)
    plain = token.replace(",", "")
    target = float(plain) * factor
    comma = "," in token or float(plain) < 1000 <= target
    decimals = variance._decimals(plain)
    shown = variance._format(target, decimals, comma)
    extra = 0
    while target and abs(float(shown.replace(",", "")) / target - 1) > 0.005 and extra < 2:
        extra += 1
        shown = variance._format(target, decimals + extra, comma)

    def renamed(part: str) -> str:
        for old, new in years.items():
            part = _year_re(old).sub(str(new), part)
        return part

    return renamed(value[:match.start()]) + shown + renamed(value[match.end():])


def _move_statements(fs: dict, base: int, end: int, logger: logging.Logger) -> None:
    start, stop = config.FORECAST_START, config.FORECAST_END
    period = re.compile(rf"(?<!\d){base}(\s*[-\u2013]\s*|\s+to\s+){end}(?!\d)")
    between = re.compile(rf"\b(between\s+){base}(\s+and\s+){end}(?!\d)", re.I)

    def move(original: str, about_market: bool = False) -> str | None:
        """The text on the new period. When it still names the old end year: None if it is a market forecast (about
        the market and with a number other than a year), otherwise the text unchanged (a fact such as a legal target)."""
        text = period.sub(lambda m: f"{start}{m.group(1)}{stop}", original)
        text = between.sub(lambda m: f"{m.group(1)}{start}{m.group(2)}{stop}", text)
        if not _year_re(end).search(text):
            return text
        forecast = (about_market or _MARKET_RE.search(original)) and variance._first_number(original)
        return None if forecast else original

    for key in _STATEMENTS:
        kept = []
        for e in fs.get(key) or []:
            if not e.get("edited_by_editor"):
                new = move(e.get("text") or "")
                if new is None:
                    logger.info(f"[period] removed a market forecast that looks ahead to {end}: {e.get('text')}")
                    continue
                e["text"] = new
            kept.append(e)
        if key in fs:
            fs[key] = kept
    for region in (fs.get("regions") or {}).values():
        if region and region.get("basis") and not region.get("edited_by_editor"):
            region["basis"] = move(region["basis"], about_market=True) or ""


def roll_forward(fs: dict, logger: logging.Logger) -> list[str]:
    """Move size, forecast, growth rate period and statements of `fs` IN PLACE to the configured forecast period.
    Returns warnings for the editor. A second call changes nothing."""
    entries = {k: fs.get(k) for k in _HEADLINES}
    if fs.get("built_by_editor") or fs.get("period_rolled") or not any(entries.values()):
        return []
    open_entries = {k: e for k, e in entries.items() if e and not e.get("edited_by_editor")}
    if not open_entries:
        return []
    start, stop = config.FORECAST_START, config.FORECAST_END
    size, forecast, cagr = (entries[k] for k in _HEADLINES)
    span = _years((cagr or {}).get("when"))
    size_years, forecast_years = _years((size or {}).get("when")), _years((forecast or {}).get("when"))
    base = size_years[0] if size_years else (span[0] if span else None)
    end = forecast_years[-1] if forecast_years else (span[-1] if span else None)
    if (base or end) and base in (None, start) and end in (None, stop):
        return []
    old = "-".join(str(y) for y in (base, end) if y)

    shifts = {"size": start - base if base else None, "forecast": stop - end if end else None}
    amounts = [k for k in ("size", "forecast") if k in open_entries]
    rate, no_rate = _rate(size, forecast, cagr, base, end)
    reason = ""
    if any(open_entries[k].get("stale") for k in amounts):
        reason = "they are older figures"
    elif any(shifts[k] is None for k in amounts) or not (base or end):
        reason = "a year is missing"
    elif any(shifts[k] for k in amounts) and rate is None:
        reason = no_rate
    elif (base and not -1 <= start - base <= 3) or (end and not -6 <= stop - end <= 4):
        reason = "the years are too far from the new period"

    changes = {}
    if not reason:
        years = {y: new for y, new in ((base, start), (end, stop)) if y}
        for key, entry in open_entries.items():
            value, when = entry.get("value") or "", entry.get("when") or ""
            if key == "cagr":
                new_value, new_when = value, f"{start}-{stop}"
            else:
                new_value, new_when = value, str(start if key == "size" else stop)
                if shifts[key]:
                    new_value = _moved(value, (1 + rate) ** shifts[key], years)
                    if new_value is None:
                        reason = "a figure has no amount"
                        break
            if (new_value, new_when) != (value, when):
                changes[key] = (new_value, new_when)

    if reason:
        about = f"The report's figures are for {old} and could not" if old else "The report's figures could not"
        return [f"{about} be moved to {start}-{stop} ({reason}). Check the years before continuing."]

    log = []
    for key, (value, when) in changes.items():
        entry = open_entries[key]
        entry["report_value"], entry["report_when"], entry["rolled"] = entry.get("value"), entry.get("when"), True
        entry["value"], entry["when"] = value, when
        log.append(f"{key} {entry['report_value']} ({entry['report_when']}) -> {value} ({when})")
        for row in fs.get("variance") or []:
            if key != "cagr" and row.get("field") == key:
                row["shown"] = value
    if base and end and end != stop:
        _move_statements(fs, base, end, logger)
    percent = None if rate is None else f"{round(rate * 100, 2):g}%"
    fs["period_rolled"] = {"from": old, "to": f"{start}-{stop}", "rate": percent}
    logger.info(f"[period] {old} -> {start}-{stop} at {percent}: {'; '.join(log)}")
    how = f" with the report's own growth rate ({percent})" if percent else ""
    return [f"The report's figures are for {old}. They were moved to {start}-{stop}{how}, so they differ from the numbers "
            "on the report page."]
