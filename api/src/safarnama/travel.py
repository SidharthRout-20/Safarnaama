"""TripWeaver travel logic: routes and timing, traffic and wellbeing insights, nearby places and meal slots.

Pure functions (no I/O), so every rule is unit-tested directly. Data comes from free services fetched by
`tripweaver.Tools`: OSRM (routing), Overpass / OpenStreetMap (nearby places), Open-Meteo (weather, UV,
air quality). Traffic advice is based on typical rush hours, not live traffic (which needs a paid API).
"""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any

WALK_KMH = 4.5
WALK_MAX_KM = 1.2  # shorter legs are walked
PEAK_WINDOWS = (("08:00", "10:00"), ("17:00", "20:00"))
PEAK_FACTOR = 1.4  # typical rush-hour slowdown on city roads
LUNCH = ("12:00", "14:30")
DINNER = ("19:00", "21:30")
_TRAVELLER_NEEDS = re.compile(
    r"\b(kid|kids|child|children|toddler|baby|elderly|senior|parents|grand|wheelchair|pregnan)", re.I
)


# ── geometry & time helpers ────────────────────────────────────────────────
def km_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def to_min(hhmm: str) -> int:
    try:
        h, m = hhmm.split(":")
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return 9 * 60


def to_hhmm(minutes: int) -> str:
    minutes = max(0, min(minutes, 23 * 60 + 55))
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def in_window(hhmm: str, window: tuple[str, str]) -> bool:
    return to_min(window[0]) <= to_min(hhmm) < to_min(window[1])


def located(acts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [a for a in acts if a.get("lat") is not None and a.get("lng") is not None]


# ── routes ─────────────────────────────────────────────────────────────────
def build_route(acts: list[dict[str, Any]], drive_legs: list[dict[str, float]] | None) -> dict[str, Any]:
    """Legs between consecutive located stops: walk short hops, drive the rest; flag rush-hour departures."""
    stops = located(acts)
    legs: list[dict[str, Any]] = []
    for i, (a, b) in enumerate(zip(stops, stops[1:], strict=False)):
        straight = km_between((a["lat"], a["lng"]), (b["lat"], b["lng"]))
        osrm = (drive_legs or [])[i] if drive_legs and i < len(drive_legs) else None
        km = osrm["distance_m"] / 1000 if osrm else straight * 1.3
        walk = km <= WALK_MAX_KM
        minutes = round(km / WALK_KMH * 60) if walk else round((osrm["duration_s"] / 60) if osrm else km / 25 * 60)
        depart = to_hhmm(to_min(a.get("time", "09:00")) + int(a.get("duration_min", 60)))
        peak = not walk and minutes >= 10 and any(in_window(depart, w) for w in PEAK_WINDOWS)
        legs.append({
            "from": a["id"], "to": b["id"], "from_name": a["name"], "to_name": b["name"], "km": round(km, 1),
            "minutes": max(1, minutes), "mode": "walk" if walk else "drive", "depart": depart, "peak": peak,
            "peak_minutes": round(minutes * PEAK_FACTOR) if peak else None,
        })  # fmt: skip
    return {
        "legs": legs,
        "walk_min": sum(leg["minutes"] for leg in legs if leg["mode"] == "walk"),
        "drive_min": sum(leg["minutes"] for leg in legs if leg["mode"] == "drive"),
    }


_LIGHT = re.compile(r"sun\s*-?(?:rise|set)|golden[\s-]*hour|blue[\s-]*hour|stargaz", re.I)


def light_bound(a: dict[str, Any]) -> bool:
    """A stop that is about the light (sunrise, sunset, golden hour): its time matters more than the order."""
    return bool(_LIGHT.search(f"{a.get('name', '')} {a.get('note', '')}"))


def retime(acts: list[dict[str, Any]], route: dict[str, Any]) -> list[dict[str, Any]]:
    """Re-time a day after reordering: each stop starts when the previous one ends plus travel (meals and stops
    about the light, like a sunset viewpoint, never earlier than planned)."""
    if not acts:
        return acts
    travel = {leg["to"]: leg["peak_minutes"] or leg["minutes"] for leg in route.get("legs", [])}
    out, clock = [], to_min(acts[0].get("time", "09:00"))
    for i, a in enumerate(acts):
        if i:
            clock += travel.get(a["id"], 10)
            clock = math.ceil(clock / 5) * 5
            if a.get("kind") == "food" or light_bound(a):
                clock = max(clock, to_min(a.get("time", "12:30")))
        out.append({**a, "time": to_hhmm(clock)})
        clock += int(a.get("duration_min", 60))
    return out


STRAY_KM = 100  # a stop pinned further than this from the day's destination is another place with the same name
LONELY_KM = 50  # ...or this far from both the destination and every other stop of the day


def drop_strays(acts: list[dict[str, Any]], centre: tuple[float, float] | None) -> list[str]:
    """Unpin stops the map placed somewhere else ("Warung Bambu" in Uluwatu matched a Jakarta neighbourhood): their
    Directions would send the traveller there. The stop stays, without a pin. Returns the names unpinned."""
    if centre is None or centre[0] is None:
        return []
    pinned = located(acts)
    out = []
    for a in pinned:
        here = (a["lat"], a["lng"])
        from_centre = km_between(here, centre)
        others = [km_between(here, (b["lat"], b["lng"])) for b in pinned if b is not a and b.get("lat") is not None]
        lonely = len(others) >= 2 and min(others) > LONELY_KM
        if from_centre > STRAY_KM or (from_centre > LONELY_KM and lonely):
            a.update({"lat": None, "lng": None, "label": None, "unpinned": "far"})
            a.pop("bbox", None)
            out.append(a.get("name", ""))
    return out


def _leg_minutes(a: dict[str, Any], b: dict[str, Any]) -> int:
    """Travel time between two stops by straight-line estimate (walk short hops, drive the rest); 10 min unknown."""
    if a.get("lat") is None or b.get("lat") is None:
        return 10
    km = km_between((a["lat"], a["lng"]), (b["lat"], b["lng"])) * 1.3
    return max(1, round(km / WALK_KMH * 60) if km <= WALK_MAX_KM else round(km / 25 * 60))


def settle(acts: list[dict[str, Any]], fixed_id: str) -> list[dict[str, Any]] | None:
    """The day after one stop was given a new time by hand: that stop keeps it, and only what now collides moves.
    Stops before it that would run into it go after it (in their order); later stops start when the previous one ends
    plus travel, never earlier than they were. None when the day no longer fits before midnight."""
    fixed = next((a for a in acts if a.get("id") == fixed_id), None)
    if fixed is None:
        return acts
    start = to_min(fixed.get("time", "09:00"))
    others = sorted((a for a in acts if a is not fixed), key=lambda a: to_min(a.get("time", "09:00")))
    before, after = [], []
    for a in others:
        ends = to_min(a.get("time", "09:00")) + int(a.get("duration_min", 60)) + _leg_minutes(a, fixed)
        (before if ends <= start else after).append(a)
    # keep the stops before as they are (they fit), then cascade from the fixed stop
    out = [dict(a) for a in before] + [dict(fixed)]
    clock = start + int(fixed.get("duration_min", 60))
    prev = fixed
    for a in after:
        t = max(to_min(a.get("time", "09:00")), math.ceil((clock + _leg_minutes(prev, a)) / 5) * 5)
        if t + int(a.get("duration_min", 60)) > 24 * 60:
            return None
        out.append({**a, "time": to_hhmm(t)})
        clock, prev = t + int(a.get("duration_min", 60)), a
    return out


def reorder(acts: list[dict[str, Any]], order: list[int]) -> list[dict[str, Any]]:
    """Apply an optimised visiting order to the movable stops; meals and unlocated stops keep their slots."""
    movable = [i for i, a in enumerate(acts) if a.get("kind") != "food" and a.get("lat") is not None]
    if len(order) != len(movable) or sorted(order) != list(range(len(movable))):
        return acts
    out = list(acts)
    for slot, src in zip(movable, order, strict=True):
        out[slot] = acts[movable[src]]
    return out


# ── insights ───────────────────────────────────────────────────────────────
def insights(day: dict[str, Any], travellers: str | None, pace: str) -> list[dict[str, str]]:
    """Traffic, rest, heat, UV, air, hydration, meals, pace and accessibility advice for one day."""
    out: list[dict[str, str]] = []
    acts = day.get("activities", [])
    route = day.get("route") or {}
    w = day.get("weather") or {}

    def add(kind: str, level: str, text: str) -> None:
        out.append({"type": kind, "level": level, "text": text})

    for leg in route.get("legs", []):
        if leg.get("peak"):
            add("traffic", "warn", f"Leaving {leg['from_name']} at {leg['depart']} hits rush hour: allow "
                f"~{leg['peak_minutes']} min instead of {leg['minutes']}, or leave before 08:00 / after 10:00 "
                f"(evenings: after 20:00).")  # fmt: skip
        if leg["mode"] == "drive" and leg["minutes"] >= 120:
            add(
                "rest",
                "warn",
                f"{leg['minutes'] // 60} h+ drive to {leg['to_name']}: stop for 15 minutes every 2 hours.",
            )
    if route.get("drive_min", 0) >= 180:
        add("rest", "warn", f"About {route['drive_min'] // 60} h of driving today: keep the evening light.")

    feels = w.get("feels_max") if w.get("feels_max") is not None else w.get("tmax")
    if feels is not None and feels >= 35:
        hot = [
            a["name"]
            for a in acts
            if a.get("kind") == "outdoor" and in_window(a.get("time", "09:00"), ("11:00", "16:00"))
        ]
        add("heat", "warn", f"Feels like {round(feels)}°C. " + (
            f"Move {', '.join(hot[:3])} before 11:00 or after 16:00." if hot else "Keep outdoor time to mornings and evenings."))  # fmt: skip
    if (w.get("tmax") or 0) >= 30 or (feels or 0) >= 32:
        add("hydration", "info", "Hot day: carry water and plan a cool indoor break mid-afternoon.")
    if (w.get("uv") or 0) >= 8:
        add("uv", "warn", f"UV index {round(w['uv'])}: sunscreen, hats and shade between 11:00 and 15:00.")
    aqi = w.get("aqi")
    if aqi is not None and aqi >= 150:
        add(
            "air",
            "warn",
            f"Air quality is unhealthy (US AQI {round(aqi)}): limit strenuous outdoor time; a mask helps.",
        )
    elif aqi is not None and aqi >= 100:
        add("air", "info", f"Air quality is poor for sensitive groups (US AQI {round(aqi)}).")
    if (w.get("rain") or 0) >= 60 and any(a.get("kind") == "outdoor" for a in acts):
        add("rain", "warn", f"{w['rain']}% chance of rain: keep an indoor backup handy.")

    if acts and not any(a.get("kind") == "food" and in_window(a.get("time", ""), LUNCH) for a in acts):
        add("meal", "info", "No lunch stop planned: use “Add meal stops” to slot one in near where you'll be.")
    from safarnama.stops import is_rest  # local import: stops is a leaf module, travel is imported by it indirectly

    busy = (
        sum(int(a.get("duration_min", 60)) for a in acts if not is_rest(a.get("name", "")))
        + route.get("walk_min", 0)
        + route.get("drive_min", 0)
    )
    if busy >= (480 if pace == "relaxed" else 600):
        add("pace", "warn", f"A long day (~{busy // 60} h of activities and travel): add a rest break.")
    if travellers and _TRAVELLER_NEEDS.search(travellers):
        long_walks = [leg for leg in route.get("legs", []) if leg["mode"] == "walk" and leg["km"] >= 0.8]
        add("access", "info", "Travelling with kids, seniors or limited mobility: check step-free access and seating."
            + (f" {len(long_walks)} walk(s) of 800 m+ today; consider a cab." if long_walks else ""))  # fmt: skip
    return out


# ── opening hours (common OpenStreetMap patterns; unknown → None) ──────────
_DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]


def _day_set(spec: str) -> set[int] | None:
    days: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            if a not in _DAYS or b not in _DAYS:
                return None
            i, j = _DAYS.index(a), _DAYS.index(b)
            days |= set(range(i, j + 1)) if i <= j else set(range(i, 7)) | set(range(0, j + 1))
        elif part in _DAYS:
            days.add(_DAYS.index(part))
        else:
            return None
    return days


def is_open(opening_hours: str | None, when: dt.datetime) -> bool | None:
    """True/False for common patterns ("Mo-Fr 09:00-17:00; Sa 10:00-14:00", "24/7", "… off"); None if unknown."""
    if not opening_hours:
        return None
    oh = opening_hours.strip()
    if oh == "24/7":
        return True
    t = when.hour * 60 + when.minute
    verdict: bool | None = None
    for rule in (r.strip() for r in oh.split(";") if r.strip()):
        m = re.match(r"^(?:([A-Za-z,\- ]+?)\s+)?((?:\d{1,2}:\d{2}-\d{1,2}:\d{2}\+?,?\s*)+|off|closed)$", rule)
        if not m:
            if re.match(r"^PH\b", rule):
                continue
            return None
        days = _day_set(m[1].replace(" ", "")) if m[1] else set(range(7))
        if days is None:
            return None
        if when.weekday() not in days:
            continue
        if m[2] in ("off", "closed"):
            verdict = False
            continue
        verdict = False
        for span in re.findall(r"(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})", m[2]):
            start, end = int(span[0]) * 60 + int(span[1]), int(span[2]) * 60 + int(span[3])
            if (start <= t < end) if end > start else (t >= start or t < end):  # spans past midnight
                verdict = True
    return verdict


# ── nearby places ──────────────────────────────────────────────────────────
def describe_place(tags: dict[str, str]) -> tuple[str, str]:
    """(group, category) for an OpenStreetMap feature: group is "food" or "sights"."""
    if tags.get("amenity") in ("restaurant", "cafe", "fast_food", "food_court", "ice_cream", "bar", "pub"):
        return "food", tags["amenity"].replace("_", " ")
    for key in ("tourism", "historic", "leisure"):
        if key in tags:
            return "sights", tags[key].replace("_", " ") if tags[key] != "yes" else key
    return "sights", "place"


def filter_places(
    places: list[dict[str, Any]], *, cuisine: str | None = None, veg: bool = False, open_at: dt.datetime | None = None
) -> list[dict[str, Any]]:
    out = []
    for p in places:
        if cuisine and cuisine.lower() not in (p.get("cuisine") or "").lower():
            continue
        if veg and not p.get("veg"):
            continue
        if open_at is not None:
            state = is_open(p.get("opening_hours"), open_at)
            if state is False:
                continue
            p = {**p, "open": state}
        out.append(p)
    return out


def pick_meal(places: list[dict[str, Any]], when: dt.datetime, prefer_veg: bool) -> dict[str, Any] | None:
    """Best nearby restaurant for a meal slot: open (or unknown), closest, veg-friendly if wanted, sit-down first."""

    def score(p: dict[str, Any]) -> float:
        s = p.get("distance_m", 9999) / 100
        s += {"restaurant": 0, "food court": 2, "cafe": 3, "fast food": 4}.get(p.get("category", ""), 5)
        s += 0 if is_open(p.get("opening_hours"), when) else 3
        s -= 4 if prefer_veg and p.get("veg") else 0
        s -= 1 if p.get("cuisine") else 0
        return s

    candidates = [p for p in places if p.get("group") == "food" and is_open(p.get("opening_hours"), when) is not False]
    return min(candidates, key=score, default=None)


# A business the plan names: when the map can't find it, it may well have closed (Hubud Coworking in Ubud did).
_CAFE_LIKE = re.compile(r"\b(?:caf[eé]s?|coffee|co-?working|cowork\w*|espresso|roaster[sy]?|bakery|patisserie)\b", re.I)
_EATERY = re.compile(r"\b(?:restaurants?|warung|bistro|eatery|kitchen|diner|deli|brasserie|dhaba|trattoria|"
                     r"pizzeria|canteen|bar|pub|grill|tavern|izakaya|cantina|food\s*court)\b", re.I)  # fmt: skip


def business_kind(name: str | None) -> str | None:
    """ "cafe" for a café or coworking space (an editing block works in either), "restaurant" for an eatery the plan
    names, None for anything else (sights aren't swapped: a temple missing from the map is still there)."""
    if _CAFE_LIKE.search(name or ""):
        return "cafe"
    return "restaurant" if _EATERY.search(name or "") else None


def pick_swap(places: list[dict[str, Any]], kind: str, when: dt.datetime, prefer_veg: bool,
              taken: set[str]) -> dict[str, Any] | None:  # fmt: skip
    """A real, open place of the same kind for a stop the map couldn't find: cafés for a café or coworking stop."""
    pool = [p for p in places if p.get("name", "").lower() not in taken]
    if kind == "cafe":
        cafes = [p for p in pool if p.get("category") == "cafe"]
        pool = cafes or pool
    return pick_meal(pool, when, prefer_veg)


# A food stop already covers a meal when it's named for it ("Lunch at…") or sits near the usual time.
COVERS = {"lunch": ("11:30", "15:00"), "dinner": ("18:30", "22:00")}
MEAL_MIN = {"lunch": 60, "dinner": 60}
# The stop where the travellers leave town: no meal is planned after it.
_LEAVES = re.compile(
    r"\b(?:check[\s-]?out|depart(?:ure)?|fly\s+(?:home|back|out)|(?:to|for)\s+the\s+(?:airport|station))\b", re.I
)
# A night out isn't a meal: "Titos Nightclub" at 20:00 doesn't stand in for dinner, unless it also serves food.
# A drinks-only venue is not a meal, unless its name says it serves food ("Bar & Restaurant", "Dinner at ... Club").
# A bare "club" is left alone: lake, country and golf clubs serve meals.
_DRINKS = re.compile(r"\b(?:night\s?clubs?|pubs?|bars?|lounges?|brewer(?:y|ies)|taverns?|discos?)\b", re.I)
_SERVES_FOOD = re.compile(
    r"\b(?:restaurants?|kitchens?|caf[eé]s?|dhabas?|diners?|eatery|bistros?|grills?|shacks?"
    r"|breakfast|brunch|lunch|dinner|meals?|thalis?|buffets?)\b",
    re.I,
)


def is_meal(a: dict[str, Any]) -> bool:
    name = str(a.get("name", ""))
    return a.get("kind") == "food" and not (_DRINKS.search(name) and not _SERVES_FOOD.search(name))


def _busy(acts: list[dict[str, Any]]) -> list[tuple[int, int]]:
    return sorted(
        (to_min(a.get("time", "09:00")), to_min(a.get("time", "09:00")) + int(a.get("duration_min", 60))) for a in acts
    )


def fits(acts: list[dict[str, Any]], start: int, minutes: int) -> bool:
    """Whether a stop of this length can start then without overlapping any of the day's stops."""
    return all(start + minutes <= s or start >= e for s, e in _busy(acts))


def _reachable(acts: list[dict[str, Any]], stop: dict[str, Any], t: int, minutes: int) -> bool:
    """Whether the stop can start at t with time to get there from the stop before and on to the stop after."""
    order = sorted(acts, key=lambda a: to_min(a.get("time", "09:00")))
    before = [a for a in order if to_min(a.get("time", "09:00")) < t]
    after = [a for a in order if to_min(a.get("time", "09:00")) >= t]
    if before:
        prev = before[-1]
        if to_min(prev.get("time", "09:00")) + int(prev.get("duration_min", 60)) + _leg_minutes(prev, stop) > t:
            return False
    return not after or t + minutes + _leg_minutes(stop, after[0]) <= to_min(after[0].get("time", "09:00"))


def next_free(
    acts: list[dict[str, Any]], start: int, minutes: int, latest: int = 22 * 60, stop: dict[str, Any] | None = None
) -> int:
    """The asked-for start if it is free, else the first gap after it where the new stop fits: with `stop` (its place),
    one you can get to from the stop before and leave in time for the stop after; otherwise (or when no such gap) the
    first gap with no overlap. The asked-for start when nothing fits, so the heads-up can flag it rather than the stop
    vanishing."""
    if stop is not None:
        arrivals = [
            math.ceil((to_min(a.get("time", "09:00")) + int(a.get("duration_min", 60)) + _leg_minutes(a, stop)) / 5) * 5
            for a in acts
        ]
        for t in [start, *sorted(t for t in arrivals if t > start)]:
            if t <= latest and fits(acts, t, minutes) and _reachable(acts, stop, t, minutes):
                return t
    for t in [start, *sorted(e for _, e in _busy(acts) if e > start)]:
        if t <= latest and fits(acts, t, minutes):
            return t
    return start


def after_travel(acts: list[dict[str, Any]], route: dict[str, Any] | None, act_id: str) -> int | None:
    """A later start for a just-added stop when the route says you can't get there in time from the stop before it:
    the arrival time, if the stop still fits there and leaves time to reach the next one. None when it's fine as it
    is, or when nothing better fits (the heads-up then says so)."""
    order = sorted(acts, key=lambda a: to_min(a.get("time", "09:00")))
    i = next((k for k, a in enumerate(order) if a.get("id") == act_id), None)
    if not i:
        return None
    legs = {leg["to"]: leg.get("peak_minutes") or leg["minutes"] for leg in (route or {}).get("legs", [])}
    act, prev = order[i], order[i - 1]
    arrive = to_min(prev.get("time", "09:00")) + int(prev.get("duration_min", 60)) + legs.get(act_id, 0)
    if to_min(act.get("time", "09:00")) >= arrive:
        return None
    start, minutes = math.ceil(arrive / 5) * 5, int(act.get("duration_min", 60))
    others = [a for a in order if a.get("id") != act_id]
    nxt = order[i + 1] if i + 1 < len(order) else None
    on_to_next = start + minutes + (legs.get(nxt["id"], 0) if nxt else 0)
    if start > 22 * 60 or not fits(others, start, minutes) or (nxt and on_to_next > to_min(nxt.get("time", "09:00"))):
        return None
    return start


def free_slot(
    acts: list[dict[str, Any]], minutes: int, food: bool = False, within: tuple[str, str] | None = None
) -> int | None:
    """The first start time (minutes after midnight) where a new stop of this length fits between the day's stops,
    with 15 minutes to get there: a meal at lunch or dinner time (11:30-15:00, 18:30-22:00), anything else between
    09:00 and 20:00, or only inside `within` when given.
    None when the day has no such gap."""
    busy = _busy(acts)
    windows = [within] if within else [COVERS["lunch"], COVERS["dinner"]] if food else [("09:00", "20:00")]
    for lo, hi in windows:
        t = to_min(lo)
        while t <= to_min(hi):
            if all(t + minutes + 15 <= s or t >= e + 15 for s, e in busy):
                return t
            t += 15
    return None


def left_at(acts: list[dict[str, Any]]) -> int | None:
    """When the travellers leave town that day ("Check out and leave", "Head to the airport"), or None. An early
    "departure to the Rann" with sights after it is a day trip, not leaving."""
    starts = [to_min(a.get("time", "09:00")) for a in acts]
    sights = [t for a, t in zip(acts, starts, strict=True) if a.get("kind") not in ("food", "transit")]
    leaves = [t for a, t in zip(acts, starts, strict=True)
              if a.get("kind") != "food" and _LEAVES.search(str(a.get("name", "")))]  # fmt: skip
    return next((t for t in sorted(leaves) if not any(s > t for s in sights)), None)


def meal_gaps(acts: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Meal slots ("lunch"/"dinner", "HH:MM") the day is missing, timed after the stop in progress, never overlapping
    another stop and never after the travellers have left."""
    gone = left_at(acts)
    gaps = []
    for label, window in (("lunch", LUNCH), ("dinner", DINNER)):
        if any(
            is_meal(a) and (label in str(a.get("name", "")).lower() or in_window(a.get("time", ""), COVERS[label]))
            for a in acts
        ):
            continue
        ends = [to_min(a.get("time", "09:00")) + int(a.get("duration_min", 60)) for a in acts]
        inside = [e for e in ends if to_min(window[0]) <= e <= to_min(window[1]) - 45]
        start = math.ceil((min(inside) if inside else to_min(window[0]) + 30) / 5) * 5
        if label == "dinner" and acts and max(ends) < to_min(window[0]) - 120:
            continue  # the day ends well before dinner
        minutes = MEAL_MIN[label]
        if not fits(acts, start, minutes):  # never on top of another stop: the next free gap at that meal time
            start = free_slot(acts, minutes, within=COVERS[label])  # type: ignore[assignment]
            if start is None:
                continue  # busy right through it (a theme park, a long drive): they eat where they are
        if gone is not None and start + minutes > gone:
            continue  # they have checked out and left by then
        gaps.append((label, to_hhmm(start)))
    return gaps


def anchor_for(acts: list[dict[str, Any]], hhmm: str) -> dict[str, Any] | None:
    """The located stop the traveller is at (or just left) at a given time."""
    from safarnama.stops import placeless

    places = [a for a in located(acts) if not a.get("placeless") and not placeless(a.get("name", ""))]
    before = [a for a in places if to_min(a.get("time", "09:00")) <= to_min(hhmm)]
    return before[-1] if before else (places or [None])[0]
