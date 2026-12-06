"""Read-only MongoDB storage report — finds out what fills the 512 MB Atlas quota.

Never writes anything to the database. Copy-paste friendly:
    python db_usage.py
Reads the same Mongo URI environment as the backend (.env / exports).
"""
from __future__ import annotations

import os
import sys


def load_env(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    if not os.path.exists(path):
        return values
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:,.1f} GB"


def main() -> int:
    root = os.path.dirname(os.path.abspath(__file__))
    env = {**load_env(os.path.join(root, "result_service", ".env")),
           **load_env(os.path.join(root, "..", "backend", ".env")),
           **os.environ}
    uri = (env.get("MONGODB_URI") or env.get("MONGO_URI")
           or env.get("RESULT_SERVICE_MONGO_URI") or "")
    if not uri:
        print("No Mongo URI found — set MONGODB_URI or put it in backend/.env")
        return 1
    # Report only (never write); keep the server-side timeout short.
    from pymongo import MongoClient
    client = MongoClient(uri, serverSelectionTimeoutMS=15000)
    db_names = [n for n in client.list_database_names() if n not in ("admin", "local")]
    for db_name in db_names:
        db = client[db_name]
        stats = db.command("dbstats")
        print(f"\n=== database: {db_name} ===")
        print(f"total data size: {human(stats.get('dataSize', 0))}   "
              f"on-disk storage: {human(stats.get('storageSize', 0))}   "
              f"indexes: {human(stats.get('indexSize', 0))}")
        collections = sorted(db.list_collection_names())
        rows = []
        for name in collections:
            try:
                s = db.command("collstats", name)
            except Exception as exc:  # view/system collection
                print(f"  {name}: (skipped: {exc})")
                continue
            rows.append((s.get("size", 0), name, s))
        for size, name, s in sorted(rows, reverse=True):
            print(f"  {name:28s} docs={s.get('count', 0):>9,}  "
                  f"data={human(s.get('size', 0)):>12}  "
                  f"disk={human(s.get('storageSize', 0)):>12}  "
                  f"idx={human(s.get('totalIndexSize', 0)):>10}")
        # Estimate the space recoverable by removing debug fields.
        rec = db["btebresultrecords"]
        sample = list(rec.find({}, {"raw": 1}).limit(200))
        if sample:
            raw_total = 0
            for doc in sample:
                raw = doc.get("raw") or {}
                raw_total += len(str(raw.get("line", ""))) + len(str(raw.get("sourceUrl", "")))
            avg = raw_total / len(sample)
            count = rec.estimated_document_count()
            print(f"\n  ~ recoverable by dropping 'raw' fields on btebresultrecords: "
                  f"~{human(avg * count)} (avg {avg:,.0f} bytes/doc x {count:,} docs)")

    quota_note = """
WHAT THIS MEANS
---------------
- Atlas free tier (M0) hard-caps storage at 512 MB; once exceeded ALL writes
  are blocked (reads keep working — the app can still search results).
- The biggest collection is your real data (official gazette records), so the
  realistic choices are: free up auxiliary data (stored PDFs, audit logs),
  slim the records (drop raw fields), or move to local MongoDB (free, no
  quota) / a paid Atlas tier.
"""
    print(quota_note)
    client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
