"""Owner metrics on the standalone service: model calls, plans started vs finished, feedback, behind the owner key."""

from __future__ import annotations

import datetime as dt

from fastapi.testclient import TestClient
from pydantic import SecretStr

from appcore.llm.router import report_call
from safarnama.main import create_app
from safarnama.owner import percentile
from tests.conftest import FakeTools, ScriptedLLM, parse_sse

KEY = "owner-key-for-tests-0123456789"
PROMPT = {"prompt": "2 days in Lisbon from May 1 2030, love food"}


def _app(settings, key=KEY, llm=None):
    keyed = settings.model_copy(update={"owner_key": SecretStr(key) if key else None})
    return create_app(keyed, llm_factory=lambda _: llm or ScriptedLLM(), tools=FakeTools())


def test_percentile_by_nearest_rank():
    assert percentile([], 50) is None
    assert percentile([300.0, 100.0, 200.0], 50) == 200.0
    assert percentile([float(n) for n in range(1, 21)], 95) == 19.0


def test_owner_stats_count_calls_plans_and_feedback(settings):
    with TestClient(_app(settings)) as c:
        c.headers["X-Trip-Owner"] = c.post("/api/trips/owner").json()["token"]
        trip = parse_sse(c.post("/api/trips/plan", json=PROMPT).text)[-1][1]["trip"]
        # Calls as the router and the paid provider report them (the scripted model makes none of its own).
        now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        for ms, outcome in ((1200, "ok"), (3400, "ok"), (900, "error")):
            report_call({"at": now, "product": "tripweaver", "feature": "itinerary", "model": "claude-haiku-5-5",
                         "outcome": outcome, "latency_ms": ms, "input_tokens": 1000, "output_tokens": 400})  # fmt: skip
        report_call({"at": now, "product": "tripweaver", "feature": "parse", "model": "openai/gpt-oss-120b",
                     "outcome": "ok", "latency_ms": 500, "input_tokens": 200, "output_tokens": 50})  # fmt: skip
        assert (
            c.post(
                f"/api/trips/{trip['id']}/feedback", json={"rating": "up", "comment": "Great food stops"}
            ).status_code
            == 201
        )

        assert c.get("/api/owner/stats").status_code == 401  # no key
        assert c.get("/api/owner/stats", headers={"X-Owner-Key": "wrong"}).status_code == 401
        r = c.get("/api/owner/stats", headers={"X-Owner-Key": KEY})
        assert r.status_code == 200, r.text
        week = r.json()["7d"]
        assert week["plans"] == {"started": 1, "finished": 1, "failed": 0, "unfinished": 0, "finish_rate": 1.0}
        itinerary = week["tasks"]["tripweaver.itinerary"]
        assert (itinerary["calls"], itinerary["failures"]) == (3, 1)
        assert (itinerary["p50_ms"], itinerary["p95_ms"]) == (1200.0, 3400.0)  # successful calls only
        assert itinerary["providers"] == {"anthropic": 3} and week["tasks"]["tripweaver.parse"]["providers"] == {
            "groq": 1
        }
        assert week["calls"]["calls"] == 4 and week["calls"]["input_tokens"] == 3200
        assert week["feedback"]["up"] == 1 and week["feedback"]["recent"][0]["comment"] == "Great food stops"
        assert r.json()["30d"]["plans"]["started"] == 1
        assert "prompt" not in r.text and "Lisbon from May" not in r.text  # metadata only, never what was asked


def test_a_failed_plan_is_counted_as_failed(settings):
    class Broken(ScriptedLLM):
        async def complete(self, system, messages, *, short=False):
            raise RuntimeError("model down")

    with TestClient(_app(settings, llm=Broken())) as c:
        c.headers["X-Trip-Owner"] = c.post("/api/trips/owner").json()["token"]
        events = parse_sse(c.post("/api/trips/plan", json=PROMPT).text)
        assert events[-1][0] == "error"
        plans = c.get("/api/owner/stats", headers={"X-Owner-Key": KEY}).json()["7d"]["plans"]
        assert plans["started"] == 1 and plans["failed"] == 1 and plans["finished"] == 0


def test_owner_stats_are_off_without_a_key(settings):
    with TestClient(_app(settings, key=None)) as c:
        assert c.get("/api/owner/stats", headers={"X-Owner-Key": "anything"}).status_code == 503
