"""Claude Haiku first, within a monthly budget; Groq's free tier when the budget is spent or Haiku fails.

Off unless the owner sets both ANTHROPIC_API_KEY and SAFARNAAMA_CLAUDE_BUDGET_USD (a monthly cap in US dollars):

* Every text call Safarnaama makes (understand, plan, guide, companion…) tries Claude Haiku 5.5 first, at low effort
  with thinking off (the plan eval: same JSON, fewer tokens and seconds). Photos (receipts) always go to Groq's vision
  model, which is the router underneath (`.base`).
* Spend is metered per call from Claude's own token counts at list price and kept per calendar month (UTC) in the
  shared database, so every server copy sees the same total. Once it reaches the cap, calls go to Groq until the month
  ends. The check is soft: a few calls already in flight can go a few cents past the cap, so keep a spend limit on the
  Anthropic account as the hard stop.
* If Claude fails (an outage, an overloaded API, a refusal, a timeout), that one call is retried on Groq, so planning
  keeps working. Nothing about the prompt is stored: only the month's totals and a count per task.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import time
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

from appcore.docstore import DocStore
from appcore.llm.chat import ClaudeLLM
from appcore.llm.prices import PRICES
from appcore.llm.router import report_call

logger = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"
COLLECTION = "llm_spend"
CALL_TIMEOUT_S = 45.0  # the slowest guide took 32 s; a stuck call must leave time for Groq inside the 90 s limit


class LeanClaude(ClaudeLLM):
    """Haiku 5.5 at low effort with thinking off, no SDK retries (a failure goes to Groq instead of waiting)."""

    def __init__(self, settings: Any) -> None:
        super().__init__(settings.model_copy(update={"claude_model": MODEL, "claude_effort": "low"}))
        self._client = self._client.with_options(timeout=CALL_TIMEOUT_S, max_retries=0)

    def _params(self, system: str | None, messages: Sequence[Any], *, short: bool) -> dict:
        params = super()._params(system, messages, short=short)
        params["thinking"] = {"type": "disabled"}  # allowed at effort high and below
        params["max_tokens"] = 16000  # without thinking this is all answer: the longest guide was about 12,000
        return params


class Budget:
    """This month's Claude spend, shared through the database."""

    def __init__(self, store: DocStore, cap_usd: float, clock: Callable[[], dt.datetime] | None = None) -> None:
        self.store, self.cap_usd = store, cap_usd
        self.clock = clock or (lambda: dt.datetime.now(dt.UTC))

    def month(self) -> str:
        return self.clock().strftime("%Y-%m")

    def spend(self) -> dict[str, Any]:
        d = self.store.get(COLLECTION, self.month()) or {}
        return {
            "month": self.month(),
            "usd": float(d.get("usd", 0)),
            "calls": int(d.get("calls", 0)),
            "input_tokens": int(d.get("input_tokens", 0)),
            "output_tokens": int(d.get("output_tokens", 0)),
            "errors": int(d.get("errors", 0)),
            "over_budget": int(d.get("over_budget", 0)),
            "tasks": dict(d.get("tasks") or {}),
        }

    def left(self) -> bool:
        return self.cap_usd > 0 and self.spend()["usd"] < self.cap_usd

    def record(
        self, *, task: str | None = None, input_tokens: int = 0, output_tokens: int = 0, error: bool = False,
        over_budget: bool = False,
    ) -> None:  # fmt: skip
        s = self.spend()
        price_in, price_out = PRICES[MODEL]
        usd = (input_tokens * price_in + output_tokens * price_out) / 1_000_000
        paid = not (error or over_budget)
        if task and paid:
            t = s["tasks"].get(task) or {}
            s["tasks"][task] = {"usd": round(float(t.get("usd", 0)) + usd, 6), "calls": int(t.get("calls", 0)) + 1}
        self.store.put(
            COLLECTION,
            {
                "usd": round(s["usd"] + usd, 6),
                "calls": s["calls"] + int(paid),
                "input_tokens": s["input_tokens"] + input_tokens,
                "output_tokens": s["output_tokens"] + output_tokens,
                "errors": s["errors"] + int(error),
                "over_budget": s["over_budget"] + int(over_budget),
                "tasks": s["tasks"],
            },
            id=s["month"],
        )


class HaikuFirst:
    """A ChatLLM: Claude Haiku while the month's budget lasts, the Groq router (`base`) otherwise or on failure."""

    def __init__(self, base: Any, budget: Budget, claude: Callable[[], Any], task: str = "app.unspecified") -> None:
        self.base, self.budget, self._make, self.task = base, budget, claude, task
        self._client: dict[str, Any] = {}

    def for_task(self, task: str) -> HaikuFirst:
        twin = HaikuFirst(self.base, self.budget, self._make, task)
        twin._client = self._client  # one Claude client for every task
        return twin

    def _free(self) -> Any:
        return self.base.for_task(self.task) if hasattr(self.base, "for_task") else self.base

    def ready(self) -> bool:
        """Whether a call made now would go to Claude (the shared capacity relaxes its per-minute limits then)."""
        return self.budget.left()

    def _claude(self) -> Any | None:
        if not self.budget.left():
            if self.budget.cap_usd > 0:
                self.budget.record(over_budget=True)
            return None
        if "c" not in self._client:
            try:
                self._client["c"] = self._make()
            except Exception as exc:  # noqa: BLE001 - no key / SDK missing: stay on Groq
                logger.warning("Claude unavailable (%s); using Groq", type(exc).__name__)
                return None
        return self._client["c"]

    def _report(self, started: float, outcome: str, usage: Any = None) -> None:
        product, _, feature = self.task.partition(".")
        report_call({
            "at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "product": product,
            "feature": feature or "default", "model": MODEL, "provider": "anthropic", "outcome": outcome,
            "error": None if outcome == "ok" else "paid_provider", "fallback": outcome != "ok", "attempts": 1,
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
            "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
        })  # fmt: skip

    def _meter(self, client: Any, started: float) -> None:
        usage = getattr(client, "last_usage", None)
        self.budget.record(
            task=self.task,
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        )
        self._report(started, "ok", usage)

    def _failed(self, exc: Exception, started: float) -> None:
        logger.warning("Claude call failed (%s); retrying it on Groq", type(exc).__name__)
        self.budget.record(error=True)
        self._report(started, "error")

    async def complete(self, system: str | None, messages: Sequence[Any], *, short: bool = False) -> str:
        client = await asyncio.to_thread(self._claude)
        if client is not None:
            started = time.perf_counter()
            try:
                text = await client.complete(system, messages, short=short)
            except Exception as exc:  # noqa: BLE001 - Claude failing must not stop the plan
                await asyncio.to_thread(self._failed, exc, started)
            else:
                await asyncio.to_thread(self._meter, client, started)
                return text
        return await self._free().complete(system, messages, short=short)

    async def stream(self, system: str | None, messages: Sequence[Any]) -> AsyncIterator[str]:
        client = await asyncio.to_thread(self._claude)
        if client is not None:
            started = time.perf_counter()
            sent = False
            try:
                async for chunk in client.stream(system, messages):
                    sent = True
                    yield chunk
            except Exception as exc:  # noqa: BLE001
                await asyncio.to_thread(self._failed, exc, started)
                if sent:  # half an answer is already out: don't start a second one after it
                    raise
            else:
                await asyncio.to_thread(self._meter, client, started)
                return
        async for chunk in self._free().stream(system, messages):
            yield chunk


def has_key(settings: Any) -> bool:
    key = settings.anthropic_api_key
    return bool((key and key.get_secret_value()) or os.environ.get("ANTHROPIC_API_KEY"))


def haiku_first(base: Any, store: DocStore, settings: Any) -> HaikuFirst | None:
    """The switch, when the owner turned it on (a key and a budget above $0); None keeps Groq only."""
    if settings.claude_budget_usd <= 0 or not has_key(settings):
        return None
    return HaikuFirst(base, Budget(store, settings.claude_budget_usd), lambda: LeanClaude(settings))
