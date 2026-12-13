#!/usr/bin/env python3
"""Trim the result database down to the LATEST published batch.

If the full 2025+ import ran WITHOUT the --match scope filter, every batch
published since 2025 is in the database. This script enforces the decided
scope ("only the latest batch + its board-challenge gazettes"):

  * walks the official results page (same discovery as the importer)
  * KEEPS every registered file whose title matches a --match pattern
  * for every OTHER registered 2025+ file: deletes its student records and
    marks the file excluded (status failed, recordCount 0, warning
    "excluded: ..."). The file doc STAYS registered (deletedAt untouched),
    so the auto-monitor's registered-URL pre-check keeps skipping it forever.
  * inserts an excluded placeholder for 2025+ page items that never made it
    into the database (e.g. the board's broken Oracle PDFs) so the monitor
    never retries them either

Safety:
  * DRY-RUN by default — prints what would happen, changes nothing
  * --go applies
  * files registered from other sources that the walk cannot match to a
    results-page item are LEFT UNTOUCHED and listed

Usage (from result-service/):
    python keep_latest_batch.py --match "Held in August-September, 2026" ...
    python keep_latest_batch.py --go --match "Held in August-September, 2026" ...
"""

import argparse
import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bson import ObjectId  # noqa: E402
from pymongo import MongoClient  # noqa: E402

from import_missing_official import (  # noqa: E402
    EXCLUDED_WARNING, drive_id_of, find_db, read_env_value)
from result_service.bteb_results_page import (  # noqa: E402
    discover_result_pdfs, parse_gazette_title)
from result_service.bteb_monitor import BtebFetcher  # noqa: E402

MIN_YEAR = 2025


def main() -> int:
    ap = argparse.ArgumentParser(description="Keep only the latest result batch; exclude the rest")
    ap.add_argument("--go", action="store_true", help="apply (default: dry-run)")
    ap.add_argument("--match", action="append", default=[], metavar="TEXT",
                    help="KEEP files whose title contains TEXT (case-insensitive); "
                         "repeatable, ANY pattern matches")
    ap.add_argument("--min-year", type=int, default=MIN_YEAR)
    args = ap.parse_args()

    if not args.match:
        print("ERROR: at least one --match pattern is required (otherwise nothing would be kept)")
        return 1

    def title_matches(title: str) -> bool:
        text = (title or "").lower()
        return any(p.lower() in text for p in args.match)

    here = Path(__file__).resolve().parent
    mongo_uri = read_env_value(here.parent / "backend" / ".env", "MONGODB_URI")
    if not mongo_uri:
        print("ERROR: MONGODB_URI not found in ../backend/.env")
        return 1
    client, db = find_db(mongo_uri)

    print("walking the official BTEB results page + all linked Drive folders (depth 6)...")
    items = discover_result_pdfs(BtebFetcher(), max_depth=6,
                                 progress=lambda msg: print(f"  [walk] {msg}"))
    by_key = {drive_id_of(it.url) or it.url: (it, parse_gazette_title(it.title)) for it in items}
    print(f"discovered: {len(items)} candidate PDFs")

    files_coll, records_coll = db["btebresultfiles"], db["btebresultrecords"]
    registered = list(files_coll.find({"deletedAt": None,
                                       "sourceUrl": {"$exists": True, "$nin": [None, ""]}}))
    print(f"registered: {len(registered)} files")

    keep, trim, untouched = [], [], []
    for f in registered:
        key = drive_id_of(f["sourceUrl"]) or f["sourceUrl"].strip()
        hit = by_key.get(key)
        if hit is None:
            untouched.append(f)  # registered from another source — never touch
            continue
        item, meta = hit
        year = meta.get("examYear")
        if year is not None and year >= args.min_year and not title_matches(item.title):
            trim.append(f)
        else:
            keep.append(f)

    print(f"\n==== KEEP ({len(keep)} files) ====")
    for f in keep:
        print(f"  {f.get('fileName') or f['sourceUrl'][:80]}")
    print(f"\n==== TRIM — records deleted + marked excluded ({len(trim)} files) ====")
    for f in trim:
        print(f"  {f.get('fileName') or f['sourceUrl'][:80]}")
    if untouched:
        print(f"\n==== UNTOUCHED — not found on the results page ({len(untouched)} files) ====")
        for f in untouched:
            print(f"  {f.get('fileName') or f['sourceUrl'][:80]}")

    # 2025+ page items that are NOT registered and NOT part of the latest batch
    # (broken PDFs that failed to parse, etc.) → excluded placeholders so the
    # auto-monitor never retries them.
    registered_keys = {drive_id_of(f["sourceUrl"]) or f["sourceUrl"].strip() for f in registered}
    placeholders = []
    for it in items:
        key = drive_id_of(it.url) or it.url
        if key in registered_keys:
            continue
        meta = parse_gazette_title(it.title)
        year = meta.get("examYear")
        if year is None or year < args.min_year or title_matches(it.title):
            continue
        placeholders.append((it, meta))
    if placeholders:
        print(f"\n==== PLACEHOLDER — never imported, mark excluded ({len(placeholders)} files) ====")
        for it, meta in placeholders:
            print(f"  {(meta.get('fileName') or it.title)[:80]}")

    if not args.go:
        print("\nDRY-RUN — nothing was changed. Run again with --go to apply.")
        return 0

    now = datetime.now(timezone.utc)
    total_records = 0
    print(f"\ntrimming {len(trim)} files...")
    for f in trim:
        res = records_coll.delete_many({"resultFileId": ObjectId(str(f["_id"]))})
        total_records += res.deleted_count
        files_coll.update_one(
            {"_id": f["_id"], "deletedAt": None},
            {"$set": {"status": "failed", "recordCount": 0, "updatedAt": now},
             "$addToSet": {"warnings": EXCLUDED_WARNING}})
    print(f"deleted records: {total_records:,} | files marked excluded: {len(trim)}")

    for it, meta in placeholders:
        files_coll.update_one(
            {"sourceUrl": it.url},
            {"$setOnInsert": {
                "sourceUrl": it.url,
                "sha256": hashlib.sha256(it.url.encode("utf-8")).hexdigest(),
                "fileName": (meta.get("fileName") or it.title)[:300],
                "resultType": "other",
                "status": "failed",
                "recordCount": 0,
                "warnings": [EXCLUDED_WARNING],
                **({"curriculumSlug": meta["curriculumSlug"]} if meta.get("curriculumSlug") else {}),
                **({"examYear": meta["examYear"]} if meta.get("examYear") else {}),
                **({"semester": meta["semester"]} if meta.get("semester") else {}),
                "deletedAt": None,
                "createdAt": now, "updatedAt": now,
            }},
            upsert=True)
    print(f"excluded placeholders created: {len(placeholders)}")

    s = db.command("dbstats")
    print(f"\ndata={s['dataSize']/1e6:.0f}MB index={s['indexSize']/1e6:.0f}MB")
    print("NOTE: MongoDB frees disk space lazily — the reported dataSize drops now,")
    print("storage reuse happens in the background (nothing to do).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
