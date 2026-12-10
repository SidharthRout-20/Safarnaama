"""TripWeaver travel rules: routes, rush hour, re-timing, wellbeing insights, opening hours, meal slots."""

from __future__ import annotations

import datetime as dt

from safarnama import travel


def act(i: int, time: str, kind: str = "outdoor", lat: float | None = 38.70, lng: float = -9.14, dur: int = 60):
    return {"id": f"a{i}", "name": f"Stop {i}", "time": time, "kind": kind, "duration_min": dur,
            "lat": None if lat is None else lat + i * 0.02, "lng": lng}  # fmt: skip


def test_route_walks_short_hops_drives_long_ones_and_flags_rush_hour():
    near = [act(0, "09:00"), {**act(1, "10:30"), "lat": 38.7005, "lng": -9.1405}]
    leg = travel.build_route(near, None)["legs"][0]
    assert leg["mode"] == "walk" and not leg["peak"]
    far = [act(0, "07:30", dur=60), act(1, "09:30")]  # leaves 08:30, in the morning rush
    route = travel.build_route(far, [{"duration_s": 1800, "distance_m": 6000}])
    leg = route["legs"][0]
    assert leg["mode"] == "drive" and leg["minutes"] == 30 and leg["peak"] and leg["peak_minutes"] == 42
    assert route["drive_min"] == 30


def test_retime_follows_travel_and_never_moves_meals_earlier():
    acts = [act(0, "09:00", dur=90), act(1, "11:00", dur=60), act(2, "13:00", kind="food", dur=60)]
    route = {
        "legs": [{"to": "a1", "minutes": 12, "peak_minutes": None}, {"to": "a2", "minutes": 8, "peak_minutes": None}]
    }
    out = travel.retime(acts, route)
    assert [a["time"] for a in out] == ["09:00", "10:45", "13:00"]  # 09:00+90+12 → 10:45 (5-min steps); lunch kept


def test_reorder_moves_sights_but_keeps_meals_in_place():
    acts = [act(0, "09:00"), act(1, "10:00"), act(2, "12:30", kind="food"), act(3, "14:00")]
    out = travel.reorder(acts, [0, 2, 1])
    assert [a["id"] for a in out] == ["a0", "a3", "a2", "a1"]
    assert travel.reorder(acts, [0, 0, 1]) == acts  # invalid order → unchanged


def test_insights_cover_heat_uv_air_traffic_meals_and_access():
    day = {
        "activities": [act(0, "12:00"), act(1, "15:00")],
        "weather": {"tmax": 36, "feels_max": 39, "uv": 10, "aqi": 170, "rain": 10},
        "route": {"legs": [{"from_name": "A", "to_name": "B", "depart": "17:30", "minutes": 25, "peak": True,
                            "peak_minutes": 35, "mode": "drive", "km": 8}], "drive_min": 25, "walk_min": 0},
    }  # fmt: skip
    kinds = {i["type"]: i for i in travel.insights(day, "with two kids", "balanced")}
    assert {"heat", "uv", "air", "traffic", "hydration", "meal", "access"} <= set(kinds)
    assert "Stop 0" in kinds["heat"]["text"] and kinds["air"]["level"] == "warn"


def test_opening_hours_common_patterns():
    tue_noon = dt.datetime(2030, 5, 7, 12, 0)  # a Tuesday
    assert travel.is_open("24/7", tue_noon) is True
    assert travel.is_open("Mo-Fr 09:00-17:00; Sa 10:00-14:00", tue_noon) is True
    assert travel.is_open("Mo-Fr 09:00-11:00,18:00-23:00", tue_noon) is False
    assert travel.is_open("Mo-Su 18:00-02:00", dt.datetime(2030, 5, 7, 1, 0)) is True  # past midnight
    assert travel.is_open("Tu off; We-Su 12:00-22:00", tue_noon) is False
    assert travel.is_open("sunrise-sunset", tue_noon) is None  # unknown pattern → unknown, not closed


def test_a_lunch_the_planner_already_gave_is_never_doubled():
    acts = [{"time": "09:00", "name": "Amber Fort", "kind": "outdoor", "duration_min": 150},
            {"time": "11:30", "name": "Lunch at Laxmi Misthan Bhandar", "kind": "food", "duration_min": 60},
            {"time": "13:00", "name": "City Palace", "kind": "indoor", "duration_min": 120},
            {"time": "18:45", "name": "Chokhi Dhani", "kind": "food", "duration_min": 120}]  # fmt: skip
    assert travel.meal_gaps(acts) == []


def test_a_stop_added_to_a_day_goes_in_a_free_gap_not_on_top_of_another():
    day = [
        {"time": "11:30", "name": "Panjim Market", "duration_min": 60},
        {"time": "13:00", "name": "Fontainhas", "duration_min": 90},
        {"time": "17:30", "name": "Miramar Beach", "duration_min": 90},
        {"time": "20:00", "name": "Titos Nightclub", "duration_min": 150},
    ]
    assert travel.to_hhmm(travel.free_slot(day, 60, food=True)) == "14:45"  # lunch, after Fontainhas
    assert travel.to_hhmm(travel.free_slot(day, 90)) == "09:00"
    packed = [{"time": f"{h:02d}:00", "duration_min": 60} for h in range(9, 23)]
    assert travel.free_slot(packed, 60, food=True) is None


def test_a_nightclub_is_not_dinner_but_a_bar_and_restaurant_is():
    day = [
        {"time": "17:30", "name": "Miramar Beach", "kind": "outdoor", "duration_min": 90, "lat": 15.4, "lng": 73.8},
        {"time": "20:00", "name": "Titos Nightclub", "kind": "food", "duration_min": 150, "lat": 15.5, "lng": 73.7},
        {"time": "12:30", "name": "Panjim Market", "kind": "food", "duration_min": 60, "lat": 15.4, "lng": 73.8},
    ]
    assert [label for label, _ in travel.meal_gaps(day)] == ["dinner"]
    day[1]["name"] = "Britto's Bar & Restaurant"
    assert travel.meal_gaps(day) == []
    day[1]["name"] = "Dinner & Live Music at Hongdae Club Evans"  # the name says it is dinner
    assert travel.meal_gaps(day) == []
    day[1]["name"] = "Kandy Lake Club"  # a members' club with a dining room, not a nightclub
    assert travel.meal_gaps(day) == []


def test_a_missing_meal_never_lands_on_another_stop_or_after_check_out():
    def stop(time, name, minutes, kind="outdoor"):
        return {"time": time, "name": name, "duration_min": minutes, "kind": kind}

    # From the recorded Singapore trip: five hours at Universal Studios right through lunch, so no lunch slot on top
    theme_park = [stop("09:00", "Breakfast at your stay", 45, "food"), stop("09:55", "Universal Studios", 300, "indoor"),
                  stop("19:00", "Makansutra Gluttons Bay", 75, "food")]  # fmt: skip
    assert travel.meal_gaps(theme_park) == []
    # Ladakh: lunch would clash with Pangong Lake at 13:00, so it moves to the free gap before it
    drive = [stop("07:00", "Breakfast at your stay", 40, "food"), stop("10:30", "Changla Pass", 30),
             stop("13:00", "Pangong Lake", 150)]  # fmt: skip
    (label, hhmm), *_ = travel.meal_gaps(drive)
    assert label == "lunch" and travel.fits(drive, travel.to_min(hhmm), travel.MEAL_MIN["lunch"])
    # Udaipur's last day: they check out at 12:30, so no lunch and no dinner after that
    last_day = [stop("08:30", "Breakfast at your stay", 60, "food"), stop("10:00", "Sajjangarh Palace", 120),
                stop("12:30", "Check out and leave", 60, "transit")]  # fmt: skip
    assert travel.meal_gaps(last_day) == []
    last_day[-1]["time"], last_day[-1]["name"] = "15:30", "Head to the airport"
    assert [label for label, _ in travel.meal_gaps(last_day)] == ["lunch"]
    # Bhuj: an early "departure to the Rann" with sights after it is a day trip, so dinner is still planned
    rann = [stop("04:30", "Early departure to Rann", 150, "transit"), stop("12:00", "Lunch at a dhaba", 60, "food"),
            stop("17:30", "Sunset at the Rann", 60)]  # fmt: skip
    assert [label for label, _ in travel.meal_gaps(rann)] == ["dinner"]


def test_meal_gaps_and_picking_a_nearby_restaurant():
    acts = [act(0, "09:00", dur=120), act(1, "11:30", dur=90), act(2, "15:00", dur=120), act(3, "18:00", dur=90)]
    gaps = travel.meal_gaps(acts)
    assert gaps == [("lunch", "13:00"), ("dinner", "19:30")]
    assert travel.anchor_for(acts, "13:00")["id"] == "a1"
    places = [
        {"name": "Snack", "group": "food", "category": "fast food", "distance_m": 50, "opening_hours": None},
        {"name": "Bistro", "group": "food", "category": "restaurant", "distance_m": 200, "cuisine": "french",
         "opening_hours": "Mo-Su 12:00-15:00"},
        {"name": "Closed", "group": "food", "category": "restaurant", "distance_m": 10, "opening_hours": "Mo-Su 18:00-22:00"},
    ]  # fmt: skip
    when = dt.datetime(2030, 5, 7, 13, 0)
    assert travel.pick_meal(places, when, prefer_veg=False)["name"] == "Bistro"
    assert [p["name"] for p in travel.filter_places(places, open_at=when)] == ["Snack", "Bistro"]


# ── a time set by hand: the day settles around it ───────────────────────────
def _stop(i: str, t: str, dur: int, lat: float = -8.5, lng: float = 115.26, kind: str = "outdoor") -> dict:
    return {"id": i, "name": i, "time": t, "duration_min": dur, "lat": lat, "lng": lng, "kind": kind}


def test_settle_moves_what_collides_with_the_new_time():
    # Campuhan Ridge at 06:30; Tegalalang (11 km away) moved from 11:15 to 06:30: both at 06:30 before the fix.
    day = [_stop("campuhan", "06:30", 90), _stop("cafe", "09:00", 60), _stop("tegalalang", "06:30", 120, -8.43, 115.28)]
    out = travel.settle(day, "tegalalang")
    times = {a["id"]: a["time"] for a in out}
    assert times["tegalalang"] == "06:30"  # the traveller's time is kept
    assert [a["id"] for a in out][0] == "tegalalang"
    starts = [(travel.to_min(a["time"]), travel.to_min(a["time"]) + a["duration_min"]) for a in out]
    assert all(b[0] >= a[1] for a, b in zip(starts, starts[1:], strict=False))  # no two stops at once
    assert travel.to_min(times["campuhan"]) >= travel.to_min("08:30") + travel._leg_minutes(day[2], day[0])


def test_settle_keeps_stops_that_still_fit_and_never_moves_later_ones_earlier():
    day = [_stop("a", "07:00", 60), _stop("b", "14:00", 60), _stop("c", "18:00", 60)]
    out = travel.settle(day, "b")
    assert [(a["id"], a["time"]) for a in out] == [("a", "07:00"), ("b", "14:00"), ("c", "18:00")]


def test_settle_refuses_a_day_that_runs_past_midnight():
    assert travel.settle([_stop("a", "21:00", 60), _stop("b", "20:00", 60)], "b") is not None  # a still fits after b
    assert travel.settle([_stop("a", "20:00", 240), _stop("b", "22:30", 90)], "b") is None


# ── a pin in another city ───────────────────────────────────────────────────
ULUWATU = (-8.8291, 115.0849)


def test_a_stop_pinned_in_jakarta_loses_its_pin_on_an_uluwatu_day():
    day = [_stop("Uluwatu Temple", "16:00", 120, -8.8291, 115.0849),
           _stop("Lunch at Warung Bambu", "12:30", 60, -6.1150, 106.8790),  # Sungai Bambu, Tanjung Priok, Jakarta
           _stop("Padang Padang Beach", "10:00", 90, -8.8111, 115.1031)]  # fmt: skip
    assert travel.drop_strays(day, ULUWATU) == ["Lunch at Warung Bambu"]
    warung = day[1]
    assert warung["lat"] is None and warung["lng"] is None and warung["unpinned"] == "far"
    assert day[0]["lat"] is not None and day[2]["lat"] is not None  # the real ones keep theirs


def test_a_real_day_trip_keeps_its_pins():
    # Ubud → Mount Batur (~30 km) and Jatiluwih (~35 km): far from town but on the trip, with each other nearby.
    ubud = (-8.5069, 115.2625)
    day = [_stop("Mount Batur", "04:00", 240, -8.2420, 115.3750), _stop("Toya Bungkah", "09:00", 60, -8.2560, 115.3990),
           _stop("Jatiluwih Rice Terraces", "13:00", 120, -8.3700, 115.1320)]  # fmt: skip
    assert travel.drop_strays(day, ubud) == []
    assert all(a["lat"] is not None for a in day)


# ── sun, light and tidy days ────────────────────────────────────────────────
def test_sun_times_match_published_ones():
    from safarnama.sun import sun_times

    assert sun_times(28.61, 77.21, dt.date(2026, 6, 21), "Asia/Kolkata") == {"sunrise": "05:23", "sunset": "19:22"}
    ubud = sun_times(-8.5069, 115.2625, dt.date(2027, 2, 14), "Asia/Makassar")
    assert ubud["sunrise"].startswith("06:2") and ubud["sunset"].startswith("18:4")
    assert sun_times(69.65, 18.96, dt.date(2026, 12, 21), "Europe/Oslo") is None  # polar night
    assert sun_times(-8.5069, 115.2625, dt.date(2027, 2, 14))["sunrise"].startswith("06:2")  # no zone: from longitude


def test_light_checks_catch_the_creator_trip_mistakes():
    from safarnama.sun import light_insights

    sun = {"sunrise": "06:22", "sunset": "18:45"}
    acts = [
        {"name": "Tegalalang Rice Terrace", "time": "11:15", "duration_min": 90, "note": "Golden-hour prep"},
        {"name": "Mount Batur sunrise trek", "time": "05:10", "duration_min": 240, "note": ""},
        {"name": "Uluwatu Temple", "time": "15:00", "duration_min": 120, "note": "Cliff-top sunset views"},
        {"name": "Sunrise at Campuhan Ridge", "time": "06:00", "duration_min": 60, "note": ""},  # fine
    ]
    warned = " ".join(x["text"] for x in light_insights(acts, sun))
    assert "Tegalalang" in warned and "Mount Batur" in warned and "Uluwatu Temple" in warned
    assert "Campuhan" not in warned


def test_retime_never_pulls_a_sunset_stop_earlier():
    day = [_stop("cafe", "12:00", 60), {**_stop("uluwatu", "17:30", 90), "note": "sunset views"}]
    route = travel.build_route(day, None)
    out = travel.retime(day, route)
    assert out[1]["time"] == "17:30"


def test_tidy_drops_drive_stops_the_route_times_and_moves_an_early_check_in():
    from safarnama.stops import tidy

    acts = [{"name": "Drive to Jatiluwih", "time": "10:10", "duration_min": 60},
            {"name": "Jatiluwih Rice Terraces", "time": "12:35", "duration_min": 120},
            {"name": "Transfer to Ngurah Rai Airport", "time": "15:00", "duration_min": 60},
            {"name": "Check-in & settle", "time": "10:30", "duration_min": 60}]  # fmt: skip
    names = [a["name"] for a in tidy(acts)]
    assert "Drive to Jatiluwih" not in names and "Transfer to Ngurah Rai Airport" in names
    assert "Drop bags at your stay" in names and "Check-in & settle" not in names
    assert tidy([{"name": "Check in at Alaya Resort", "time": "14:30", "duration_min": 30}])[0]["name"].startswith(
        "Check in"
    )
    # seen live: "Arrive and check in" at 11:00, and an airport's check-in desk, which stays
    assert tidy([{"name": "Arrive and check in", "time": "11:00"}])[0]["name"] == "Arrive and drop bags at your stay"
    assert tidy([{"name": "Airport check-in", "time": "08:00"}])[0]["name"] == "Airport check-in"


def test_a_just_added_stop_starts_when_you_can_get_there():
    def stop(i, time, minutes):
        return {"id": i, "time": time, "duration_min": minutes, "name": i, "kind": "outdoor"}

    day = [stop("park", "07:50", 180), stop("museum", "10:50", 60), stop("lunch", "14:00", 60)]
    route = {"legs": [{"to": "museum", "minutes": 40}, {"to": "lunch", "minutes": 20}]}
    assert travel.to_hhmm(travel.after_travel(day, route, "museum")) == "11:30"  # Eravikulam to town, live QA
    assert travel.after_travel(day, {"legs": [{"to": "museum", "minutes": 0}]}, "museum") is None  # fine as it is
    day[2]["time"] = "12:00"  # no room before lunch once you've travelled: left for the heads-up to flag
    assert travel.after_travel(day, route, "museum") is None
    assert travel.after_travel(day, route, "park") is None  # the first stop has nothing to travel from


def test_an_added_stop_goes_where_you_can_reach_it_not_just_where_it_doesnt_overlap():
    # The live Munnar day: asked for 07:20 on top of Eravikulam; the 11:30 gap after Lockhart Gap has no time to get
    # there and on to Kolukkumalai at 12:15, so it goes to the free afternoon.
    def stop(i, time, minutes, lat=None, lng=None):
        return {"id": i, "name": i, "time": time, "duration_min": minutes, "kind": "outdoor", "lat": lat, "lng": lng}

    day = [stop("park", "07:20", 180, 10.17, 77.06), stop("gap", "10:30", 60, 10.03, 77.17),
           stop("estate", "12:15", 120, 10.07, 77.21), stop("view", "18:00", 60, 10.06, 77.07)]  # fmt: skip
    garden = stop("garden", "07:20", 45, 10.09, 77.06)
    t = travel.next_free(day, travel.to_min("07:20"), 45, stop=garden)
    assert travel.to_min("14:15") < t < travel.to_min("18:00")
    assert travel.to_hhmm(travel.next_free(day, travel.to_min("07:20"), 45)) == "11:30"  # no place: no overlap only
