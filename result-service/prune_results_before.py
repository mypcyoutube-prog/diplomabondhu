#!/usr/bin/env python3
"""Prune result records older than a cutoff year (default 2025).

The Atlas M0 free tier caps at 512 MB (uncompressed data + indexes) and the
full 2023+ history no longer fits. Per the product decision:

  * result RECORDS are kept only for exams from the cutoff year onwards;
  * CUMULATIVE gpa-map books (examYear unknown/null) are NEVER pruned — they
    carry every semester's GPA on one line and power the full marksheet;
  * the subject catalogue (btebsubjects) and the result-file registry are
    untouched, so pruned exams can always be re-imported later via
    `backfill_semester_gpas.py --min-year 2023`.

Usage:
    python prune_results_before.py             # dry-run: shows what would go
    python prune_results_before.py --go        # actually delete
    python prune_results_before.py --year 2024
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from pymongo import MongoClient

sys.path.insert(0, str(Path(__file__).resolve().parent))


def read_env_value(path: Path, key: str) -> str | None:
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def find_db(client: MongoClient):
    for name in client.list_database_names():
        if "btebresultfiles" in client[name].list_collection_names():
            return client[name]
    return None


def dbstats_mb(db) -> tuple[float, float]:
    s = db.command("dbstats")
    return s.get("dataSize", 0) / 1e6, s.get("indexSize", 0) / 1e6


def main() -> int:
    ap = argparse.ArgumentParser(description="Delete result records older than a cutoff year (default 2025)")
    ap.add_argument("--year", type=int, default=2025, help="keep records with examYear >= YEAR (default 2025)")
    ap.add_argument("--go", action="store_true", help="actually delete (default: dry-run)")
    args = ap.parse_args()

    here = Path(__file__).resolve().parent
    mongo_uri = read_env_value(here.parent / "backend" / ".env", "MONGODB_URI")
    if not mongo_uri:
        print("ERROR: MONGODB_URI not found in ../backend/.env")
        return 1

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=15000)
    db = find_db(client)
    if db is None:
        print("ERROR: no database with a 'btebresultfiles' collection found")
        return 1
    rec = db["btebresultrecords"]
    print(f"database: {db.name}  |  cutoff: keep examYear >= {args.year} (cumulative books always kept)")

    files = list(db["btebresultfiles"].find(
        {"deletedAt": None},
        {"fileName": 1, "examYear": 1, "curriculumSlug": 1},
    ))
    keep_ids, prune_ids = [], []
    for f in files:
        yr = f.get("examYear")
        (keep_ids if (yr is None or yr >= args.year) else prune_ids).append(f["_id"])

    print(f"files: {len(files)} total | kept (2025+ or cumulative): {len(keep_ids)} | pruned: {len(prune_ids)}")

    by_year: dict[int, int] = {}
    for f in files:
        if f["_id"] in prune_ids:
            by_year[f.get("examYear") or 0] = by_year.get(f.get("examYear") or 0, 0) + 1
    for yr in sorted(by_year):
        print(f"  pruned files examYear={yr}: {by_year[yr]}")

    prune_query = {"resultFileId": {"$in": prune_ids}} if prune_ids else {"_id": {"$exists": False}}
    n_records = rec.count_documents(prune_query)

    total, index_mb = None, None
    g = list(rec.aggregate([
        {"$sample": {"size": 5000}},
        {"$project": {"sz": {"$bsonSize": "$$ROOT"}}},
        {"$group": {"_id": None, "avg": {"$avg": "$sz"}}},
    ]))
    avg = g[0]["avg"] if g else 350.0

    print(f"\nRECORDS to delete: {n_records:,}  (~{n_records * avg / 1e6:.0f} MB expected)")
    if not args.go:
        print("\nDRY-RUN — nothing was deleted. Run again with --go to delete these records.")
        return 0

    data0, idx0 = dbstats_mb(db)
    print(f"before: data={data0:.0f}MB index={idx0:.0f}MB")
    t0 = time.time()
    res = rec.delete_many(prune_query)
    print(f"deleted: {res.deleted_count:,} records in {time.time() - t0:.0f}s")

    # Safety net: any stray record stamped with an older examYear whose file
    # metadata was missing.
    stray = rec.delete_many({"examYear": {"$lt": args.year, "$ne": None}})
    if stray.deleted_count:
        print(f"deleted stray old-year records: {stray.deleted_count:,}")

    data1, idx1 = dbstats_mb(db)
    print(f"after:  data={data1:.0f}MB index={idx1:.0f}MB  (freed ~{data0 - data1:.0f}MB + {idx0 - idx1:.0f}MB index)")
    print(f"records remaining: {rec.estimated_document_count():,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
