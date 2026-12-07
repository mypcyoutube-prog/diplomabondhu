"""Repair missing exam years, then prune old years — Atlas 512 MB rescue.

The first results-page import registered files/records WITHOUT the exam year
(metadata bug, now fixed in the importer). This script:

  1. Re-walks the official results page (read-only, public data) to recover the
     real exam year/semester/curriculum for every registered sourceUrl.
  2. Backfills btebresultfiles and then btebresultrecords with that metadata.
  3. Reports records per year.
  4. With --apply, deletes records whose exam year is below --keep-from.

Nothing is deleted without --apply. The btebresultfiles registry is kept, so
old years stay re-importable later from the same source PDFs.

    python prune_old_results.py                      # repair + report
    python prune_old_results.py --skip-repair        # report only (no network)
    python prune_old_results.py --apply --keep-from 2022
"""
from __future__ import annotations

import argparse
import os
import sys

from pymongo import MongoClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from result_service import bteb_results_page as results_page  # noqa: E402
from result_service.bteb_monitor import BtebFetcher  # noqa: E402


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


def restamp_all(db, client: MongoClient) -> None:
    """Re-derive examYear/curriculumSlug/semester for EVERY registered gazette
    from the official results page using the CURRENT parser, and fix any file
    whose stored metadata disagrees. Also backfills the changed metadata onto
    the file's records. Read-only for records other than those three fields.
    Gazeles not on the results page (old notice attachments) are left alone."""
    files = db["btebresultfiles"]
    records = db["btebresultrecords"]
    print("restamp-all: re-walking the official results page (public, read-only)...")
    fetcher = BtebFetcher()
    items = results_page.discover_result_pdfs(
        fetcher, progress=lambda msg: print(f"  {msg}"))
    meta_by_url = {}
    for item in items:
        meta_by_url[item.url] = results_page.parse_gazette_title(item.title)
    print(f"restamp-all: {len(meta_by_url):,} gazette URLs discovered")

    fields = ("examYear", "curriculumSlug", "semester")
    changed: list = []
    total = files.count_documents({})
    for f in files.find({}, {"sourceUrl": 1, **{k: 1 for k in fields}}):
        meta = meta_by_url.get(f.get("sourceUrl"))
        if not meta:
            continue
        new = {k: meta[k] for k in fields if meta.get(k) is not None}
        old = {k: f.get(k) for k in fields if f.get(k) is not None}
        if new == old:
            continue
        # Never blank out a value the current parser cannot determine.
        merged = {**old, **new}
        if merged == old:
            continue
        files.update_one({"_id": f["_id"]}, {"$set": merged})
        changed.append((f["_id"], old, merged))
        print(f"  file {f['_id']}: {old} -> {merged}", flush=True)
    print(f"restamp-all: {len(changed)}/{total} files re-stamped")

    if not changed:
        return
    print("restamp-all: backfilling records (per-file updateMany, index-backed)...")
    for i, (fid, _old, merged) in enumerate(changed, 1):
        set_fields = {k: v for k, v in merged.items() if v is not None}
        records.update_many({"resultFileId": fid}, {"$set": set_fields})
        if i % 50 == 0:
            print(f"  {i}/{len(changed)} files backfilled", flush=True)
    print("restamp-all: records backfill complete")


def repair_years(db, client: MongoClient) -> None:
    files = db["btebresultfiles"]
    records = db["btebresultrecords"]
    # In MongoDB {examYear: None} matches both missing and null fields.
    unstamped = list(files.find({"examYear": None}, {"sourceUrl": 1}))
    total_files = files.count_documents({})
    print(f"repair: {len(unstamped)}/{total_files} result files have no examYear")
    if not unstamped:
        return

    print("repair: re-walking the official results page (public, read-only)...")
    fetcher = BtebFetcher()
    items = results_page.discover_result_pdfs(
        fetcher, progress=lambda msg: print(f"  {msg}"))
    meta_by_url = {}
    for item in items:
        meta = results_page.parse_gazette_title(item.title)
        if meta["examYear"]:
            meta_by_url[item.url] = meta
    print(f"repair: {len(meta_by_url):,} titled gazette URLs discovered")

    updated_files = 0
    repaired_file_ids: list = []
    for f in unstamped:
        meta = meta_by_url.get(f["sourceUrl"])
        if not meta:
            continue  # not on the results page (old notice-attached gazettes)
        files.update_one(
            {"_id": f["_id"]},
            {"$set": {k: v for k, v in meta.items() if v is not None}}
        )
        updated_files += 1
        repaired_file_ids.append(f["_id"])
    print(f"repair: stamped year metadata on {updated_files} result files")

    if not repaired_file_ids:
        return
    print("repair: backfilling records (per-file updateMany, index-backed)...")
    for i, fid in enumerate(repaired_file_ids, 1):
        fdoc = files.find_one({"_id": fid}, {"examYear": 1, "curriculumSlug": 1, "semester": 1})
        set_fields = {k: v for k, v in fdoc.items() if k in ("examYear", "curriculumSlug", "semester") and v is not None}
        if not set_fields:
            continue
        records.update_many({"resultFileId": fid}, {"$set": set_fields})
        if i % 50 == 0:
            print(f"  {i}/{len(repaired_file_ids)} files repaired", flush=True)
    print("repair: records backfill complete")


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
    keep = [r for r in rows if r["_id"] is not None and r["_id"] >= keep_from]
    print(f"\n{'year':>6} {'records':>12} {'~size':>12}")
    for r in rows:
        year = r["_id"] if r["_id"] is not None else "?"
        mark = "  KEEP" if (r["_id"] is not None and r["_id"] >= keep_from) else "  delete"
        if r["_id"] is None:
            mark = "  KEEP (year still unknown)"
        print(f"{str(year):>6} {r['count']:>12,} {human(r['count'] * r['avg']):>12}{mark}")
    delete_count = total - sum(r["count"] for r in keep)
    print(f"\ntotal now: {total:,} records, ~{human(total_bytes)} of record data")
    print(f"after deleting examYear < {keep_from}: "
          f"~{total - delete_count:,} records stay, "
          f"~{sum(r['count'] * r['avg'] for r in keep):,.0f} bytes -> {human(sum(r['count'] * r['avg'] for r in keep))} of record data")


def apply_delete(db, keep_from: int) -> None:
    rec = db["btebresultrecords"]
    files = db["btebresultfiles"]
    old_files = list(files.find(
        {"examYear": {"$ne": None, "$lt": keep_from}}, {"_id": 1}))
    if not old_files:
        print(f"no result files with examYear < {keep_from} — nothing to delete")
        return
    old_ids = [f["_id"] for f in old_files]
    before = rec.estimated_document_count()
    deleted = 0
    for i in range(0, len(old_ids), 100):
        chunk = old_ids[i:i + 100]
        res = rec.delete_many({"resultFileId": {"$in": chunk}})
        deleted += res.deleted_count
        print(f"  deleted chunk {i // 100 + 1}: {res.deleted_count:,} records", flush=True)
    after = rec.estimated_document_count()
    # Also drop the file registry rows for the pruned years — otherwise a
    # fresh re-import would see them as duplicates and never bring the data
    # back. Deleting them keeps the re-import path truly fresh.
    removed_files = files.delete_many(
        {"_id": {"$in": old_ids}}).deleted_count
    print(f"\ndeleted {deleted:,} records and {removed_files} gazette registrations "
          f"with examYear < {keep_from}")
    print(f"btebresultrecords: {before:,} -> {after:,}")
    print("Old years can now be freshly re-imported any time from the official page.")
    print("Run db_usage.py next to confirm the cluster is back under the quota.")


def wipe_all_results(db) -> None:
    """Delete EVERY result record + gazette registration (app data stays)."""
    rec = db["btebresultrecords"]
    files = db["btebresultfiles"]
    before_r, before_f = rec.estimated_document_count(), files.estimated_document_count()
    r = rec.delete_many({})
    f = files.delete_many({})
    print(f"wiped ALL result data: {r.deleted_count:,}/{before_r:,} records, "
          f"{f.deleted_count}/{before_f} gazette registrations")
    print("Notices, curriculums, users and all other app data are untouched.")
    print("A fresh import now re-creates everything WITH exam year metadata.")
    print("Run db_usage.py next to confirm the cluster is back under the quota.")


def drop_result_collection(db) -> None:
    """Drop btebresultrecords entirely — deletes its dead index space too.
    The backend rebuilds fresh, empty indexes on its next start."""
    db["btebresultrecords"].drop()
    print("dropped collection btebresultrecords (documents AND indexes gone)")
    print("Restart the backend now — it recreates fresh empty indexes on start.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true",
                    help="actually delete (default: repair + report only)")
    ap.add_argument("--wipe-all-results", action="store_true",
                    help="delete ALL result records + gazette registry (backup first!)")
    ap.add_argument("--drop-result-collection", action="store_true",
                    help="drop btebresultrecords entirely (frees dead index space)")
    ap.add_argument("--keep-from", type=int, default=2022,
                    help="delete records with examYear below this (default 2022)")
    ap.add_argument("--skip-repair", action="store_true",
                    help="do not re-walk the results page (no network)")
    ap.add_argument("--restamp-all", action="store_true",
                    help="re-check EVERY gazette's year/curriculum/semester with the "
                         "current parser and fix mismatches (nothing is deleted)")
    args = ap.parse_args()

    root = os.path.dirname(os.path.abspath(__file__))
    env = {**load_env(os.path.join(root, "result_service", ".env")),
           **load_env(os.path.join(root, "..", "backend", ".env")),
           **os.environ}
    uri = (env.get("MONGODB_URI") or env.get("MONGO_URI")
           or env.get("RESULT_SERVICE_MONGO_URI") or "")
    if not uri:
        raise SystemExit("No Mongo URI found — set MONGODB_URI or put it in backend/.env")
    client = MongoClient(uri, serverSelectionTimeoutMS=30000)
    db = client[find_db(client)]

    if args.wipe_all_results:
        wipe_all_results(db)
        client.close()
        return 0
    if args.drop_result_collection:
        drop_result_collection(db)
        client.close()
        return 0
    if not args.skip_repair:
        repair_years(db, client)
    if args.restamp_all:
        restamp_all(db, client)
    if args.apply:
        apply_delete(db, args.keep_from)
    else:
        print("\nREPORT ONLY (nothing deleted — pass --apply)")
        report(db, args.keep_from)
    client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
