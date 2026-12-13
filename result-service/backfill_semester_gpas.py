#!/usr/bin/env python3
"""One-shot backfill: re-parse every registered result file with the CURRENT
parser from disk and write semesterGpas / examSemester (plus refreshed
extracted fields) straight into MongoDB.

Deliberately bypasses the Node backend and uvicorn — whatever code is on disk
is exactly what runs, so a stale server process can never silently drop the
new fields again.

Usage (from result-service/, after `git pull`):
    python backfill_semester_gpas.py --limit 3   # smoke test first
    python backfill_semester_gpas.py             # full run (~1 hour)

Safe to interrupt and re-run: files whose records already carry a gpa-map are
skipped (pass --force to redo everything). Nothing is deleted — only $set.
"""

import argparse
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pymongo import MongoClient, UpdateOne  # noqa: E402

from result_service.bteb_results_page import download_result_pdf  # noqa: E402
from result_service.parser import _looks_like_gpa_map, normalize_status, parse_pdf  # noqa: E402

DEFAULT_TOKEN = "change-me-shared-secret-with-result-service"

# Only fields the current parser legitimately re-extracts; 'type' on subject
# dicts is a parser-internal label and is stripped to match the DB contract.
_SUBJECT_KEYS = ("code", "name", "grade", "gpa")


@dataclass
class _Shim:
    """Minimal duck-typed stand-in for a discovered ResultPdf item."""
    url: str
    title: str = ""


def read_env_value(path: Path, key: str) -> str | None:
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def clean_subjects(subjects: list[dict]) -> list[dict]:
    return [{k: v for k, v in s.items() if k in _SUBJECT_KEYS} for s in (subjects or [])]


def main() -> int:
    ap = argparse.ArgumentParser(description="Backfill semesterGpas onto btebresultrecords")
    ap.add_argument("--limit", type=int, default=None, help="process at most N files (smoke test)")
    ap.add_argument("--force", action="store_true", help="re-parse files whose records already carry a gpa-map")
    ap.add_argument("--min-year", type=int, default=2025,
                    help="skip files whose examYear is below this (cumulative books, examYear unknown, are always kept; "
                         "pass --min-year 2023 to re-import pruned history)")
    args = ap.parse_args()

    # Fail FAST if the repo on disk is older than the gpa-map router fix.
    if not hasattr(_looks_like_gpa_map, "__call__"):
        print("ERROR: parser.py has no _looks_like_gpa_map — `git pull origin main` first!")
        return 1

    here = Path(__file__).resolve().parent
    mongo_uri = read_env_value(here.parent / "backend" / ".env", "MONGODB_URI")
    if not mongo_uri:
        print("ERROR: MONGODB_URI not found in ../backend/.env")
        return 1

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=15000)
    db = None
    for name in client.list_database_names():
        if "btebresultfiles" in client[name].list_collection_names():
            db = client[name]
            break
    if db is None:
        print("ERROR: no database with a 'btebresultfiles' collection found")
        return 1
    rec = db["btebresultrecords"]
    print(f"database: {db.name}")

    # Cumulative gpa-map books (examYear unknown) are always kept; dedicated
    # sheets older than the cutoff were pruned from the DB and must not be
    # silently re-imported here.
    files = list(db["btebresultfiles"].find(
        {"deletedAt": None, "sourceUrl": {"$nin": [None, ""]},
         "$or": [{"examYear": None}, {"examYear": {"$gte": args.min_year}}]},
        {"fileName": 1, "sourceUrl": 1, "examYear": 1, "semester": 1},
    ).sort("_id", 1))
    if args.limit:
        files = files[: args.limit]
    total = len(files)
    print(f"files to process: {total}")

    from result_service.bteb_monitor import BtebFetcher
    fetcher = BtebFetcher()

    done = skipped = failed = rows_written = maps_written = 0
    errors: list[str] = []
    started = time.time()
    for i, f in enumerate(files, 1):
        fid = f["_id"]
        name = f.get("fileName") or "(no name)"
        try:
            if not args.force and rec.count_documents(
                    {"resultFileId": fid, "semesterGpas": {"$exists": True, "$ne": {}}}, limit=1):
                skipped += 1
                print(f"[{i}/{total}] SKIP (map already backfilled): {name}", flush=True)
                continue

            data = download_result_pdf(fetcher, _Shim(url=f["sourceUrl"]))
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp.write(data)
                tmp_path = tmp.name
            try:
                result = parse_pdf(tmp_path, ocr=True)
            finally:
                Path(tmp_path).unlink(missing_ok=True)

            ops: list[UpdateOne] = []
            file_maps = 0
            for r in result.records:
                setd: dict = {"subjects": clean_subjects(r.subjects)}
                if r.semester_gpas:
                    setd["semesterGpas"] = r.semester_gpas
                    file_maps += 1
                if r.exam_semester:
                    setd["examSemester"] = int(r.exam_semester)
                st = normalize_status(r.status)
                if st:
                    setd["status"] = st
                if r.gpa is not None:
                    setd["gpa"] = r.gpa
                if r.cgpa is not None:
                    setd["cgpa"] = r.cgpa
                if r.name:
                    setd["name"] = r.name
                if r.institute:
                    setd["institute"] = r.institute
                if r.registration_no:
                    setd["registrationNo"] = r.registration_no
                ops.append(UpdateOne({"resultFileId": fid, "roll": r.roll}, {"$set": setd}, upsert=True))

            if ops:
                res = rec.bulk_write(ops, ordered=False)
                rows_written += len(ops)
                maps_written += file_maps
            done += 1
            mark = f"{file_maps} maps" if file_maps else "no gpa-map (regular sheet)"
            print(f"[{i}/{total}] {name}: {len(result.records)} rows ({mark})", flush=True)
        except KeyboardInterrupt:
            print("interrupted — re-run the same command to RESUME (done files are skipped)", flush=True)
            raise
        except Exception as exc:  # noqa: BLE001
            failed += 1
            errors.append(f"{name}: {exc}")
            print(f"[{i}/{total}] FAILED: {name}: {exc}", flush=True)

    mins = (time.time() - started) / 60
    print("\n==== BACKFILL SUMMARY ====")
    print(f"files: {total} | parsed: {done} | skipped: {skipped} | failed: {failed}")
    print(f"rows written: {rows_written:,} | gpa-map rows: {maps_written:,}")
    print(f"took {mins:.1f} min")
    for e in errors[:10]:
        print(f"  error: {e[:200]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
