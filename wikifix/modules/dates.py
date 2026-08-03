"""
Date normalization module.

Normalizes date format to Wikipedia style while preserving all
available date information (day, month, year).

Mirrors the TS ``src/lib/dates.ts`` utilities for cross-implementation parity:
    - monthIndex (with "sept" alias)
    - isValidCalendarDate (rejects 2024-02-31, month 13, day 0)
    - Ordinal day suffixes (1st/2nd/3rd/4th)
    - ISO YYYY-MM-DD with T time component
    - Single-digit month/year forms (YYYY-M-D, YYYY-M)
    - "Month DD, YYYY" with ordinal suffix
"""

import re
from typing import Any

from wikifix.base import CitationModule
from wikifix.config import ProcessingResult
from wikifix.logger import get_logger

log = get_logger()

_MONTHS_SHORT = {
    "01": "January",
    "02": "February",
    "03": "March",
    "04": "April",
    "05": "May",
    "06": "June",
    "07": "July",
    "08": "August",
    "09": "September",
    "10": "October",
    "11": "November",
    "12": "December",
}

_MONTHS_FULL = {
    "january": "January",
    "february": "February",
    "march": "March",
    "april": "April",
    "may": "May",
    "june": "June",
    "july": "July",
    "august": "August",
    "september": "September",
    "october": "October",
    "november": "November",
    "december": "December",
    "jan": "January",
    "feb": "February",
    "mar": "March",
    "apr": "April",
    "jun": "June",
    "jul": "July",
    "aug": "August",
    "sep": "September",
    "sept": "September",
    "oct": "October",
    "nov": "November",
    "dec": "December",
}

_MONTH_INDEX = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def month_index(name: str) -> int | None:
    """Return the 1-based month index for a month name/abbreviation.

    Mirrors TS monthIndex (including the ``sept`` alias and trailing
    dot stripping).
    """
    m = re.match(r"^(\w{3,})\.$", name.lower())
    lower = m.group(1) if m else name.lower()
    return _MONTH_INDEX.get(lower)


def is_valid_calendar_date(year: int, month: int, day: int) -> bool:
    """Reject impossible dates (2024-02-31, month 13, day 0).

    Mirrors TS isValidCalendarDate without importing date libraries.
    """
    if (
        not isinstance(year, int)
        or not isinstance(month, int)
        or not isinstance(day, int)
    ):
        return False
    if month < 1 or month > 12 or day < 1:
        return False
    leap = (year % 4 == 0 and year % 100 != 0) or year % 400 == 0
    days_in_month = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    return day <= days_in_month[month - 1]


def _normalize_month(m: str) -> str | None:
    """Normalize a month name to title-case (e.g. ``jan`` → ``January``)."""
    match = re.match(r"^(\w{3,})\..*$", m, re.IGNORECASE)
    lower = (match.group(1) if match else m).lower()
    return _MONTHS_FULL.get(lower)


def _ordinal_day(d: str) -> int:
    """Parse an ordinal day like ``1st`` → 1, ``22nd`` → 22."""
    return int(re.sub(r"^(\d+)\w*$", r"\1", d))


def _normalize_date(date: str) -> str:
    """Convert a date string to Wikipedia format (DD Month YYYY).

    Mirrors TS normalizeDate format list.
    """
    original = date.strip()
    if not original:
        return date
    if re.fullmatch(r"\d{4}", original):
        return original

    # ISO YYYY-MM-DD (zero-padded)
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", original)
    if m:
        y, mo, d = m.groups()
        if not is_valid_calendar_date(int(y), int(mo), int(d)):
            return date
        month = _MONTHS_SHORT.get(mo)
        return f"{int(d)} {month} {y}" if month else date

    # ISO YYYY-M-D (unpadded month/day)
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", original)
    if m:
        y, mo, d = m.groups()
        if not is_valid_calendar_date(int(y), int(mo), int(d)):
            return date
        padded = str(int(mo)).zfill(2)
        month = _MONTHS_SHORT.get(padded)
        return f"{int(d)} {month} {y}" if month else date

    # ISO YYYY-M (single-digit month)
    m = re.fullmatch(r"(\d{4})-(\d{1})", original)
    if m:
        y, mo = m.groups()
        padded = str(int(mo)).zfill(2)
        month = _MONTHS_SHORT.get(padded)
        return f"{month} {y}" if month else date

    # ISO YYYY-MM-DDTHH:MM:SS...
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})T", original)
    if m:
        y, mo, d = m.groups()
        if not is_valid_calendar_date(int(y), int(mo), int(d)):
            return date
        month = _MONTHS_SHORT.get(mo)
        return f"{int(d)} {month} {y}" if month else date

    # ISO YYYY-MM
    m = re.fullmatch(r"(\d{4})-(\d{2})", original)
    if m:
        y, mo = m.groups()
        month = _MONTHS_SHORT.get(mo)
        return f"{month} {y}" if month else date

    # "Month DDth, YYYY" or "Month DD YYYY" (ordinal day)
    m = re.match(r"^(\w+\.?)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})$", original)
    if m:
        month_name, d, y = m.groups()
        month = _normalize_month(month_name)
        idx = month_index(month_name)
        if month is None or idx is None:
            return date
        if not is_valid_calendar_date(int(y), idx, _ordinal_day(d)):
            return date
        return f"{_ordinal_day(d)} {month} {y}"

    # "DDth Month YYYY" (ordinal day)
    m = re.match(r"^(\d{1,2})(?:st|nd|rd|th)?\s+(\w+\.?)\s+(\d{4})$", original)
    if m:
        d, month_name, y = m.groups()
        month = _normalize_month(month_name)
        idx = month_index(month_name)
        if month is None or idx is None:
            return date
        if not is_valid_calendar_date(int(y), idx, _ordinal_day(d)):
            return date
        return f"{_ordinal_day(d)} {month} {y}"

    # "Month YYYY"
    m = re.match(r"^(\w+\.?)\s+(\d{4})$", original)
    if m:
        month_name, y = m.groups()
        month = _normalize_month(month_name)
        return f"{month} {y}" if month else date

    return original


class DateModule(CitationModule):
    """Normalize dates to Wikipedia format."""

    name = "dates"
    description = "Normalize dates to Wikipedia format (preserving day info)"

    _MONTH = _MONTHS_FULL

    _NUM_TO_MONTH = _MONTHS_SHORT

    @staticmethod
    def _normalize_month(m: str) -> str:
        """Normalize a month name to title-case (e.g. ``jan`` → ``January``)."""
        return _normalize_month(m) or m

    def _normalize(self, date: str) -> str:
        """Convert a date string to Wikipedia format (DD Month YYYY)."""
        return _normalize_date(date)

    def process(self, text: str, context: dict[str, Any]) -> ProcessingResult:
        """Normalize |date=, |access-date=, and |archive-date= values."""
        changes = {"date": False}

        # Main date field (TS parity: normalizeDate)
        m = re.search(r"\|\s*date\s*=\s*([^\|}]+)", text)
        if m:
            old = m.group(1).strip()
            new = _normalize_date(old)
            if new != old:
                text = text[: m.start(1)] + new + text[m.end(1) :]
                changes["date"] = True

        # access-date and archive-date (TS parity: normalizeDate + compact
        # YYYYMMDD → YYYY-MM-DD for archive-date)
        for field in ("access-date", "archive-date"):
            m = re.search(r"\|\s*" + field + r"\s*=\s*([^\|}]+)", text, re.I)
            if not m:
                continue
            old = m.group(1).strip()
            new = _normalize_date(old)
            if field == "archive-date":
                compact = re.sub(r"^(\d{4})(\d{2})(\d{2}).*$", r"\1-\2-\3", new)
                new = compact
            if new != old:
                text = text[: m.start(1)] + new + text[m.end(1) :]
                changes["date"] = True

        return ProcessingResult(text=text, changes=changes)
