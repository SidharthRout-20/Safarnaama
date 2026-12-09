"""Sunrise and sunset for a day and place, and the light checks a photographer's day needs.

Computed (NOAA's solar equations, good to a minute or two), so every date works: forecasts only reach 16 days ahead,
and a trip planned months out still needs to know when the sun rises. Times are local to the destination.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import math
import re
from typing import Any

from safarnama import travel


def _offset_hours(tz: str | None, day: dt.date, lng: float) -> float:
    """The destination's UTC offset that day: from its time zone when known, else from its longitude."""
    if tz:
        from zoneinfo import ZoneInfo

        with contextlib.suppress(Exception):  # an unknown zone or no tz database: fall back to the longitude
            off = dt.datetime.combine(day, dt.time(12), ZoneInfo(tz)).utcoffset()
            if off is not None:
                return off.total_seconds() / 3600
    return float(round(lng / 15))  # most zones are whole hours from UTC


def sun_times(lat: float, lng: float, day: dt.date, tz: str | None = None) -> dict[str, str] | None:
    """{"sunrise": "06:14", "sunset": "18:41"} local time; None where the sun doesn't rise or set that day."""
    n = day.timetuple().tm_yday
    gamma = 2 * math.pi / 365 * (n - 1)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
                       - 0.014615 * math.cos(2 * gamma) - 0.040849 * math.sin(2 * gamma))  # fmt: skip
    decl = (0.006918 - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma) - 0.006758 * math.cos(2 * gamma)
            + 0.000907 * math.sin(2 * gamma) - 0.002697 * math.cos(3 * gamma) + 0.00148 * math.sin(3 * gamma))  # fmt: skip
    phi = math.radians(lat)
    cos_ha = math.cos(math.radians(90.833)) / (math.cos(phi) * math.cos(decl)) - math.tan(phi) * math.tan(decl)
    if not -1 <= cos_ha <= 1:
        return None
    ha = math.degrees(math.acos(cos_ha))
    offset = _offset_hours(tz, day, lng) * 60
    rise = 720 - 4 * (lng + ha) - eqtime + offset
    sets = 720 - 4 * (lng - ha) - eqtime + offset
    return {"sunrise": travel.to_hhmm(round(rise) % 1440), "sunset": travel.to_hhmm(round(sets) % 1440)}


_SUNRISE = re.compile(r"\bsun\s*-?rise\b", re.I)
_SUNSET = re.compile(r"\bsun\s*-?set\b", re.I)
_GOLDEN = re.compile(r"\bgolden[\s-]*hour\b", re.I)
_CLIMB = re.compile(r"\b(?:trek|trekking|hike|hiking|climb|summit|ascent)\b", re.I)


def light_insights(acts: list[dict[str, Any]], sun: dict[str, str] | None) -> list[dict[str, str]]:
    """Stops whose light is planned at the wrong time of day: a "sunrise" stop at 11:15, a sunset viewpoint that ends
    before the sun sets, "golden hour" at noon, a sunrise trek that starts as the sun comes up."""
    if not sun:
        return []
    rise, sets = travel.to_min(sun["sunrise"]), travel.to_min(sun["sunset"])
    out = []

    def warn(text: str) -> None:
        out.append({"type": "light", "level": "warn", "text": text})

    for a in acts:
        text = f"{a.get('name', '')} {a.get('note', '')}"
        start = travel.to_min(a.get("time", "09:00"))
        end = start + int(a.get("duration_min", 60))
        name = a.get("name", "")
        if _SUNRISE.search(text):
            if _CLIMB.search(text) and start > rise - 90:
                warn(f"{name} starts at {a.get('time')}, but sunrise is at {sun['sunrise']}: sunrise treks set off "
                     f"well before dawn (about {travel.to_hhmm(max(0, rise - 180))}–{travel.to_hhmm(max(0, rise - 120))}) to "
                     f"reach the top in time.")  # fmt: skip
            elif not _CLIMB.search(text) and not (rise - 60 <= start <= rise + 30):
                warn(f"{name} is at {a.get('time')}, but sunrise is at {sun['sunrise']}: be there by "
                     f"{travel.to_hhmm(max(0, rise - 30))}.")  # fmt: skip
        elif _SUNSET.search(text) and not (start <= sets - 15 and end >= sets - 15):
            warn(f"{name} is {a.get('time')}–{travel.to_hhmm(end)}, but sunset is at {sun['sunset']}: be there from "
                 f"about {travel.to_hhmm(sets - 60)}.")  # fmt: skip
        elif _GOLDEN.search(text) and not (rise <= start <= rise + 60 or sets - 90 <= start <= sets):
            warn(f"{name} is at {a.get('time')}, which isn't golden hour (after sunrise {sun['sunrise']}, or the hour "
                 f"before sunset {sun['sunset']}). Midday light is harsh and the crowds are at their peak.")  # fmt: skip
    return out
