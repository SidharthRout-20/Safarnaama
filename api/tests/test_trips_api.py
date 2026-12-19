"""Safarnaama's HTTP API end to end: plan → map → weather → re-plan → vote, and what a trip records."""

from __future__ import annotations

from tests.conftest import FakeTools, parse_sse


def test_trip_plan_replan_vote_weather(app_client):
    c = app_client
    c.headers["X-Trip-Owner"] = c.post("/api/trips/owner").json()["token"]
    events = parse_sse(c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon from May 1 2030, love food"}).text)
    steps = [d["step"] for e, d in events if e == "step"]
    assert (
        steps == ["understand", "geocode", "weather", "plan", "map", "meals", "wellbeing"] and events[-1][0] == "done"
    )
    trip = events[-1][1]["trip"]
    act = trip["days"][0]["activities"][0]
    assert act["lat"] and trip["days"][0]["weather"]["rain"] == 80 and trip["days"][0]["date"] == "2030-05-01"

    day2 = trip["days"][1]
    assert day2["route"]["legs"] and day2["weather"]["aqi"] == 160.0
    kinds = {i["type"] for i in day2["insights"]}
    assert {"heat", "uv", "air", "hydration"} <= kinds  # 38°C feels-like, UV 9, AQI 160
    assert any(
        a.get("added") == "meal" and a["name"] == "Tasca do Chico" for d in trip["days"] for a in d["activities"]
    )

    first = trip["days"][0]["activities"][0]
    near = c.get(
        f"/api/trips/{trip['id']}/nearby", params={"activity_id": first["id"], "group": "food", "veg": True}
    ).json()
    assert [p["name"] for p in near["places"]] == ["Green Bowl"]
    sights = c.get(f"/api/trips/{trip['id']}/nearby", params={"activity_id": first["id"], "group": "sights"}).json()
    stop = sights["places"][0]
    added = c.post(f"/api/trips/{trip['id']}/days/1/stops",
                   json={"name": stop["name"], "lat": stop["lat"], "lng": stop["lng"], "time": "16:00"}).json()  # fmt: skip
    assert any(a["name"] == "Miradouro da Graça" for a in added["days"][0]["activities"])
    opt = c.post(f"/api/trips/{trip['id']}/days/1/optimise").json()
    assert opt["trip"]["version"] > added["version"] and "travel_after" in opt
    trip = opt["trip"]

    wx = c.post(f"/api/trips/{trip['id']}/weather-check").json()
    assert wx["alerts"][0]["day"] == 1 and "Castelo de São Jorge" in wx["alerts"][0]["outdoor"]
    out = c.post(f"/api/trips/{trip['id']}/replan", json={"event": "Heavy rain on day 1"}).json()
    assert out["days_changed"] == [1] and out["trip"]["version"] == trip["version"] + 1
    assert (
        out["trip"]["days"][0]["activities"][0]["name"] == "Gulbenkian Museum"
        and out["trip"]["days"][1]["changed"] is False
    )

    new_act = out["trip"]["days"][1]["activities"][0]["id"]
    voted = c.post(f"/api/trips/{trip['id']}/votes", json={"activity_id": new_act, "voter": "Sam", "value": 1}).json()
    assert voted["days"][1]["activities"][0]["votes"] == {"Sam": 1}
    assert (
        c.post(f"/api/trips/{trip['id']}/votes", json={"activity_id": "nope", "voter": "Sam", "value": 1}).status_code
        == 404
    )


def test_trip_records_destination_days_places_and_forecast_time(app_client):
    """What TripWeaver stores today: destination, dated day-wise itinerary, located places, forecast fetch time."""
    c = app_client
    c.headers["X-Trip-Owner"] = c.post("/api/trips/owner").json()["token"]
    events = parse_sse(c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon from May 1 2030, love food"}).text)
    trip = events[-1][1]["trip"]
    assert trip["city"]["name"] == "Lisbon" and trip["request"]["days"] == 2
    assert [d["day"] for d in trip["days"]] == [1, 2] and [d["date"] for d in trip["days"]] == [
        "2030-05-01",
        "2030-05-02",
    ]
    assert all(a.get("lat") is not None and a.get("time") for d in trip["days"] for a in d["activities"])
    planned_at = trip["weather_updated_at"]
    assert planned_at and planned_at.endswith("+00:00")  # forecast time is recorded, never implied to be live
    assert trip["id"] in [t["id"] for t in c.get("/api/trips").json()]  # trip history
    wx = c.post(f"/api/trips/{trip['id']}/weather-check").json()
    assert wx["trip"]["weather_updated_at"] >= planned_at


def test_trip_without_forecast_records_no_forecast_time(app_client):
    class NoWeather(FakeTools):
        async def forecast(self, lat, lng, tz):
            raise RuntimeError("weather provider down")

    c = app_client
    c.app.state.trips.tools = NoWeather()
    c.headers["X-Trip-Owner"] = c.post("/api/trips/owner").json()["token"]
    events = parse_sse(c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon from May 1 2030, love food"}).text)
    trip = events[-1][1]["trip"]
    assert trip["weather_updated_at"] is None
    assert not any("rain" in (d["weather"] or {}) for d in trip["days"])  # air quality may exist; no forecast


def test_typed_request_keeps_group_size_and_budget(settings):
    """'for 4 friends, total budget ₹40,000' typed in words: the trip keeps 4 travellers and the budget."""
    from tests.conftest import PLAN, TRIP_REQ, FakeTools, ScriptedLLM

    class Reader(ScriptedLLM):
        RULES = [("Extract a trip request", {**TRIP_REQ, "party": "friends", "people": 4, "budget_total": "40,000",
                                             "budget_currency": "inr"}), ("travel planner", PLAN)]  # fmt: skip

    from fastapi.testclient import TestClient

    from safarnama.main import create_app

    with TestClient(create_app(settings, llm_factory=lambda _: Reader(), tools=FakeTools())) as c:
        h = {"X-Trip-Owner": c.post("/api/trips/owner").json()["token"]}
        c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon for 4 friends, total budget ₹40,000"}, headers=h)
        (listed,) = c.get("/api/trips", headers=h).json()
        trip = c.get(f"/api/trips/{listed['id']}", headers=h).json()
        assert trip["party"] == {"type": "friends", "travellers": 4}
        assert trip["budget"]["total"] == 40000 and trip["budget"]["currency"] == "INR"


def test_free_text_keeps_origin_nights_and_diet(settings):
    """'flying from Mumbai: 4 nights in Ubud then 3 in Uluwatu … Vegetarian': 8 days (4 + 4), the trip starts from
    Mumbai, and the planner is told the diet. The model read the nights as 7 days; the trip doesn't."""
    from fastapi.testclient import TestClient

    from safarnama.main import create_app
    from tests.conftest import PLAN, TRIP_REQ, ScriptedLLM

    seen: list[str] = []

    class Reader(ScriptedLLM):
        RULES = [("Extract a trip request", {**TRIP_REQ, "destination": "Ubud", "days": 7, "origin": "Mumbai",
                                             "diet": "vegetarian", "party": "solo",
                                             "legs": [{"destination": "Ubud", "days": 4},
                                                      {"destination": "Uluwatu", "days": 3}]}),
                 ("travel planner", PLAN)]  # fmt: skip

        async def complete(self, system, messages, *, short=False):
            seen.append(str(messages))
            return await super().complete(system, messages, short=short)

    prompt = ("7 days solo in Bali from 14 Feb 2030, flying from Mumbai: 4 nights in Ubud then 3 in Uluwatu. "
              "Vegetarian.")  # fmt: skip
    with TestClient(create_app(settings, llm_factory=lambda _: Reader(), tools=FakeTools())) as c:
        h = {"X-Trip-Owner": c.post("/api/trips/owner").json()["token"]}
        events = parse_sse(c.post("/api/trips/plan", json={"prompt": prompt}, headers=h).text)
        understand = next(d for e, d in events if e == "step" and d["step"] == "understand")
        assert understand["origin"] == "Mumbai"
        assert understand["detail"].startswith("We understood: 8 days (7 nights)") and "Mumbai" in understand["detail"]
        trip = events[-1][1]["trip"]
        assert trip["request"]["days"] == 8 and [leg["days"] for leg in trip["request"]["legs"]] == [4, 4]
        assert trip["request"]["origin"] == "Mumbai" and trip["request"]["diet"] == "vegetarian"
        assert [(d["start_day"], d["end_day"]) for d in trip["destinations"]] == [(1, 4), (5, 8)]
        plan_prompt = next(m for m in seen if "Destination:" in m)
        assert "Setting off from: Mumbai" in plan_prompt and "DIET: vegetarian" in plan_prompt


def test_nights_named_per_place_split_the_trip_when_the_model_keeps_one_place(settings):
    """Seen live: the model read '4 nights in Ubud then 3 in Uluwatu' as 7 days in Ubud. The trip is still 4 + 4."""
    from fastapi.testclient import TestClient

    from safarnama.main import create_app
    from tests.conftest import PLAN, TRIP_REQ, ScriptedLLM

    class Reader(ScriptedLLM):
        RULES = [("Extract a trip request", {**TRIP_REQ, "destination": "Ubud", "days": 7, "legs": []}),
                 ("travel planner", PLAN)]  # fmt: skip

    prompt = "4 nights in Ubud then 3 in Uluwatu from 14 February 2030, solo, vegetarian"
    with TestClient(create_app(settings, llm_factory=lambda _: Reader(), tools=FakeTools())) as c:
        h = {"X-Trip-Owner": c.post("/api/trips/owner").json()["token"]}
        events = parse_sse(c.post("/api/trips/plan", json={"prompt": prompt}, headers=h).text)
        understand = next(d for e, d in events if e == "step" and d["step"] == "understand")
        assert "Ubud (4 nights) → Uluwatu (3 nights)" in understand["detail"]
        trip = events[-1][1]["trip"]
        assert [(leg["destination"], leg["days"]) for leg in trip["request"]["legs"]] == [("Ubud", 4), ("Uluwatu", 4)]


def test_a_typed_starting_point_wins(app_client):
    c = app_client
    c.headers["X-Trip-Owner"] = c.post("/api/trips/owner").json()["token"]
    events = parse_sse(c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon", "origin": "Pune"}).text)
    assert events[-1][1]["trip"]["request"]["origin"] == "Pune"


def test_a_vegetarian_trip_swaps_a_meat_house_and_never_picks_one(settings):
    """Seen live: 'Bebek Tepi Sawah' (a duck house) in a vegetarian Ubud trip. It's swapped for a place that suits the
    diet, and a seafood grill nearby is never the pick."""
    from fastapi.testclient import TestClient

    from safarnama.main import create_app
    from tests.conftest import PLAN, TRIP_REQ, ScriptedLLM

    plan = {**PLAN, "days": [{"day": 1, "theme": "Ubud", "activities": [
        {"time": "09:00", "name": "Castelo de São Jorge", "place_query": "Castelo de São Jorge Lisbon", "kind": "outdoor"},
        {"time": "13:00", "name": "Bebek Tepi Sawah", "place_query": "Bebek Tepi Sawah Ubud", "kind": "food",
         "duration_min": 75}]}, PLAN["days"][1]]}  # fmt: skip

    class Planner(ScriptedLLM):
        RULES = [("Extract a trip request", {**TRIP_REQ, "diet": "vegetarian"}), ("travel planner", plan)]

    class Food(FakeTools):
        async def nearby(self, lat, lng, group, radius=900):
            return [{"name": "Jimbaran Seafood Grill", "group": "food", "category": "restaurant", "lat": lat + 0.001,
                     "lng": lng, "distance_m": 90, "cuisine": "seafood", "veg": False, "opening_hours": "24/7"},
                    {"name": "Sari Organik", "group": "food", "category": "restaurant", "lat": lat + 0.002, "lng": lng,
                     "distance_m": 250, "cuisine": "vegetarian", "veg": True, "opening_hours": "24/7"}]  # fmt: skip

    with TestClient(create_app(settings, llm_factory=lambda _: Planner(), tools=Food())) as c:
        h = {"X-Trip-Owner": c.post("/api/trips/owner").json()["token"]}
        events = parse_sse(c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon, vegetarian"}, headers=h).text)
        names = [a["name"] for d in events[-1][1]["trip"]["days"] for a in d["activities"]]
        assert "Bebek Tepi Sawah" not in names and "Sari Organik" in names
        assert "Jimbaran Seafood Grill" not in names
        swapped = next(a for d in events[-1][1]["trip"]["days"] for a in d["activities"] if a.get("swapped_from"))
        assert "doesn't suit a vegetarian trip" in swapped["note"]


def test_a_cafe_the_map_cannot_find_is_swapped_for_an_open_one(settings):
    """'Hubud Coworking Space' (closed) isn't on the map: the editing block moves to a real café nearby, same time."""
    from fastapi.testclient import TestClient

    from safarnama.main import create_app
    from tests.conftest import PLAN, ScriptedLLM

    plan = {**PLAN, "days": [{"day": 1, "theme": "Edit day", "activities": [
        {"time": "09:00", "name": "Castelo de São Jorge", "place_query": "Castelo de São Jorge Lisbon", "kind": "outdoor"},
        {"time": "13:30", "name": "Hubud Coworking Space", "place_query": "Hubud Ubud", "kind": "indoor",
         "duration_min": 240, "note": "Edit videos"}]}, PLAN["days"][1]]}  # fmt: skip

    class Planner(ScriptedLLM):
        RULES = [*ScriptedLLM.RULES[:1], ("travel planner", plan)]

    class Missing(FakeTools):
        async def geocode_place(self, query, near):
            return None if "hubud" in query.lower() else await super().geocode_place(query, near)

        async def nearby(self, lat, lng, group, radius=900):
            return [{"name": "Seniman Coffee", "group": "food", "category": "cafe", "lat": lat + 0.002, "lng": lng,
                     "distance_m": 220, "cuisine": "coffee", "veg": False, "opening_hours": None}]  # fmt: skip

    with TestClient(create_app(settings, llm_factory=lambda _: Planner(), tools=Missing())) as c:
        h = {"X-Trip-Owner": c.post("/api/trips/owner").json()["token"]}
        events = parse_sse(c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon"}, headers=h).text)
        day1 = events[-1][1]["trip"]["days"][0]["activities"]
        swapped = next(a for a in day1 if a.get("swapped_from"))
        assert swapped["name"] == "Seniman Coffee" and swapped["swapped_from"] == "Hubud Coworking Space"
        assert swapped["lat"] is not None and swapped["duration_min"] == 240 and "may have closed" in swapped["note"]
        assert not any(a["name"] == "Hubud Coworking Space" for a in day1)


def test_a_past_date_and_too_many_days_are_said_not_silently_changed(settings):
    from fastapi.testclient import TestClient

    from safarnama.main import create_app
    from tests.conftest import PLAN, TRIP_REQ, ScriptedLLM

    class Reader(ScriptedLLM):
        RULES = [
            ("Extract a trip request", {**TRIP_REQ, "start_date": "2025-01-01", "days": 10}),
            ("travel planner", PLAN),
        ]

    with TestClient(create_app(settings, llm_factory=lambda _: Reader(), tools=FakeTools())) as c:
        h = {"X-Trip-Owner": c.post("/api/trips/owner").json()["token"]}
        events = parse_sse(
            c.post("/api/trips/plan", json={"prompt": "60 days in Lisbon from 1 Jan 2025"}, headers=h).text
        )
        detail = next(d for e, d in events if e == "step" and d["step"] == "understand")["detail"]
        assert "01 Jan 2025 has already passed" in detail and "first 10 of your 60" in detail


def test_a_view_only_link_shows_the_plan_but_no_votes_money_or_edits(app_client):
    c = app_client
    owner = {"X-Trip-Owner": c.post("/api/trips/owner").json()["token"]}
    trip = parse_sse(c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon"}, headers=owner).text)[-1][1]["trip"]
    first = trip["days"][0]["activities"][0]
    member = {"X-Trip-Share": c.get(f"/api/trips/{trip['id']}", headers=owner).json()["share_key"]}
    c.post(
        f"/api/trips/{trip['id']}/votes", json={"activity_id": first["id"], "voter": "Asha", "value": 1}, headers=member
    )
    key = c.post(f"/api/trips/{trip['id']}/share/view", headers=owner).json()["view_key"]
    viewer = {"X-Trip-Share": key}

    seen = c.get(f"/api/trips/{trip['id']}", headers=viewer).json()
    assert seen["role"] == "viewer" and seen["days"][0]["activities"]
    assert "budget" not in seen and "share_key" not in seen and "view_key" not in seen
    assert all("votes" not in a for d in seen["days"] for a in d["activities"])
    assert c.get(f"/api/trips/{trip['id']}/places", headers=viewer).status_code == 200  # reading is fine
    vote = c.post(
        f"/api/trips/{trip['id']}/votes", json={"activity_id": first["id"], "voter": "X", "value": 1}, headers=viewer
    )
    assert vote.status_code == 403 and "view-only" in vote.json()["detail"]
    assert c.get(f"/api/trips/{trip['id']}/budget", headers=viewer).status_code == 403
    assert c.post(f"/api/trips/{trip['id']}/expenses", json={"amount": 5, "currency": "EUR", "category": "food"},
                  headers=viewer).status_code == 403  # fmt: skip
    assert c.post(f"/api/trips/{trip['id']}/share/view", headers=owner).json()["view_key"] == key  # made once


def test_feedback_is_kept_per_browser_and_goes_with_the_trip(app_client):
    from safarnama.feedback_report import summary

    c = app_client
    owner = {"X-Trip-Owner": c.post("/api/trips/owner").json()["token"]}
    trip = parse_sse(c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon"}, headers=owner).text)[-1][1]["trip"]
    url = f"/api/trips/{trip['id']}/feedback"
    assert c.post(url, json={"rating": "down"}, headers=owner).status_code == 201
    assert c.post(url, json={"rating": "up", "comment": "  Loved   the trams "}, headers=owner).status_code == 201
    key = c.post(f"/api/trips/{trip['id']}/share/view", headers=owner).json()["view_key"]
    viewer = {"X-Trip-Owner": c.post("/api/trips/owner").json()["token"], "X-Trip-Share": key}
    assert c.post(url, json={"rating": "down", "comment": "Too rushed"}, headers=viewer).status_code == 201
    assert c.post(url, json={"rating": "meh"}, headers=owner).status_code == 422
    assert c.post(url, json={"rating": "up"}, headers={"X-Trip-Owner": viewer["X-Trip-Owner"]}).status_code == 404

    store = c.app.state.trips.db
    rows = store.list("feedback", parent=trip["id"])
    assert sorted((r["rating"], r["comment"], r["role"]) for r in rows) == [
        ("down", "Too rushed", "viewer"), ("up", "Loved the trams", "owner")]  # fmt: skip
    assert all("X-Trip" not in str(r) and owner["X-Trip-Owner"] not in str(r) for r in rows)
    assert summary(rows).startswith("2 ratings: 1 up, 1 down") and "Too rushed" in summary(rows)
    c.delete(f"/api/trips/{trip['id']}", headers=owner)
    assert store.list("feedback", parent=trip["id"]) == []


def test_link_previews_show_a_shared_trip_and_leak_nothing_without_its_key(app_client):
    c = app_client
    owner = {"X-Trip-Owner": c.post("/api/trips/owner").json()["token"]}
    trip = parse_sse(c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon"}, headers=owner).text)[-1][1]["trip"]
    key = c.get(f"/api/trips/{trip['id']}", headers=owner).json()["share_key"]
    shared = c.get(f"/api/trips/{trip['id']}/preview", params={"share": key}).text
    assert 'property="og:title" content="Lisbon long weekend · Safarnaama"' in shared
    assert "2 days in Lisbon" in shared and f"/{trip['id']}?share={key}" in shared
    bare = c.get(f"/api/trips/{trip['id']}/preview").text  # no key: the site's own tags only
    assert "Lisbon" not in bare and 'content="Safarnaama · Plan, book and keep every journey"' in bare
    evil = c.get(f"/api/trips/{trip['id']}/preview", params={"share": '"><script>x</script>'}).text
    assert "<script>x" not in evil


def test_the_packing_list_arrives_while_the_trip_is_planned(app_client):
    """Right after the forecast, the stream sends the trip's packing list (same rules as the trip's own list)."""
    c = app_client
    c.headers["X-Trip-Owner"] = c.post("/api/trips/owner").json()["token"]
    events = parse_sse(c.post("/api/trips/plan", json={"prompt": "2 days in Lisbon from May 1 2030, love food"}).text)
    order = [d["step"] if e == "step" else e for e, d in events]
    assert order.index("weather") < order.index("packing") < order.index("plan")
    items = next(d["items"] for e, d in events if e == "packing")
    texts = [i["text"] for i in items]
    assert texts[:5] == ["ID / passport and visas", "Phone charger and power adapter", "Travel insurance details",
                         "Personal medication", "Clothes for 2 days"]  # fmt: skip
    # From the forecast: 80% rain on day 1, 36°C on day 2. Not yet: air quality and outdoor stops, known later.
    assert {"Umbrella or rain jacket", "Sunscreen and hat", "Refillable water bottle"} <= set(texts)
    assert "Face mask" not in texts and "Comfortable walking shoes" not in texts
    assert next(i["why"] for i in items if i["text"] == "Umbrella or rain jacket") == "rain likely on 1 day"
    # The trip's own list (made when it opens) has every early item with the same words, and may add more.
    trip = events[-1][1]["trip"]
    full = [i["text"] for i in c.post(f"/api/trips/{trip['id']}/checklists/packing").json()["checklists"][0]["items"]]
    assert set(texts) <= set(full)


def test_a_family_trip_packs_for_the_children_while_it_is_planned(app_client):
    c = app_client
    c.headers["X-Trip-Owner"] = c.post("/api/trips/owner").json()["token"]
    body = {"prompt": "2 days in Lisbon from May 1 2030", "party": "family", "travellers": 4}
    events = parse_sse(c.post("/api/trips/plan", json=body).text)
    texts = [i["text"] for e, d in events if e == "packing" for i in d["items"]]
    assert "Snacks and entertainment for kids" in texts and "Kids' medication" in texts
