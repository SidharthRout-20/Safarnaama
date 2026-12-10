"""Claude Haiku first within a monthly budget, Groq otherwise: with fake models only (no network, no spend)."""

from __future__ import annotations

import asyncio
import datetime as dt
from types import SimpleNamespace

import pytest

from appcore.docstore import DocStore
from safarnama.main import create_app
from safarnama.paid import MODEL, Budget, HaikuFirst, LeanClaude, haiku_first
from safarnama.settings import SafarnamaSettings

ASK = [{"role": "user", "content": "plan"}]


class FakeGroq:
    def __init__(self) -> None:
        self.tasks: list[str] = []
        self.task = "app.unspecified"

    def for_task(self, task: str) -> FakeGroq:
        twin = FakeGroq()
        twin.tasks, twin.task = self.tasks, task
        return twin

    async def complete(self, system, messages, *, short=False):
        self.tasks.append(self.task)
        return "groq"

    async def stream(self, system, messages):
        yield "groq"


class FakeClaude:
    def __init__(self, fail: Exception | None = None, usage=(1_000, 2_000)) -> None:
        self.fail, self.calls = fail, 0
        self.last_usage = SimpleNamespace(input_tokens=usage[0], output_tokens=usage[1])

    async def complete(self, system, messages, *, short=False):
        self.calls += 1
        if self.fail:
            raise self.fail
        return "claude"

    async def stream(self, system, messages):
        self.calls += 1
        if self.fail:
            raise self.fail
        yield "claude"


def month(m: int):
    return lambda: dt.datetime(2026, m, 15, tzinfo=dt.UTC)


@pytest.fixture
def store(tmp_path) -> DocStore:
    return DocStore(tmp_path / "t.sqlite3", None)


DECEMBER = month(12)


def switch(store, claude, cap=5.0, clock=DECEMBER):
    groq = FakeGroq()
    return HaikuFirst(groq, Budget(store, cap, clock), lambda: claude), groq


def test_haiku_serves_while_the_budget_lasts_and_spend_is_metered_at_list_price(store):
    claude = FakeClaude(usage=(1_000, 2_000))
    llm, groq = switch(store, claude)
    plan = llm.for_task("tripweaver.plan")
    assert asyncio.run(plan.complete(None, ASK)) == "claude"
    spend = Budget(store, 5.0, month(12)).spend()
    assert spend["usd"] == pytest.approx((1_000 * 0.10 + 2_000 * 0.50) / 1_000_000)
    assert spend["calls"] == 1 and spend["tasks"]["tripweaver.plan"]["calls"] == 1
    assert groq.tasks == []


def test_once_the_budget_is_spent_calls_go_to_groq_until_the_month_ends(store):
    claude = FakeClaude(usage=(0, 2_000_000))  # $1.00 a call
    llm, groq = switch(store, claude, cap=1.0)
    guide = llm.for_task("tripweaver.guide")
    assert asyncio.run(guide.complete(None, ASK)) == "claude"
    assert asyncio.run(guide.complete(None, ASK)) == "groq"  # $1.00 spent of $1.00
    assert groq.tasks == ["tripweaver.guide"] and claude.calls == 1
    assert Budget(store, 1.0, month(12)).spend()["over_budget"] == 1
    next_month, _ = switch(store, claude, cap=1.0, clock=month(1))
    assert next_month.ready()  # a new month starts from $0


def test_a_failing_claude_call_is_retried_on_groq_and_costs_nothing(store):
    llm, groq = switch(store, FakeClaude(fail=RuntimeError("overloaded")))
    assert asyncio.run(llm.for_task("tripweaver.understand").complete(None, ASK)) == "groq"
    spend = Budget(store, 5.0, month(12)).spend()
    assert spend["usd"] == 0 and spend["errors"] == 1 and groq.tasks == ["tripweaver.understand"]


def test_streaming_falls_back_before_anything_is_sent(store):
    async def collect(llm):
        return [c async for c in llm.stream(None, ASK)]

    ok, _ = switch(store, FakeClaude())
    assert asyncio.run(collect(ok)) == ["claude"]
    broken, _ = switch(store, FakeClaude(fail=RuntimeError("down")))
    assert asyncio.run(collect(broken)) == ["groq"]


def test_off_without_a_budget_or_a_key(store, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    base = FakeGroq()
    no_budget = SafarnamaSettings(_env_file=None, environment="test", anthropic_api_key="sk-test")
    no_key = SafarnamaSettings(_env_file=None, environment="test", claude_budget_usd=5)
    both = SafarnamaSettings(_env_file=None, environment="test", claude_budget_usd=5, anthropic_api_key="sk-test")
    assert haiku_first(base, store, no_budget) is None
    assert haiku_first(base, store, no_key) is None
    on = haiku_first(base, store, both)
    assert isinstance(on, HaikuFirst) and on.base is base  # receipts reach the Groq router through .base


def test_haiku_runs_at_low_effort_with_thinking_off_and_no_sdk_retries():
    s = SafarnamaSettings(
        _env_file=None, environment="test", anthropic_api_key="sk-test", claude_model="claude-opus-5-5"
    )
    claude = LeanClaude(s)
    params = claude._params("system", ASK, short=False)
    assert params["model"] == MODEL == "claude-haiku-5-5"
    assert params["output_config"] == {"effort": "low"} and params["thinking"] == {"type": "disabled"}
    assert "fallbacks" not in params
    assert claude._client.max_retries == 0


def test_the_app_puts_haiku_first_only_when_the_owner_turns_it_on(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    common = {"_env_file": None, "environment": "test", "data_dir": tmp_path, "database_url": None}
    off = create_app(SafarnamaSettings(**common), llm_factory=lambda s: FakeGroq())
    assert isinstance(off.state.trips.get_llm(), FakeGroq)
    on = create_app(
        SafarnamaSettings(**common, claude_budget_usd=5, anthropic_api_key="sk-test"), llm_factory=lambda s: FakeGroq()
    )
    assert isinstance(on.state.trips.get_llm(), HaikuFirst)
