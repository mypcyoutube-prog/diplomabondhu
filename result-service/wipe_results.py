#!/usr/bin/env python3
"""Wipe ALL result data — records AND the file registry — for a clean re-import.

Per the owner's decision: every result record in the database is deleted, then
re-added from scratch via the official importers. The file registry
(btebresultfiles) is wiped too, otherwise the importers would see every book as
"already registered" and import nothing.

NEVER touched (kept intact on purpose):
  * bteb_subjects             — the full subject catalogue
  * btebnotices / btebsources / users / everything else

Both result collections are DROPPED (not emptied) — on Atlas M0 a drop reclaims
data + index space immediately, and the backend recreates the collections and
their indexes automatically on startup.

Usage:
    python wipe_results.py          # dry-run: shows counts, changes nothing
    python wipe_results.py --go     # actually drop both collections
"""

from __future__ import annotations

import argparse
from pathlib import Path

from pymongo import MongoClient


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
    ap = argparse.ArgumentParser(description="Drop ALL result records + file registry for a clean re-import")
    ap.add_argument("--go", action="store_true", help="actually drop (default: dry-run)")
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
    print(f"database: {db.name}")

    protected = {
        "bteb_subjects": db["bteb_subjects"].count_documents({}),
        "btebnotices": db["btebnotices"].count_documents({}),
    }
    targets = {
        "btebresultrecords": db["btebresultrecords"].count_documents({}),
        "btebresultfiles": db["btebresultfiles"].count_documents({}),
    }
    semester_gpas = db["btebresultrecords"].count_documents(
        {"semesterGpas": {"$exists": True, "$ne": {}}})

    print("\n-- KEPT (untouched) --")
    for name, n in protected.items():
        print(f"  {name:24s} {n:>9,} docs  (subject catalogue / notices — SAFE)")
    print("-- WILL BE DROPPED --")
    for name, n in targets.items():
        print(f"  {name:24s} {n:>9,} docs")
    print(f"  (including {semester_gpas:,} rows with semesterGpas maps)")

    if not args.go:
        print("\nDRY-RUN — nothing was dropped. Run again with --go to wipe all result data.")
        return 0

    data0, idx0 = dbstats_mb(db)
    print(f"\nbefore: data={data0:.0f}MB index={idx0:.0f}MB")
    for name in targets:
        db[name].drop()
        print(f"dropped collection: {name}")

    data1, idx1 = dbstats_mb(db)
    print(f"after:  data={data1:.0f}MB index={idx1:.0f}MB  (freed ~{data0 - data1:.0f}MB data + {idx0 - idx1:.0f}MB index)")
    print("\nNext steps:")
    print("  1. start the backend (npm run dev) — it recreates collections + indexes")
    print("  2. python import_missing_official.py --go --roll 712990")
    print("  3. python backfill_semester_gpas.py --roll 712990")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
