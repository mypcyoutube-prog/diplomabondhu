"""Prune old exam years from the result records — Atlas 512 MB rescue.

Reads are always safe; deletion only happens with --apply, so run the report
first and check the numbers yourself:

    python prune_old_results.py                      # report only (no changes)
    python prune_old_results.py --apply --keep-from 2022
                                                     # deletes examYear < 2022

Notes
- The result-file registry (btebresultfiles, tiny) is KEPT, so a future
  re-import of the old years is still possible from the same source PDFs.
- Nothing is deleted on Google Drive / bteb.gov.bd — the data is always
  recoverable by re-importing with reparse.
"""
from __future__ import annotations

import argparse
import os
import sys

from pymongo import MongoClient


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


def find_db(client: MongoClient) -> str:
    for db_name in client.list_database_names():
        if "btebresultrecords" in client[db_name].list_collection_names():
            return db_name
    raise SystemExit("ERROR: no database with 'btebresultrecords' found")


def report(db, keep_from: int) -> None:
    rec = db["btebresultrecords"]
    pipeline = [
        {"$group": {
            "_id": "$examYear",
            "count": {"$sum": 1},
            "avg": {"$avg": {"$bsonSize": "$$ROOT"}},
        }},
        {"$sort": {"_id": 1}},
    ]
    rows = list(rec.aggregate(pipeline))
    total = sum(r["count"] for r in rows)
    total_bytes = sum(r["count"] * r["avg"] for r in rows)
    keep_bytes = sum(r["count"] * r["avg"] for r in rows
                     if r["_id"] is not None and r["_id"] >= keep_from)
    print(f"{'year':>6} {'records':>12} {'~size':>12}")
    for r in rows:
        year = r["_id"] if r["_id"] is not None else "?"
        mark = "  KEEP" if (r["_id"] is not None and r["_id"] >= keep_from) else "  delete"
        if r["_id"] is None:
            mark = "  KEEP (year unknown)"
        print(f"{str(year):>6} {r['count']:>12,} {human(r['count'] * r['avg']):>12}{mark}")
    print(f"\ntotal now: {total:,} records, ~{human(total_bytes)} of record data")
    print(f"after deleting examYear < {keep_from}: "
          f"~{total - sum(r['count'] for r in rows if r['_id'] is not None and r['_id'] < keep_from):,} records, "
          f"~{human(keep_bytes)} of record data")
    print("(indexes add on top of this — the db_usage.py report shows the exact totals)")


def apply_delete(db, keep_from: int) -> None:
    rec = db["btebresultrecords"]
    before = rec.estimated_document_count()
    res = rec.delete_many({"examYear": {"$lt": keep_from, "$ne": None}})
    after = rec.estimated_document_count()
    print(f"deleted {res.deleted_count:,} records with examYear < {keep_from}")
    print(f"btebresultrecords: {before:,} -> {after:,}")
    # Remove result-file rows for the pruned years too? NO — the registry is
    # tiny and keeping it preserves the idempotent re-import path.
    print("\nKept the btebresultfiles registry so old years stay re-importable.")
    print("Run db_usage.py next to confirm the cluster is back under the quota.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true",
                    help="actually delete (default: report only)")
    ap.add_argument("--keep-from", type=int, default=2022,
                    help="delete records with examYear below this (default 2022)")
    args = ap.parse_args()

    root = os.path.dirname(os.path.abspath(__file__))
    env = {**load_env(os.path.join(root, "result_service", ".env")),
           **load_env(os.path.join(root, "..", "backend", ".env")),
           **os.environ}
    uri = (env.get("MONGODB_URI") or env.get("MONGO_URI")
           or env.get("RESULT_SERVICE_MONGO_URI") or "")
    if not uri:
        raise SystemExit("No Mongo URI found — set MONGODB_URI or put it in backend/.env")
    client = MongoClient(uri, serverSelectionTimeoutMS=15000)
    db = client[find_db(client)]

    if args.apply:
        apply_delete(db, args.keep_from)
    else:
        print("REPORT ONLY (nothing changed — pass --apply to delete)\n")
        report(db, args.keep_from)
    client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
