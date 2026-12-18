"""Destinations resolve to the right place: never a city in another country, never a hamlet that shares the name."""

from __future__ import annotations

import asyncio

import httpx

from safarnama.service import Tools

# Open-Meteo's real answer for "Goa": Genoa first, and the Indian matches are villages (Goa is a state).
OPEN_METEO = {"results": [
    {"name": "Genoa", "country": "Italy", "feature_code": "PPLA", "population": 580097, "latitude": 44.4, "longitude": 8.9, "timezone": "Europe/Rome"},
    {"name": "Goa", "country": "Philippines", "feature_code": "PPLA3", "population": 20936, "latitude": 13.7, "longitude": 123.5},
    {"name": "Goa", "country": "India", "feature_code": "PPL", "population": None, "latitude": 26.1, "longitude": 73.0},
]}  # fmt: skip
NOMINATIM = [
    {"lat": "15.3004", "lon": "74.0855", "display_name": "Goa, India", "address": {"state": "Goa", "country": "India"}}
]


def _tools(open_meteo, nominatim):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=open_meteo if "open-meteo" in req.url.host else nominatim)

    t = Tools()
    t._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return t


def test_goa_is_goa_india_not_genoa():
    hit = asyncio.run(_tools(OPEN_METEO, NOMINATIM).geocode_city("Goa", "India"))
    assert hit["country"] == "India" and hit["name"] == "Goa" and 14 < hit["lat"] < 16 and 73 < hit["lng"] < 75


def test_a_real_city_comes_straight_from_open_meteo_with_its_timezone():
    lisbon = {"results": [{"name": "Lisbon", "country": "Portugal", "feature_code": "PPLC", "population": 517802,
                           "latitude": 38.7, "longitude": -9.1, "timezone": "Europe/Lisbon"}]}  # fmt: skip
    hit = asyncio.run(_tools(lisbon, []).geocode_city("Lisbon", "Portugal"))
    assert hit == {"name": "Lisbon", "country": "Portugal", "lat": 38.7, "lng": -9.1, "timezone": "Europe/Lisbon"}


def test_never_a_place_in_another_country():
    hit = asyncio.run(_tools(OPEN_METEO, []).geocode_city("Goa", "India"))
    assert hit is None or hit["country"] == "India"


# Open-Meteo's real answer for "Manali": a Chennai suburb first (more people), the Himachal hill town second.
MANALI = {"results": [
    {"name": "Manali", "country": "India", "admin1": "Tamil Nadu", "feature_code": "PPL", "population": 35248, "latitude": 13.17, "longitude": 80.27},
    {"name": "Manali", "country": "India", "admin1": "Himachal Pradesh", "feature_code": "PPL", "population": 8096, "latitude": 32.26, "longitude": 77.17},
]}  # fmt: skip


def test_the_state_tells_namesakes_apart():
    hit = asyncio.run(_tools(MANALI, []).geocode_city("Manali", "India", region="Himachal Pradesh"))
    assert hit["lat"] == 32.26
    assert asyncio.run(_tools(MANALI, []).geocode_city("Manali", "India", region="Himachal"))["lat"] == 32.26
    assert asyncio.run(_tools(MANALI, []).geocode_city("Manali", "India"))["lat"] == 13.17  # no hint: the bigger town


def test_country_names_as_geocoders_spell_them():
    amsterdam = {"results": [
        {"name": "Amsterdam", "country": "The Netherlands", "feature_code": "PPLC", "population": 741636, "latitude": 52.37, "longitude": 4.89},
        {"name": "Amsterdam", "country": "United States", "feature_code": "PPL", "population": 18008, "latitude": 42.9, "longitude": -74.2},
    ]}  # fmt: skip
    hit = asyncio.run(_tools(amsterdam, []).geocode_city("Amsterdam", "Netherlands"))
    assert hit["lat"] == 52.37
    assert asyncio.run(_tools(amsterdam, []).geocode_city("Amsterdam", "USA"))["lat"] == 42.9


def test_near_duplicates_prefer_the_exact_spelling():
    twins = {"results": [
        {"name": "Mahābaleshwar", "country": "India", "admin1": "Maharashtra", "feature_code": "PPL", "population": 13598, "latitude": 17.56, "longitude": 73.4},
        {"name": "Mahabaleshwar", "country": "India", "admin1": "Maharashtra", "feature_code": "PPL", "population": 13393, "latitude": 17.92, "longitude": 73.66},
    ]}  # fmt: skip
    assert asyncio.run(_tools(twins, []).geocode_city("Mahabaleshwar", "India", region="Maharashtra"))["lat"] == 17.92
    assert asyncio.run(_tools(twins, []).geocode_city("Mahabaleshwar", "India"))["lat"] == 17.92


def test_place_lookups_ask_for_english_names():
    """A stop is matched against the map's name for it: '明治神宮' shares no word with 'Meiji Shrine', so the map
    services are asked for English names (Photon with lang=en, Nominatim with accept-language=en)."""
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if "photon" in req.url.host:
            return httpx.Response(503)  # busy: the lookup falls back to Nominatim
        return httpx.Response(200, json=[{"lat": "35.676", "lon": "139.699", "display_name": "Meiji Jingu, Shibuya"}])

    t = Tools()
    t._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    hit = asyncio.run(t.geocode_place("Meiji Shrine", (35.68, 139.76)))
    assert hit and hit["label"] == "Meiji Jingu"
    photon, nominatim = seen[0], seen[-1]
    assert photon.url.params["lang"] == "en"
    assert nominatim.url.params["accept-language"] == "en"


def test_places_nearby_use_the_english_name_when_the_map_has_one():
    from safarnama.service import _english

    assert (
        _english({"name": "北京飯店", "name:en": "Beijing Hanten", "amenity": "restaurant"})["name"] == "Beijing Hanten"
    )
    assert _english({"name": "SUSHIYOKO"})["name"] == "SUSHIYOKO"  # no English name: kept as it is


# Open-Meteo's real answer for "Singapore": the city (PPLC) and the country (PCLI, more people) share the name.
SINGAPORE = {"results": [
    {"name": "Singapore", "country": "Singapore", "feature_code": "PPLC", "population": 5638700, "latitude": 1.29, "longitude": 103.85, "timezone": "Asia/Singapore"},
    {"name": "Singapore", "country": "Singapore", "feature_code": "PCLI", "population": 6111175, "latitude": 1.37, "longitude": 103.8, "timezone": "Asia/Singapore"},
]}  # fmt: skip


def test_a_city_state_is_the_city_not_the_country():
    hit = asyncio.run(_tools(SINGAPORE, []).geocode_city("Singapore", "Singapore"))
    assert hit["lat"] == 1.29 and "scope" not in hit
    pakistan = {"results": [{"name": "Pakistan", "country": "Pakistan", "feature_code": "PCLI", "population": 2.4e8,
                             "latitude": 30.0, "longitude": 70.0}]}  # fmt: skip
    assert asyncio.run(_tools(pakistan, []).geocode_city("Pakistan", None))["scope"] == "country"  # still a country


def test_a_place_search_that_did_not_answer_is_busy_not_missing():
    import pytest

    from safarnama.service import ProviderBusy

    def down(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503 if "open-meteo" in req.url.host else 200, json=[] if "nominatim" in req.url.host else {}
        )

    t = Tools()
    t._client = httpx.AsyncClient(transport=httpx.MockTransport(down))
    with pytest.raises(ProviderBusy):
        asyncio.run(t.geocode_city("Kathmandu", "Nepal"))
    assert asyncio.run(_tools({"results": []}, []).geocode_city("Atlantis", None)) is None  # both answered: not found


def test_a_one_letter_country_is_dropped_and_a_two_letter_code_matches():
    """gpt-oss-20b once wrote "country": "N" for Nepal, which filtered out every real Kathmandu."""
    from safarnama.service import TripRequest, same_country

    req = TripRequest.model_validate({"destination": "Kathmandu", "country": "N", "days": 4,
                                      "legs": [{"destination": "Kathmandu", "country": "N", "days": 3},
                                               {"destination": "Nagarkot", "country": "NP", "days": 1}]})  # fmt: skip
    assert req.country is None and [leg.country for leg in req.stops()] == [None, "NP"]
    assert same_country("NP", "Nepal", "NP") and not same_country("IN", "Nepal", "NP")
    ktm = {"results": [{"name": "Kathmandu", "country": "Nepal", "country_code": "NP", "feature_code": "PPLC",
                        "population": 1442271, "latitude": 27.70, "longitude": 85.32, "timezone": "Asia/Kathmandu"}]}  # fmt: skip
    assert asyncio.run(_tools(ktm, []).geocode_city("Kathmandu", "NP"))["lat"] == 27.70
    assert asyncio.run(_tools(ktm, []).geocode_city("Kathmandu", None))["lat"] == 27.70


# ── Stops the map knows by a name made only of place words ("City Palace" in Jaipur) ─────────────────────────────
# The golden misses: each is on the map under exactly its name, but every word is a kind of place or the town's
# name, so the word-sharing check (stops.related) never accepted the answer and the stop stayed without a pin.
GOLDEN_MISSES = [  # (stop, town, the map's name for it, near)
    ("City Palace, Jaipur", "Jaipur", "City Palace", (26.92, 75.82)),
    ("Fort Kochi", "Kochi", "Fort Kochi", (9.93, 76.26)),
    ("Varkala Beach", "Varkala", "Varkala Beach", (8.73, 76.71)),
    ("Om Beach", "Gokarna", "Om Beach", (14.55, 74.32)),
    ("Sunset Point", "Mount Abu", "Sunset Point", (24.59, 72.71)),
    ("Gurudwara Sis Ganj Sahib", "Delhi", "Gurdwara Sis Ganj Sahib", (28.65, 77.23)),
]


def test_a_map_answer_must_be_the_named_place_word_for_word():
    from safarnama import stops

    for stop, town, found, _ in GOLDEN_MISSES:
        assert stops.names_place(found, stop, town), stop
        assert not stops.related(found, stop, town=town) or stop.startswith("Gurudwara")  # why they were missed
    for stop, town, found in [("Varkala Beach", "Varkala", "Papanasam Beach"), ("Om Beach", "Gokarna", "Kudle Beach"),
                              ("City Palace, Jaipur", "Jaipur", "Jaipur Palace Hotel"),
                              ("Sunset Point", "Mount Abu", "Nakki Lake")]:  # fmt: skip
        assert not stops.names_place(found, stop, town), (stop, found)  # another place, however close
    assert stops.without_prefix("Gurudwara Sis Ganj Sahib") == "Sis Ganj Sahib"
    assert stops.without_prefix("Gokarna Shri Mahabaleshwar Temple", "Gokarna") == "Mahabaleshwar Temple"
    assert stops.without_prefix("Varkala Beach", "Varkala") == "Varkala Beach"  # one word left would name no place


class _MapByName:
    """A map that knows places only by their own names (as Photon does), and no Wikidata. `places` maps what a search
    must start with to the place: (lat, lng), named as searched, or (its name on the map, (lat, lng))."""

    def __init__(self, places, wikidata=None):
        self.places, self.wikidata, self.asked = places, wikidata or {}, []

    async def geocode_place(self, query, near):
        self.asked.append(query)
        for searched, place in self.places.items():
            name, (lat, lng) = place if isinstance(place[1], tuple) else (searched, place)
            if query.lower().startswith(searched.lower()):
                return {"lat": lat, "lng": lng, "label": name, "name": name}
        return None

    async def wikidata_place(self, name, near, town=""):
        return self.wikidata.get(name)


def _locate(tools, stop, town, near):
    import tempfile
    from pathlib import Path

    from appcore.docstore import DocStore
    from safarnama.service import Day, TripService

    svc = TripService(DocStore(Path(tempfile.mkdtemp()) / "t.sqlite3"), lambda: None, tools)
    day = Day(day=1, theme="t", activities=[{"name": stop, "place_query": f"{stop} {town}", "kind": "outdoor"}])
    return asyncio.run(svc._locate([day], near, town))[0]["activities"][0]


def test_golden_misses_get_a_pin_from_the_fallback():
    for stop, town, found, near in GOLDEN_MISSES:
        place = (near[0] + 0.01, near[1] + 0.01)
        a = _locate(_MapByName({stop.split(",")[0]: (found, place)}), stop, town, near)
        assert (a["lat"], a["lng"]) == place, stop
        assert a["name"] == stop  # the stop keeps its own name


def test_the_fallback_tries_the_name_in_town_then_without_its_prefix_then_wikidata():
    near = (28.65, 77.23)
    tools = _MapByName({"Sis Ganj Sahib": (28.656, 77.232)})  # filed only under the short name
    a = _locate(tools, "Gurudwara Sis Ganj Sahib", "Delhi", near)
    assert a["lat"] == 28.656 and "Sis Ganj Sahib" in tools.asked
    assert tools.asked.index("Gurudwara Sis Ganj Sahib, Delhi") < tools.asked.index("Sis Ganj Sahib")
    wiki = {"Sunset Point": {"lat": 24.5852, "lng": 72.6953, "label": "Sunset Point", "name": "Sunset Point"}}
    a = _locate(_MapByName({}, wikidata=wiki), "Sunset Point", "Mount Abu", (24.59, 72.71))
    assert (a["lat"], a["lng"]) == (24.5852, 72.6953)
    a = _locate(_MapByName({"Nakki Lake": (24.6, 72.7)}), "Sunset Point", "Mount Abu", (24.59, 72.71))
    assert a["lat"] is None  # a different place nearby is never taken for it


def test_wikidata_coordinates_for_a_named_place_near_the_town():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.headers.get("user-agent", ""))
        if req.url.params.get("action") == "wbsearchentities":
            return httpx.Response(200, json={"search": [
                {"id": "Q1", "label": "City Palace", "description": "palace in Udaipur"},
                {"id": "Q2", "label": "City Palace", "description": "palace in Jaipur"},
                {"id": "Q3", "label": "Jaipur Palace Hotel"},
            ]})  # fmt: skip
        coords = {"Q1": (24.576, 73.683), "Q2": (26.9255, 75.8236)}
        return httpx.Response(200, json={"entities": {
            q: {"labels": {"en": {"value": "City Palace"}},
                "claims": {"P625": [{"mainsnak": {"datavalue": {"value": {"latitude": lat, "longitude": lng}}}}]}}
            for q, (lat, lng) in coords.items()
        }})  # fmt: skip

    t = Tools()
    t._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    hit = asyncio.run(t.wikidata_place("City Palace, Jaipur", (26.92, 75.82), "Jaipur"))
    assert (hit["lat"], hit["lng"]) == (26.9255, 75.8236)  # the one near Jaipur, not Udaipur's
    assert all("safarnaama" in ua.lower() and "http" in ua for ua in seen)  # Wikimedia refuses generic clients
