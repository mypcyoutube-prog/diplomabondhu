#!/usr/bin/env python3
"""Zero-miss importer: walk the OFFICIAL BTEB results page (including every
linked Google Drive folder, recursively — exactly like the deep scan), compare
every discovered result PDF against what is already registered in MongoDB, and
import anything missing (2023+) through the production ingest API.

Why: the deep scan's gazette probe historically skipped some valid result
books (e.g. the cumulative "RESULT_7th_2022_Regulation.pdf" 2022-probidhan
batch books), so entire batches lacked semesters 5-8. This script closes that
gap for ALL curricula, not just Diploma in Engineering.

Safety:
  * default is DRY-RUN — prints what is missing, changes nothing
  * --go performs the import (backend must be running on :4100)
  * only PDFs that actually parse into student records are registered
  * registration is idempotent (sha256|sourceUrl) and record ingest upserts,
    so re-running is always safe
  * files whose title has no parseable exam year are LISTED but never imported
    silently (pass --allow-unknown-year to include them)

Usage (from result-service/):
    python import_missing_official.py            # dry-run: shows missing list
    python import_missing_official.py --go       # import everything missing (2023+)
    python import_missing_official.py --go --roll 712990
"""

import argparse
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx  # noqa: E402
from pymongo import MongoClient  # noqa: E402

from import_local_pdf import clean_subjects, sha256_of  # noqa: E402
from result_service.bteb_monitor import BtebFetcher  # noqa: E402
from result_service.bteb_results_page import (  # noqa: E402
    download_result_pdf, discover_result_pdfs, parse_gazette_title)
from result_service.parser import normalize_status, parse_pdf  # noqa: E402

DEFAULT_BASE_URL = "http://127.0.0.1:4100"
DEFAULT_TOKEN = "change-me-shared-secret-with-result-service"
BATCH_SIZE = 500
MIN_YEAR = 2025  # result records are only kept for 2025+ (Atlas M0 quota); use --min-year to override


def read_env_value(path: Path, key: str) -> str | None:
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def drive_id_of(url: str) -> str | None:
    m = __import__("re").search(r"file/d/([A-Za-z0-9_-]{10,})", url or "")
    return m.group(1) if m else None


def find_db(mongo_uri: str):
    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=15000)
    for name in client.list_database_names():
        probe = client[name]
        if "btebresultfiles" in probe.list_collection_names():
            print(f"database: {name}")
            return client, probe
    print("ERROR: no database with a btebresultfiles collection")
    sys.exit(1)


def main() -> int:
    ap = argparse.ArgumentParser(description="Import result PDFs missing from the DB (official page, 2023+)")
    ap.add_argument("--go", action="store_true", help="actually import (default: dry-run)")
    ap.add_argument("--roll", default=None, help="highlight this roll in per-file summaries")
    ap.add_argument("--min-year", type=int, default=MIN_YEAR)
    ap.add_argument("--allow-unknown-year", action="store_true",
                    help="also import files whose title has no parseable exam year")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL)
    ap.add_argument("--token", default=DEFAULT_TOKEN)
    args = ap.parse_args()

    here = Path(__file__).resolve().parent
    mongo_uri = read_env_value(here.parent / "backend" / ".env", "MONGODB_URI")
    if not mongo_uri:
        print("ERROR: MONGODB_URI not found in ../backend/.env")
        return 1
    client, db = find_db(mongo_uri)

    print("walking the official BTEB results page + all linked Drive folders (depth 6)...")
    fetcher = BtebFetcher()
    items = discover_result_pdfs(fetcher, max_depth=6, progress=lambda msg: print(f"  [walk] {msg}"))
    print(f"discovered: {len(items)} candidate PDFs")

    registered_ids = set()
    for f in db["btebresultfiles"].find({"deletedAt": None, "sourceUrl": {"$nin": [None, ""]}},
                                        {"sourceUrl": 1}):
        did = drive_id_of(f["sourceUrl"])
        if did:
            registered_ids.add(did)
        else:
            registered_ids.add(f["sourceUrl"].strip())
    print(f"already registered: {len(registered_ids)} files")

    missing, unknown_year, failed_urls = [], [], []
    for it in items:
        did = drive_id_of(it.url) or it.url
        if did in registered_ids:
            continue
        meta = parse_gazette_title(it.title)
        year = meta.get("examYear")
        if year is None:
            unknown_year.append(it)
            continue
        if year < args.min_year:
            continue
        missing.append((it, meta))

    print(f"\n==== MISSING ({len(missing)} files, {args.min_year}+) ====")
    for it, meta in missing:
        print(f"  [{meta.get('examYear')}] sem={meta.get('semester')} "
              f"cur={meta.get('curriculumSlug')}  {it.title[:80]}")
    if unknown_year:
        print(f"\n==== UNKNOWN YEAR ({len(unknown_year)}) — listed, NOT imported ====")
        for it in unknown_year[:20]:
            print(f"  {it.title[:90]}")
        if len(unknown_year) > 20:
            print(f"  ... and {len(unknown_year) - 20} more")

    if not args.go:
        print("\nDRY-RUN — nothing was changed. Run with --go to import these files.")
        return 0

    if not missing and not (args.allow_unknown_year and unknown_year):
        print("nothing missing — database is complete")
        return 0

    targets = list(missing)
    if args.allow_unknown_year:
        targets += [(it, parse_gazette_title(it.title)) for it in unknown_year]

    api = httpx.Client(timeout=120.0)
    headers = {"Authorization": f"Bearer {args.token}"}
    total_maps = 0
    for idx, (it, meta) in enumerate(targets, 1):
        label = (meta.get("fileName") or it.title)[:70]
        try:
            print(f"\n[{idx}/{len(targets)}] {label}")
            data = download_result_pdf(fetcher, it)
            print(f"  downloaded {len(data):,} bytes")
            if data[:5] != b"%PDF-":
                print("  SKIP: not a PDF")
                failed_urls.append((it.url, "not a PDF"))
                continue
            tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
            try:
                tmp.write(data)
                tmp.close()
                parse_result = parse_pdf(tmp.name, ocr=True)
            finally:
                try:
                    Path(tmp.name).unlink()
                except OSError:
                    pass
            records = parse_result.records
            maps = sum(1 for r in records if r.semester_gpas)
            total_maps += maps
            print(f"  parsed: {len(records):,} records, {maps:,} with semesterGpas")
            if args.roll:
                for r in records:
                    if r.roll == args.roll:
                        print(f"  [{args.roll}] status={normalize_status(r.status)} gpa={r.gpa}"
                              f" map={r.semester_gpas}")
            if not records:
                print("  SKIP: 0 student records (notice letter / not a result book) — not registered")
                continue

            reg_payload = {
                "sourceUrl": it.url,
                "sha256": sha256_of(data),
                "fileName": (meta.get("fileName") or it.title)[:300],
                **({"curriculumSlug": meta["curriculumSlug"]} if meta.get("curriculumSlug") else {}),
                **({"examYear": meta["examYear"]} if meta.get("examYear") else {}),
                **({"semester": meta["semester"]} if meta.get("semester") else {}),
            }
            resp = api.post(f"{args.base_url}/api/v1/bteb/ingest/result-file",
                            json=reg_payload, headers=headers)
            resp.raise_for_status()
            reg = resp.json().get("data", {})
            file_id = reg.get("resultFileId", "")
            print(f"  registered: action={reg.get('action')} resultFileId={file_id}")
            if not file_id:
                failed_urls.append((it.url, "no resultFileId"))
                continue
            api.post(f"{args.base_url}/api/v1/bteb/ingest/result-file/{file_id}/status",
                     json={"status": "processing"}, headers=headers)

            inserted = duplicates = 0
            for start in range(0, len(records), BATCH_SIZE):
                batch = []
                for rec in records[start:start + BATCH_SIZE]:
                    status = normalize_status(rec.status)
                    batch.append({
                        "resultFileId": file_id,
                        "roll": rec.roll,
                        **({"gpa": rec.gpa} if rec.gpa is not None else {}),
                        **({"cgpa": rec.cgpa} if rec.cgpa is not None else {}),
                        **({"registrationNo": rec.registration_no} if rec.registration_no else {}),
                        **({"name": rec.name} if rec.name else {}),
                        **({"institute": rec.institute} if rec.institute else {}),
                        **({"status": status} if status else {}),
                        **({"semesterGpas": rec.semester_gpas} if rec.semester_gpas else {}),
                        **({"examSemester": rec.exam_semester} if rec.exam_semester else {}),
                        "subjects": clean_subjects(rec.subjects or []),
                    })
                resp = api.post(f"{args.base_url}/api/v1/bteb/ingest/records",
                                json={"records": batch}, headers=headers)
                resp.raise_for_status()
                d = resp.json().get("data", {})
                inserted += int(d.get("inserted", 0))
                duplicates += int(d.get("duplicates", 0))

            api.post(f"{args.base_url}/api/v1/bteb/ingest/result-file/{file_id}/status",
                     json={"status": "processed", "recordCount": len(records)}, headers=headers)
            print(f"  DONE: {len(records):,} rows (ins+{inserted:,} dup+{duplicates:,})")
        except KeyboardInterrupt:
            print("\ninterrupted — re-run the same command to resume (already-imported files are skipped)")
            return 1
        except Exception as exc:
            print(f"  FAILED: {str(exc)[:200]}")
            failed_urls.append((it.url, str(exc)[:200]))
            continue
        time.sleep(1.0)  # be polite to Drive

    print("\n==== IMPORT SUMMARY ====")
    print(f"files processed: {len(targets)} | total semesterGpas rows: {total_maps:,}")
    if failed_urls:
        print(f"failed ({len(failed_urls)}):")
        for url, err in failed_urls:
            print(f"  {url[:80]} → {err[:120]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
