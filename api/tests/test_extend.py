"""A request for a date the trip doesn't cover (audit P1 5): the plan doesn't promise it, the trip records it, and
the owner can add the day and have it planned. The model is scripted: no live calls."""

from __future__ import annotations

from fastapi.testclient import TestClient

from safarnama.main import create_app
from tests.conftest import PLAN, REPLAN, TRIP_REQ, FakeTools, ScriptedLLM, parse_sse

DAY3 = {"explanation": "Added a riverside evening for the extra day.",
        "changed_days": [{"day": 3, "theme": "Last evening", "activities": [
            {"time": "19:00", "name": "Time Out Market", "place_query": "Time Out Market Lisbon", "kind": "food"}]}]}  # fmt: skip


class ExtendLLM(ScriptedLLM):
    def __init__(self, replan):
        self.prompts: list[str] = []
        self.RULES = [
            ("Extract a trip request", TRIP_REQ),
            ("travel planner", PLAN),
            ("revise an existing itinerary", replan),
        ]

    async def complete(self, system, messages, *, short=False):
        self.prompts.append(str(messages))
        return await super().complete(system, messages, short=short)


def _client(settings, replan):
    llm = ExtendLLM(replan)
    return TestClient(create_app(settings, llm_factory=lambda _: llm, tools=FakeTools())), llm


def _plan(c):
    c.headers["X-Trip-Owner"] = c.post("/api/trips/owner").json()["token"]
    prompt = "2 days in Lisbon from May 1 2030, love food. A fado dinner on the 3rd would be lovely."
    return parse_sse(c.post("/api/trips/plan", json={"prompt": prompt}).text)[-1][1]["trip"]


def test_a_date_after_the_trip_is_recorded_kept_out_of_the_plan_and_can_be_added(settings):
    client, llm = _client(settings, DAY3)
    with client as c:
        trip = _plan(c)
        assert trip["outside"] == [{"date": "2030-05-03", "said": "3rd", "after": True}]
        assert any("NOT ON THESE DATES: 3rd (2030-05-03)" in p for p in llm.prompts)  # the planner is told
        out = c.post(f"/api/trips/{trip['id']}/extend", json={"days": 1, "ask": "3rd"}).json()
        t = out["trip"]
        assert len(t["days"]) == 3 and t["days"][2]["date"] == "2030-05-03" and t["outside"] == []
        assert t["destinations"][-1]["end_day"] == 3 and t["request"]["days"] == 3
        assert out["days_changed"] == [3] and t["days"][2]["activities"][0]["name"] == "Time Out Market"
        assert "A fado dinner on the 3rd would be lovely." in llm.prompts[-1]  # the request's own sentence


def test_the_day_stays_when_planning_it_fails(settings):
    client, _ = _client(settings, REPLAN)  # the model only changes day 1, which isn't allowed here
    with client as c:
        trip = _plan(c)
        out = c.post(f"/api/trips/{trip['id']}/extend", json={"days": 1}).json()
        assert len(out["trip"]["days"]) == 3 and out["trip"]["days"][2]["activities"] == []
        assert "Re-plan" in out["explanation"]
        assert c.post(f"/api/trips/{trip['id']}/extend", json={"days": 4}).status_code == 422  # 1-3 days at a time
