"""Read what travellers said in "How was this plan?": `python -m safarnama.feedback_report [--days 7]`.

Reads the same store the site writes (DATABASE_URL from the environment or api/.env; local SQLite without it). Read-only:
it never changes or deletes anything. Prints the thumbs per destination and the comments, newest first.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from collections import Counter
from typing import Any

from appcore.docstore import DocStore
from safarnama.settings import get_settings


def summary(rows: list[dict[str, Any]]) -> str:
    up = sum(1 for r in rows if r.get("rating") == "up")
    lines = [f"{len(rows)} ratings: {up} up, {len(rows) - up} down"]
    by_where = Counter((r.get("where") or "?", r.get("rating")) for r in rows)
    for where in sorted({w for w, _ in by_where}):
        lines.append(f"  {where}: {by_where[(where, 'up')]} up, {by_where[(where, 'down')]} down")
    said = [r for r in rows if r.get("comment")]
    if said:
        lines.append("Comments:")
        lines += [f"  [{r.get('rating')}] {r.get('where') or '?'} ({r.get('role')}, {r['updated_at'][:10]}): "
                  f"{r['comment']}" for r in said]  # fmt: skip
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--days", type=int, default=30, help="only the last N days (default 30)")
    args = ap.parse_args(argv)
    settings = get_settings()
    store = DocStore(settings.data_dir / "tripweaver.sqlite3", settings.db_url)
    since = (dt.datetime.now(dt.UTC) - dt.timedelta(days=args.days)).isoformat(timespec="seconds")
    rows = [r for r in store.list("feedback", limit=5000) if r["updated_at"] >= since]
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    print(summary(rows))


if __name__ == "__main__":
    main()
