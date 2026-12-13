"""DiplomaBondhu result-service.

Separate Python service (approved by the project owner) that:
  1. parses BTEB institute-wise result PDFs into JSON batches
  2. bulk-imports confirmed batches into MongoDB (database: results_db)

The Node API remains the ONLY student-facing entry point; this service is
internal and protected by a shared service token.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
from pathlib import Path

import httpx
from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pymongo import MongoClient, ASCENDING

from .parser import parse_pdf, to_batch
from . import bteb_importer, bteb_monitor


def _load_env_file(path: Path) -> None:
    """Populate os.environ from the local .env file (already-set vars win)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# result-service/.env sits next to this package — same keys as the backend
# (.env style), so one file is enough to run the monitor locally.
_load_env_file(Path(__file__).resolve().parent.parent / ".env")

# Make the monitor/importer INFO logs visible in the uvicorn console
# (no-op when a host app already configured logging).
logging.basicConfig(level=logging.INFO)
# Per-request httpx lines flooded the console during scans (thousands per
# scan); failures still surface through the importer/monitor loggers.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

BATCH_DIR = Path(os.environ.get("RESULT_BATCH_DIR", "/tmp/result-batches"))
BATCH_DIR.mkdir(parents=True, exist_ok=True)

MONGO_URI = os.environ.get("MONGODB_URI", "mongodb://127.0.0.1:27017/")
RESULTS_DB = os.environ.get("RESULTS_DB", "results_db")
APP_DB = os.environ.get("APP_DB", "diplomabondhu")
SERVICE_TOKEN = os.environ.get("RESULT_SERVICE_TOKEN", "")
# Node backend base URL the monitor publishes notices/results through.
NODE_API_URL = os.environ.get("NODE_API_URL", "http://127.0.0.1:4100")
BTEB_MONITOR_ENABLED = os.environ.get("BTEB_MONITOR_ENABLED", "true").lower() != "false"

app = FastAPI(title="DiplomaBondhu result-service", version="0.1.0")
bearer = HTTPBearer(auto_error=False)

# Live job state so hosts (and the admin panel through the Node proxy) can
# show progress while long PDF parses and record imports run.
PARSE_JOBS: dict[str, dict] = {}
IMPORT_PROGRESS: dict[str, dict] = {}


def _hex24() -> str:
    return secrets.token_hex(12)


def require_service_token(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:
    if not SERVICE_TOKEN:
        raise HTTPException(status_code=503, detail="Service token not configured")
    if creds is None or creds.credentials != SERVICE_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid service token")


def db():
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    return client[RESULTS_DB]


@app.get("/health")
def health():
    return {"ok": True, "service": "result-service"}


# ---- BTEB automation (Phase B) --------------------------------------------

@app.on_event("startup")
def _start_bteb_scheduler() -> None:
    if not BTEB_MONITOR_ENABLED or not SERVICE_TOKEN:
        return
    # Quota guard for automatic scans: only gazettes from this exam year
    # onwards (set RESULT_SCAN_MIN_YEAR=2023 in the environment / backend .env).
    _min_year_raw = os.environ.get("RESULT_SCAN_MIN_YEAR", "").strip()
    _min_year = int(_min_year_raw) if _min_year_raw.isdigit() else None
    _scan_interval_raw = os.environ.get("RESULT_SCAN_INTERVAL_MINUTES", "").strip()
    _scan_interval = (int(_scan_interval_raw) if _scan_interval_raw.isdigit()
                      else 360)  # default: every 6 hours
    try:
        scheduler = bteb_monitor.build_scheduler(
            MONGO_URI, NODE_API_URL, SERVICE_TOKEN, APP_DB,
            job_runner=_auto_run_import_job, results_min_year=_min_year,
            results_scan_interval_minutes=_scan_interval)
        scheduler.start()
    except Exception:  # monitoring must never block service startup
        import logging
        logging.getLogger("bteb_monitor").exception("failed to start BTEB scheduler")


def _auto_run_import_job(job_id: str) -> None:
    """Start a cron-queued import job in a background thread (same process)."""
    try:
        importer = bteb_importer.build_importer(MONGO_URI, APP_DB, NODE_API_URL, SERVICE_TOKEN)
    except Exception:
        import logging
        logging.getLogger("bteb_monitor").exception("auto import build failed for %s", job_id)
        return
    if importer._running_job_id is not None:
        return  # honest skip — one job at a time, the queued one stays queued
    threading.Thread(
        target=importer.run_job, args=(job_id, "cron"),
        name=f"bteb-import-{job_id}", daemon=True).start()


@app.on_event("shutdown")
def _stop_bteb_scheduler() -> None:
    bteb_monitor.shutdown_scheduler()


@app.post("/sync/notices")
def sync_notices_now(_: None = Depends(require_service_token)):
    """Manual 'Sync Now' trigger — runs one full notice sync across all
    enabled notice sources and returns the honest per-source outcome."""
    scheduler = bteb_monitor.get_scheduler()
    if scheduler is None:
        raise HTTPException(status_code=503, detail="BTEB monitor is not running")
    return {"triggeredBy": "manual", "results": scheduler.sync_all_once(triggered_by="manual")}


@app.post("/import/run")
def run_import_job(body: dict = Body(...), _: None = Depends(require_service_token)):
    """Execute a historical import job (kind = notices | results) created by
    the admin. Runs in a background thread and reports progress through the
    Node ingest API (import-job/progress), honouring pause between items."""
    if not SERVICE_TOKEN:
        raise HTTPException(status_code=503, detail="Service token not configured")
    job_id = str(body.get("importJobId") or "").strip()
    if not job_id:
        raise HTTPException(status_code=400, detail="importJobId is required")
    try:
        importer = bteb_importer.build_importer(MONGO_URI, APP_DB, NODE_API_URL, SERVICE_TOKEN)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"importer unavailable: {exc}")

    # Reject if this process is already executing a job (honest, no queueing lie).
    if bteb_importer.get_importer() is importer and importer._running_job_id is not None:
        raise HTTPException(status_code=409, detail=f"import job {importer._running_job_id} is already running")

    thread = threading.Thread(
        target=importer.run_job, args=(job_id, "manual"),
        name=f"bteb-import-{job_id}", daemon=True)
    thread.start()
    return {"started": True, "importJobId": job_id}


def _run_parse(
    data: bytes,
    filename: str | None,
    exam_id: str,
    title: str,
    on_page=None,
    on_warning=None,
) -> dict:
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="PDF too large (max 50 MB)")
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="Not a PDF file")

    tmp = BATCH_DIR / f"upload-{int(time.time() * 1000)}-{_hex24()}.pdf"
    tmp.write_bytes(data)
    try:
        result = parse_pdf(str(tmp), on_page=on_page, on_warning=on_warning)
    finally:
        tmp.unlink(missing_ok=True)

    meta = {k: v for k, v in (("examId", exam_id), ("title", title)) if v}

    batch_id = hashlib.sha256(data).hexdigest()[:24]
    batch_path = BATCH_DIR / f"{batch_id}.json"
    batch = to_batch(result.records, {"fileName": filename, **meta})
    batch["meta"]["batchId"] = batch_id
    batch["meta"]["pagesScanned"] = result.pages_scanned
    batch["meta"]["warnings"] = result.warnings[:50]
    batch_path.write_text(json.dumps(batch, ensure_ascii=False))

    return {
        "batchId": batch_id,
        "fileName": filename,
        "pagesScanned": result.pages_scanned,
        "recordCount": len(result.records),
        "warnings": result.warnings[:50],
        "sample": [
            {k: v for k, v in r.items() if k != "raw"}
            for r in batch["records"][:5]
        ],
    }


@app.post("/parse")
async def parse(
    file: UploadFile = File(...),
    examId: str = Form(""),
    title: str = Form(""),
    _: None = Depends(require_service_token),
):
    data = await file.read()
    return _run_parse(data, file.filename, examId, title)


MAX_PDF_BYTES = 50 * 1024 * 1024


def _validate_public_url(url: str) -> None:
    """Only http(s) URLs pointing at PUBLIC hosts are accepted — private,
    loopback and link-local targets are refused (SSRF guard)."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid URL")
    if parsed.scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="Only http:// or https:// URLs are allowed")
    host = parsed.hostname
    if not host:
        raise HTTPException(status_code=400, detail="Invalid URL")
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        raise HTTPException(status_code=400, detail=f"Cannot resolve host: {host}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise HTTPException(status_code=400, detail="Refusing private/loopback URL host")


def _download_pdf(url: str) -> tuple[bytes, str | None]:
    _validate_public_url(url)
    filename = os.path.basename(urllib.parse.urlsplit(url).path) or None
    chunks: list[bytes] = []
    total = 0
    try:
        with httpx.stream("GET", url, timeout=60, follow_redirects=True) as response:
            if response.status_code != 200:
                raise HTTPException(status_code=400, detail=f"Download failed: HTTP {response.status_code}")
            final_host = urllib.parse.urlsplit(str(response.url)).hostname
            if final_host and final_host != urllib.parse.urlsplit(url).hostname:
                _validate_public_url(str(response.url))
            for chunk in response.iter_bytes(64 * 1024):
                total += len(chunk)
                if total > MAX_PDF_BYTES:
                    raise HTTPException(status_code=413, detail="Downloaded file too large (max 50 MB)")
                chunks.append(chunk)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Download failed: {type(exc).__name__}")
    data = b"".join(chunks)
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="URL did not return a PDF file")
    return data, filename


@app.post("/parse/url/job")
async def parse_url_job(body: dict = Body(default={}), _: None = Depends(require_service_token)):
    url = str(body.get("url", "")).strip()
    if not url:
        raise HTTPException(status_code=400, detail="A PDF URL is required")
    exam_id = str(body.get("examId", ""))
    title = str(body.get("title", ""))

    job_id = _hex24()
    PARSE_JOBS[job_id] = {
        "stage": "downloading",
        "pagesDone": 0,
        "pages": 0,
        "fileName": urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1] or url,
        "log": [],
    }

    def worker() -> None:
        job = PARSE_JOBS[job_id]
        try:
            def log(line: str) -> None:
                job["log"].append(f"[{time.strftime('%H:%M:%S')}] {line}")
                if len(job["log"]) > 200:
                    del job["log"][:-200]

            log(f"downloading {url} …")
            data, filename = _download_pdf(url)
            job["fileName"] = filename or job["fileName"]
            log(f"downloaded {filename or 'file'} ({len(data)} bytes)")

            job["stage"] = "parsing"

            def on_page(pages_done: int, pages: int) -> None:
                job["pagesDone"] = pages_done
                job["pages"] = pages
                if pages_done in (1, pages) or pages_done % 25 == 0:
                    log(f"page {pages_done}/{pages} scanned")

            def on_warning(message: str) -> None:
                log(f"⚠ WARNING: {message}")

            result = _run_parse(data, filename, exam_id, title, on_page=on_page, on_warning=on_warning)
            log(
                f"done: {result['recordCount']} records, "
                f"{len(result['warnings'])} warning(s) → batch {result['batchId']}"
            )
            job["result"] = result
            job["stage"] = "done"
        except HTTPException as exc:
            job["stage"] = "error"
            job["detail"] = exc.detail
        except Exception as exc:
            job["stage"] = "error"
            job["detail"] = f"{type(exc).__name__}: {exc}"

    threading.Thread(target=worker, daemon=True).start()
    return {"jobId": job_id}


DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
MAX_DRIVE_FILES = 20
_DRIVE_FOLDER_RE = re.compile(r"drive\.google\.com/drive/folders/([A-Za-z0-9_-]{10,})")


def _extract_drive_folder_id(url: str) -> str | None:
    url = url.strip()
    match = _DRIVE_FOLDER_RE.search(url)
    if match:
        return match.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{10,}", url):
        return url
    return None


def _list_drive_pdfs(folder_id: str, api_key: str) -> list[dict]:
    params = {
        "q": f"'{folder_id}' in parents and mimeType='application/pdf' and trashed=false",
        "pageSize": 200,
        "fields": "files(id,name,size)",
        "key": api_key,
    }
    try:
        response = httpx.get(f"{DRIVE_API_BASE}/files", params=params, timeout=30)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Cannot reach Google Drive: {type(exc).__name__}")
    if response.status_code != 200:
        detail = response.json().get("error", {}).get("message", f"HTTP {response.status_code}")
        raise HTTPException(status_code=400, detail=f"Google Drive API rejected the request: {detail}")
    files = [
        {"id": f["id"], "name": f.get("name", "drive.pdf")}
        for f in response.json().get("files", [])
    ][:MAX_DRIVE_FILES]
    if not files:
        raise HTTPException(status_code=400, detail="No PDF files found in that Drive folder (is it shared as 'Anyone with the link'?)")
    return files


def _download_drive_file(file_id: str, api_key: str, filename: str) -> bytes:
    try:
        with httpx.stream(
            "GET",
            f"{DRIVE_API_BASE}/files/{file_id}",
            params={"alt": "media", "key": api_key},
            timeout=120,
            follow_redirects=True,
        ) as response:
            if response.status_code != 200:
                raise HTTPException(status_code=400, detail=f"Download failed: HTTP {response.status_code}")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes(64 * 1024):
                total += len(chunk)
                if total > MAX_PDF_BYTES:
                    raise HTTPException(status_code=413, detail=f"{filename} too large (max 50 MB)")
                chunks.append(chunk)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Download failed: {type(exc).__name__}")
    data = b"".join(chunks)
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail=f"{filename} is not a PDF file")
    return data


@app.post("/parse/drive/job")
async def parse_drive_job(body: dict = Body(default={}), _: None = Depends(require_service_token)):
    """One Drive folder link -> every PDF inside it is parsed into its own
    batch. Files are listed with the Drive API key the admin saved (public
    'Anyone with the link' folders only); each batch is then imported
    individually after review — never automatically."""
    api_key = str(body.get("apiKey", "")).strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="Google Drive API key is not set")
    folder_id = _extract_drive_folder_id(str(body.get("folderUrl", "")))
    if not folder_id:
        raise HTTPException(status_code=400, detail="Not a Drive folder link (need drive.google.com/drive/folders/…)")
    exam_id = str(body.get("examId", ""))
    title = str(body.get("title", ""))

    job_id = _hex24()
    PARSE_JOBS[job_id] = {
        "stage": "waiting",
        "pagesDone": 0,
        "pages": 0,
        "fileName": f"drive-folder-{folder_id[:12]}",
        "log": [],
    }

    def worker() -> None:
        job = PARSE_JOBS[job_id]
        try:
            def log(line: str) -> None:
                job["log"].append(f"[{time.strftime('%H:%M:%S')}] {line}")
                if len(job["log"]) > 200:
                    del job["log"][:-200]

            job["stage"] = "downloading"
            log(f"listing PDFs in Drive folder {folder_id} …")
            files = _list_drive_pdfs(folder_id, api_key)
            log(f"found {len(files)} PDF(s): " + ", ".join(f['name'] for f in files))

            results: list[dict] = []
            total_records = 0
            for idx, entry in enumerate(files, start=1):
                name = entry["name"]
                log(f"— file {idx}/{len(files)}: {name} —")
                try:
                    data = _download_drive_file(entry["id"], api_key, name)
                    log(f"downloaded {name} ({len(data)} bytes)")
                    job["stage"] = "parsing"

                    def on_page(pages_done: int, pages: int) -> None:
                        job["pagesDone"] = pages_done
                        job["pages"] = pages
                        if pages_done in (1, pages) or pages_done % 25 == 0:
                            log(f"{name}: page {pages_done}/{pages} scanned")

                    def on_warning(message: str) -> None:
                        log(f"⚠ WARNING: {name}: {message}")

                    parsed = _run_parse(data, name, exam_id, title, on_page=on_page, on_warning=on_warning)
                    total_records += parsed["recordCount"]
                    results.append({
                        "fileName": name,
                        "batchId": parsed["batchId"],
                        "recordCount": parsed["recordCount"],
                        "pagesScanned": parsed["pagesScanned"],
                        "warnings": parsed["warnings"],
                        "sample": parsed["sample"],
                    })
                    log(f"done: {name} → {parsed['recordCount']} records → batch {parsed['batchId']}")
                except HTTPException as exc:
                    results.append({"fileName": name, "error": str(exc.detail)})
                    log(f"⚠ SKIPPED {name}: {exc.detail}")

            job["fileName"] = f"drive-folder ({len(files)} PDFs)"
            job["result"] = {
                "files": results,
                "totalRecords": total_records,
                "fileCount": len(files),
            }
            job["stage"] = "done"
        except HTTPException as exc:
            job["stage"] = "error"
            job["detail"] = exc.detail
        except Exception as exc:
            job["stage"] = "error"
            job["detail"] = f"{type(exc).__name__}: {exc}"

    threading.Thread(target=worker, daemon=True).start()
    return {"jobId": job_id}


@app.post("/parse/job")
async def parse_job(
    file: UploadFile = File(...),
    examId: str = Form(""),
    title: str = Form(""),
    _: None = Depends(require_service_token),
):
    data = await file.read()
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="PDF too large (max 50 MB)")
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="Not a PDF file")

    job_id = _hex24()
    PARSE_JOBS[job_id] = {
        "stage": "waiting",
        "pagesDone": 0,
        "pages": 0,
        "fileName": file.filename,
        "log": [],
    }

    def worker() -> None:
        job = PARSE_JOBS[job_id]
        try:
            job["stage"] = "parsing"

            def log(line: str) -> None:
                """Terminal-style live log (last 200 lines) for the admin panel."""
                job["log"].append(f"[{time.strftime('%H:%M:%S')}] {line}")
                if len(job["log"]) > 200:
                    del job["log"][:-200]

            log(f"parsing {file.filename!r} …")

            def on_page(pages_done: int, pages: int) -> None:
                job["pagesDone"] = pages_done
                job["pages"] = pages
                if pages_done in (1, pages) or pages_done % 25 == 0:
                    log(f"page {pages_done}/{pages} scanned")

            def on_warning(message: str) -> None:
                log(f"⚠ WARNING: {message}")

            result = _run_parse(data, file.filename, examId, title, on_page=on_page, on_warning=on_warning)
            log(
                f"done: {result['recordCount']} records, "
                f"{len(result['warnings'])} warning(s) → batch {result['batchId']}"
            )
            job["result"] = result
            job["stage"] = "done"
        except HTTPException as exc:
            job["stage"] = "error"
            job["detail"] = exc.detail
        except Exception as exc:
            job["stage"] = "error"
            job["detail"] = f"{type(exc).__name__}: {exc}"

    threading.Thread(target=worker, daemon=True).start()
    return {"jobId": job_id}


@app.get("/parse/job/{job_id}")
def parse_job_status(job_id: str, _: None = Depends(require_service_token)):
    if not re_ok(job_id):
        raise HTTPException(status_code=400, detail="Invalid job id")
    job = PARSE_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown job id (parse again)")
    if job["stage"] == "done":
        return {"stage": "done", "log": job.get("log", [])[-40:], **job["result"]}
    if job["stage"] == "error":
        return {"stage": "error", "log": job.get("log", [])[-40:], "detail": job["detail"]}
    return {
        "stage": job["stage"],
        "pagesDone": job["pagesDone"],
        "pages": job["pages"],
        "fileName": job["fileName"],
        "log": job.get("log", [])[-40:],
    }


@app.get("/batches")
def list_batches(_: None = Depends(require_service_token)):
    batches = []
    for path in sorted(BATCH_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:100]:
        try:
            batch = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        meta = batch.get("meta", {})
        batches.append({
            "batchId": meta.get("batchId", path.stem),
            "fileName": meta.get("fileName"),
            "examId": meta.get("examId"),
            "recordCount": batch.get("count", 0),
            "pagesScanned": meta.get("pagesScanned"),
            "warnings": meta.get("warnings", []),
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(path.stat().st_mtime)),
        })
    return {"batches": batches}


@app.post("/import/{batch_id}")
def import_batch(batch_id: str, body: dict = Body(default={}), _: None = Depends(require_service_token)):
    if not re_ok(batch_id):
        raise HTTPException(status_code=400, detail="Invalid batch id")
    batch_path = BATCH_DIR / f"{batch_id}.json"
    if not batch_path.exists():
        raise HTTPException(status_code=404, detail="Batch not found (parse again)")

    meta = body.get("meta", {}) if isinstance(body, dict) else {}

    batch = json.loads(batch_path.read_text())
    records = batch.get("records", [])
    if not records:
        raise HTTPException(status_code=400, detail="Batch has no records")

    exam_id = meta.get("examId") or batch["meta"].get("examId")
    if not exam_id:
        raise HTTPException(status_code=400, detail="examId is required (exam name + date identifies a result set)")

    try:
        db().client.admin.command("ping")
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Cannot reach MongoDB ({MONGO_URI}): {type(exc).__name__}: {exc}",
        ) from exc

    coll = db()["records"]
    docs = []
    for r in records:
        doc = {
            "examId": exam_id,
            "roll": r["roll"],
            "gpa": r.get("gpa"),
            "cgpa": r.get("cgpa"),
            "registrationNo": r.get("registrationNo"),
            "name": r.get("name"),
            "status": r.get("status"),
            "subjects": r.get("subjects", []),
            "instituteCode": r.get("instituteCode"),
            "institute": r.get("institute"),
            "semesterGpas": r.get("semesterGpas"),
            "examSemester": r.get("examSemester"),
            "batchId": batch_id,
            "meta": {k: v for k, v in {**batch["meta"], **meta}.items() if k not in ("warnings", "records")},
        }
        docs.append(doc)

    inserted = 0
    CHUNK = 500
    IMPORT_PROGRESS[batch_id] = {"total": len(docs), "done": 0, "examId": exam_id}
    from pymongo import ReplaceOne
    try:
        for i in range(0, len(docs), CHUNK):
            ops = [ReplaceOne({"examId": exam_id, "roll": doc["roll"]}, doc, upsert=True) for doc in docs[i:i + CHUNK]]
            res = coll.bulk_write(ops, ordered=False)
            inserted += res.upserted_count
            IMPORT_PROGRESS[batch_id]["done"] = min(i + CHUNK, len(docs))
    finally:
        done = IMPORT_PROGRESS.get(batch_id)
        if done is not None:
            done["done"] = done["total"]
            done["finished"] = True

    coll.create_index([("examId", ASCENDING), ("roll", ASCENDING)], unique=True)
    coll.create_index([("examId", ASCENDING), ("name", ASCENDING)])

    exams = db()["exams"]
    exams.update_one(
        {"examId": exam_id},
        {"$set": {"examId": exam_id, "recordCount": coll.count_documents({"examId": exam_id}), "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **{k: v for k, v in meta.items() if k != "examId"}}},
        upsert=True,
    )

    return {"batchId": batch_id, "examId": exam_id, "total": len(docs), "inserted": inserted, "updated": len(docs) - inserted}


@app.get("/import/{batch_id}/progress")
def import_progress(batch_id: str, _: None = Depends(require_service_token)):
    if not re_ok(batch_id):
        raise HTTPException(status_code=400, detail="Invalid batch id")
    progress = IMPORT_PROGRESS.get(batch_id)
    if progress is None:
        return {"stage": "idle"}
    return {"stage": "finished" if progress.get("finished") else "importing", **progress}


def re_ok(batch_id: str) -> bool:
    import re
    return bool(re.fullmatch(r"[a-f0-9]{24}", batch_id))
