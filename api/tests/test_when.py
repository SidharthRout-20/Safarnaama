"""Dates a request names outside the trip (audit: "a New Year's Eve party on the 31st" on a trip ending the 30th)."""

from __future__ import annotations

import datetime as dt

from safarnama.when import outside_dates

GOA = (
    "5 days in Goa, India, from 2026-12-26 to 2026-12-30, for a group of 3 friends (3 travellers). "
    "Note from the traveller: We are 3 friends, not 4. Want to see New Year's Eve party in North Goa on 31st if possible."
)
START = dt.date(2026, 12, 26)


def test_the_audit_request_is_one_day_after_the_trip():
    assert outside_dates(GOA, START, 5) == [{"date": "2026-12-31", "said": "New Year's Eve", "after": True}]


def test_dates_inside_the_trip_and_plain_numbers_are_not_requests():
    assert outside_dates("Dinner on the 28th, 4 friends, 30 Dec flight home, 2026-12-27 market", START, 5) == []


def test_month_names_holidays_and_the_year_turn():
    got = outside_dates("Christmas with family first, then back by 2 Jan, and New Year's Day brunch", START, 5)
    assert [(x["date"], x["after"]) for x in got] == [("2026-12-25", False), ("2027-01-01", True), ("2027-01-02", True)]
    assert outside_dates("Jan 3rd works too", START, 5)[0]["date"] == "2027-01-03"


def test_far_off_dates_and_undated_trips_are_left_alone():
    assert outside_dates("my birthday is 14 March", START, 5) == []  # not a request to travel then
    assert outside_dates("party on the 31st", None, 5) == []
