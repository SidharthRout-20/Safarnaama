"""Dates a request names outside the trip (audit: "a New Year's Eve party on the 31st" on a trip ending the 30th)."""

from __future__ import annotations

import datetime as dt

from safarnama import when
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


# ── nights are not days ─────────────────────────────────────────────────────
def test_nights_per_leg_become_days_with_one_more_for_leaving():
    text = ("7 days solo in Bali from 14 Feb 2027, flying from Mumbai: 4 nights in Ubud then 3 in Uluwatu. "
            "I'm a travel content creator.")  # fmt: skip
    assert when.nights(text) == [4, 3]
    assert when.days_for_nights([4, 3], when.nights(text)) == [4, 4]  # 7 nights = 8 days


def test_nights_for_one_place_and_other_spellings():
    assert when.days_for_nights([5], when.nights("5 nights in Goa with friends")) == [6]
    assert when.nights("three nights at Manali and 2 more in Kasol") == [3, 2]
    assert when.nights("2 nights in Paris, 3 nights in Rome") == [2, 3]


def test_no_nights_no_change():
    assert when.nights("4 days in Jaipur, forts and food") == []
    assert when.days_for_nights([3], []) is None
    assert when.days_for_nights([2, 2, 2], [3, 2]) is None  # nights that don't line up with the legs: left alone


def test_night_stays_keep_the_places_named():
    text = "4 nights in Ubud then 3 in Uluwatu from 14 February 2027, solo travel creator, vegetarian"
    assert when.night_stays(text) == [(4, "Ubud"), (3, "Uluwatu")]
    assert when.night_stays("2 nights in Paris, 3 nights in Rome with my partner") == [(2, "Paris"), (3, "Rome")]
    assert when.night_stays("5 nights for a couple") == [(5, None)]


def test_a_total_and_its_breakdown_are_not_counted_twice():
    said = "5 nights in Bali for a couple from 15 January: 3 nights in Ubud then 2 in Seminyak, from Delhi"
    assert when.night_stays(said) == [(3, "Ubud"), (2, "Seminyak")]
    assert when.nights("3 nights in Ubud then 2 in Seminyak, 5 nights in all") == [3, 2]
    assert when.nights("4 nights in Ubud then 3 in Uluwatu") == [4, 3]  # no total: both are stays


def test_package_shorthand_nights_are_read():
    assert when.nights("3N Ubud + 2N Seminyak") == [3, 2]
    assert when.nights("Goa 3N/4D package") == [3]
    assert when.nights("3n Munnar, 2n Alleppey") == [3, 2]
    assert when.nights("a 4WD drive in Leh, 2 nights") == [2]  # "4WD" is not nights
