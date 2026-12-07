"""One-command BTEB deep-scan import runner.

Zero manual steps: reads Mongo credentials from ../backend/.env itself,
creates a deep-scan import job directly in the DB, triggers the Python
service, watches progress, and at the end prints the summary plus the
result lookup for a roll number.

Usage (from the result-service folder):
    python run_deep_scan.py
    python run_deep_scan.py --roll 712990
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from pymongo import MongoClient

POLL_SECONDS = 15
DEFAULT_SERVICE = "http://127.0.0.1:8300"
DEFAULT_TOKEN = "change-me-shared-secret-with-result-service"


def _out(text: str) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # pragma: no cover - very old Pythons
        pass
    print(text, flush=True)


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip().strip('"').strip("'")
        if key.strip():
            values[key.strip()] = val
    return values


def find_notices_db(client: MongoClient) -> str:
    for db_name in client.list_database_names():
        if "btebnotices" in client[db_name].list_collection_names():
            return db_name
    raise SystemExit("ERROR: no database with a 'btebnotices' collection found")


def create_deep_scan_job(client: MongoClient, db_name: str, results_page: bool = False,
                         min_year: int | None = None, reparse: bool = False) -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    filters = ({"resultsPage": True} if results_page
               else {"reparse": False, "deepScan": True})
    if results_page and min_year is not None:
        # Quota guard: only walk gazettes from this year onwards.
        filters["minYear"] = min_year
    if reparse:
        # Re-download and re-parse already-imported files too — needed after a
        # parser upgrade (e.g. cumulative gpa-map extraction) so existing
        # records gain the newly extracted fields.
        filters["reparse"] = True
    doc = {
        "kind": "results",
        "status": "queued",
        "totalItems": 0,
        "processedItems": 0,
        "newItems": 0,
        "duplicateItems": 0,
        "failedItems": 0,
        "filters": filters,
        "triggeredBy": "admin",
        "createdAt": now,
        "updatedAt": now,
    }
    r = client[db_name]["btebimportjobs"].insert_one(doc)
    return str(r.inserted_id)


def trigger_service(service_url: str, token: str, job_id: str) -> None:
    req = urllib.request.Request(
        f"{service_url}/import/run",
        data=json.dumps({"importJobId": job_id}).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise SystemExit(
            f"ERROR: could not reach the Python service at {service_url} ({exc}).\n"
            "Start it first:  python -m uvicorn result_service.app:app --host 127.0.0.1 --port 8300"
        ) from exc
    if not body.get("started"):
        raise SystemExit(f"ERROR: service refused to start the job: {body}")


def fetch_job(client: MongoClient, db_name: str, job_id: str) -> dict:
    doc = client[db_name]["btebimportjobs"].find_one({"_id": _oid(job_id)})
    if doc is None:
        raise SystemExit(f"ERROR: job {job_id} disappeared")
    return doc


def _oid(job_id: str):
    try:
        from bson import ObjectId

        return ObjectId(job_id)
    except Exception:
        return job_id


def count_records(client: MongoClient, db_name: str) -> int:
    return client[db_name]["btebresultrecords"].count_documents({})


def find_roll(client: MongoClient, db_name: str, roll: str) -> list[dict]:
    col = client[db_name]["btebresultrecords"]
    docs = list(
        col.find(
            {"roll": str(roll).strip()},
            {
                "roll": 1,
                "name": 1,
                "gpa": 1,
                "cgpa": 1,
                "status": 1,
                "curriculumSlug": 1,
                "examYear": 1,
                "semester": 1,
                "institute": 1,
                "sourceUrl": 1,
            },
        )
    )
    return docs


def print_roll_matches(client: MongoClient, db_name: str, roll: str) -> None:
    docs = find_roll(client, db_name, roll)
    _out("")
    _out(f"--- roll {roll} ---")
    if not docs:
        _out(f"NOT FOUND in database ({count_records(client, db_name)} records total).")
        return
    for d in docs:
        gpa = d.get("gpa", d.get("cgpa"))
        _out(
            f"  FOUND  roll={d.get('roll')}  name={d.get('name') or '?'}  "
            f"gpa={gpa if gpa is not None else '?'}  status={d.get('status') or '?'}  "
            f"{d.get('curriculumSlug') or '?'} {d.get('examYear') or '?'} sem={d.get('semester') or '?'}"
        )
        if d.get("sourceUrl"):
            _out(f"         source: {d['sourceUrl']}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Run a BTEB deep-scan import end-to-end")
    ap.add_argument("--roll", action="append", default=[],
                    help="roll number to look up after the import (repeatable; default: 712990)")
    ap.add_argument("--service", default=os.environ.get("RESULT_SERVICE_URL", DEFAULT_SERVICE))
    ap.add_argument("--max-wait", type=int, default=4 * 60, help="max minutes to wait")
    ap.add_argument("--min-year", type=int, default=None,
                    help="results-page mode: only import gazettes from this exam year onwards")
    ap.add_argument("--results-page", action="store_true",
                    help="import the official 2019-2026 gazettes from bteb.gov.bd's "
                         "results page (Drive folders + direct PDFs) instead of "
                         "deep-scanning the notice PDFs")
    ap.add_argument("--reparse", action="store_true",
                    help="re-download and re-parse already-imported gazettes too "
                         "(slower; use after a parser upgrade to backfill new fields)")
    args = ap.parse_args()

    here = Path(__file__).resolve().parent
    env = read_env_file(here.parent / "backend" / ".env")
    mongo_uri = os.environ.get("MONGODB_URI") or env.get("MONGODB_URI") or "mongodb://127.0.0.1:27017/"
    token = os.environ.get("RESULT_SERVICE_TOKEN") or env.get("RESULT_SERVICE_TOKEN") or DEFAULT_TOKEN
    rolls = args.roll or ["712990"]

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=10000)
    db_name = find_notices_db(client)
    _out(f"database: {db_name}")

    records_before = count_records(client, db_name)
    _out(f"records before: {records_before}")

    job_id = create_deep_scan_job(client, db_name, results_page=args.results_page,
                                  min_year=args.min_year, reparse=args.reparse)
    if args.results_page:
        mode = "results-page " + (f"{args.min_year}-now gazettes" if args.min_year
                                  else "2019-2026 gazettes") + (" [reparse]" if args.reparse else "")
    else:
        mode = "notice deep-scan" + (" [reparse]" if args.reparse else "")
    _out(f"job created: {job_id}  (mode: {mode})")

    trigger_service(args.service, token, job_id)
    _out("import started — watching progress (walking the official BTEB results page)..." if args.results_page else "import started — watching progress (deep scan of every notice PDF)...")

    deadline = time.time() + args.max_wait * 60
    last_line = ""
    while True:
        job = fetch_job(client, db_name, job_id)
        status = job.get("status")
        total = job.get("totalItems", 0)
        done = job.get("processedItems", 0)
        new = job.get("newItems", 0)
        failed = job.get("failedItems", 0)
        line = f"  status={status}  items={done}/{total}  new={new}  failed={failed}"
        if line != last_line:
            _out(line)
            last_line = line
        if total == 12 and done >= 12 and status != "running":
            _out("")
            _out("!! totalItems is only 12 — the running uvicorn is OLD code.")
            _out("!! Restart it (Ctrl+C in the uvicorn window, then run the uvicorn")
            _out("!! command again) and re-run:  python run_deep_scan.py")
            return 2
        if status in ("completed", "failed"):
            break
        if time.time() > deadline:
            _out("Timed out waiting — the import is still running in the background.")
            _out(f"Check later with job id {job_id}.")
            return 3
        time.sleep(POLL_SECONDS)

    _out("")
    _out(
        f"JOB FINISHED: status={job.get('status')}  totalItems={job.get('totalItems')}  "
        f"newItems={job.get('newItems')}  duplicateItems={job.get('duplicateItems')}  "
        f"failedItems={job.get('failedItems')}  processedItems={job.get('processedItems')}"
    )
    records_after = count_records(client, db_name)
    _out(f"records after: {records_after}  (+{records_after - records_before})")
    if job.get("error"):
        _out(f"job error: {job['error']}")

    for roll in rolls:
        print_roll_matches(client, db_name, roll)
    client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
