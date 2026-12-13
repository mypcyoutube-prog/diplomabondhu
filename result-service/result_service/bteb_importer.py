"""Historical import engine — Phase C of the BTEB Automation & Official Result System.

Runs `BtebImportJob` documents created by the admin (kind = notices | results):

- notices : full historical archive scan of the configured notice sources
            (canonical listing path honours ?page/page_size — live-verified).
- results : every result notice with an attached PDF is downloaded, validated
            (%PDF- magic, size cap), hashed (SHA-256), deduplicated through the
            Node ingest API, parsed (parser.parse_pdf) and its student records
            are bulk-ingested in batches.

Honesty guarantees (directive Part 3/5/11):
- duplicates are counted, never re-created (idempotent ingest contracts);
- failures are recorded as real processing errors with stage + message;
- pause is honoured between items (job status polled read-only from MongoDB);
- the cursor field records real resume position; resume never reprocesses
  finished items;
- statuses are never faked: a completed job means every discovered item was
  processed or its failure was logged.

All WRITES flow through the Node ingest API; MongoDB is only read here
(architecture directive).
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timezone
from typing import Any

from . import bteb_monitor
from .bteb_monitor import BtebFetcher, NodeIngestClient, SourceConfig, canonical_list_url, paginated_url
from . import bteb_results_page as results_page
from . import parser as parser_module
from .parser import normalize_status, parse_pdf

log = logging.getLogger("bteb_importer")

RECORD_BATCH_SIZE = 1000
PROGRESS_EVERY_ITEMS = 1


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class _JobControls:
    """Read-only view of a BtebImportJob document (polling for pause)."""

    def __init__(self, mongo_uri: str, db_name: str) -> None:
        from pymongo import MongoClient  # pymongo already in requirements

        self._client = MongoClient(mongo_uri, serverSelectionTimeoutMS=10000)
        self._col = self._client[db_name]["btebimportjobs"]

    def get(self, job_id: str) -> dict[str, Any] | None:
        from bson import ObjectId

        try:
            oid = ObjectId(job_id)
        except Exception:
            return None
        return self._col.find_one({"_id": oid})

    def status(self, job_id: str) -> str | None:
        doc = self.get(job_id)
        return doc.get("status") if doc else None

    def close(self) -> None:
        self._client.close()


class BtebImporter:
    """Executes historical import jobs. One job runs at a time per process."""

    def __init__(self, ingest: NodeIngestClient, fetcher: BtebFetcher | None = None,
                 mongo_uri: str = "mongodb://127.0.0.1:27017/", db_name: str = "diplomabondhu",
                 max_pdf_bytes: int = 25 * 1024 * 1024) -> None:
        self.ingest = ingest
        self.fetcher = fetcher or BtebFetcher(timeout=60.0)
        self.mongo_uri = mongo_uri
        self.db_name = db_name
        self.max_pdf_bytes = max_pdf_bytes
        self._job_lock = threading.Lock()
        self._running_job_id: str | None = None

    # ------------------------------------------------------------------ #
    # Public entry point
    # ------------------------------------------------------------------ #
    def run_job(self, import_job_id: str, triggered_by: str = "manual") -> dict[str, Any]:
        with self._job_lock:
            if self._running_job_id is not None:
                raise RuntimeError(f"another import job is already running ({self._running_job_id})")
            self._running_job_id = import_job_id
        try:
            return self._run_job_locked(import_job_id, triggered_by)
        finally:
            with self._job_lock:
                self._running_job_id = None

    def _run_job_locked(self, import_job_id: str, triggered_by: str) -> dict[str, Any]:
        controls = _JobControls(self.mongo_uri, self.db_name)
        try:
            job = controls.get(import_job_id)
            if job is None:
                raise ValueError(f"import job not found: {import_job_id}")
            status = job.get("status")
            if status not in ("queued", "paused", "failed"):
                raise ValueError(f"import job status is '{status}', expected queued | paused | failed")

            self._progress(import_job_id, status="running", startedAt=_utcnow().isoformat(),
                           error=None, finishedAt=None)
            kind = job.get("kind") or "notices"
            if kind == "notices":
                summary = self._run_notices(import_job_id, job, controls)
            elif kind == "results":
                summary = self._run_results(import_job_id, job, controls)
            else:
                raise ValueError(f"unknown import job kind: {kind}")
            return summary
        except _Paused:
            self._progress(import_job_id, status="paused")
            return {"status": "paused", "importJobId": import_job_id}
        except ValueError:
            # Caller error (unknown job / bad status / bad kind) — report honestly,
            # never swallow into a fake "failed run".
            raise
        except Exception as exc:
            self._progress(import_job_id, status="failed", error=str(exc)[:2000],
                           finishedAt=_utcnow().isoformat())
            return {"status": "failed", "importJobId": import_job_id, "error": str(exc)}
        finally:
            controls.close()

    # ------------------------------------------------------------------ #
    # Historical NOTICES import
    # ------------------------------------------------------------------ #
    def _run_notices(self, job_id: str, job: dict[str, Any], controls: _JobControls) -> dict[str, Any]:
        sources = bteb_monitor.load_sources(self.mongo_uri, self.db_name)
        notice_sources = [s for s in sources if s.kind == "notices" and s.enabled]
        if not notice_sources:
            raise ValueError("no enabled notice sources configured in the database")

        resume_page = int(job.get("cursor") or 0)
        counts = {"itemsFound": 0, "itemsNew": 0, "itemsDuplicate": 0, "errors": []}

        for source in notice_sources:
            canonical = canonical_list_url(source.list_urls[0]) if source.list_urls else None
            if not canonical:
                continue
            page_size = 500
            page = 1
            while True:
                self._check_pause(job_id, controls)
                if resume_page and page <= resume_page:
                    page += 1
                    continue
                url = paginated_url(canonical, page, page_size)
                html = self.fetcher.get_text(url)
                items = bteb_monitor.parse_notice_list(html, url)
                if not items:
                    break
                for item in items:
                    try:
                        pdf_hash = self._download_hash(item.pdf_url) if item.pdf_url else None
                        action = self.ingest.ingest_notice(item, pdf_hash)
                        if action == "created":
                            counts["itemsNew"] += 1
                        elif action == "duplicate":
                            counts["itemsDuplicate"] += 1
                        counts["itemsFound"] += 1
                    except Exception as exc:
                        counts["errors"].append(f"{item.source_url}: {exc}")
                    time.sleep(0.3)
                self._progress(job_id, processedItems=counts["itemsFound"],
                               newItems=counts["itemsNew"], duplicateItems=counts["itemsDuplicate"],
                               failedItems=len(counts["errors"]), cursor=str(page))
                if len(items) < page_size or page >= 40:
                    break
                page += 1

        ok = not counts["errors"] or counts["itemsFound"] > 0
        self._progress(job_id, status="completed" if ok else "failed",
                       error="; ".join(counts["errors"])[:2000] or None,
                       finishedAt=_utcnow().isoformat())
        summary = {**counts, "status": "completed" if ok else "failed", "importJobId": job_id}
        log.info("notices history import finished: %s", summary)
        return summary

    # ------------------------------------------------------------------ #
    # Historical RESULT PDFs import
    # ------------------------------------------------------------------ #
    def _run_results(self, job_id: str, job: dict[str, Any], controls: _JobControls) -> dict[str, Any]:
        filters = job.get("filters") or {}
        # Official results page mode: the board's own "ফলাফল" static page hosts
        # the 2019–2026 diploma gazette PDFs (Drive folders + direct PDFs).
        # These gazettes are not attached to notices, so the notice-based flow
        # below can never find them — walk the results page instead. Checked
        # BEFORE the Mongo-backed notice discovery (which needs a live DB).
        if bool(filters.get("resultsPage")):
            return self._run_results_page(job_id, job, controls)
        notices = self._discover_result_notices(job)
        total = len(notices)
        resume_cursor = job.get("cursor")
        skipping = bool(resume_cursor)

        reparse = bool(filters.get("reparse"))
        # Deep scan: probe EVERY notice PDF for gazette content (any category),
        # because real result gazettes are often attached to notices that are
        # classified as examination/other — not only to result_notice items.
        deep_scan = bool(filters.get("deepScan"))
        counts = {"itemsFound": total, "itemsNew": 0, "itemsDuplicate": 0, "failedItems": 0,
                  "skippedItems": 0, "recordsInserted": 0, "errors": []}
        self._progress(job_id, totalItems=total)

        for notice in notices:
            self._check_pause(job_id, controls)
            notice_id = str(notice["_id"])
            if skipping:
                if notice_id == resume_cursor:
                    skipping = False  # resume AFTER the cursor item
                continue
            try:
                self._import_one_result_pdf(
                    job_id, notice, counts, reparse=reparse,
                    probe=deep_scan and notice.get("category") != "result_notice")
            except Exception as exc:
                counts["failedItems"] += 1
                counts["errors"].append(f"{notice_id}: {exc}")
                self.ingest.record_processing_error(
                    stage="import", message=str(exc)[:2000], notice_id=notice_id,
                    import_job_id=job_id)
            self._progress(job_id, cursor=notice_id)
            self._progress_counts(job_id, counts)

        # Honest completion: completed only if every item was processed or its
        # failure was recorded; otherwise the job stays failed with the errors.
        status = "completed" if counts["failedItems"] == 0 else "failed"
        self._progress(job_id, status=status, error="; ".join(counts["errors"])[:2000] or None,
                       finishedAt=_utcnow().isoformat())
        summary = {**counts, "status": status, "importJobId": job_id}
        log.info("results history import finished: %s", summary)
        return summary

    # ------------------------------------------------------------------ #
    # Official results-page import (2019–2026 gazettes: Drive + direct PDFs)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _source_key(url: str) -> str:
        """Dedup key for a results-page source URL: the Drive file id when
        present, else the URL itself (mirrors import_missing_official's
        registered-set build)."""
        m = re.search(r"file/d/([A-Za-z0-9_-]{10,})", url or "")
        return m.group(1) if m else (url or "").strip()

    def _known_result_source_urls(self) -> set[str]:
        """sourceUrls that scheduled scans must never re-download.

        Only files with actual data (status=processed) or deliberate
        excluded markers (warnings "excluded: ...") count as known.
        Files stuck in processing/failed/review WITHOUT an excluded marker
        (e.g. a gazette whose PDF the board published broken) are deliberately
        NOT in this set: every scan retries them, so a board-side fix to the
        file is picked up automatically instead of being skipped forever.

        An empty set is returned when MongoDB cannot be reached so a transient
        DB problem degrades to the old download+dedup flow instead of failing
        the whole scan."""
        client = None
        try:
            from pymongo import MongoClient

            client = MongoClient(self.mongo_uri, serverSelectionTimeoutMS=10000)
            docs = client[self.db_name]["btebresultfiles"].find(
                {"deletedAt": None,
                 "sourceUrl": {"$exists": True, "$nin": [None, ""]},
                 "$or": [
                     {"status": "processed"},
                     {"warnings": {"$elemMatch": {"$regex": "^excluded:"}}},
                 ]},
                {"sourceUrl": 1})
            return {self._source_key(d["sourceUrl"]) for d in docs}
        except Exception:
            log.warning("results page: registered-URL pre-check unavailable — "
                        "falling back to download+dedup", exc_info=True)
            return set()
        finally:
            if client is not None:
                client.close()

    def _result_file_status(self, result_file_id: str) -> str | None:
        """Read one result file's current status directly from MongoDB
        (read-only, single lookup). None when it cannot be read (DB down,
        unknown id) so callers can keep the conservative old behaviour."""
        if not result_file_id:
            return None
        client = None
        try:
            from bson import ObjectId
            from pymongo import MongoClient

            client = MongoClient(self.mongo_uri, serverSelectionTimeoutMS=2000)
            doc = client[self.db_name]["btebresultfiles"].find_one(
                {"_id": ObjectId(result_file_id)}, {"status": 1})
            return str(doc["status"]) if doc and doc.get("status") else None
        except Exception:
            log.warning("results page: could not read status of result file %s",
                        result_file_id, exc_info=True)
            return None
        finally:
            if client is not None:
                client.close()

    def _duplicate_must_retry(self, result_file_id: str) -> bool:
        """True when a duplicate-registered file must be re-parsed this scan.

        Only stuck 'processing' or 'failed' files retry. Cleanly 'processed'
        files are never re-parsed by scheduled scans (the known-URL pre-check
        already skips them before the download), and an unreadable status
        conservatively keeps the old skip behaviour so a transient DB problem
        cannot trigger a mass re-parse."""
        status = self._result_file_status(result_file_id)
        return status in ("processing", "failed")

    @staticmethod
    def _title_year(title: str) -> int | None:
        """Latest 4-digit exam year mentioned in a results-page item title
        (folder paths may also carry regulation years, hence max()). Lookarounds
        instead of \b: file names like "..._RESULT_2026.pdf" hold the year next
        to an underscore, which \b wrongly treats as a word character."""
        years = [int(y) for y in re.findall(r"(?<![0-9])(20[0-2]\d)(?![0-9])", title or "")]
        return max(years) if years else None

    def _run_results_page(self, job_id: str, job: dict[str, Any],
                          controls: _JobControls) -> dict[str, Any]:
        filters = job.get("filters") or {}
        reparse = bool(filters.get("reparse"))
        # Optional quota guard: only import gazettes from this year onwards
        # (older years stay re-importable later — the source PDFs never move).
        min_year = filters.get("minYear")
        min_year = int(min_year) if isinstance(min_year, (int, float)) else None
        counts = {"itemsFound": 0, "itemsNew": 0, "itemsDuplicate": 0,
                  "failedItems": 0, "skippedItems": 0, "recordsInserted": 0,
                  "errors": []}

        try:
            items = results_page.discover_result_pdfs(
                self.fetcher,
                progress=lambda msg: log.info("results page discovery: %s", msg))
        except Exception as exc:
            self._progress(job_id, status="failed", error=f"discovery failed: {exc}"[:2000],
                           finishedAt=_utcnow().isoformat())
            return {"status": "failed", "importJobId": job_id,
                    "error": f"discovery failed: {exc}"}
        counts["itemsFound"] = len(items)
        self._progress(job_id, totalItems=len(items))

        # Registered-URL pre-check: without it every scheduled scan re-downloaded
        # EVERY gazette (hundreds of MB per scan) just to learn at ingest time
        # that it was already imported. Known sourceUrls are now skipped before
        # any download; filters.reparse=true still forces the full re-parse.
        # If MongoDB is unreachable the scan falls back to the old behaviour.
        known_urls: set[str] = set() if reparse else self._known_result_source_urls()

        resume_cursor = job.get("cursor")
        skipping = bool(resume_cursor)
        # Progress is pushed to the backend in batches: per-item pushes meant
        # 2 HTTP POSTs per skipped item (~2400 POSTs per scan) and flooded the
        # console. Every 25 items is plenty for an admin progress display.
        pending_pushes = 0

        def _push_progress_maybe(force: bool = False) -> None:
            nonlocal pending_pushes
            if force or pending_pushes >= 25:
                self._progress(job_id, cursor=item.url)
                self._progress_counts(job_id, counts)
                pending_pushes = 0

        for item in items:
            self._check_pause(job_id, controls)
            if skipping:
                if item.url == resume_cursor:
                    skipping = False  # resume AFTER the cursor item
                continue
            if min_year is not None:
                year = self._title_year(item.title)
                # Unknown-year titles (manuals, focal-point lists, guide books)
                # are never imported either — same rule as import_missing_official.
                if year is None or year < min_year:
                    counts["skippedItems"] += 1
                    # Per-item skip lines are DEBUG so the console does not
                    # flood with ~840 lines per scan; the final summary line
                    # still reports skippedItems, and DEBUG can be enabled
                    # temporarily if a specific skip ever needs auditing.
                    log.debug("results page: gazette year %s is below minYear %s "
                             "(or unknown), skipped: %s", year, min_year, item.url)
                    pending_pushes += 1
                    _push_progress_maybe()
                    continue
            if not reparse and self._source_key(item.url) in known_urls:
                counts["itemsDuplicate"] += 1
                log.debug("results page: already registered, download skipped: %s", item.url)
                pending_pushes += 1
                _push_progress_maybe()
                continue
            try:
                self._import_one_results_page_pdf(item, counts, reparse=reparse)
            except Exception as exc:
                counts["failedItems"] += 1
                counts["errors"].append(f"{item.url}: {exc}")
                self.ingest.record_processing_error(
                    stage="import", message=str(exc)[:2000], import_job_id=job_id)
            pending_pushes += 1
            _push_progress_maybe(force=True)

        # Flush the last partial batch so the final counts are complete.
        if pending_pushes:
            self._progress_counts(job_id, counts)
        status = "completed" if counts["failedItems"] == 0 else "failed"
        self._progress(job_id, status=status, error="; ".join(counts["errors"])[:2000] or None,
                       finishedAt=_utcnow().isoformat())
        summary = {**counts, "status": status, "importJobId": job_id}
        log.info("results-page import finished: %s", summary)
        return summary

    def _import_one_results_page_pdf(self, item, counts: dict[str, Any],
                                     reparse: bool = False) -> None:
        """Download, probe, register and parse one PDF from the results page.

        Like deep-scan probe mode, a non-gazette PDF (rescrutiny roll lists,
        instruction letters) is skipped WITHOUT becoming a result file.
        Dedup is idempotent on (sha256 | sourceUrl) via the Node ingest API.
        """
        data = results_page.download_result_pdf(self.fetcher, item)
        if len(data) > self.max_pdf_bytes:
            raise ValueError(f"pdf too large ({len(data)} bytes)")
        if not bteb_monitor.looks_like_pdf(data):
            raise ValueError("downloaded file is not a PDF")
        sha256 = bteb_monitor.sha256_of(data)

        # Probe BEFORE registering so skipped files never pollute the DB.
        tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
        try:
            tmp.write(data)
            tmp.close()
            if not parser_module.gazette_probe(tmp.name):
                counts["skippedItems"] += 1
                log.debug("results page: PDF is not a gazette, skipped: %s", item.url)
                return
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

        # Official results-page titles carry the real exam metadata
        # ("...Result, 2019/Semester 1/...") - stamp it on the file and every
        # record so year filtering and year-based pruning work.
        meta = results_page.parse_gazette_title(item.title)
        action, result_file_id = self.ingest.ingest_result_file(
            source_url=item.url, sha256=sha256,
            file_name=meta["fileName"], curriculum_slug=meta["curriculumSlug"],
            exam_year=meta["examYear"], semester=meta["semester"])
        duplicate = action == "duplicate"
        if duplicate:
            counts["itemsDuplicate"] += 1
            if not reparse and not self._duplicate_must_retry(result_file_id):
                return
            # Scheduled scans only reach this point for duplicates that are
            # NOT cleanly processed (stuck 'processing' or 'failed'): the
            # known-URL pre-check already skips processed files before the
            # download. Re-parsing either picks up a board-side fix of a
            # previously broken PDF (status -> processed) or honestly marks
            # the file failed instead of leaving it 'processing' forever.
        else:
            counts["itemsNew"] += 1

        if result_file_id:
            try:
                self.ingest.update_result_file_status(result_file_id, status="processing")
            except Exception:
                log.warning("failed to mark result file %s as processing", result_file_id,
                            exc_info=True)

        try:
            parse_result = self._parse_pdf_bytes(data)
        except Exception as exc:
            # Honest status: a registered file whose parse failed must not sit
            # in 'processing' forever in the admin panel. Scheduled scans keep
            # retrying it — it is not in the known-URL set unless excluded-marked.
            self._mark_result_file_failed(result_file_id, exc)
            raise

        def _finish_status() -> None:
            if not result_file_id:
                return
            try:
                if parse_result.records:
                    self.ingest.update_result_file_status(
                        result_file_id, status="processed", record_count=len(parse_result.records))
                else:
                    reason = "; ".join(parse_result.warnings[:3]) or "parsed 0 student records"
                    self.ingest.update_result_file_status(
                        result_file_id, status="failed", record_count=0, error=reason)
            except Exception:
                log.warning("failed to report parse status for result file %s", result_file_id,
                            exc_info=True)

        records_payload = []
        for rec in parse_result.records:
            records_payload.append({
                "resultFileId": result_file_id,
                "roll": rec.roll,
                **({"gpa": rec.gpa} if rec.gpa is not None else {}),
                **({"cgpa": rec.cgpa} if rec.cgpa is not None else {}),
                **({"registrationNo": rec.registration_no} if rec.registration_no else {}),
                **({"name": rec.name} if rec.name else {}),
                **({"institute": rec.institute} if rec.institute else {}),
                **({"status": normalize_status(rec.status)} if normalize_status(rec.status) else {}),
                # Cumulative (gpa-map) sheets carry every semester's GPA on one
                # line — shipped verbatim so the marksheet can show ALL
                # semesters, not just the sheet's own exam semester.
                **({"semesterGpas": rec.semester_gpas} if rec.semester_gpas else {}),
                **({"examSemester": rec.exam_semester} if rec.exam_semester else {}),
                "subjects": rec.subjects or [],
                "raw": {"line": (rec.raw or {}).get("line", "")[:500],
                        "sourceUrl": item.url},
                **({"examYear": meta["examYear"]} if meta["examYear"] else {}),
                **({"curriculumSlug": meta["curriculumSlug"]} if meta["curriculumSlug"] else {}),
                **({"semester": meta["semester"]} if meta["semester"] else {}),
            })
        inserted_total = 0
        try:
            for i in range(0, len(records_payload), RECORD_BATCH_SIZE):
                chunk = records_payload[i:i + RECORD_BATCH_SIZE]
                if not chunk:
                    continue
                result = self.ingest.ingest_records_bulk(chunk)
                inserted_total += int(result.get("inserted", 0))
        except Exception as exc:
            self._mark_result_file_failed(result_file_id, exc)
            raise
        counts["recordsInserted"] += inserted_total
        _finish_status()

    def _mark_result_file_failed(self, result_file_id: str | None, exc: Exception) -> None:
        """Report a parse/store failure on a registered result file as
        status=failed (instead of leaving it stuck in 'processing')."""
        if not result_file_id:
            return
        try:
            self.ingest.update_result_file_status(
                result_file_id, status="failed", record_count=0,
                error=str(exc)[:2000])
        except Exception:
            log.warning("failed to mark result file %s as failed", result_file_id,
                        exc_info=True)

    def _discover_result_notices(self, job: dict[str, Any]) -> list[dict[str, Any]]:
        from pymongo import MongoClient

        filters = job.get("filters") or {}
        query: dict[str, Any] = {
            "deletedAt": None,
            "pdfUrl": {"$exists": True, "$nin": [None, ""]},
        }
        # Default: only notices already classified as result notices. Deep
        # scan lifts the category restriction — every notice PDF is probed
        # for gazette content before anything is imported.
        if not filters.get("deepScan"):
            query["category"] = "result_notice"
        if filters.get("sourceId"):
            from bson import ObjectId

            query["sourceId"] = ObjectId(filters["sourceId"]) if ObjectId.is_valid(filters["sourceId"]) else None
        client = MongoClient(self.mongo_uri, serverSelectionTimeoutMS=10000)
        try:
            docs = list(client[self.db_name]["btebnotices"]
                        .find(query, {"title": 1, "category": 1, "pdfUrl": 1, "pdfSha256": 1, "publishedAt": 1})
                        .sort("publishedAt", 1))
            return docs
        finally:
            client.close()

    def _import_one_result_pdf(self, job_id: str, notice: dict[str, Any], counts: dict[str, Any],
                               reparse: bool = False, probe: bool = False) -> None:
        pdf_url = notice.get("pdfUrl")
        if not pdf_url:
            raise ValueError("notice has no pdfUrl")

        # The monitor already hashed this PDF when the notice was ingested; use
        # that hash for the dedup check first so known duplicates are never
        # downloaded again. If it turns out to be new, download and verify.
        # With filters.reparse=true an already-known file is downloaded and
        # re-parsed again (records upsert on {resultFileId, roll} — idempotent,
        # never duplicates) so improved parsing can fill in missed records.
        # In probe (deep-scan) mode nothing is registered before the PDF has
        # proven to be a gazette, so notice letters never become result files.
        known_hash = notice.get("pdfSha256") or None
        result_file_id: str | None = None
        duplicate = False
        if known_hash and not probe:
            action, result_file_id = self.ingest.ingest_result_file(
                source_url=pdf_url, sha256=known_hash)
            if action == "duplicate":
                if not reparse:
                    counts["itemsDuplicate"] += 1
                    return
                counts["itemsDuplicate"] += 1
                duplicate = True

        data = self.fetcher.download_bytes(pdf_url)
        if len(data) > self.max_pdf_bytes:
            raise ValueError(f"pdf too large ({len(data)} bytes)")
        if not bteb_monitor.looks_like_pdf(data):
            raise ValueError("downloaded file is not a PDF")
        sha256 = bteb_monitor.sha256_of(data)
        if known_hash and sha256 != known_hash:
            raise ValueError("downloaded PDF hash does not match the notice's recorded pdfSha256")

        if probe:
            tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
            try:
                tmp.write(data)
                tmp.close()
                if not parser_module.gazette_probe(tmp.name):
                    counts["skippedItems"] += 1
                    log.debug("deep scan: notice PDF is not a gazette, skipped: %s", pdf_url)
                    return
            finally:
                try:
                    os.unlink(tmp.name)
                except OSError:
                    pass

        if known_hash and not probe:
            pass  # already registered above
        else:
            action, result_file_id = self.ingest.ingest_result_file(
                source_url=pdf_url, sha256=sha256)
            if action == "duplicate":
                counts["itemsDuplicate"] += 1
                if not reparse:
                    return
                duplicate = True
        if not duplicate:
            counts["itemsNew"] += 1

        # Real pipeline state: the file must never sit in 'pending' forever.
        # processing → processed | failed, with the failure reason recorded.
        if result_file_id:
            try:
                self.ingest.update_result_file_status(result_file_id, status="processing")
            except Exception:
                log.warning("failed to mark result file %s as processing", result_file_id, exc_info=True)

        # New gazette: parse and ingest student records in batches.
        parse_result = self._parse_pdf_bytes(data)

        def _finish_status() -> None:
            if not result_file_id:
                return
            try:
                if parse_result.records:
                    self.ingest.update_result_file_status(
                        result_file_id, status="processed", record_count=len(parse_result.records))
                else:
                    reason = "; ".join(parse_result.warnings[:3]) or "parsed 0 student records"
                    self.ingest.update_result_file_status(
                        result_file_id, status="failed", record_count=0, error=reason)
            except Exception:
                log.warning("failed to report parse status for result file %s", result_file_id, exc_info=True)

        batch_meta = {
            "noticeId": str(notice["_id"]),
            "sourceUrl": pdf_url,
            "sha256": sha256,
        }
        records_payload = []
        for rec in parse_result.records:
            records_payload.append({
                "resultFileId": result_file_id,
                "roll": rec.roll,
                **({"gpa": rec.gpa} if rec.gpa is not None else {}),
                **({"cgpa": rec.cgpa} if rec.cgpa is not None else {}),
                **({"registrationNo": rec.registration_no} if rec.registration_no else {}),
                **({"name": rec.name} if rec.name else {}),
                **({"institute": rec.institute} if rec.institute else {}),
                **({"status": normalize_status(rec.status)} if normalize_status(rec.status) else {}),
                # Cumulative (gpa-map) sheets carry every semester's GPA on one
                # line — shipped verbatim so the marksheet can show ALL
                # semesters, not just the sheet's own exam semester.
                **({"semesterGpas": rec.semester_gpas} if rec.semester_gpas else {}),
                **({"examSemester": rec.exam_semester} if rec.exam_semester else {}),
                "subjects": rec.subjects or [],
                "raw": {"line": (rec.raw or {}).get("line", "")[:500]},
            })
        inserted_total = 0
        for i in range(0, len(records_payload), RECORD_BATCH_SIZE):
            chunk = records_payload[i:i + RECORD_BATCH_SIZE]
            if not chunk:
                continue
            result = self.ingest.ingest_records_bulk(chunk)
            inserted_total += int(result.get("inserted", 0))
            invalid = int(result.get("invalidFileRefs", 0))
            if invalid:
                counts["errors"].append(f"{result_file_id}: {invalid} invalid file refs in batch")
        counts["recordsInserted"] += inserted_total
        for warning in parse_result.warnings[:20]:
            self.ingest.record_processing_error(
                stage="parse", message=warning, result_file_id=result_file_id,
                notice_id=str(notice["_id"]), import_job_id=job_id)
        # Only after the records are actually saved (or honestly failed) does
        # the file leave 'processing' — never a premature success report.
        _finish_status()

    def _parse_pdf_bytes(self, data: bytes):
        tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
        try:
            tmp.write(data)
            tmp.close()
            return parse_pdf(tmp.name)
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

    def _download_hash(self, pdf_url: str) -> str | None:
        data = self.fetcher.download_bytes(pdf_url)
        if len(data) > self.max_pdf_bytes:
            return None
        if not bteb_monitor.looks_like_pdf(data):
            return None
        return bteb_monitor.sha256_of(data)

    # ------------------------------------------------------------------ #
    # Pause / progress plumbing
    # ------------------------------------------------------------------ #
    def _check_pause(self, job_id: str, controls: _JobControls) -> None:
        if controls.status(job_id) == "paused":
            raise _Paused()

    def _progress(self, job_id: str, **fields: Any) -> None:
        payload = {k: v for k, v in fields.items() if v is not None or k in ("error", "finishedAt")}
        if not payload:
            return
        try:
            self.ingest.update_import_job_progress(job_id, payload)
        except Exception:
            log.exception("failed to push import progress for job %s", job_id)

    def _progress_counts(self, job_id: str, counts: dict[str, Any]) -> None:
        self._progress(job_id, processedItems=counts["itemsNew"] + counts["itemsDuplicate"]
                       + counts["failedItems"] + counts.get("skippedItems", 0),
                       newItems=counts["itemsNew"], duplicateItems=counts["itemsDuplicate"],
                       failedItems=counts["failedItems"])


class _Paused(Exception):
    """Raised internally when the job was paused by an admin."""


# --------------------------------------------------------------------------- #
# Module-level singleton (used by the FastAPI app)
# --------------------------------------------------------------------------- #

_importer: BtebImporter | None = None
_importer_lock = threading.Lock()


def build_importer(mongo_uri: str, db_name: str, node_api_url: str, service_token: str) -> BtebImporter:
    global _importer
    with _importer_lock:
        if _importer is None:
            ingest = NodeIngestClient(node_api_url, service_token)
            _importer = BtebImporter(ingest, mongo_uri=mongo_uri, db_name=db_name)
        return _importer


def get_importer() -> BtebImporter | None:
    return _importer
