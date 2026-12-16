"""TripWeaver: an agent that plans trips with real tools and re-plans when things change.

Tools (all free, no API keys):
  * geocoding: Open-Meteo geocoding (cities) and Photon / OpenStreetMap (places, biased to the destination)
  * weather:   Open-Meteo daily forecast (≈16 days ahead) with UV and feels-like temperature, plus air quality
  * routing:   OSRM (leg times, best visiting order); rush-hour advice uses typical traffic patterns
  * nearby:    Overpass / OpenStreetMap attractions and food (cuisine, vegetarian, opening hours)
The agent: understand the request → geocode destination → fetch the forecast → LLM drafts a day-by-day plan that
must respect the weather → every activity is geocoded onto the map. Re-planning rewrites only the affected days.
Group mode: votes are shared live to every open browser through Server-Sent Events.

The wider travel ecosystem (ownership, discovery, bookings, budget, documents, companion) lives in
`trip_ecosystem.py` (service) and `trip_api.py` (HTTP); pure rules are in `trip_logic.py` and `travel.py`.
Model calls go through the central Groq LLM router with declared tasks (no model IDs here).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import logging
import re
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from typing import Any, ClassVar, Literal

import httpx
from fastapi import HTTPException
from pydantic import Field, field_validator, model_validator

from appcore.ai import Lenient, ask_json
from appcore.docstore import DocStore, new_id
from appcore.llm.router import CALL_TAGS
from safarnama import alerts, stops, sun, travel, when
from safarnama import guide as trip_guide
from safarnama import logic as trip_logic
from safarnama.capacity import Capacity
from safarnama.ecosystem import TripEcosystem
from safarnama.guide import GuideMixin
from safarnama.liteapi import LiteAPI
from safarnama.logic import destination_of

logger = logging.getLogger(__name__)
UA = {"User-Agent": "TripWeaver-portfolio/1.0"}
# Wikimedia refuses generic clients (403): its policy wants a name and a way to reach the site's owner.
WIKI_UA = {"User-Agent": "Safarnaama/1.0 (https://safarnaama-jet.vercel.app; travel planner place lookup) httpx"}
RAINY = 60  # % precipitation probability that counts as a wet day
# One server, short timeout: when it is at capacity the Nominatim fallback answers in ~2 s instead of waiting
# on mirrors that are usually just as busy.
OVERPASS = ("https://overpass-api.de/api/interpreter",)


def _country_or_none(v: Any) -> Any:
    """A country the map can use: a name or a two-letter code ("NP"); a single letter (a small model once wrote "N"
    for Nepal) says nothing, so it is dropped rather than filtering out every real match."""
    return None if isinstance(v, str) and len(v.strip()) < 2 else v


class Leg(Lenient):
    destination: str = Field(max_length=120)
    country: str | None = Field(None, max_length=60)
    region: str | None = Field(None, max_length=80)  # state / province: tells Manali (Himachal) from Manali (Chennai)
    days: int = Field(1, ge=1, le=10)

    @field_validator("country", mode="before")
    @classmethod
    def _country(cls, v: Any) -> Any:
        return _country_or_none(v)

    @field_validator("days", mode="before")
    @classmethod
    def _days(cls, v: Any) -> Any:
        try:
            return max(1, min(10, int(v)))
        except (TypeError, ValueError):
            return 1


class TripRequest(Lenient):
    destination: str = Field(max_length=120)
    country: str | None = Field(None, max_length=60)

    @field_validator("country", mode="before")
    @classmethod
    def _country(cls, v: Any) -> Any:
        return _country_or_none(v)

    region: str | None = Field(None, max_length=80)
    start_date: dt.date | None = None
    days: int = Field(3, ge=1, le=10)
    interests: list[str] = Field(default_factory=list, max_length=10)
    pace: Literal["relaxed", "balanced", "packed"] = "balanced"
    travellers: str | None = Field(None, max_length=80)
    party: Literal["solo", "couple", "family", "friends", "group"] | None = None
    legs: list[Leg] = Field(default_factory=list, max_length=4)
    broad: str | None = Field(None, max_length=80)  # a whole country or big region the traveller named
    people: int | None = Field(None, ge=1, le=50)  # how many are travelling, when the request says ("4 friends")
    budget_total: float | None = Field(None, gt=0, le=100_000_000)  # the whole trip's budget, when it says
    budget_currency: str | None = None  # ISO code of that budget ("INR" for ₹)
    origin: str | None = Field(None, max_length=80)  # where the traveller sets off from ("flying from Mumbai")
    diet: str | None = Field(None, max_length=40)  # a diet the request asks for ("vegetarian"), never assumed

    @field_validator("people", "budget_total", mode="before")
    @classmethod
    def _number(cls, v: Any) -> Any:
        try:
            n = float(str(v).replace(",", "")) if v not in (None, "", "null") else None
        except ValueError:
            return None
        return None if n is None or n <= 0 else n

    @field_validator("origin", "diet", mode="before")
    @classmethod
    def _text(cls, v: Any) -> Any:
        v = str(v).strip() if v is not None else ""
        return v[:80] if v and v.lower() not in ("null", "none", "n/a", "unknown") else None

    @field_validator("budget_currency", mode="before")
    @classmethod
    def _currency(cls, v: Any) -> Any:
        return v.strip().upper() if isinstance(v, str) and re.fullmatch(r"\s*[A-Za-z]{3}\s*", v) else None

    @field_validator("party", mode="before")
    @classmethod
    def _party(cls, v: Any) -> Any:
        return v if v in ("solo", "couple", "family", "friends", "group") else None

    @field_validator("pace", mode="before")
    @classmethod
    def _pace(cls, v: Any) -> Any:
        return v if v in ("relaxed", "balanced", "packed") else "balanced"

    @field_validator("start_date", mode="before")
    @classmethod
    def _date(cls, v: Any) -> Any:
        if isinstance(v, dt.date):
            return v
        if not isinstance(v, str) or v.strip() in ("", "null"):
            return None
        try:
            return dt.date.fromisoformat(v.strip()[:10])
        except ValueError:
            return None  # "next weekend" etc.: plan without a date rather than fail

    @field_validator("days", mode="before")
    @classmethod
    def _days(cls, v: Any) -> Any:
        try:
            return max(1, min(10, int(v)))
        except (TypeError, ValueError):
            return 3

    @model_validator(mode="before")
    @classmethod
    def _shape(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        legs = [x for x in out.get("legs") or [] if isinstance(x, dict) and x.get("destination")]
        out["legs"] = legs
        if not out.get("destination") and legs:
            out["destination"] = legs[0]["destination"]
        return out

    def stops(self) -> list[Leg]:
        """Destinations with their number of days (10 days in total at most)."""
        legs = (
            self.legs
            if len(self.legs) >= 2
            else [Leg(destination=self.destination, country=self.country, region=self.region, days=self.days)]
        )
        out, left = [], 10
        for leg in legs:
            if left <= 0:
                break
            out.append(leg.model_copy(update={"days": min(leg.days, left)}))
            left -= out[-1].days
        return out


_CLOCK = re.compile(r"(\d{1,2})(?:\s*[:.h]\s*(\d{2}))?\s*([ap])?\.?\s*m?\b", re.I)


def clock(v: Any, default: str = "09:00") -> str:
    """ "9:00 AM", "9am", "09:00-10:30", "14h30" → "HH:MM" (24 h); anything else → default."""
    m = _CLOCK.search(str(v or ""))
    if not m:
        return default
    h, mins, ampm = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if ampm == "p" and h < 12:
        h += 12
    elif ampm == "a" and h == 12:
        h = 0
    return f"{h:02d}:{mins:02d}" if h < 24 and mins < 60 else default


class Activity(Lenient):
    _aliases: ClassVar[dict[str, str]] = {
        "place": "name", "title": "name", "activity": "name", "location": "place_query", "query": "place_query",
        "duration": "duration_min", "minutes": "duration_min", "notes": "note", "description": "note",
        "start": "time", "start_time": "time", "type": "kind",
    }  # fmt: skip
    time: str = Field("09:00", max_length=5)
    name: str = Field(max_length=120)
    place_query: str = Field("", max_length=160, description="searchable place name")
    kind: Literal["outdoor", "indoor", "food", "transit"] = "outdoor"
    duration_min: int = Field(90, ge=10, le=600)
    note: str = Field("", max_length=300)

    @field_validator("kind", mode="before")
    @classmethod
    def _kind(cls, v: Any) -> Any:
        return v if v in ("outdoor", "indoor", "food", "transit") else "outdoor"

    @field_validator("time", mode="before")
    @classmethod
    def _time(cls, v: Any) -> Any:
        return clock(v)

    @model_validator(mode="before")
    @classmethod
    def _named(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("name") and data.get("place_query"):
            data = {**data, "name": str(data["place_query"]).split(",")[0]}
        return data

    @field_validator("duration_min", mode="before")
    @classmethod
    def _dur(cls, v: Any) -> Any:
        try:
            return max(10, min(600, int(v)))
        except (TypeError, ValueError):
            return 90


_STOP_NAMES = ("name", "place_query", "place", "title", "activity")


class Day(Lenient):
    _aliases: ClassVar[dict[str, str]] = {
        "stops": "activities", "schedule": "activities", "items": "activities", "plan": "activities",
        "title": "theme", "day_number": "day",
    }  # fmt: skip
    day: int = 0  # 0 = not given: numbered by position
    theme: str = Field("", max_length=120)
    activities: list[Activity] = Field(default_factory=list, max_length=8)

    @field_validator("day", mode="before")
    @classmethod
    def _day(cls, v: Any) -> Any:
        m = re.search(r"\d+", str(v if v is not None else ""))
        return int(m.group()) if m else 0

    @field_validator("activities", mode="before")
    @classmethod
    def _stops(cls, v: Any) -> Any:
        # Drop entries that aren't stops at all (a stray string, one without a name) rather than the whole plan.
        if not isinstance(v, list):
            return v
        return [a for a in v if isinstance(a, dict) and any(a.get(k) for k in _STOP_NAMES)]


def _days_of(data: Any, key: str) -> Any:
    """Accept the shapes models drift into: a bare list of days, {"plan": {...}}, {"itinerary": [...]}."""
    if isinstance(data, list):
        return {key: data}
    if not isinstance(data, dict) or key in data:
        return data
    for wrapper in ("plan", "trip", "result", "data"):
        if isinstance(data.get(wrapper), dict):
            rest = {k: v for k, v in data.items() if k != wrapper}
            return _days_of({**data[wrapper], **rest}, key)
    for alias in ("days", "itinerary", "changed_days", "day_plans"):
        if isinstance(data.get(alias), list):
            return {**data, key: data[alias]}
    return data


def _numbered(days: list[Day]) -> list[Day]:
    """Days with stops, in order; days the model didn't number are numbered by position."""
    kept = [d for d in days if d.activities]
    return [d if d.day else d.model_copy(update={"day": i + 1}) for i, d in enumerate(kept)]


class Plan(Lenient):
    _aliases: ClassVar[dict[str, str]] = {
        "name": "title", "trip_title": "title", "overview": "summary", "description": "summary",
        "travel_tips": "tips",
    }  # fmt: skip
    title: str = Field("", max_length=120)
    summary: str = Field("", max_length=800)
    days: list[Day] = Field(min_length=1, max_length=10)
    tips: list[str] = Field(default_factory=list, max_length=6)

    @model_validator(mode="before")
    @classmethod
    def _unwrap(cls, data: Any) -> Any:
        return _days_of(data, "days")

    @field_validator("days", mode="after")
    @classmethod
    def _real_days(cls, v: list[Day]) -> list[Day]:
        days = _numbered(v)
        if not days:
            raise ValueError("no day has any stops")
        return days


class Replan(Lenient):
    _aliases: ClassVar[dict[str, str]] = {"summary": "explanation", "reason": "explanation"}
    changed_days: list[Day] = Field(min_length=1, max_length=10)
    explanation: str = Field("", max_length=600)

    @model_validator(mode="before")
    @classmethod
    def _unwrap(cls, data: Any) -> Any:
        return _days_of(data, "changed_days")

    @field_validator("changed_days", mode="after")
    @classmethod
    def _real_days(cls, v: list[Day]) -> list[Day]:
        days = [d for d in v if d.activities and d.day]
        if not days:
            raise ValueError("no re-planned day with a day number and stops")
        return days


UNDERSTAND_SYSTEM = """Extract a trip request as JSON: {"destination": str (city/region), "country": str|null (its full
English name, e.g. "Nepal"),
"region": str|null (the state or province it is in, e.g. "Himachal Pradesh" for Manali; null if unsure),
"start_date": "YYYY-MM-DD"|null (resolve relative dates from today), "days": int (1-10, default 3),
"interests": [str], "pace": "relaxed"|"balanced"|"packed", "travellers": str|null,
"party": "solo"|"couple"|"family"|"friends"|"group"|null,
"legs": [{"destination": str, "country": str|null, "region": str|null, "days": int}] (ONLY when several cities are requested, in order;
otherwise []),
"broad": str|null, "people": int|null (how many are travelling, only if the request says: "4 friends" = 4,
"family of 4" = 4, "for two"/"a couple" = 2, "solo" = 1), "budget_total": number|null (the whole trip's budget if the
request gives one; a per-person or per-day figure only if it says so, then multiplied out), "budget_currency": ISO
code|null ("INR" for ₹ or Rs, "USD" for $), "origin": str|null (the city the traveller sets off or flies from, only
if the request says: "flying from Mumbai" = "Mumbai"), "diet": str|null (only a diet the request asks for:
"vegetarian", "vegan", "jain", "halal", "eggetarian"...)}. Today is {today}.
"party" is "friends" when they say friends, "family" with children or family, "couple" for two partners.
If the traveller names a whole COUNTRY (e.g. "Pakistan", "Japan", "Vietnam") or a very large region (e.g. "Rajasthan",
"Kerala", "Scandinavia") instead of a city or town, choose for them: destination = the best-known city to visit there
for that many days (for 5+ days you may add legs with a second well-known city), country = that country, and
"broad" = exactly what they named. Small places people visit as a whole (Goa, Bali, Maldives as "Malé", Singapore,
Coorg) are fine as they are; then "broad" is null."""

PLAN_SYSTEM = """You are an expert local travel planner. Plan a realistic day-by-day itinerary using REAL, existing,
well-known places in the destination (exact names that a map search will find). Group nearby places on the same day,
include meals, and respect opening-hours common sense. When a day's rain probability is >= 60%, prefer indoor
activities that day. On multi-destination trips each day happens in the destination given for it.
Rules:
- Each date's weekday is given: never schedule a place on a day it is usually closed (many museums close on
  Mondays) and say opening days in the note when they matter.
- Travel between stops is calculated for you: do NOT add separate "Drive to…", "Transfer" or "Return to hotel"
  stops. For a sight far out of town, mention the realistic drive time in its note and group far sights that lie
  on the same road on the same day.
- Leave enough time between stops for real travel; never overlap times.
- Meals and breaks at the traveller's own accommodation are fine, written as "Breakfast at your stay".
- "name" is the place itself, exactly as a map knows it (no brackets, no "Stroll through…"); put the activity in
  the note. "place_query" is that name plus the town.
- Diet and access: only if the request asks for one, follow it strictly (e.g. vegetarian then means no meat at
  all). Never assume a diet nobody asked for, and don't mention diet in the title, summary or notes otherwise.
- Notes say what to do or try there. Never claim what a business offers (menu options, Wi-Fi, prices, ratings,
  "best in town"): that isn't known.
- For famous sights with long queues or limited entry, suggest arriving at opening time.
- Never repeat a place on two days.
- Day 1 is the arrival day: unless the request says when they arrive, start it with "Arrive and check in" around
  13:00-14:00 and keep the rest light (no sunrise stop on day 1). The last day ends by early afternoon with "Check out
  and leave". Never invent flight numbers or exact flight times.
- Check-in at a stay is usually from 14:00: before then, write "Drop bags at your stay" instead of a check-in.
- Light (use the SUN times given; they matter most for photography, sunrise or sunset interests): a sunrise spot is
  reached 20-30 min before sunrise; sunrise treks and hikes set off 2-3 hours before sunrise to reach the top in time;
  sunset spots run from about an hour before sunset until it sets (and face west: a west-facing coast is a sunset
  place, not a sunrise one); "golden hour" means the hour after sunrise or before sunset, never midday. Busy photo
  spots (rice terraces, waterfalls) are best early, before the crowds and the harsh midday light. Dinner goes after
  sunset, never over it. Shows held at a sunset venue usually start around sunset: say to check the show time.
- Weather and season tips only from the Weather and CLIMATE lines given; never guess a season.
- An excursion far out of town (an hour or more each way, e.g. river rafting, a distant viewpoint) needs most of a
  day: don't squeeze it into an afternoon after city sights.
- Keep it compact: at most 6 stops a day and notes under 140 characters.
- Plan and mention only what happens on the trip's dates. A request for a date the trip doesn't cover (listed under
  NOT ON THESE DATES) is never planned, promised or suggested in the title, summary, tips or notes: the traveller is
  offered an extra day for it separately.
Reply with ONE JSON object:
{"title": str, "summary": str, "tips": [str],
 "days": [{"day": 1, "theme": str, "activities": [{"time": "HH:MM", "name": str, "place_query": str
   (place name + city, for map search), "kind": "outdoor"|"indoor"|"food"|"transit", "duration_min": int, "note": str}]}]}"""

REPLAN_SYSTEM = """You revise an existing itinerary after something changed. Change ONLY the days that must change
(and only days listed in ALLOWED DAYS when given), keep good parts and every PINNED stop, keep real place names (with
place_query for map search). Reply with ONE JSON object:
{"explanation": str (what you changed and why, 1-3 sentences),
 "changed_days": [{"day": int, "theme": str, "activities": [ ...same activity shape... ]}]}"""


# ── Tools ────────────────────────────────────────────────────────────────
def _fold(s: Any) -> str:
    """Lower case without accents: "Goā" and "goa" compare equal."""
    import unicodedata

    return (
        "".join(c for c in unicodedata.normalize("NFKD", str(s or "")) if not unicodedata.combining(c)).lower().strip()
    )


def _same(a: Any, b: Any) -> bool:
    return bool(a) and bool(b) and _fold(a) == _fold(b)


# The same country under the names people (and the model) use and the names geocoders return.
_COUNTRY_ALIASES = {
    "netherlands": "netherlands", "holland": "netherlands", "united states": "usa", "united states of america": "usa",
    "us": "usa", "usa": "usa", "united kingdom": "uk", "uk": "uk", "great britain": "uk", "britain": "uk", "england": "uk",
    "scotland": "uk", "wales": "uk", "uae": "uae", "united arab emirates": "uae", "czechia": "czechia",
    "czech republic": "czechia", "turkey": "turkiye", "turkiye": "turkiye", "south korea": "south korea",
    "korea": "south korea", "republic of korea": "south korea", "vietnam": "vietnam", "viet nam": "vietnam",
    "russia": "russia", "russian federation": "russia", "bahamas": "bahamas", "philippines": "philippines",
}  # fmt: skip


def _country(c: Any) -> str:
    folded = _fold(c)
    folded = folded[4:] if folded.startswith("the ") else folded
    return _COUNTRY_ALIASES.get(folded, folded)


def same_country(a: Any, b: Any, code: str | None = None) -> bool:
    """ "Netherlands" is "The Netherlands", "UK" is "United Kingdom", "Turkey" is "Türkiye"; with the geocoder's
    two-letter `code` for `b`, "NP" is Nepal too."""
    if not (a and b):
        return False
    if _country(a) == _country(b):
        return True
    a = str(a).strip()
    return bool(code) and len(a) == 2 and a.upper() == str(code).upper()


def _pick(candidates: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """The biggest place; among places of about the same size, the one spelled exactly as asked (GeoNames has
    near-duplicates: two Mahabaleshwars of ~13,500 people, the hill station spelled without the accent)."""
    top = max((x.get("population") or 0) for x in candidates)
    close = [x for x in candidates if (x.get("population") or 0) >= 0.5 * top]
    return max(close, key=lambda x: (x.get("name") == name.strip(), x.get("population") or 0))


def region_match(region: str, x: dict[str, Any]) -> bool:
    """Is a geocoder result in this state / province ("Himachal Pradesh", or "Himachal")?"""
    want = _fold(region)
    return any(
        want and (want == _fold(a) or _fold(a).startswith(want)) for a in (x.get("admin1"), x.get("admin2")) if a
    )


def _mentions(text: str, name: str) -> bool:
    """Whether `text` names `name` as a word (accents and case aside)."""
    return bool(name.strip()) and re.search(rf"\b{re.escape(_fold(name))}\b", _fold(text)) is not None


def _city(x: dict[str, Any]) -> dict[str, Any]:
    """An Open-Meteo result as a destination; "scope": "country" when it is a whole country (GeoNames PCL*)."""
    out = {"name": x["name"], "country": x.get("country"), "lat": x["latitude"], "lng": x["longitude"],
           "timezone": x.get("timezone")}  # fmt: skip
    if str(x.get("feature_code") or "").startswith("PCL"):
        out["scope"] = "country"
    return out


def _not_country(xs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The cities among same-name matches, if any: "Singapore" is both a country (GeoNames PCLI) and its capital
    (PPLC), and a trip there means the city; a country alone ("Pakistan") stays a country."""
    return [x for x in xs if not str(x.get("feature_code") or "").startswith("PCL")] or xs


def _significant(x: dict[str, Any]) -> bool:
    """A city or town people travel to, not a hamlet that shares the name: a capital or seat, or 5,000+ people."""
    code = str(x.get("feature_code") or "")
    return code.startswith(("PPLA", "PPLC", "ADM")) or (x.get("population") or 0) >= 5000


def _near(hit: dict[str, Any], near: tuple[float, float]) -> dict[str, Any] | None:
    """Reject matches > ~100 km from the destination (same-name places elsewhere)."""
    return hit if abs(hit["lat"] - near[0]) <= 1.0 and abs(hit["lng"] - near[1]) <= 1.0 else None


GEO_KEEP = {True: dt.timedelta(days=30), False: dt.timedelta(days=3)}  # found / not on the map


def _geo_id(key: tuple[str, float, float]) -> str:
    return hashlib.sha256(f"{key[0]}|{key[1]:.2f}|{key[2]:.2f}".encode()).hexdigest()[:32]


def _area_box(south: Any, west: Any, north: Any, east: Any) -> dict[str, list[float]]:
    """{"bbox": [south, west, north, east]} when the map's answer is an area worth checking stops against (a park or
    a fort, bigger than a building and smaller than a district); {} for a point or a whole region."""
    try:
        s, w, n, e = (float(v) for v in (south, west, north, east))
    except (TypeError, ValueError):
        return {}
    if not (0.0015 <= max(n - s, e - w) <= 0.6) or n < s or e < w:
        return {}
    return {"bbox": [round(s, 5), round(w, 5), round(n, 5), round(e, 5)]}


# The spending level picked in the quick planner, in the words the planner model reads.
STAY_WORDS = {"budget": "easy on the wallet (guest houses, street food, buses)",
              "mid": "comfortable (good 3-star hotels, sit-down restaurants, cabs where useful)",
              "premium": "a treat (fine hotels and resorts, the best restaurants, private transfers)"}  # fmt: skip


class ProviderBusy(Exception):
    """A provider answered but couldn't serve the request (rate limit, error page, malformed body)."""


MAP_BUSY = (
    "The map service isn't answering right now, so the destination couldn't be looked up. Please try again in a minute."
)


def _english(tags: dict[str, Any]) -> dict[str, Any]:
    """OSM tags with the English name as the name, when the map has one ("Beijing Hanten" rather than "北京飯店"):
    a traveller reading the plan, and the name check against a stop, both need a name they can read."""
    en = (tags.get("name:en") or "").strip()
    return {**tags, "name": en} if en else tags


class Tools:
    """External calls in one place (swappable with fakes in tests)."""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._sem = asyncio.Semaphore(4)
        self._nominatim_lock = asyncio.Lock()  # OSM policy: max 1 request/second
        self._photon_down_until = 0.0
        self._overpass_down_until = 0.0
        self._cache: dict[tuple[str, float, float], dict[str, Any] | None] = {}
        self.store: DocStore | None = None  # shared lookup cache (Postgres in production), see remember_in()

    def remember_in(self, store: DocStore) -> None:
        """Keep map lookups in the shared database too. Serverless instances each start with an empty memory, and the
        free map services throttle busy shared hosts, so a place one traveller's guide found is found again for the
        next one without asking the map service."""
        self.store = store

    async def _kept(self, key: tuple[str, float, float]) -> tuple[bool, dict[str, Any] | None]:
        """(known, hit) from the shared cache: a found place for 30 days, a confirmed "not on the map" for 3."""
        if self.store is None:
            return False, None
        try:
            doc = await asyncio.to_thread(self.store.get, "geo", _geo_id(key))
        except Exception:  # noqa: BLE001 - the cache is a nicety; the map service still answers
            return False, None
        if not doc:
            return False, None
        age = dt.datetime.now(dt.UTC) - dt.datetime.fromisoformat(doc["updated_at"])
        return (age <= GEO_KEEP[doc.get("hit") is not None]), doc.get("hit")

    async def _keep(self, key: tuple[str, float, float], hit: dict[str, Any] | None) -> None:
        if self.store is None:
            return
        try:
            await asyncio.to_thread(self.store.put, "geo", {"q": key[0][:200], "hit": hit}, id=_geo_id(key))
        except Exception:  # noqa: BLE001
            logger.info("map lookup cache: write failed")

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=15, headers=UA)
        return self._client

    async def geocode_city(self, name: str, country: str | None, region: str | None = None) -> dict[str, Any] | None:
        """The destination's coordinates. Never a place in another country, and never a hamlet that merely shares the
        name: "Goa" alone matches Genoa (Italy) first in Open-Meteo, and its Indian matches are villages, because Goa
        is a state. With a `region` (state / province), a town there wins over a bigger namesake elsewhere: "Manali"
        alone is a Chennai suburb (35,000 people) before the Himachal hill town (8,000). Open-Meteo first (it gives the
        timezone), then OpenStreetMap, which knows states and regions. Raises ProviderBusy when nothing was found and
        Open-Meteo didn't answer, so the traveller is told to retry rather than that the place doesn't exist."""
        try:
            r = await self.client.get(
                "https://geocoding-api.open-meteo.com/v1/search", params={"name": name, "count": 10}
            )
            answered = r.status_code == 200
            results = (r.json().get("results") or []) if answered else []
        except (httpx.HTTPError, ValueError):
            answered, results = False, []
        if country:
            results = [x for x in results if same_country(country, x.get("country"), x.get("country_code"))]
        if region:
            local = [x for x in results if _same(name, x.get("name")) and region_match(region, x)]
            if local:
                return _city(_pick(_not_country([y for y in local if _significant(y)] or local), name))
        good = [x for x in results if _same(name, x.get("name")) and _significant(x)]
        if good:
            return _city(_pick(_not_country(good), name))
        if hit := await self._nominatim_city(name, country, region):
            return hit
        if results:
            return _city(results[0])  # last resort, still in the right country
        if not answered:
            raise ProviderBusy("the place search didn't answer")
        return None

    async def _nominatim_city(self, name: str, country: str | None, region: str | None = None) -> dict[str, Any] | None:
        query = ", ".join(x for x in (name, region, country) if x)
        async with self._nominatim_lock:
            started = time.monotonic()
            try:
                r = await self.client.get(
                    "https://nominatim.openstreetmap.org/search",
                    params={"q": query, "format": "jsonv2", "limit": 3, "addressdetails": 1, "accept-language": "en"},
                    timeout=httpx.Timeout(10, connect=5),
                )
                rows = r.json() if r.status_code == 200 else []
            except (httpx.HTTPError, ValueError):
                rows = []
            finally:
                await asyncio.sleep(max(0.0, 1.05 - (time.monotonic() - started)))
        for row in rows:
            got_country = (row.get("address") or {}).get("country")
            if country and not same_country(country, got_country, (row.get("address") or {}).get("country_code")):
                continue
            out = {"name": name.strip().title() if name.islower() else name.strip(), "country": got_country or country,
                   "lat": float(row["lat"]), "lng": float(row["lon"]), "timezone": None}  # fmt: skip
            if row.get("addresstype") == "country" or row.get("type") == "country":
                out["scope"] = "country"
            return out
        return None

    async def geocode_place(self, query: str, near: tuple[float, float]) -> dict[str, Any] | None:
        """Photon first (fast, typo-tolerant); if it misses, fails or throttles us (shared hosting IPs often are),
        OpenStreetMap Nominatim (1 request/second). Only real answers are cached, never a failed lookup: a place
        found, or "not on the map" when every service that was asked answered."""
        key = (query.lower(), round(near[0], 2), round(near[1], 2))
        if key in self._cache:
            return self._cache[key]
        known, kept = await self._kept(key)
        if known:
            self._cache[key] = kept
            return kept
        hit: dict[str, Any] | None = None
        answered, refused = False, False
        if time.monotonic() >= self._photon_down_until:
            try:
                hit = await self._photon(query, near)
                answered = True
            except (httpx.HTTPError, ProviderBusy) as e:
                logger.info("Photon unavailable (%s: %s); using Nominatim for a minute", e.__class__.__name__, e)
                self._photon_down_until = time.monotonic() + 60
                refused = True
        if hit is None:
            try:
                hit = await self._nominatim(query, near)
                answered = True
            except (httpx.HTTPError, ProviderBusy) as e:
                logger.info("Nominatim unavailable (%s)", e.__class__.__name__)
                refused = True
        if answered:
            self._cache[key] = hit
            if hit is not None or not refused:
                await self._keep(key, hit)
        return hit

    async def wikidata_place(self, name: str, near: tuple[float, float], town: str = "") -> dict[str, Any] | None:
        """A known place's coordinates from Wikidata (P625), for a stop the map services couldn't place: the item
        whose label or alias names it (stops.names_place) and whose coordinates are within ~40 km of the day's town.
        Cached like map lookups (a place for 30 days, "not on Wikidata" for 3); a request that fails is not cached."""
        from safarnama import stops

        key = ("wikidata:" + name.lower(), round(near[0], 2), round(near[1], 2))
        if key in self._cache:
            return self._cache[key]
        known, kept = await self._kept(key)
        if known:
            self._cache[key] = kept
            return kept
        api = "https://www.wikidata.org/w/api.php"
        try:
            async with self._sem:
                r = await self.client.get(api, params={"action": "wbsearchentities", "search": name[:80],
                                                       "language": "en", "limit": "7", "format": "json"},
                                          headers=WIKI_UA, timeout=httpx.Timeout(8, connect=4))  # fmt: skip
                r.raise_for_status()
                found = r.json().get("search") or []
                names = lambda h: (h.get("label"), (h.get("match") or {}).get("text"), *(h.get("aliases") or []))  # noqa: E731
                ids = [h["id"] for h in found if any(n and stops.names_place(n, name, town) for n in names(h))]
                hit = None
                if ids:
                    r = await self.client.get(api, params={"action": "wbgetentities", "ids": "|".join(ids[:5]),
                                                           "props": "claims|labels", "languages": "en", "format": "json"},
                                              headers=WIKI_UA, timeout=httpx.Timeout(8, connect=4))  # fmt: skip
                    r.raise_for_status()
                    entities = r.json().get("entities") or {}
                    for qid in ids[:5]:  # in Wikidata's search order: the best-known match first
                        e = entities.get(qid) or {}
                        for claim in (e.get("claims") or {}).get("P625", []):
                            v = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}
                            lat, lng = v.get("latitude"), v.get("longitude")
                            if lat is None or lng is None or abs(lat - near[0]) > 0.4 or abs(lng - near[1]) > 0.4:
                                continue
                            label = ((e.get("labels") or {}).get("en") or {}).get("value") or name
                            hit = {
                                "lat": float(lat),
                                "lng": float(lng),
                                "label": label,
                                "name": label,
                                "source": "wikidata",
                            }
                            break
                        if hit:
                            break
        except (httpx.HTTPError, ValueError, KeyError) as e:
            logger.info("Wikidata unavailable (%s)", e.__class__.__name__)
            return None
        self._cache[key] = hit
        await self._keep(key, hit)
        return hit

    async def _photon(self, query: str, near: tuple[float, float]) -> dict[str, Any] | None:
        async with self._sem:
            r = await self.client.get(
                "https://photon.komoot.io/api/",
                # Only places within ~30 km: a bare name ("Chotiwala") then finds the local one, where "Chotiwala,
                # Rishikesh" misses it because the map files it under the neighbouring area.
                params={
                    "q": query,
                    "lat": near[0],
                    "lon": near[1],
                    "limit": 1,
                    "lang": "en",
                    "bbox": f"{near[1] - 0.3},{near[0] - 0.3},{near[1] + 0.3},{near[0] + 0.3}",
                },
                timeout=httpx.Timeout(8, connect=4),
            )
        if r.status_code != 200:
            raise ProviderBusy(f"HTTP {r.status_code}")
        try:
            feats = r.json().get("features") or []
        except ValueError as e:
            raise ProviderBusy("not JSON") from e
        if not feats:
            return None
        lng, lat = feats[0]["geometry"]["coordinates"]
        props = feats[0].get("properties", {})
        label = ", ".join(filter(None, [props.get("name"), props.get("street"), props.get("city")]))
        ext = props.get("extent")  # [west, north, east, south] for an area (a park, a fort): its outline's box
        box = _area_box(ext[3], ext[0], ext[1], ext[2]) if isinstance(ext, list) and len(ext) == 4 else {}
        return _near({"lat": lat, "lng": lng, "label": label, "name": props.get("name"), **box}, near)

    async def _nominatim(self, query: str, near: tuple[float, float]) -> dict[str, Any] | None:
        box = f"{near[1] - 0.5},{near[0] + 0.5},{near[1] + 0.5},{near[0] - 0.5}"  # left,top,right,bottom
        async with self._nominatim_lock:
            started = time.monotonic()
            try:
                r = await self.client.get(
                    "https://nominatim.openstreetmap.org/search",
                    # English names where the map has them: a stop's name is checked against the answer's, and
                    # "明治神宮" shares no word with "Meiji Shrine" (Photon already asks for English).
                    params={
                        "q": query,
                        "format": "jsonv2",
                        "limit": 1,
                        "viewbox": box,
                        "bounded": 1,
                        "accept-language": "en",
                    },  # fmt: skip
                    timeout=httpx.Timeout(10, connect=5),
                )
                if r.status_code != 200:
                    raise ProviderBusy(f"HTTP {r.status_code}")
                try:
                    rows = r.json()
                except ValueError as e:
                    raise ProviderBusy("not JSON") from e
            finally:
                await asyncio.sleep(max(0.0, 1.05 - (time.monotonic() - started)))
        if not rows:
            return None
        row = rows[0]
        label = row.get("display_name", "").split(",")[0]
        hit = {"lat": float(row["lat"]), "lng": float(row["lon"]), "label": label, "name": row.get("name") or label}
        bb = row.get("boundingbox")  # [south, north, west, east], as strings
        if isinstance(bb, list) and len(bb) == 4:
            hit |= _area_box(bb[0], bb[2], bb[1], bb[3])
        return _near(hit, near)

    async def climate(self, lat: float, lng: float, first: str, days: int) -> str | None:
        """What the same dates were like last year (Open-Meteo's free history archive), in words: "rain on 6 of 8 days
        (94 mm in all), highs 29–31°C". For trips beyond the forecast: February in Bali is the wet season, and the
        planner and the traveller should know it rather than guess. None if the archive has nothing."""
        start = dt.date.fromisoformat(first)
        try:
            start = start.replace(year=start.year - 1)
        except ValueError:  # 29 February
            start = start.replace(year=start.year - 1, day=28)
        r = await self.client.get(
            "https://archive-api.open-meteo.com/v1/archive",
            params={
                "latitude": lat,
                "longitude": lng,
                "start_date": start.isoformat(),
                "end_date": (start + dt.timedelta(days=max(1, days) - 1)).isoformat(),
                "daily": "precipitation_sum,temperature_2m_max",
                "timezone": "auto",
            },  # fmt: skip
            timeout=httpx.Timeout(10, connect=5),
        )
        daily = (r.json().get("daily") or {}) if r.status_code == 200 else {}
        rain = [x for x in daily.get("precipitation_sum") or [] if x is not None]
        highs = [x for x in daily.get("temperature_2m_max") or [] if x is not None]
        if not rain:
            return None
        wet = sum(1 for x in rain if x >= 1)
        text = f"rain on {wet} of {len(rain)} days ({round(sum(rain))} mm in all)"
        if highs:
            text += f", highs {round(min(highs))}–{round(max(highs))}°C"
        return text + (". Plan an indoor or covered backup for each outdoor shoot." if wet >= len(rain) / 2 else "")

    async def forecast(self, lat: float, lng: float, tz: str | None) -> dict[str, dict[str, Any]]:
        r = await self.client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={"latitude": lat, "longitude": lng, "timezone": tz or "auto", "forecast_days": 16,
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                             "uv_index_max,apparent_temperature_max"},
        )  # fmt: skip
        d = r.json().get("daily") or {}
        n = len(d.get("time", []))
        col = lambda k: d.get(k) or [None] * n  # noqa: E731
        return {
            day: {"code": code, "tmax": tmax, "tmin": tmin, "rain": rain, "uv": uv, "feels_max": feels}
            for day, code, tmax, tmin, rain, uv, feels in zip(
                d.get("time", []), col("weather_code"), col("temperature_2m_max"), col("temperature_2m_min"),
                col("precipitation_probability_max"), col("uv_index_max"), col("apparent_temperature_max"), strict=False,
            )
        }  # fmt: skip

    async def air_quality(self, lat: float, lng: float) -> dict[str, float]:
        """Daily max US AQI for the next ~5 days (Open-Meteo air quality)."""
        r = await self.client.get(
            "https://air-quality-api.open-meteo.com/v1/air-quality",
            params={"latitude": lat, "longitude": lng, "hourly": "us_aqi", "timezone": "auto", "forecast_days": 5},
        )
        h = r.json().get("hourly") or {}
        out: dict[str, float] = {}
        for t, v in zip(h.get("time", []), h.get("us_aqi", []), strict=False):
            if v is not None:
                out[t[:10]] = max(out.get(t[:10], 0), float(v))
        return out

    async def route(self, stops: list[tuple[float, float]]) -> list[dict[str, float]]:
        """Driving legs between consecutive stops (OSRM): [{duration_s, distance_m}]."""
        coords = ";".join(f"{lng:.5f},{lat:.5f}" for lat, lng in stops)
        async with self._sem:
            r = await self.client.get(f"https://router.project-osrm.org/route/v1/driving/{coords}",
                                      params={"overview": "false", "steps": "false"})  # fmt: skip
        body = r.json()
        if body.get("code") != "Ok":
            return []
        return [{"duration_s": leg["duration"], "distance_m": leg["distance"]} for leg in body["routes"][0]["legs"]]

    async def best_order(self, stops: list[tuple[float, float]]) -> list[int]:
        """Fastest visiting order that starts at the first stop (OSRM trip service): stop indices in order."""
        coords = ";".join(f"{lng:.5f},{lat:.5f}" for lat, lng in stops)
        async with self._sem:
            r = await self.client.get(f"https://router.project-osrm.org/trip/v1/driving/{coords}",
                                      params={"source": "first", "roundtrip": "false", "destination": "any",
                                              "overview": "false"})  # fmt: skip
        body = r.json()
        if body.get("code") != "Ok":
            return list(range(len(stops)))
        visit = [w["waypoint_index"] for w in body["waypoints"]]  # input i is visited at position visit[i]
        return sorted(range(len(stops)), key=lambda i: visit[i])

    async def nearby(self, lat: float, lng: float, group: str, radius: int = 900) -> list[dict[str, Any]]:
        """Named attractions ("sights") or eateries ("food") around a point, from OpenStreetMap (Overpass)."""
        key = ("nearby:" + group, round(lat, 3), round(lng, 3))
        if key in self._cache:
            return self._cache[key]  # type: ignore[return-value]
        around = f"(around:{radius},{lat:.5f},{lng:.5f})"
        if group == "food":
            body = f'nwr{around}["amenity"~"^(restaurant|cafe|fast_food|food_court|ice_cream)$"]["name"];'
        else:
            body = (f'nwr{around}["tourism"~"^(attraction|museum|viewpoint|gallery|artwork|zoo|aquarium|theme_park)$"]["name"];'
                    f'nwr{around}["historic"]["name"];nwr{around}["leisure"~"^(park|garden|nature_reserve)$"]["name"];')  # fmt: skip
        query = f"[out:json][timeout:15];({body});out center tags 80;"
        try:
            raw = await self._overpass(query)
        except httpx.HTTPError:
            raw = await self._nominatim_area(lat, lng, group, radius)  # Overpass busy: OSM search as a fallback
        places: dict[str, dict[str, Any]] = {}
        for tags, plat, plng, *_ in raw:
            if not tags.get("name") or plat is None:
                continue
            grp, category = travel.describe_place(tags)
            if grp != group:
                continue
            diet = (tags.get("diet:vegetarian") or "") + (tags.get("diet:vegan") or "")
            places.setdefault(tags["name"].lower(), {
                "name": tags["name"], "group": grp, "category": category, "lat": plat, "lng": plng,
                "distance_m": round(travel.km_between((lat, lng), (plat, plng)) * 1000),
                "cuisine": (tags.get("cuisine") or "").replace(";", ", ").replace("_", " ") or None,
                "veg": diet.startswith(("yes", "only")) or "only" in diet,
                "opening_hours": tags.get("opening_hours"),
                "website": tags.get("website") or tags.get("contact:website"),
                "wheelchair": tags.get("wheelchair"),
            })  # fmt: skip
        out = sorted(places.values(), key=lambda p: p["distance_m"])[:40]
        self._cache[key] = out  # type: ignore[assignment]
        return out

    async def discover(self, lat: float, lng: float, group: str, radius: int | None = None) -> list[dict[str, Any]]:
        """Named OpenStreetMap features of one discovery group around a point (Overpass; Nominatim as fallback)."""
        radius = radius or trip_logic.DEFAULT_RADIUS.get(group, 1200)
        key = (f"discover:{group}:{radius}", round(lat, 3), round(lng, 3))
        if key in self._cache:
            return self._cache[key]  # type: ignore[return-value]
        around = f"(around:{radius},{lat:.5f},{lng:.5f})"
        body = "".join(f'nwr{around}{sel}["name"];' for sel in trip_logic.SELECTORS[group])
        try:
            raw = await self._overpass(f"[out:json][timeout:20];({body});out center tags 150;")
        except httpx.HTTPError:
            raw = await self._nominatim_area(lat, lng, group, radius)
        places: dict[str, dict[str, Any]] = {}
        for tags, plat, plng, oid in raw:
            if not tags.get("name") or plat is None:
                continue
            if group == "stay" and not trip_logic.for_travellers(tags):
                continue  # a college, hospital or staff hostel is no place for a traveller to book
            p = trip_logic.place_from(tags, plat, plng, (lat, lng), oid)
            if trip_logic.matches(p, group):
                places.setdefault(p["name"].lower(), p)
        out = sorted(places.values(), key=lambda p: p["distance_m"])[:60]
        self._cache[key] = out  # type: ignore[assignment]
        return out

    async def forecast_detail(self, lat: float, lng: float, tz: str | None) -> dict[str, Any]:
        """Daily forecast + current conditions + hourly rain probability in one Open-Meteo call."""
        r = await self.client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={"latitude": lat, "longitude": lng, "timezone": tz or "auto", "forecast_days": 16,
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                             "uv_index_max,apparent_temperature_max,wind_gusts_10m_max",
                    "current": "temperature_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m",
                    "hourly": "precipitation_probability"},
        )  # fmt: skip
        body = r.json()
        d = body.get("daily") or {}
        n = len(d.get("time", []))
        col = lambda k: d.get(k) or [None] * n  # noqa: E731
        daily = {
            day: {"code": code, "tmax": tmax, "tmin": tmin, "rain": rain, "uv": uv, "feels_max": feels, "wind_max": gust}
            for day, code, tmax, tmin, rain, uv, feels, gust in zip(
                d.get("time", []), col("weather_code"), col("temperature_2m_max"), col("temperature_2m_min"),
                col("precipitation_probability_max"), col("uv_index_max"), col("apparent_temperature_max"),
                col("wind_gusts_10m_max"), strict=False,
            )
        }  # fmt: skip
        hourly: dict[str, list[list[float]]] = defaultdict(list)
        h = body.get("hourly") or {}
        for t, prob in zip(h.get("time", []), h.get("precipitation_probability", []), strict=False):
            if prob is not None:
                hourly[t[:10]].append([int(t[11:13]), prob])
        c = body.get("current") or {}
        current = {
            "temp": c.get("temperature_2m"), "feels": c.get("apparent_temperature"),
            "precipitation": c.get("precipitation"), "code": c.get("weather_code"), "wind": c.get("wind_speed_10m"),
            "observed_at": c.get("time"),
        } if c else None  # fmt: skip
        return {"daily": daily, "hourly": dict(hourly), "current": current}

    async def fx(self, base: str, quote: str) -> dict[str, Any] | None:
        """Reference exchange rate (Frankfurter, no key; rates update a few times a day, they are not live quotes)."""
        key = ("fx", base, quote)
        if key in self._cache and self._cache[key] and self._cache[key].get("_at", 0) > time.monotonic() - 3600:  # type: ignore[union-attr]
            return self._cache[key]  # type: ignore[return-value]
        r = await self.client.get("https://api.frankfurter.dev/v1/latest", params={"base": base, "symbols": quote})
        if r.status_code != 200:
            return None
        body = r.json()
        rate = (body.get("rates") or {}).get(quote)
        if rate is None:
            return None
        out = {"rate": float(rate), "date": body.get("date"), "from": base, "to": quote,
               "source": "Frankfurter reference rates", "_at": time.monotonic()}  # fmt: skip
        self._cache[key] = out  # type: ignore[assignment]
        return out

    async def _overpass(self, query: str) -> list[tuple[dict[str, str], float | None, float | None, str | None]]:
        if time.monotonic() < self._overpass_down_until:
            raise httpx.HTTPError("Overpass recently unavailable")
        for server in OVERPASS:  # public servers are often at capacity: fall through to the next mirror
            try:
                async with self._sem:
                    r = await self.client.post(server, data={"data": query}, timeout=httpx.Timeout(7, connect=4))
                if r.status_code == 200:
                    return [
                        (_english(el.get("tags") or {}), el.get("lat") or (el.get("center") or {}).get("lat"),
                         el.get("lon") or (el.get("center") or {}).get("lon"), f"{el.get('type')}/{el.get('id')}")
                        for el in r.json().get("elements", [])
                    ]  # fmt: skip
            except (httpx.HTTPError, ValueError):
                continue
        self._overpass_down_until = time.monotonic() + 600  # skip it for 10 minutes; use the fallback meanwhile
        logger.info("Overpass unavailable; using Nominatim for nearby places for 10 minutes")
        raise httpx.HTTPError("All Overpass servers are busy")

    async def _nominatim_area(
        self, lat: float, lng: float, group: str, radius: int
    ) -> list[tuple[dict[str, str], float | None, float | None, str | None]]:
        """OpenStreetMap search inside a box around the point (1 request/second, per the usage policy)."""
        d = radius / 111_000
        box = f"{lng - d * 1.3},{lat + d},{lng + d * 1.3},{lat - d}"
        words = trip_logic.NOMINATIM_WORDS.get(group, ("museum", "attraction", "viewpoint", "park"))
        out: list[tuple[dict[str, str], float | None, float | None, str | None]] = []
        for word in words:
            async with self._nominatim_lock:
                started = time.monotonic()
                try:
                    r = await self.client.get(
                        "https://nominatim.openstreetmap.org/search",
                        params={
                            "q": word,
                            "format": "jsonv2",
                            "limit": 30,
                            "viewbox": box,
                            "bounded": 1,
                            "extratags": 1,
                            "accept-language": "en",
                        },
                        timeout=httpx.Timeout(10, connect=5),
                    )
                    rows = r.json() if r.status_code == 200 else []
                except (httpx.HTTPError, ValueError):
                    rows = []
                finally:
                    await asyncio.sleep(max(0.0, 1.05 - (time.monotonic() - started)))
            for row in rows:
                if not row.get("name"):
                    continue  # unnamed match: its address (often a street) must never pass as a place name
                tags = {k: str(v) for k, v in (row.get("extratags") or {}).items()}
                tags.setdefault(row.get("category", ""), row.get("type", "yes"))
                tags["name"] = row["name"]
                oid = f"{row.get('osm_type')}/{row.get('osm_id')}" if row.get("osm_id") else None
                out.append((tags, float(row["lat"]), float(row["lon"]), oid))
        return out


# ── Live updates for group mode ──────────────────────────────────────────
class Hub:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def publish(self, trip_id: str, event: dict[str, Any]) -> None:
        for q in list(self._subs.get(trip_id, ())):
            q.put_nowait(event)

    async def subscribe(
        self, trip_id: str, load: Callable[[], dict[str, Any] | None] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Live events for one trip. On serverless hosts a change may happen on another instance, so the
        stored trip is also re-read every few seconds and pushed when its version/updated_at moved."""
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subs[trip_id].add(q)
        seen = (load() or {}).get("updated_at") if load else None
        idle = 0.0
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), 4)
                    if ev.get("event") == "trip":
                        seen = ev["trip"].get("updated_at")
                    yield ev
                except TimeoutError:
                    idle += 4
                    current = load() if load else None
                    if current and current.get("updated_at") != seen:
                        seen = current.get("updated_at")
                        yield {"event": "trip", "trip": current}
                    elif idle >= 20:
                        idle = 0
                        yield {"event": "ping"}
        finally:
            self._subs[trip_id].discard(q)


def _now_iso() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def day_dates(start: dt.date | None, n: int) -> list[str | None]:
    return [(start + dt.timedelta(days=i)).isoformat() if start else None for i in range(n)]


class TripService(TripEcosystem, GuideMixin):
    def __init__(self, store: DocStore, get_llm: Callable[[], Any], tools: Tools | None = None) -> None:
        self.db = store
        self.get_llm = get_llm
        self.tools = tools or Tools()
        if remember := getattr(self.tools, "remember_in", None):
            remember(store)  # map lookups shared across server instances
        self.hub = Hub()
        self.live: LiteAPI | None = None  # live hotel prices, when a LiteAPI key is set (liteapi.py)
        self.capacity: Capacity | None = None  # shared AI capacity (capacity.py); off until the app switches it on
        self.metrics: Any = None  # owner metrics (owner.py): set by the standalone service only

    async def plan(
        self,
        prompt: str,
        today: dt.date,
        owner: str | None = None,
        *,
        party: str | None = None,
        travellers: int | None = None,
        budget: float | None = None,
        currency: str | None = None,
        stay_level: str | None = None,
        origin: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        def step(name: str, detail: str) -> dict[str, Any]:
            return {"event": "step", "step": name, "detail": detail}

        trip_id = new_id()  # chosen up front: every model call for this trip is logged under it (cost per trip)
        CALL_TAGS.set({"trip": trip_id})

        req = await ask_json(
            self.get_llm,
            UNDERSTAND_SYSTEM.replace("{today}", today.isoformat()),
            prompt,
            TripRequest,
            task="tripweaver.understand",
        )
        heads_up = []  # what was changed from the request, said in the first step rather than silently
        if req.start_date and req.start_date < today:
            heads_up.append(f"{req.start_date:%d %b %Y} has already passed, so this plans from today")
            req = req.model_copy(update={"start_date": today})
        if (asked := max((int(n) for n in re.findall(r"\b(\d{1,3})\s*days?\b", prompt)), default=0)) > 10:
            heads_up.append(f"Safarnaama plans up to 10 days at a time: these are the first 10 of your {asked}")
        if party:
            req = req.model_copy(update={"party": party})
        if origin and origin.strip():
            req = req.model_copy(update={"origin": origin.strip()[:80]})  # typed in the quick planner: it wins
        # "4 nights in Ubud then 3 in Uluwatu": 8 days (models often read nights as days)
        legs_now = req.legs if len(req.legs) >= 2 else []
        stays = when.night_stays(prompt)
        if len(stays) >= 2 and len(legs_now) < len(stays) and all(place for _, place in stays):
            # the request names each stay ("4 nights in Ubud then 3 in Uluwatu") but the model kept one of them
            legs_now = [Leg(destination=place, country=req.country, region=req.region, days=1) for _, place in stays]
        if by_nights := when.days_for_nights([leg.days for leg in legs_now] or [req.days], when.nights(prompt)):
            if legs_now:
                legs_now = [leg.model_copy(update={"days": n}) for leg, n in zip(legs_now, by_nights, strict=True)]
                req = req.model_copy(update={"legs": legs_now, "days": min(10, sum(by_nights))})
            else:
                req = req.model_copy(update={"days": min(10, by_nights[0])})
        # What the request itself says, unless the traveller chose it explicitly (the quick planner sends both).
        travellers = travellers or (int(req.people) if req.people else None)
        if budget is None and req.budget_total:
            budget, currency = req.budget_total, currency or req.budget_currency
        broad = (req.broad or "").strip()
        if not broad and req.country and _mentions(prompt, req.country) and not _mentions(prompt, req.destination):
            broad = req.country  # "3 days in Pakistan" read as Lahore without saying so: say so
        if broad and broad.lower() == req.destination.strip().lower():
            broad = ""  # the model kept the country itself: the map check below catches it
        legs = req.stops()
        req = req.model_copy(update={"days": sum(leg.days for leg in legs)})
        said = when.nights(prompt)
        where = " → ".join(f"{leg.destination} ({leg.days - (1 if said and i == len(legs) - 1 else 0)} night"
                           f"{'s' if leg.days - (1 if said and i == len(legs) - 1 else 0) != 1 else ''})"
                           if said else leg.destination for i, leg in enumerate(legs))  # fmt: skip
        understood = [
            f"{req.days} days" + (f" ({sum(said)} nights)" if said else "") + f" in {where}",
            *([f"from {req.start_date:%a %d %b %Y}"] if req.start_date else []),
            *([f"setting off from {req.origin}"] if req.origin else []),
            *([req.party] if req.party else []),
            *([req.diet] if req.diet else []),
            req.pace,
        ]
        ev = step(
            "understand",
            (f"{broad} is a whole {'country' if req.country and same_country(broad, req.country) else 'region'}: "
             f"planning around {req.destination} · " if broad else "")
            + "We understood: " + " · ".join(understood)
            + "".join(f". Heads-up: {h}" for h in heads_up),
        )  # fmt: skip
        if req.origin:
            ev["origin"] = req.origin
        yield ev

        destinations: list[dict[str, Any]] = []
        first_day = 1
        for leg in legs:
            try:
                place = await self.tools.geocode_city(leg.destination, leg.country, region=leg.region)
            except ProviderBusy as e:
                raise HTTPException(503, MAP_BUSY) from e
            if place is None:
                raise HTTPException(422, f"Couldn't find “{leg.destination}” on the map.")
            if place.get("scope") == "country":
                # A country's centre point is no place to plan a day around (Pakistan's is open country).
                raise HTTPException(422, f"“{leg.destination}” is a whole country. Pick a city or town in it, for "
                                         f"example “Lahore, Pakistan” instead of “Pakistan”.")  # fmt: skip
            destinations.append({**place, "id": new_id(), "start_day": first_day, "end_day": first_day + leg.days - 1})
            first_day += leg.days
        city = destinations[0]
        yield step("geocode", "; ".join(f"{d['name']}, {d.get('country') or ''} ({d['lat']:.3f}, {d['lng']:.3f})"
                                         for d in destinations))  # fmt: skip

        dates = day_dates(req.start_date, req.days)
        # Dates the request names that these days don't cover ("a party on the 31st" on a trip ending the 30th)
        outside = when.outside_dates(prompt, req.start_date, req.days)
        dest_for_day = {n: d for d in destinations for n in range(d["start_day"], d["end_day"] + 1)}
        weather_at: str | None = None  # when the forecast was fetched: the UI shows it, never "live"
        forecasts: dict[str, dict[str, dict[str, Any]]] = {}
        for d in destinations:
            try:
                forecasts[d["id"]] = await self.tools.forecast(d["lat"], d["lng"], d.get("timezone"))
                weather_at = weather_at or (_now_iso() if forecasts[d["id"]] else None)
            except Exception:  # noqa: BLE001 - plan without weather rather than fail
                logger.info("forecast unavailable")
        wx = [forecasts.get(dest_for_day[i + 1]["id"], {}).get(d) if d else None for i, d in enumerate(dates)]
        known = [
            f"Day {i + 1} ({d}, {dest_for_day[i + 1]['name']}): rain {w['rain']}%, {w['tmin']}–{w['tmax']}°C"
            for i, (d, w) in enumerate(zip(dates, wx, strict=True))
            if w
        ]
        climate = None
        if dates and dates[0] and not known:  # no forecast for these dates: what the same dates were like last year
            try:
                climate = await self.tools.climate(city["lat"], city["lng"], dates[0], req.days)
            except Exception:  # noqa: BLE001 - optional: plan without it
                logger.info("climate unavailable")
        yield step(
            "weather",
            "; ".join(known[:4]) + ("…" if len(known) > 4 else "")
            if known
            else f"No forecast yet for these dates. Last year on the same dates: {climate}"
            if climate
            else "No forecast for these dates (too far ahead or no date given)",
        )
        sun_lines = []
        for i, d in enumerate(dates):
            place = dest_for_day[i + 1]
            if d and (s := sun.sun_times(place["lat"], place["lng"], dt.date.fromisoformat(d), place.get("timezone"))):
                sun_lines.append(f"Day {i + 1} sunrise {s['sunrise']}, sunset {s['sunset']}")
        route_text = "; ".join(
            f"Days {d['start_day']}-{d['end_day']}: {d['name']}, {d.get('country')}" for d in destinations
        ) + (f" ({sum(said)} nights; the last day is for leaving)" if said else "")
        plan_prompt = (
            f"Destination: {route_text}\nDays: {req.days}\nStart: {req.start_date or 'flexible'}\n"
            f"Interests: {', '.join(req.interests) or 'general sightseeing'}\nPace: {req.pace}\nTravellers: {req.travellers or 'n/a'}\n"
            f"Weather: {'; '.join(known) or 'unknown'}\n"
            f"Dates: {'; '.join(f'Day {i + 1} = {d} ({dt.date.fromisoformat(d).strftime("%A")})' for i, d in enumerate(dates) if d) or 'flexible'}\n"
            + (f"NOT ON THESE DATES: {'; '.join(f'{o["said"]} ({o["date"]})' for o in outside)}\n" if outside else "")
            + (f"SUN: {'; '.join(sun_lines)}\n" if sun_lines else "")
            + (f"CLIMATE (the same dates last year): {climate}\n" if climate else "")
            + (f"Setting off from: {req.origin} (day 1 is the arrival day)\n" if req.origin else "")
            + (
                f"DIET: {req.diet}. Every meal, dish and food stop follows it strictly (vegetarian: no meat, fish, "
                "seafood or dishes usually made with them).\n"
                if req.diet
                else ""
            )
            + "\n"
            + (
                f"Budget: {currency or ''} {budget:,.0f} for the whole trip, about {currency or ''} "
                f"{budget / max(1, req.days) / max(1, travellers or 1):,.0f} a person a day including "
                "getting there. Match the plan to that level: favour free and good-value sights, local food and public "
                "transport when it's tight, and don't hold back when it's generous; never state prices or costs.\n"
                if budget
                else ""
            )
            + (
                f"Spending level the traveller chose: {STAY_WORDS[stay_level]}. Pick places and meals to match it.\n"
                if stay_level in STAY_WORDS
                else ""
            )  # fmt: skip
            + f"Original request: {prompt}"
        )
        plan = await self._full_plan(plan_prompt, req.days)
        if not plan.title.strip():
            plan = plan.model_copy(update={"title": f"{req.days} days in {city['name']}"[:120]})
        yield step("plan", f"{sum(len(d.activities) for d in plan.days)} activities across {len(plan.days)} days")

        near = {n: ((d["lat"], d["lng"]), d["name"]) for n, d in dest_for_day.items()}
        days = await self._locate(plan.days[: req.days], (city["lat"], city["lng"]), city["name"], near)
        for d in days:
            d["activities"] = stops.tidy(d["activities"])  # no drive stops the route already times, no 10:30 check-in
        folded = stops.fold_nested(days, city["name"])  # "Anamudi Peak" is seen inside "Eravikulam National Park"
        found = sum(1 for d in days for a in d["activities"] if a.get("lat") is not None)
        total = sum(len(d["activities"]) for d in days)
        yield step("map", f"{found}/{total} places located on the map"
                   + (f" · {len(folded)} repeated or nested stop{'s' if len(folded) != 1 else ''} folded into one visit"
                      if folded else ""))  # fmt: skip

        for i, d in enumerate(days):
            d["date"] = dates[i] if i < len(dates) else None
            d["weather"] = wx[i] if i < len(wx) else None
            d["destination"] = dest_for_day.get(d["day"], city)["id"]
        draft = {"request": req.model_dump(mode="json"), "city": city, "destinations": destinations, "days": days}
        swaps = await self._swap_missing(draft)
        meals = await self._add_meals(draft)
        yield step("meals", (f"{meals} meal stop{'s' if meals != 1 else ''} added near your route" if meals
                             else "Meals already planned (or no restaurant data nearby)")
                   + (f" · {len(swaps)} place{'s' if len(swaps) != 1 else ''} the map can't find (maybe closed) "
                      f"swapped for open ones nearby" if swaps else ""))  # fmt: skip
        await self._enrich(draft, retime=True)
        warn = sum(1 for d in days for x in d.get("insights", []) if x["level"] == "warn")
        drive = sum((d.get("route") or {}).get("drive_min", 0) for d in days)
        yield step("wellbeing", f"Routes timed ({drive} min driving in total) · {warn} heads-up"
                   f"{'s' if warn != 1 else ''} on traffic, heat, air or pace")  # fmt: skip
        if not known:
            weather_at = None  # a forecast was fetched but none of it covers these dates
        trip = self.db.put(
            "trips",
            {"id": trip_id, "request": req.model_dump(mode="json"), "prompt": prompt, "title": plan.title, "summary": plan.summary,
             "tips": plan.tips, "city": city, "destinations": destinations, "days": days, "version": 1, "history": [],
             "weather_updated_at": weather_at, "folded": folded, "outside": outside,
             **({"climate": climate} if climate else {}),
             **({"stay_level": stay_level} if stay_level else {}),
             **self.new_trip_fields(owner, req, country=city.get("country"), travellers=travellers, budget=budget, currency=currency)},
        )  # fmt: skip
        yield {"event": "done", "trip": trip}

    async def _locate(
        self,
        days: list[Day],
        near: tuple[float, float],
        city: str,
        by_day: dict[int, tuple[tuple[float, float], str]] | None = None,
    ) -> list[dict[str, Any]]:
        async def one(a: Activity, near: tuple[float, float], city: str) -> dict[str, Any]:
            hit = None
            if a.kind == "transit":  # "walk to X" legs: X has its own stop
                return {**a.model_dump(), "id": new_id(), "votes": {}, "lat": None, "lng": None, "label": None}
            if stops.placeless(a.name):  # "Breakfast at your stay", "Drive to…": part of the day, not a place
                return {**a.model_dump(), "id": new_id(), "votes": {}, "lat": None, "lng": None, "label": None,
                        "placeless": True}  # fmt: skip
            queries = [stops.core_name(a.name), *stops.place_queries(a.name, a.place_query, city)]
            for query in list(dict.fromkeys(q for q in queries if len(q) >= 4))[:5]:
                try:
                    got = await self.tools.geocode_place(query, near)
                except Exception:  # noqa: BLE001
                    logger.info("geocode failed for one stop")
                    got = None
                # only an answer that shares a place word with the stop (never a railway "near" the rapids)
                if (
                    got
                    and got.get("lat") is not None
                    and stops.related(got.get("name") or got.get("label"), a.name, a.place_query, town=city)
                ):
                    hit = got
                    break
            if hit is None:
                hit = await self._fallback_pin(a, near, city)
            found = (
                {
                    "lat": hit["lat"],
                    "lng": hit["lng"],
                    "label": hit.get("label"),
                    **({"bbox": hit["bbox"]} if hit.get("bbox") else {}),
                }  # fmt: skip
                if hit
                else {"lat": None, "lng": None, "label": None}
            )
            return {**a.model_dump(), "id": new_id(), "votes": {}, **found}  # the stop keeps its own name

        out = []
        for d in days:
            where, name = (by_day or {}).get(d.day, (near, city))
            acts = await asyncio.gather(*(one(a, where, name) for a in d.activities))
            out.append({"day": d.day, "theme": d.theme, "activities": list(acts)})
        return out

    async def _fallback_pin(self, a: Activity, near: tuple[float, float], city: str) -> dict[str, Any] | None:
        """Before a stop is left without a pin: "<name>, <town>", then the name without its prefix words ("Gurudwara
        Sis Ganj Sahib" → "Sis Ganj Sahib"), then Wikidata's coordinates. A map answer counts when it is the named
        place word for word (stops.names_place): "City Palace" in Jaipur, "Om Beach" in Gokarna, whose every word is a
        kind of place or the town, so the word-sharing check above can never accept them."""
        name = stops.bare_name(a.name)
        in_town = f"{name}, {city}" if city and city.lower() not in name.lower() else name
        for query in dict.fromkeys(q for q in (in_town, stops.without_prefix(a.name, city)) if len(q) >= 4):
            try:
                got = await self.tools.geocode_place(query, near)
            except Exception:  # noqa: BLE001
                logger.info("geocode failed for one stop")
                continue
            if (
                got
                and got.get("lat") is not None
                and (
                    stops.names_place(got.get("name") or got.get("label"), a.name, city)
                    or stops.related(got.get("name") or got.get("label"), a.name, a.place_query, town=city)
                )
            ):
                return got
        lookup = getattr(self.tools, "wikidata_place", None)  # test doubles may not have it
        if lookup is None:
            return None
        try:
            return await lookup(name, near, city)
        except Exception:  # noqa: BLE001
            logger.info("Wikidata lookup failed for one stop")
            return None

    async def _full_plan(self, plan_prompt: str, days: int) -> Plan:
        """The planner's itinerary for every day. A long reply cut off by the output budget keeps its complete days;
        the missing days are then asked for on their own (smaller replies that fit), so long trips still plan."""
        plan = await ask_json(self.get_llm, PLAN_SYSTEM, plan_prompt, Plan, limit_s=120, task="tripweaver.plan")
        got = sorted({d.day for d in plan.days if 1 <= d.day <= days})
        for _ in range(3):
            missing = [n for n in range(1, days + 1) if n not in got]
            if not missing:
                break
            done = "; ".join(f"Day {d.day}: " + ", ".join(a.name for a in d.activities) for d in plan.days)
            more = await ask_json(
                self.get_llm,
                PLAN_SYSTEM,
                f"{plan_prompt}\n\nAlready planned (do not repeat these places): {done}\n"
                f"Now plan ONLY days {', '.join(map(str, missing))}, numbered as such, in the same JSON shape.",
                Plan,
                limit_s=120,
                task="tripweaver.plan",
            )
            new = [d for d in more.days if d.day in missing] or [
                d.model_copy(update={"day": n}) for n, d in zip(missing, more.days, strict=False)
            ]  # numbered from 1 again: take them in order
            plan = plan.model_copy(update={"days": sorted([*plan.days, *new], key=lambda d: d.day)})
            got = sorted({d.day for d in plan.days if 1 <= d.day <= days})
        by_day = {d.day: d for d in plan.days if 1 <= d.day <= days}
        if not by_day:
            # Day numbers outside the trip: keep the order the model gave.
            return plan.model_copy(
                update={"days": [d.model_copy(update={"day": i + 1}) for i, d in enumerate(plan.days[:days])]}
            )
        return plan.model_copy(update={"days": [by_day[n] for n in sorted(by_day)]})

    async def replan(self, trip: dict[str, Any], event: str, only_days: list[int] | None = None) -> dict[str, Any]:
        compact = [
            {"day": d["day"], "date": d.get("date"), "weather": d.get("weather"), "theme": d["theme"],
             "activities": [{k: a[k] for k in ("time", "name", "place_query", "kind", "duration_min", "note")} for a in d["activities"]]}
            for d in trip["days"]
        ]  # fmt: skip
        pinned = [f"day {d['day']}: {a['name']}" for d in trip["days"] for a in d["activities"] if a.get("pinned")]
        allowed = sorted(set(only_days or [])) or None
        prompt = (
            f"Trip: {trip['title']} in {trip['city']['name']}\nCurrent itinerary JSON:\n{compact}\n\n"
            + (f"ALLOWED DAYS: {allowed}\n" if allowed else "")
            + (f"PINNED (keep): {'; '.join(pinned)}\n" if pinned else "")
            + f"WHAT CHANGED: {event}"
        )
        result = await ask_json(self.get_llm, REPLAN_SYSTEM, prompt, Replan, limit_s=120, task="tripweaver.replan")
        city = trip["city"]
        existing = {d["day"] for d in trip["days"]}
        changed = [d for d in result.changed_days if d.day in existing and (allowed is None or d.day in allowed)]
        if not changed:
            raise HTTPException(422, "The re-plan didn't change any of the selected days. Try describing the change.")
        near = {d["day"]: ((dest := destination_of(trip, d))["lat"], dest["lng"]) for d in trip["days"]}
        names = {d["day"]: destination_of(trip, d)["name"] for d in trip["days"]}
        located = {
            d["day"]: {**d, "activities": stops.tidy(d["activities"])}
            for d in await self._locate(
                changed, (city["lat"], city["lng"]), city["name"], {n: (near[n], names[n]) for n in near}
            )
        }
        whole = [located.get(d["day"], d) for d in trip["days"]]  # changed days lose repeats of the days kept
        stops.fold_nested(whole, city["name"], only_days=set(located))
        for d in trip["days"]:  # pinned stops survive a re-plan even if the model dropped them
            if d["day"] in located:
                kept = {a["name"].strip().lower() for a in located[d["day"]]["activities"]}
                for a in d["activities"]:
                    if a.get("pinned") and a["name"].strip().lower() not in kept:
                        located[d["day"]]["activities"] = self._insert(located[d["day"]]["activities"], a)
        old_votes = {a["name"].strip().lower(): a.get("votes") or {} for d in trip["days"] for a in d["activities"]}
        for d in located.values():
            for a in d["activities"]:
                a.setdefault("votes", {})
                a["votes"] = dict(old_votes.get(a["name"].strip().lower(), a["votes"]))  # kept stops keep their votes
        days = []
        for d in trip["days"]:
            if d["day"] in located:
                new = located[d["day"]]
                days.append(
                    {**d, "theme": new["theme"] or d["theme"], "activities": new["activities"], "changed": True}
                )
            else:
                days.append({**d, "changed": False})
        await self._swap_missing({**trip, "days": days}, only_days=set(located))
        await self._enrich({**trip, "days": days}, retime=True)
        history = [*trip.get("history", []), {"version": trip.get("version", 1), "event": event, "explanation": result.explanation,
                                              "days_changed": sorted(located), "at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")}][-10:]  # fmt: skip
        updated = self.db.patch(
            "trips", trip["id"], {"days": days, "version": trip.get("version", 1) + 1, "history": history}
        )
        self.hub.publish(trip["id"], {"event": "trip", "trip": updated})
        return {"trip": updated, "explanation": result.explanation, "days_changed": sorted(located)}

    async def extend(self, trip: dict[str, Any], n: int, ask: str | None = None) -> dict[str, Any]:
        """Add `n` days at the end of the trip (the last destination stays longer) and plan them, around `ask` when
        given (e.g. the New Year's Eve party the request named for the day after the trip). If planning them fails,
        the days stay, empty, for the traveller to fill."""
        days = trip["days"]
        if len(days) + n > 14:
            raise HTTPException(422, "A trip can have at most 14 days.")
        dests = [dict(d) for d in trip.get("destinations") or []]
        if dests:
            dests[-1]["end_day"] = dests[-1].get("end_day", len(days)) + n
        place = dests[-1] if dests else {**trip["city"], "id": None}
        try:
            forecast = await self.tools.forecast(place["lat"], place["lng"], place.get("timezone"))
        except Exception:  # noqa: BLE001 - the days work without weather
            forecast = {}
        last = days[-1].get("date")
        new = []
        for i in range(1, n + 1):
            date = (dt.date.fromisoformat(last) + dt.timedelta(days=i)).isoformat() if last else None
            new.append({"day": len(days) + i, "theme": place["name"], "date": date, "destination": place.get("id"),
                        "weather": (forecast or {}).get(date or ""), "activities": []})  # fmt: skip
        first = days[0].get("date")
        start = dt.date.fromisoformat(first) if first else None
        changes: dict[str, Any] = {
            "days": [*days, *new],
            "request": {**(trip.get("request") or {}), "days": len(days) + n},
            "title": trip_logic.recount(trip.get("title") or "", len(days) + n),
            "outside": when.outside_dates(trip.get("prompt"), start, len(days) + n),
            **({"destinations": dests} if dests else {}),
        }
        extended = self._save_trip(trip, changes)
        added = [d["day"] for d in new]
        if ask:  # the traveller's own words for it, from the request ("New Year's Eve" → the sentence about the party)
            said = [x for x in re.split(r"(?<=[.!?])\s+", trip.get("prompt") or "") if ask.lower() in x.lower()]
            ask = " ".join(said)[:300] or ask
        many = n > 1
        event = (
            f"The trip now ends {n} day{'s' if many else ''} later: day{'s' if many else ''} "
            f"{', '.join(map(str, added))} {'are' if many else 'is'} new and empty. Plan {'them' if many else 'it'} in "
            f"{place['name']}" + (f", around what the traveller asked for: {ask}" if ask else "") + "."
        )
        try:
            return await self.replan(extended, event, added)
        except Exception:  # noqa: BLE001 - the day is added either way; it can be planned again from the trip
            logger.info("planning the added days failed")
            return {
                "trip": extended,
                "explanation": "The day is added. Planning it didn't work just now: use Re-plan on that day to fill it.",
                "days_changed": [],
            }

    async def weather_check(self, trip: dict[str, Any]) -> dict[str, Any]:
        """Refresh each destination's forecast (plus current conditions and hourly rain where available)."""
        dests = trip.get("destinations") or [{**trip["city"], "id": None}]
        detail: dict[Any, dict[str, Any]] = {}
        for dest in dests:
            try:
                detail[dest["id"]] = await self.tools.forecast_detail(dest["lat"], dest["lng"], dest.get("timezone"))
            except (AttributeError, httpx.HTTPError, ValueError):
                detail[dest["id"]] = {"daily": await self.tools.forecast(dest["lat"], dest["lng"], dest.get("timezone")),
                                      "hourly": {}, "current": None}  # fmt: skip
        fetched = _now_iso()
        rain_alerts, days = [], []
        for d in trip["days"]:
            dest = destination_of(trip, d)
            info = detail.get(dest.get("id")) or next(iter(detail.values()))
            w = info["daily"].get(d.get("date") or "", d.get("weather"))
            hourly = info["hourly"].get(d.get("date") or "")
            outdoor = [a["name"] for a in d["activities"] if a["kind"] == "outdoor"]
            if w and (w.get("rain") or 0) >= RAINY and outdoor:
                rain_alerts.append({"day": d["day"], "rain": w["rain"], "outdoor": outdoor})
            extra = {"hourly_rain": hourly, "best_window": trip_logic.driest_window(hourly),
                     "rain_spells": trip_logic.rain_spells(hourly)} if hourly else {}  # fmt: skip
            days.append({**d, "weather": w, **extra})
        now = {str(k): {**v["current"], "fetched_at": fetched} for k, v in detail.items() if v.get("current")}
        enriched = {**trip, "days": days}
        await self._enrich(enriched)
        updated = self.db.patch("trips", trip["id"], {"days": days, "weather_updated_at": fetched, "weather_now": now})
        self.hub.publish(trip["id"], {"event": "trip", "trip": updated})
        return {"trip": updated, "alerts": rain_alerts, "disruptions": alerts.disruptions(updated, dt.date.today())}

    # ── routes, wellbeing, nearby places and meals ────────────────────────
    async def _enrich(self, trip: dict[str, Any], *, retime: bool = False) -> None:
        """Fill each day's route (leg times, rush-hour flags), air quality and insights in place. Best effort.

        `retime` (fresh plans and re-plans only): if the model's times leave too little room for real travel, the day
        is re-timed in order (meals keep their slot) instead of showing clashes. Times set by hand are never moved.
        """
        req = trip.get("request") or {}
        aqi_by: dict[Any, dict[str, float]] = {}
        for dest in {destination_of(trip, d).get("id"): destination_of(trip, d) for d in trip["days"]}.values():
            try:
                aqi_by[dest.get("id")] = await self.tools.air_quality(dest["lat"], dest["lng"])
            except Exception:  # noqa: BLE001 - optional data
                logger.info("air quality unavailable")

        async def one(d: dict[str, Any]) -> None:
            dest = destination_of(trip, d)
            aqi = aqi_by.get(dest.get("id"), {})
            if strays := travel.drop_strays(d["activities"], (dest.get("lat"), dest.get("lng"))):
                logger.info("unpinned %d stop(s) the map placed far from the day's destination", len(strays))
            stops = travel.located(d["activities"])
            legs = None
            if len(stops) >= 2:
                try:
                    legs = await self.tools.route([(a["lat"], a["lng"]) for a in stops])
                except Exception:  # noqa: BLE001 - fall back to straight-line estimates
                    logger.info("routing unavailable")
            d["route"] = travel.build_route(d["activities"], legs)
            if retime and any(x["type"] == "overlap" for x in trip_logic.validate_day(d)):
                d["activities"] = travel.retime(d["activities"], d["route"])
                d["route"] = travel.build_route(d["activities"], legs)
                d["retimed"] = True
            if d.get("date") in aqi:
                d["weather"] = {**(d.get("weather") or {}), "aqi": aqi[d["date"]]}
            d["insights"] = travel.insights(d, req.get("travellers"), req.get("pace", "balanced"))
            if d.get("date") and dest.get("lat") is not None:
                d["sun"] = sun.sun_times(
                    dest["lat"], dest["lng"], dt.date.fromisoformat(d["date"]), dest.get("timezone")
                )
                d["insights"] += sun.light_insights(d["activities"], d["sun"])
            for a in d["activities"]:
                a["labels"] = trip_logic.stop_labels(a, d)
            d["issues"] = trip_logic.validate_day(d)
            d["alerts"] = trip_logic.weather_alerts(d)

        await asyncio.gather(*(one(d) for d in trip["days"]))

    async def _places(self, lat: float, lng: float, group: str) -> list[dict[str, Any]]:
        try:
            return await self.tools.nearby(lat, lng, group)
        except Exception:  # noqa: BLE001
            logger.info("nearby search unavailable")
            return []

    async def _swap_missing(self, trip: dict[str, Any], only_days: set[int] | None = None) -> list[str]:
        """A café, coworking space or restaurant the plan names that the map can't find may have closed: swap it for
        a real one of the same kind nearby (OpenStreetMap), keeping its time and what it was for. A stop with no
        such place nearby stays as it is, without a pin. On a vegetarian-type trip, a food stop named for meat or fish
        ("Bebek Tepi Sawah", a duck house) is swapped the same way, for a place that suits the diet. Returns
        "old → new" for each swap."""
        req = trip.get("request") or {}
        diet = req.get("diet")
        prefer_veg = any(w in " ".join([*(req.get("interests") or []), req.get("diet") or ""]).lower()
                         for w in ("vegetarian", "vegan", "veg", "jain"))  # fmt: skip
        taken = {a["name"].lower() for d in trip["days"] for a in d["activities"]}
        swaps = []
        for d in trip["days"]:
            if only_days is not None and d["day"] not in only_days:
                continue
            for a in d["activities"]:
                food = a.get("kind") == "food" or travel.business_kind(a.get("name"))
                wrong_diet = bool(food) and not a.get("pinned") and not trip_guide.diet_ok(diet, a.get("name"))
                kind = travel.business_kind(a.get("name")) or ("restaurant" if wrong_diet else None)
                missing = a.get("lat") is None and not a.get("placeless") and not a.get("pinned")
                if not kind or not (missing or wrong_diet):
                    continue
                anchor = travel.anchor_for(d["activities"], a.get("time", "12:00"))
                dest = destination_of(trip, d)
                lat, lng = (anchor["lat"], anchor["lng"]) if anchor else (dest.get("lat"), dest.get("lng"))
                if lat is None:
                    continue
                when = dt.datetime.combine(
                    dt.date.fromisoformat(d["date"]) if d.get("date") else dt.date.today(),
                    dt.time(*map(int, travel.to_hhmm(travel.to_min(a.get("time", "12:00"))).split(":"))),
                )
                pick = travel.pick_swap(await self._food(lat, lng, diet), kind, when, prefer_veg, taken)
                if pick is None:
                    continue
                old = a["name"]
                why = (
                    f"which doesn't suit a {diet} trip" if wrong_diet else "which isn't on the map (it may have closed)"
                )
                taken.add(pick["name"].lower())
                near = f" {pick['distance_m']} m from {anchor['name']}" if anchor else ""
                a.update({
                    "name": pick["name"], "place_query": pick["name"], "lat": pick["lat"], "lng": pick["lng"],
                    "label": pick["name"], "swapped_from": old,
                    "note": f"Instead of {old}, {why}: a {pick.get('category') or kind}"
                            f"{near}. {a.get('note') or ''}".strip()[:300],
                })  # fmt: skip
                swaps.append(f"{old} → {pick['name']}")
        return swaps

    async def _food(self, lat: float, lng: float, diet: str | None) -> list[dict[str, Any]]:
        """Places to eat near a point, without the ones whose name or cuisine is meat or fish on a vegetarian trip."""
        return [p for p in await self._places(lat, lng, "food")
                if trip_guide.diet_ok(diet, p.get("name"), p.get("cuisine"))]  # fmt: skip

    async def _add_meals(self, trip: dict[str, Any]) -> int:
        """Slot lunch/dinner near where the travellers will be, when a day has none. Returns meals added."""
        req = trip.get("request") or {}
        prefer_veg = any(w in " ".join([*(req.get("interests") or []), req.get("diet") or ""]).lower()
                         for w in ("vegetarian", "vegan", "veg", "jain"))  # fmt: skip
        added = 0
        for d in trip["days"]:
            for label, hhmm in travel.meal_gaps(d["activities"]):
                anchor = travel.anchor_for(d["activities"], hhmm)
                if anchor is None:
                    continue
                when = dt.datetime.combine(
                    dt.date.fromisoformat(d["date"]) if d.get("date") else dt.date.today(),
                    dt.time(*map(int, hhmm.split(":"))),
                )
                pick = travel.pick_meal(
                    await self._food(anchor["lat"], anchor["lng"], req.get("diet")), when, prefer_veg
                )
                if pick is None:
                    continue
                note = " · ".join(filter(None, [f"{label.title()} near {anchor['name']}", pick.get("cuisine"),
                                                f"{pick['distance_m']} m away", "vegetarian-friendly" if pick.get("veg") else None]))  # fmt: skip
                d["activities"] = self._insert(d["activities"], {
                    "time": hhmm, "name": pick["name"], "place_query": pick["name"], "kind": "food",
                    "duration_min": travel.MEAL_MIN[label], "note": note, "id": new_id(), "votes": {},
                    "lat": pick["lat"], "lng": pick["lng"], "label": pick["name"], "added": "meal",
                })  # fmt: skip
                added += 1
        return added

    @staticmethod
    def _insert(acts: list[dict[str, Any]], act: dict[str, Any]) -> list[dict[str, Any]]:
        out = [*acts, act]
        out.sort(key=lambda a: travel.to_min(a.get("time", "09:00")))
        return out

    def _save(self, trip: dict[str, Any], days: list[dict[str, Any]]) -> dict[str, Any]:
        updated = self.db.patch("trips", trip["id"], {"days": days, "version": trip.get("version", 1) + 1})
        self.hub.publish(trip["id"], {"event": "trip", "trip": updated})
        return updated  # type: ignore[return-value]

    def _day(self, trip: dict[str, Any], day: int) -> dict[str, Any]:
        for d in trip["days"]:
            if d["day"] == day:
                return d
        raise HTTPException(404, "Day not found.")

    def disruptions(self, trip: dict[str, Any], today: dt.date) -> list[dict[str, Any]]:
        return alerts.disruptions(trip, today)

    async def apply_disruption_fix(self, trip: dict[str, Any], alert_id: str, today: dt.date) -> dict[str, Any]:
        """Apply the fix the traveller confirmed, if it is still what the trip suggests (the plan may have changed
        since the alert was shown)."""
        alert = next((x for x in alerts.disruptions(trip, today) if x["id"] == alert_id), None)
        fix = (alert or {}).get("fix") or {}
        if fix.get("kind") == "swap":
            d = self._day(trip, alert["day"])  # type: ignore[index]
            for a in d["activities"]:
                if a["id"] == fix["a"]:
                    a["time"] = fix["a_time"]
                elif a["id"] == fix["b"]:
                    a["time"] = fix["b_time"]
            d["activities"].sort(key=lambda x: travel.to_min(x.get("time", "09:00")))
            await self._refresh_days(trip, [d])
            return self._save_trip(trip, {"days": trip["days"]})
        if fix.get("kind") == "retime" and fix.get("time"):
            return await self.edit_activity(trip, fix["activity"], {"time": fix["time"]})
        if fix.get("kind") == "optimise":
            return (await self.optimise_day(trip, fix["day"]))["trip"]
        if alert is None:
            raise HTTPException(409, "That suggestion no longer applies. The trip changed since; here are the latest.")
        raise HTTPException(422, "This one needs your choice: open the alternatives for that stop.")

    async def optimise_day(self, trip: dict[str, Any], day: int) -> dict[str, Any]:
        """Reorder a day's sights for the least travel (meals keep their slots), then re-time and re-check it."""
        d = self._day(trip, day)
        movable = [a for a in d["activities"] if a.get("kind") != "food" and a.get("lat") is not None]
        before = (d.get("route") or {}).get("drive_min", 0) + (d.get("route") or {}).get("walk_min", 0)
        if len(movable) >= 3:
            order = await self.tools.best_order([(a["lat"], a["lng"]) for a in movable])
            d["activities"] = travel.reorder(d["activities"], order)
        await self._enrich({**trip, "days": [d]})
        d["activities"] = travel.retime(d["activities"], d["route"])
        await self._enrich({**trip, "days": [d]})
        after = d["route"].get("drive_min", 0) + d["route"].get("walk_min", 0)
        return {"trip": self._save(trip, trip["days"]), "travel_before": before, "travel_after": after}

    async def nearby(
        self, trip: dict[str, Any], activity_id: str, group: str, cuisine: str | None, veg: bool, open_now: bool
    ) -> dict[str, Any]:
        for d in trip["days"]:
            for a in d["activities"]:
                if a["id"] == activity_id:
                    if a.get("lat") is None:
                        raise HTTPException(422, "This stop isn't on the map, so there's nothing to search around.")
                    places = await self._places(a["lat"], a["lng"], group)
                    when = None
                    if open_now and d.get("date"):
                        end = travel.to_min(a.get("time", "09:00")) + int(a.get("duration_min", 60))
                        when = dt.datetime.combine(
                            dt.date.fromisoformat(d["date"]), dt.time(*divmod(min(end, 1435), 60))
                        )
                    # "Breakfast at Pastelaria Versailles" already covers the café "Pastelaria Versailles".
                    planned = " | ".join(
                        f"{x['name']} {x.get('label') or ''}".lower() for day in trip["days"] for x in day["activities"]
                    )
                    out = [{**p, "planned": p["name"].lower() in planned}
                           for p in travel.filter_places(places, cuisine=cuisine, veg=veg, open_at=when)]  # fmt: skip
                    return {"day": d["day"], "around": a["name"], "places": out[:25]}
        raise HTTPException(404, "Activity not found.")

    async def add_stop(self, trip: dict[str, Any], day: int, stop: dict[str, Any]) -> dict[str, Any]:
        d = self._day(trip, day)
        d["activities"] = self._insert(d["activities"], {"added": "nearby", **stop, "id": new_id(), "votes": {},
                                                          "label": stop["name"], "place_query": stop["name"]})  # fmt: skip
        await self._enrich({**trip, "days": [d]})
        return self._save(trip, trip["days"])

    async def add_meals(self, trip: dict[str, Any]) -> dict[str, Any]:
        added = await self._add_meals(trip)
        await self._enrich(trip)
        return {"trip": self._save(trip, trip["days"]), "added": added}

    def vote(self, trip: dict[str, Any], activity_id: str, voter: str, value: int) -> dict[str, Any]:
        days = trip["days"]
        for d in days:
            for a in d["activities"]:
                if a["id"] == activity_id:
                    votes = dict(a.get("votes") or {})
                    if value == 0:
                        votes.pop(voter, None)
                    else:
                        votes[voter] = value
                    a["votes"] = votes
                    a["labels"] = trip_logic.stop_labels(a, d)
                    updated = self.db.patch("trips", trip["id"], {"days": days})
                    self.hub.publish(trip["id"], {"event": "vote", "activity_id": activity_id, "votes": votes})
                    return updated  # type: ignore[return-value]
        raise HTTPException(404, "Activity not found.")
