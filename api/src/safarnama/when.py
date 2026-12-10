"""Dates a request names that fall outside the trip ("a party on the 31st" on a trip ending the 30th).

Read from the traveller's own words without a model, so the plan never promises them and the trip page can offer to
add the day instead. Only dates within a week of the trip count: further off, a date is rarely a request to go then.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

NEAR_DAYS = 7
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_ORD = r"(?:st|nd|rd|th)"
_HOLIDAYS = (
    (r"new\s+year'?s?\s+eve|\bnye\b", 12, 31, "New Year's Eve"),
    (r"new\s+year'?s?\s+day", 1, 1, "New Year's Day"),
    (r"christmas\s+eve", 12, 24, "Christmas Eve"),
    (r"christmas(?!\s+eve)|\bxmas\b", 12, 25, "Christmas"),
)


def _month(word: str) -> int:
    return _MONTHS.index(word[:3].lower()) + 1


def _nearest(month: int, day: int, start: dt.date) -> dt.date | None:
    """The date with that month and day closest to the trip's start (a December trip's "1 Jan" is next year)."""
    options = []
    for year in (start.year - 1, start.year, start.year + 1):
        try:
            options.append(dt.date(year, month, day))
        except ValueError:
            continue
    return min(options, key=lambda d: abs((d - start).days)) if options else None


def named_dates(text: str, start: dt.date, end: dt.date) -> list[tuple[dt.date, str]]:
    """Every date the text names, with the words that named it."""
    found: list[tuple[dt.date, str]] = []
    low = text.lower()
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", low):
        try:
            found.append((dt.date(int(m[1]), int(m[2]), int(m[3])), m[0]))
        except ValueError:
            continue
    taken: list[tuple[int, int]] = []
    for pattern, order in (
        (rf"\b(\d{{1,2}}){_ORD}?\s+(?:of\s+)?{_MONTH}", "dm"),
        (rf"\b{_MONTH}\s+(\d{{1,2}}){_ORD}?\b", "md"),
    ):
        for m in re.finditer(pattern, low):
            day, month = (m[1], m[2]) if order == "dm" else (m[2], m[1])
            if (d := _nearest(_month(month), int(day), start)) is not None:
                found.append((d, m[0].strip()))
                taken.append(m.span())
    # "on the 31st": the month the trip is in (or the one after it ends)
    for m in re.finditer(rf"\b(\d{{1,2}}){_ORD}\b", low):
        if any(a <= m.start() < b for a, b in taken):
            continue
        day = int(m[1])
        options = [d for mo in {start.month, end.month, (end.month % 12) + 1} if (d := _nearest(mo, day, start))]
        if options:
            found.append((min(options, key=lambda d: _distance(d, start, end)), m[0]))
    for pattern, month, day, name in _HOLIDAYS:
        if re.search(pattern, low) and (d := _nearest(month, day, start)) is not None:
            found.append((d, name))
    return found


def _distance(d: dt.date, start: dt.date, end: dt.date) -> int:
    return 0 if start <= d <= end else (start - d).days if d < start else (d - end).days


def outside_dates(text: str | None, start: dt.date | None, days: int) -> list[dict[str, Any]]:
    """Dates the text names that the trip doesn't cover but nearly does, one entry per date, in order:
    {"date": "2026-12-31", "said": "New Year's Eve", "after": True (after the trip ends) or False (before it starts)}."""
    if not text or start is None or days < 1:
        return []
    end = start + dt.timedelta(days=days - 1)
    out: dict[dt.date, str] = {}
    for d, said in reversed(named_dates(text, start, end)):  # holidays last in the list: their names win
        gap = _distance(d, start, end)
        if 0 < gap <= NEAR_DAYS:
            out.setdefault(d, said)
    return [{"date": d.isoformat(), "said": said, "after": d > end} for d, said in sorted(out.items())]


# ── nights: "4 nights in Ubud then 3 in Uluwatu" is 7 nights, so 8 days ──────
_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_N = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
# "3 nights", "three nts", and the package shorthand "3N Ubud + 2N Seminyak" / "3N/4D"
_NIGHTS = re.compile(rf"\b(?:{_N}\s*(?:nights?|nts?)|(\d{{1,2}})n)\b", re.I)
# "... then 3 in Uluwatu", "..., 2 more at Canggu": a count after a stated number of nights, without the word
_MORE = re.compile(rf"^\s*(?:,|;|\+|and|then|&|followed by)\s*(?:then\s+)?{_N}\s+(?:more\s+)?(?:in|at)\b", re.I)


def _n(word: str) -> int:
    return int(word) if word.isdigit() else _NUM[word.lower()]


# Where a place name ends: punctuation, a joining word, or the dates / party that follow it.
_PLACE_END = r"(?=\s*(?:,|;|\+|&|\.|\band\b|\bthen\b|\bfollowed\b|\bfrom\b|\bfor\b|\bwith\b|\bstarting\b|\bon\b|$))"
_FIRST_PLACE = re.compile(rf"\s+(?:in|at)\s+([\w' .-]{{2,40}}?){_PLACE_END}", re.I)
_NEXT_PLACE = re.compile(rf"\s+([\w' .-]{{2,40}}?){_PLACE_END}", re.I)


def night_stays(text: str | None) -> list[tuple[int, str | None]]:
    """The nights the request gives, in order, with the place each is in when it names one
    ("4 nights in Ubud then 3 in Uluwatu" → [(4, "Ubud"), (3, "Uluwatu")])."""
    out: list[tuple[int, str | None]] = []
    for m in _NIGHTS.finditer(text or ""):
        rest = (text or "")[m.end() :]
        place = _FIRST_PLACE.match(rest)
        out.append((_n(m.group(1) or m.group(2)), place.group(1).strip() if place else None))
        tail = rest[place.end() :] if place else rest
        while more := _MORE.match(tail):
            tail = tail[more.end() :]
            place = _NEXT_PLACE.match(tail)
            out.append((_n(more.group(1)), place.group(1).strip() if place else None))
            tail = tail[place.end() :] if place else tail
    out = [(n, p) for n, p in out if 0 < n <= 30]
    # A total and its breakdown ("5 nights in Bali: 3 in Ubud then 2 in Seminyak", or the total last): the total is
    # not a stay of its own.
    if len(out) >= 3 and out[0][0] == sum(n for n, _ in out[1:]):
        out = out[1:]
    elif len(out) >= 3 and out[-1][0] == sum(n for n, _ in out[:-1]):
        out = out[:-1]
    return out


def nights(text: str | None) -> list[int]:
    """The nights the request gives, in order ("4 nights in Ubud then 3 in Uluwatu" → [4, 3]); [] when it gives none.
    Nights are what people count when they book stays: a trip of N nights has N + 1 days (the last is for leaving)."""
    return [n for n, _ in night_stays(text)]


def days_for_nights(legs: list[int], nights_said: list[int]) -> list[int] | None:
    """Days per leg from the nights the request gave: each leg its nights, the last one day more for leaving.
    `legs` are the days the model read per leg; None when the nights don't line up with them."""
    if not nights_said:
        return None
    if len(legs) == 1:
        return [sum(nights_said) + 1]
    if len(nights_said) != len(legs):
        return None
    return [*nights_said[:-1], nights_said[-1] + 1]
