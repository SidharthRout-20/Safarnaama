"""Owner metrics for the standalone deployment: how the planner is doing, for the person running it.

The portfolio backend keeps a call log for every product (its app/traffic.py). Safarnaama on its own site has no such
backend, so this keeps the same kind of log in its own Postgres schema ("safarnaama_metrics", next to the trips):

* every model call, as the LLM router reports it (`appcore.llm.set_call_sink`) and the paid provider too: when, task,
  provider, model, ok or not, latency and tokens. Never the prompt, the answer or who asked.
* every plan: started, then finished or failed.

GET /api/owner/stats (header X-Owner-Key: the SAFARNAAMA_OWNER_KEY setting) → for the last 7 and 30 days: model calls
and failures with p50 / p95 latency per task, plans started vs finished, and recent "How was this plan?" feedback.
Off (503) until the key is set. Rows older than KEEP_DAYS are pruned as new ones are written.
"""

from __future__ import annotations

import datetime as dt
import logging
import secrets
from collections import defaultdict
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Request

from appcore.docstore import DocStore
from appcore.llm.prices import provider_of
from appcore.security import limiter

logger = logging.getLogger(__name__)

KEEP_DAYS = 35  # a little over the longest window shown (30 days)
WINDOWS = (7, 30)
PRUNE_EVERY = 200  # writes between prunes
RECENT_FEEDBACK = 15
CALL_FIELDS = (
    "model",
    "outcome",
    "error",
    "fallback",
    "attempts",
    "latency_ms",
    "input_tokens",
    "output_tokens",
    "trip",
)


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def percentile(values: list[float], q: float) -> float | None:
    """The q-th percentile (0-100) by nearest rank; None without values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * q // 100))  # ceil
    return ordered[int(rank) - 1]


class Metrics:
    """The call and plan log. `record_call` is the router's sink: quick, and it never raises."""

    def __init__(self, store: DocStore, trips: DocStore) -> None:
        self.store = store  # the metrics schema
        self.trips = trips  # the trips store, where "How was this plan?" feedback is kept
        self._writes = 0

    def _append(self, collection: str, row: dict[str, Any]) -> None:
        try:
            self.store.append(collection, row, id=f"{row['at']}:{secrets.token_hex(4)}")
            self._writes += 1
            if self._writes % PRUNE_EVERY == 0:
                self.prune()
        except Exception:  # noqa: BLE001 - metrics must never break a plan
            logger.info("owner metrics: write failed")

    def record_call(self, call: dict[str, Any]) -> None:
        row = {k: call.get(k) for k in CALL_FIELDS} | {
            "at": call.get("at") or _now(),
            "task": f"{call.get('product') or 'app'}.{call.get('feature') or 'default'}",
            "provider": call.get("provider") or provider_of(call.get("model")),
            "ok": call.get("outcome") == "ok",
        }
        self._append("calls", row)

    def plan(self, stage: str) -> None:
        """stage: started | finished | failed."""
        self._append("plans", {"at": _now(), "stage": stage})

    def prune(self) -> int:
        cutoff = (dt.datetime.now(dt.UTC) - dt.timedelta(days=KEEP_DAYS)).isoformat(timespec="seconds")
        return sum(self.store.prune(c, cutoff) for c in ("calls", "plans"))

    def stats(self, now: dt.datetime | None = None) -> dict[str, Any]:
        now = now or dt.datetime.now(dt.UTC)
        calls = self.store.list("calls", limit=50_000)
        plans = self.store.list("plans", limit=50_000)
        feedback = self.trips.list("feedback", limit=5_000)
        out: dict[str, Any] = {"generated_at": now.isoformat(timespec="seconds")}
        for days in WINDOWS:
            since = (now - dt.timedelta(days=days)).isoformat(timespec="seconds")
            out[f"{days}d"] = window(
                [r for r in calls if (r.get("at") or "") >= since],
                [r for r in plans if (r.get("at") or "") >= since],
                [r for r in feedback if (r.get("updated_at") or "") >= since],
            )
        return out


def window(calls: list[dict[str, Any]], plans: list[dict[str, Any]], feedback: list[dict[str, Any]]) -> dict[str, Any]:
    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in calls:
        by_task[r.get("task") or "?"].append(r)

    def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
        times = [float(r["latency_ms"]) for r in rows if r.get("ok") and r.get("latency_ms") is not None]
        return {
            "calls": len(rows),
            "failures": sum(1 for r in rows if not r.get("ok")),
            "p50_ms": percentile(times, 50),
            "p95_ms": percentile(times, 95),
            "input_tokens": sum(int(r.get("input_tokens") or 0) for r in rows),
            "output_tokens": sum(int(r.get("output_tokens") or 0) for r in rows),
            "providers": dict(sorted(_count(r.get("provider") or "?" for r in rows).items())),
        }

    stages = _count(r.get("stage") for r in plans)
    started, finished, failed = stages.get("started", 0), stages.get("finished", 0), stages.get("failed", 0)
    newest = sorted(feedback, key=lambda r: r.get("updated_at") or "", reverse=True)
    return {
        "calls": summary(calls),
        "tasks": {task: summary(rows) for task, rows in sorted(by_task.items(), key=lambda kv: -len(kv[1]))},
        "plans": {
            "started": started,
            "finished": finished,
            "failed": failed,
            "unfinished": max(0, started - finished - failed),  # left before the end, or still running
            "finish_rate": round(finished / started, 3) if started else None,
        },
        "feedback": {
            "up": sum(1 for r in feedback if r.get("rating") == "up"),
            "down": sum(1 for r in feedback if r.get("rating") == "down"),
            "recent": [
                {
                    "at": (r.get("updated_at") or "")[:16],
                    "rating": r.get("rating"),
                    "comment": r.get("comment"),
                    "where": r.get("where"),
                    "days": r.get("days"),
                    "role": r.get("role"),
                }
                for r in newest[:RECENT_FEEDBACK]
            ],  # fmt: skip
        },
    }


def _count(values: Any) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for v in values:
        out[v] += 1
    return dict(out)


router = APIRouter(prefix="/api/owner", tags=["owner"])


@router.get("/stats")
@limiter.limit("10/minute")
def owner_stats(request: Request, x_owner_key: Annotated[str | None, Header()] = None) -> dict[str, Any]:
    """The owner's numbers. Needs the X-Owner-Key header to equal SAFARNAAMA_OWNER_KEY."""
    key = request.app.state.settings.owner_key
    want = (key.get_secret_value() if hasattr(key, "get_secret_value") else str(key)) if key else ""
    if not want:
        raise HTTPException(503, "Owner stats are off on this server: set SAFARNAAMA_OWNER_KEY.")
    if not x_owner_key or not secrets.compare_digest(x_owner_key.encode(), want.encode()):
        raise HTTPException(401, "Owner key required.")
    metrics: Metrics = request.app.state.metrics
    return metrics.stats()
