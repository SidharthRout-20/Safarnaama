"""Plan-quality scoring (safarnama.evals.score): deterministic on recorded runs, no model and no network."""

from __future__ import annotations

import pytest

from safarnama.evals import score


def _act(name, lat=10.0, lng=77.0, **kw):
    return {"name": name, "kind": kw.pop("kind", "outdoor"), "time": kw.pop("time", "09:00"),
            "duration_min": kw.pop("duration_min", 60), "lat": lat, "lng": lng, **kw}  # fmt: skip


def _case(cid, days, **kw):
    calls = kw.pop("calls", [
        {"task": "tripweaver.understand", "model": "openai/gpt-oss-20b", "input_tokens": 600, "output_tokens": 150},
        {"task": "tripweaver.plan", "model": "openai/gpt-oss-120b", "input_tokens": 900, "output_tokens": 1300},
    ])  # fmt: skip
    return {"id": cid, "ok": True, "days_requested": len(days), "plan_ms": kw.pop("plan_ms", 30000), "calls": calls,
            "trip": {"city": {"name": "Munnar"}, "days": days, "folded": kw.pop("folded", [])}, **kw}  # fmt: skip


GOOD = _case(
    "good",
    [
        {
            "day": 1,
            "activities": [
                _act("Tata Tea Museum", kind="indoor"),
                _act("Breakfast at your stay", None, None, time="08:00"),
                _act("Mattupetty Dam", 10.1, 77.12, time="13:00"),
            ],
        }
    ],  # fmt: skip
    estimate={"budget": 20000, "lo": 15000, "hi": 19000, "status": "fits"},
    guide_ms=20000,
)
NESTED = _case("nested", [{"day": 1, "activities": [
    _act("Eravikulam National Park", bbox=[10.08, 77.0, 10.28, 77.15]), _act("Anamudi Peak", 10.17, 77.06, time="12:00")]}],
    estimate={"budget": 20000, "lo": 24000, "hi": 30000, "status": "over"})  # fmt: skip
INVENTED = _case("invented", [{"day": 1, "activities": [_act("Hidden Glass Temple", None, None),
                                                        _act("Old Cafe Nobody Knows", None, None, verified=True),
                                                        _act("Top Station", 10.12, 77.24)]}])  # fmt: skip
CLASH = _case("clash", [{"day": 1, "issues": ["overlap"], "activities": [_act("Top Station")]}])
TRAP = _case("trap", [{"day": 1, "activities": [_act("Hampi Bazaar")]}], expect={"budget": "over"},
             estimate={"budget": 2000, "lo": 9000, "hi": 15000, "status": "over"})  # fmt: skip
SHORT = {**_case("short", [{"day": 1, "activities": [_act("Top Station")]}]), "days_requested": 3}
REFUSED = {"id": "refused", "ok": False, "error": "NoCompatibleModelError: free tier busy", "calls": []}
RUN = {"provider": "groq", "ran_at": "2026-12-08T10:00:00+00:00", "golden_version": 1, "usd_inr": 90.0,
       "cases": [GOOD, NESTED, INVENTED, CLASH, TRAP, SHORT, REFUSED]}  # fmt: skip


def test_each_check():
    m = {c["id"]: score.plan_metrics(c) for c in RUN["cases"] if not score.refused(c)}
    assert score.passes(m["good"]) and m["good"]["within_budget"] is True
    assert m["nested"]["nested"] == [("inside", "Anamudi Peak", "Eravikulam National Park")]
    assert m["nested"]["over_pct"] == pytest.approx(35.0)
    assert m["invented"]["unverified"] == ["Hidden Glass Temple"]  # the other is unmapped but on Wikidata
    assert m["invented"]["pinned"] == 1 and m["invented"]["mappable"] == 3
    assert not m["clash"]["feasible"] and m["clash"]["problems"] == ["day 1: overlap"]
    assert m["trap"]["flagged_over"] is True and score.passes(m["trap"])  # honest about a budget that can't work
    assert not m["short"]["valid"]
    assert m["good"]["mappable"] == 2  # "Breakfast at your stay" is a moment, not a place


def test_summary_rates_intervals_and_cost():
    s = score.summarise(RUN)
    assert s["unmeasured"] == ["refused"] and s["cases"] == 6  # the free tier's refusal isn't a failed plan
    assert s["passing"]["k"] == 2 and s["passing"]["n"] == 6 and 0 < s["passing"]["ci95"][0] < s["passing"]["ci95"][1]
    assert s["valid"]["k"] == 5
    assert s["within_budget"] == {"value": 0.5, "k": 1, "n": 2, "ci95": score.wilson(1, 2)}
    assert s["too_small_budget_flagged"]["k"] == 1
    per_trip = (600 * 0.17 + 150 * 0.36 + 900 * 0.33 + 1300 * 0.71) / 1e6
    assert s["usd_per_trip"] == pytest.approx(per_trip, abs=1e-5) and s["inr_per_trip"] == pytest.approx(
        per_trip * 90, abs=1e-3
    )
    assert s["plan_p50_s"] == 30.0 and s["calls_by_model"]["openai/gpt-oss-120b"] == 6
    assert {f["id"] for f in s["failures"]} == {"nested", "invented", "clash", "short"}


def test_golden_set_is_the_versioned_32():
    g = score.golden()
    ids = [c["id"] for c in g["cases"]]
    assert g["version"] == 2 and len(ids) == 32 and len(set(ids)) == 32
    assert {"gokarna-kudle-twice", "gokarna-slow-solo"} <= set(ids)  # Haiku's repeats (eval run of 10 Dec)
    tags = {t for c in g["cases"] for t in c["tags"]}
    assert {
        "one-day",
        "multi-city",
        "group-6",
        "too-small-budget",
        "nested-trap",
        "no-photo-city",
        "repeat-trap",
    } <= tags
    assert any(c["id"] == "munnar-nested" for c in g["cases"])


def test_every_recorded_run_scores():
    """The committed recordings (what CI and the Quality page show) still score with today's code."""
    for provider, run in score.latest_runs().items():
        s = score.summarise(run)
        assert s["provider"] == provider and s["cases"] + len(s["unmeasured"]) == len(run["cases"])


def test_an_overlapping_schedule_is_not_feasible_even_if_its_checks_missed_it():
    clash = _case("clash", [{"day": 1, "activities": [_act("Tea Museum", time="10:00", duration_min=90),
                                                       _act("Mattupetty Dam", 10.1, 77.12, time="11:00")]}])  # fmt: skip
    m = score.plan_metrics(clash)
    assert not m["feasible"] and any("runs into" in p for p in m["problems"])


def test_meals_and_moments_are_not_counted_as_places_to_pin():
    day = {"day": 1, "activities": [
        _act("Lunch in Fort Kochi", None, None, time="13:00"), _act("Breakfast at Cafe Mocha", None, None, time="08:00"),
        _act("Sunrise at Kolukkumalai", None, None, time="05:30"), _act("Dinner on the houseboat", None, None, time="20:00"),
        _act("Tea Museum", time="10:00"), _act("Sunset Point", None, None, time="17:00"),
    ]}  # fmt: skip
    m = score.plan_metrics(_case("meals", [day]))
    assert (m["pinned"], m["mappable"]) == (1, 2)  # the museum and Sunset Point (a place); not the four meals/moments
    assert m["unverified"] == ["Sunset Point"]
    assert score.meal_or_moment("Lunch in Fort Kochi") and not score.meal_or_moment("Lunchbox Cafe")
