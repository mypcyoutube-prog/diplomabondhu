#!/usr/bin/env python3
"""Import ONE local PDF (e.g. manually downloaded from the BTEB results page)
through the exact production pipeline: register via the Node ingest API, parse
with the CURRENT parser on disk, then bulk-ingest the student records — so
semesterGpas / examSemester flow into MongoDB exactly like automatic imports.

Why this exists: some officially published books (e.g. the cumulative
"RESULT_7th_2022_Regulation.pdf" gpa-map book) were never registered by the
deep scan, so their semesterGpas never reached the DB even after backfill.
Downloading that one PDF and running this script fixes the gap without
touching any server code.

Usage (from result-service/, with the backend running on :4100):
    python import_local_pdf.py "RESULT_7th_2022_Regulation.pdf" --roll 712990
    python import_local_pdf.py book.pdf --curriculum diploma-in-engineering --semester 7 --exam-year 2025

Metadata (curriculum/semester/year) is inferred from the file name when
possible and can be overridden with flags. Re-running is safe: registration is
idempotent by sha256 and record ingest upserts on {resultFileId, roll}.
"""

import argparse
import hashlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx  # noqa: E402

from result_service.parser import _looks_like_gpa_map, normalize_status, parse_pdf  # noqa: E402

DEFAULT_BASE_URL = "http://127.0.0.1:4100"
DEFAULT_TOKEN = "change-me-shared-secret-with-result-service"
BATCH_SIZE = 500
_SUBJECT_KEYS = ("code", "name", "grade", "gpa")

_CURRICULUM_HINTS = [
    ("textile", "diploma-in-textile"),
    ("agri", "diploma-in-agriculture"),
    ("fish", "diploma-in-fisheries"),
    ("live", "diploma-in-livestock"),
    ("forest", "diploma-in-forestry"),
    ("tour", "diploma-in-tourism"),
    ("marine", "diploma-in-marine-trade"),
]


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def clean_subjects(subjects: list[dict]) -> list[dict]:
    return [{k: v for k, v in s.items() if k in _SUBJECT_KEYS} for s in (subjects or [])]


def infer_metadata(file_name: str) -> dict:
    name = file_name.lower()
    curriculum = "diploma-in-engineering"
    for hint, slug in _CURRICULUM_HINTS:
        if hint in name:
            curriculum = slug
            break
    semester = None
    m = re.search(r"(\d{1,2})(?:th|st|nd|rd)", name)
    if m:
        semester = int(m.group(1))
    exam_year = None
    m = re.search(r"(20[0-9]{2})", name)
    if m:
        exam_year = int(m.group(1))
    return {"curriculumSlug": curriculum, "semester": semester, "examYear": exam_year}


def main() -> int:
    ap = argparse.ArgumentParser(description="Import one local result PDF through the production ingest API")
    ap.add_argument("pdf_path", help="path to the downloaded PDF")
    ap.add_argument("--roll", default=None, help="highlight this roll in the summary (e.g. 712990)")
    ap.add_argument("--curriculum", default=None, help="override curriculumSlug")
    ap.add_argument("--semester", type=int, default=None, help="override semester")
    ap.add_argument("--exam-year", type=int, default=None, help="override examYear")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL, help="backend base URL")
    ap.add_argument("--token", default=DEFAULT_TOKEN, help="shared ingest token")
    args = ap.parse_args()

    path = Path(args.pdf_path)
    if not path.is_file():
        print(f"ERROR: file not found: {path}")
        return 1

    if not hasattr(_looks_like_gpa_map, "__call__"):
        print("ERROR: parser.py has no _looks_like_gpa_map — `git pull origin main` first!")
        return 1

    data = path.read_bytes()
    if data[:5] != b"%PDF-":
        print("ERROR: not a PDF file")
        return 1
    sha = sha256_of(data)
    print(f"file: {path.name}  ({len(data):,} bytes, sha256 {sha[:12]}...)")

    meta = infer_metadata(path.name)
    if args.curriculum:
        meta["curriculumSlug"] = args.curriculum
    if args.semester:
        meta["semester"] = args.semester
    if args.exam_year:
        meta["examYear"] = args.exam_year
    print(f"metadata: {meta}")

    print("parsing (current on-disk parser)...")
    parse_result = parse_pdf(str(path), ocr=True)
    records = parse_result.records
    map_rows = [r for r in records if r.semester_gpas]
    print(f"parsed: {len(records):,} records, {len(map_rows):,} with semesterGpas"
          f" | warnings: {len(parse_result.warnings)}")
    for w in parse_result.warnings[:3]:
        print("  warn:", w[:150])
    if args.roll:
        for r in records:
            if r.roll == args.roll:
                print(f"  [{args.roll}] status={normalize_status(r.status)} gpa={r.gpa}"
                      f" examSemester={r.exam_semester} map={r.semester_gpas}"
                      f" subs={[s.get('code') for s in (r.subjects or [])]}")
    if not records:
        print("ERROR: parser extracted 0 records — send this output to the developer")
        return 1

    client = httpx.Client(timeout=60.0)
    headers = {"Authorization": f"Bearer {args.token}"}

    # 1) Register (idempotent by sha256|sourceUrl) → resultFileId
    reg_payload = {
        "sourceUrl": f"local://{path.name}",
        "sha256": sha,
        "fileName": path.name[:300],
        "curriculumSlug": meta["curriculumSlug"],
        **({"examYear": meta["examYear"]} if meta["examYear"] else {}),
        **({"semester": meta["semester"]} if meta["semester"] else {}),
    }
    resp = client.post(f"{args.base_url}/api/v1/bteb/ingest/result-file",
                       json=reg_payload, headers=headers)
    resp.raise_for_status()
    reg = resp.json().get("data", {})
    action, file_id = reg.get("action", "?"), reg.get("resultFileId", "")
    print(f"registered: action={action} resultFileId={file_id}")
    if not file_id:
        print("ERROR: backend returned no resultFileId")
        return 1

    # 2) Mark processing, then ingest records in batches
    try:
        client.post(f"{args.base_url}/api/v1/bteb/ingest/result-file/{file_id}/status",
                    json={"status": "processing"}, headers=headers)
    except Exception:
        pass

    inserted = duplicates = invalid = 0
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
        resp = client.post(f"{args.base_url}/api/v1/bteb/ingest/records",
                           json={"records": batch}, headers=headers)
        resp.raise_for_status()
        d = resp.json().get("data", {})
        inserted += int(d.get("inserted", 0))
        duplicates += int(d.get("duplicates", 0))
        invalid += int(d.get("invalidFileRefs", 0))
        print(f"  ingested {min(start + BATCH_SIZE, len(records)):,}/{len(records):,}"
              f" (ins+{d.get('inserted', 0)} dup+{d.get('duplicates', 0)})")

    # 3) Final file status
    status_payload = {"status": "processed" if records else "failed",
                      "recordCount": len(records)}
    if not records:
        status_payload["error"] = "; ".join(parse_result.warnings[:3]) or "parsed 0 records"
    try:
        client.post(f"{args.base_url}/api/v1/bteb/ingest/result-file/{file_id}/status",
                    json=status_payload, headers=headers)
    except Exception:
        pass

    print("==== SUMMARY ====")
    print(f"records: {len(records):,} | inserted: {inserted:,} | duplicates: {duplicates:,}"
          f" | invalidFileRefs: {invalid}")
    print(f"semesterGpas rows: {len(map_rows):,}")
    if args.roll:
        hit = any(r.roll == args.roll for r in records)
        print(f"roll {args.roll}: {'FOUND in this PDF' if hit else 'NOT in this PDF'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
