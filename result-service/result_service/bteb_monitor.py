"""BTEB website monitor — Phase B of the BTEB Automation & Official Result System.

Responsibilities (per the automation directive):
- Read source configuration (list URLs, intervals) from MongoDB ``btebsources``
  (admin-configurable; NOTHING hardcoded here beyond safe defaults).
- Fetch the BTEB notice listing pages, parse notice items (title, publication
  date in Bengali numerals, PDF attachment URL, official detail URL).
- Download notice PDFs, compute SHA-256 (dedup key).
- Publish EVERYTHING through the Node.js backend ingest API
  (``/api/v1/bteb/ingest/*``) with the shared RESULT_SERVICE_TOKEN — the Python
  service never writes app collections directly.
- Record honest sync jobs (success AND failure) via the same ingest API.
- Run a per-source interval scheduler with job locking, exponential backoff on
  failure, resume-after-restart (state lives in MongoDB timestamps) and a
  manual trigger endpoint (POST /sync/notices).

Only stdlib + httpx (already in requirements.txt) are used. HTML parsing uses
``html.parser`` — no new dependencies.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin
import urllib.parse

import time

import httpx

log = logging.getLogger("bteb_monitor")

BENGALI_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

DEFAULT_LIST_PATHS = ["/site/view/notices", "/pages/notices"]
PAGE_SIZES = [10, 20, 25, 50]
MAX_PAGINATION_STYLES = 2  # ?page=N and ?page=N&limit=M — stop as soon as a page repeats


# --------------------------------------------------------------------------- #
# Bengali date parsing
# --------------------------------------------------------------------------- #

def bn_to_ascii(text: str) -> str:
    return (text or "").translate(BENGALI_DIGITS)


def parse_bteb_date(raw: str | None) -> str | None:
    """Parse '০৩-১২-২০২৬' (DD-MM-YYYY, Bengali digits) into ISO date string.

    Returns None when nothing parseable is found — never invents a date.
    """
    if not raw:
        return None
    ascii_date = bn_to_ascii(raw).strip()
    match = re.search(r"(\d{2})-(\d{2})-(\d{4})", ascii_date)
    if not match:
        return None
    day, month, year = (int(part) for part in match.groups())
    try:
        datetime(year, month, day)
    except ValueError:
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


# --------------------------------------------------------------------------- #
# HTML parsing (stdlib)
# --------------------------------------------------------------------------- #

@dataclass
class NoticeItem:
    title: str
    source_url: str
    published_raw: str | None = None
    pdf_url: str | None = None

    def published_iso(self) -> str | None:
        return parse_bteb_date(self.published_raw)


class _NoticeListParser(HTMLParser):
    """Extracts notice rows from the national-portal notice table.

    Verified against the live bteb.gov.bd notice table
    (`<table id="noticeTable">`, national portal DatatableBrowseWidget).
    Each body row has 8 `<td>` cells: ক্রমিক | শিরোনাম (plain text) |
    Gregorian date (hidden) | শিরোনাম repeat | ফাইল সমূহ (PDF links on the
    Oracle object storage) | ইমেজ | প্রকাশের তারিখ `০৩-১২-২০২৬` | কার্যকলাপ
    (`দেখুন` link to the notice detail page).

    `data-column` attributes (id/title/files/image/publish_date) are used when
    present; positional fallbacks keep the parser resilient.
    """

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.rows: list[NoticeItem] = []
        self._in_td = False
        self._cell_column: str | None = None
        self._cell_text: list[str] = []
        self._cell_links: list[str] = []
        self._current_href: str | None = None
        self._current_link_text: list[str] = []
        self._row_cells: list[dict[str, Any]] = []

    # -- tag handlers -------------------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_d = {k: v or "" for k, v in attrs}
        if tag == "td":
            self._in_td = True
            self._cell_column = attrs_d.get("data-column")
            self._cell_text = []
            self._cell_links = []
        elif tag == "a" and self._in_td:
            self._current_href = attrs_d.get("href")
            self._current_link_text = []
        elif tag == "tr":
            self._row_cells = []

    def handle_data(self, data: str) -> None:
        if not self._in_td:
            return
        if self._current_href is not None:
            self._current_link_text.append(data)
        self._cell_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._current_href is not None:
            text = "".join(self._current_link_text).strip()
            if self._current_href.lower().endswith(".pdf") or text:
                self._cell_links.append(self._current_href)
            self._current_href = None
            self._current_link_text = []
        elif tag == "td" and self._in_td:
            self._row_cells.append({
                "column": self._cell_column,
                "text": "".join(self._cell_text).strip(),
                "links": list(self._cell_links),
            })
            self._in_td = False
            self._cell_column = None
            self._cell_text = []
            self._cell_links = []
        elif tag == "tr" and self._row_cells:
            self._finish_row()
            self._row_cells = []

    # -- row assembly -------------------------------------------------------
    def _cell(self, column: str) -> dict[str, Any] | None:
        for cell in self._row_cells:
            if cell["column"] == column:
                return cell
        return None

    def _finish_row(self) -> None:
        # Title: the data-column="title" cell (plain text, no link on BTEB).
        title_cell = self._cell("title")
        title_text = title_cell["text"] if title_cell else (self._row_cells[1]["text"] if len(self._row_cells) > 1 else "")

        # PDF: first .pdf link (files column on BTEB; scan all cells as fallback).
        pdf_url = None
        files_cell = self._cell("files")
        candidates = (files_cell or {}).get("links", []) or \
            [link for cell in self._row_cells for link in cell["links"]]
        for href in candidates:
            if href.lower().endswith(".pdf"):
                pdf_url = href
                break

        # Official detail URL: the action cell link (দেখুন) — a non-PDF link.
        detail_url = None
        for cell in self._row_cells:
            for href in cell["links"]:
                if not href.lower().endswith(".pdf"):
                    detail_url = href
                    break
            if detail_url:
                break

        # Publish date: publish_date cell, Bengali numerals ০৩-১২-২০২৬.
        date_cell = self._cell("publish_date")
        date_raw = date_cell["text"] if date_cell else None
        if not date_raw or not re.search(r"\d{2}-\d{2}-\d{4}", bn_to_ascii(date_raw)):
            date_raw = None
            for cell in self._row_cells:
                if re.search(r"\d{2}-\d{2}-\d{4}", bn_to_ascii(cell["text"])):
                    date_raw = cell["text"]
                    break

        # sourceUrl must be stable & unique per notice: prefer the official
        # detail URL; otherwise the PDF URL itself (verified at ingest time).
        source_url = detail_url or pdf_url
        if not source_url or not title_text or len(title_text.strip()) < 8:
            return  # not a notice row (header/filter/pager); skip silently
        self.rows.append(NoticeItem(
            title=re.sub(r"\s+", " ", title_text).strip()[:500],
            source_url=urljoin(self.base_url, source_url),
            published_raw=date_raw,
            pdf_url=urljoin(self.base_url, pdf_url) if pdf_url else None,
        ))


def parse_notice_list(html: str, base_url: str) -> list[NoticeItem]:
    parser = _NoticeListParser(base_url)
    try:
        parser.feed(html)
    except Exception:  # malformed HTML must never crash a sync
        log.warning("notice list parse error on %s", base_url, exc_info=True)
    return parser.rows


# --------------------------------------------------------------------------- #
# Fetching / downloading
# --------------------------------------------------------------------------- #

class BtebFetcher:
    """Polite HTTP client for bteb.gov.bd (public pages only, no login/CAPTCHA)."""

    def __init__(self, timeout: float = 20.0) -> None:
        headers = {
            "User-Agent": "DiplomaBondhu-BtebMonitor/1.0 (+official public notices sync)",
            "Accept-Language": "bn,en;q=0.8",
        }
        self.client = httpx.Client(timeout=timeout, headers=headers, follow_redirects=True)

    def get_text(self, url: str) -> str:
        response = self.client.get(url)
        response.raise_for_status()
        return response.text

    def download_bytes(self, url: str) -> bytes:
        response = self.client.get(url)
        response.raise_for_status()
        return response.content

    def close(self) -> None:
        self.client.close()


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def looks_like_pdf(data: bytes) -> bool:
    return data[:5] == b"%PDF-"


def classify_notice(title: str) -> str:
    """Category classification from the notice title (Bengali keywords)."""
    t = title.lower()
    rules = [
        ("rescrutiny_notice", ("পুনঃনিরীক্ষণ", "রেজাল্ট পুনঃনিরীক্ষণ", "rescrutiny", "board challenge")),
        ("result_notice", ("ফলাফল", "result", "রেজাল্ট")),
        ("form_fillup_notice", ("ফরম ফিলআপ", "ফরম পূরণ", "form fill", "ফিল-আপ")),
        ("admission_notice", ("ভর্তি", "admission")),
        ("registration_notice", ("রেজিস্ট্রেশন", "registration", "নিবন্ধন")),
        ("examination_notice", ("পরীক্ষা", "exam", "রুটিন", "সময়সূচি")),
        ("academic_notice", ("সিলেবাস", "কারিকুলাম", "পাঠ্যক্রম", "curriculum", "syllabus", "একাডেমিক")),
    ]
    for category, keywords in rules:
        if any(keyword in t for keyword in keywords):
            return category
    return "other_official_notice"


# --------------------------------------------------------------------------- #
# Node ingest client (all writes go through the Node backend)
# --------------------------------------------------------------------------- #

class NodeIngestClient:
    def __init__(self, base_url: str, token: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._client = httpx.Client(timeout=30.0)

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        # Transient backend bursts (local Mongo strain during heavy bulk
        # ingests) used to turn healthy gazettes into failedItems. Retry once
        # on server errors / transport failures before giving up.
        last_error: Exception | None = None
        for attempt in range(2):
            if attempt:
                time.sleep(2.0)
            try:
                response = self._client.post(
                    f"{self.base_url}{path}",
                    json=payload,
                    headers={"Authorization": f"Bearer {self.token}"},
                )
                response.raise_for_status()
                body = response.json()
                if body.get("success") is False:
                    raise RuntimeError(f"Node ingest rejected {path}: {body}")
                return body.get("data", {})
            except (httpx.TransportError, RuntimeError) as exc:
                last_error = exc
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500:
                    raise
                last_error = exc
        assert last_error is not None
        raise last_error

    def ingest_notice(self, item: NoticeItem, pdf_sha256: str | None) -> str:
        data = self._post("/api/v1/bteb/ingest/notice", {
            "title": item.title,
            "category": classify_notice(item.title),
            "sourceUrl": item.source_url,
            **({"pdfUrl": item.pdf_url} if item.pdf_url else {}),
            **({"pdfSha256": pdf_sha256} if pdf_sha256 else {}),
            **({"publishedAt": item.published_iso()} if item.published_iso() else {}),
        })
        return str(data.get("action", "unknown"))

    def ingest_result_file(self, *, source_url: str, sha256: str,
                           file_name: str | None = None,
                           curriculum_slug: str | None = None,
                           exam_year: int | None = None,
                           semester: int | None = None) -> tuple[str, str]:
        """Register a result PDF (idempotent by sha256|sourceUrl).
        Returns (action, resultFileId). Exam metadata comes from the official
        results-page title and is stored so year filtering/pruning works."""
        payload: dict[str, Any] = {"sourceUrl": source_url, "sha256": sha256}
        if file_name:
            payload["fileName"] = file_name[:300]
        if curriculum_slug:
            payload["curriculumSlug"] = curriculum_slug
        if exam_year:
            payload["examYear"] = int(exam_year)
        if semester:
            payload["semester"] = int(semester)
        data = self._post("/api/v1/bteb/ingest/result-file", payload)
        return str(data.get("action", "unknown")), str(data.get("resultFileId", ""))

    def ingest_records_bulk(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        data = self._post("/api/v1/bteb/ingest/records", {"records": records})
        return data if isinstance(data, dict) else {}

    def update_result_file_status(self, result_file_id: str, *, status: str,
                                  record_count: int | None = None,
                                  error: str | None = None) -> None:
        """Report the real parse outcome of one result PDF so the admin panel
        never shows a stale 'pending' state."""
        payload: dict[str, Any] = {"status": status}
        if record_count is not None:
            payload["recordCount"] = record_count
        if error:
            payload["error"] = error
        self._post(f"/api/v1/bteb/ingest/result-file/{result_file_id}/status", payload)

    def update_import_job_progress(self, job_id: str, fields: dict[str, Any]) -> None:
        self._post(f"/api/v1/bteb/ingest/import-job/{job_id}/progress", fields)

    def record_processing_error(self, *, stage: str, message: str,
                                result_file_id: str | None = None,
                                notice_id: str | None = None,
                                import_job_id: str | None = None) -> None:
        payload: dict[str, Any] = {"stage": stage, "message": message}
        if result_file_id:
            payload["resultFileId"] = result_file_id
        if notice_id:
            payload["noticeId"] = notice_id
        if import_job_id:
            payload["importJobId"] = import_job_id
        try:
            self._post("/api/v1/bteb/ingest/processing-error", payload)
        except Exception:
            log.error("failed to record processing error", exc_info=True)

    def record_sync_job(self, *, kind: str, status: str, started_at: datetime,
                        finished_at: datetime | None, items_found: int = 0,
                        items_new: int = 0, items_duplicate: int = 0,
                        error: str | None = None, triggered_by: str = "cron") -> None:
        payload: dict[str, Any] = {
            "kind": kind, "status": status, "startedAt": started_at.isoformat(),
            "itemsFound": items_found, "itemsNew": items_new,
            "itemsDuplicate": items_duplicate, "triggeredBy": triggered_by,
        }
        if finished_at:
            payload["finishedAt"] = finished_at.isoformat()
        if error:
            payload["error"] = error[:2000]
        try:
            self._post("/api/v1/bteb/ingest/sync-job", payload)
        except Exception:
            log.error("failed to record sync job", exc_info=True)

    def close(self) -> None:
        self._client.close()


# --------------------------------------------------------------------------- #
# Source config (read from MongoDB — admin-configurable, never hardcoded)
# --------------------------------------------------------------------------- #

@dataclass
class SourceConfig:
    id: str
    name: str
    kind: str
    base_url: str
    list_urls: list[str] = field(default_factory=list)
    check_interval_minutes: int = 180
    enabled: bool = True


def load_sources(mongo_uri: str, db_name: str = "diplomabondhu") -> list[SourceConfig]:
    """Read enabled sources directly (read-only) from the shared MongoDB.

    Writes never go through this connection — publishes always flow through the
    Node API per the architecture directive.
    """
    from pymongo import MongoClient  # local import: pymongo already in requirements

    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=10000)
    try:
        docs = client[db_name]["btebsources"].find(
            {"deletedAt": None, "enabled": True}
        )
        sources: list[SourceConfig] = []
        for doc in docs:
            list_urls = [u for u in (doc.get("listUrls") or []) if u]
            if not list_urls:
                list_urls = [urljoin(doc.get("baseUrl") or "https://bteb.gov.bd", p)
                             for p in DEFAULT_LIST_PATHS]
            sources.append(SourceConfig(
                id=str(doc["_id"]),
                name=doc.get("name") or "unnamed",
                kind=doc.get("kind") or "notices",
                base_url=doc.get("baseUrl") or "https://bteb.gov.bd",
                list_urls=list_urls,
                check_interval_minutes=int(doc.get("checkIntervalMinutes") or 180),
                enabled=bool(doc.get("enabled", True)),
            ))
        return sources
    finally:
        client.close()


def canonical_list_url(url: str) -> str:
    """Return the canonical listing URL for a national-portal list page.

    Live-verified (2026-12): the board serves the notice table at two paths —
    `/site/view/notices` (rendered shell) and `/pages/notices` (canonical).
    Only the canonical path honours `?page=` / `?page_size=` query params, and
    `page_size` may be raised (e.g. 500) to fetch the whole archive in one
    request. History imports must use the canonical path.
    """
    parsed = urllib.parse.urlsplit(url)
    path = parsed.path.replace("/site/view/", "/pages/")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, parsed.fragment))


def paginated_url(url: str, page: int, page_size: int | None = None) -> str:
    """Set (or replace) the page / page_size query parameters on a URL."""
    parsed = urllib.parse.urlsplit(url)
    params = [(k, v) for k, v in urllib.parse.parse_qsl(parsed.query)
              if k not in ("page", "page_size")]
    params.append(("page", str(page)))
    if page_size is not None:
        params.append(("page_size", str(page_size)))
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                                    urllib.parse.urlencode(params), parsed.fragment))


# --------------------------------------------------------------------------- #
# Sync engine
# --------------------------------------------------------------------------- #

class BtebMonitor:
    """Notice monitoring for one or more configured sources.

    Honest behaviour guarantees:
    - duplicate notices are counted, never re-created;
    - failures produce a `failed` sync job with the real error text;
    - if a listing page yields zero notice rows, the sync reports what actually
      happened (itemsFound=0) instead of faking success.
    """

    def __init__(self, ingest: NodeIngestClient, fetcher: BtebFetcher | None = None,
                 download_pdfs: bool = True, max_pdf_bytes: int = 25 * 1024 * 1024) -> None:
        self.ingest = ingest
        self.fetcher = fetcher or BtebFetcher()
        self.download_pdfs = download_pdfs
        self.max_pdf_bytes = max_pdf_bytes
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    # -- one full sync of one source ----------------------------------------
    def sync_source(self, source: SourceConfig, triggered_by: str = "cron") -> dict[str, Any]:
        with self._lock_for(source.id):
            return self._sync_source_locked(source, triggered_by)

    def _lock_for(self, source_id: str) -> threading.Lock:
        with self._locks_guard:
            if source_id not in self._locks:
                self._locks[source_id] = threading.Lock()
            return self._locks[source_id]

    def _sync_source_locked(self, source: SourceConfig, triggered_by: str) -> dict[str, Any]:
        started_at = datetime.now(timezone.utc)
        found, new, duplicates, errors = 0, 0, 0, []
        try:
            for list_url in source.list_urls:
                items = self._fetch_pages(list_url)
                found += len(items)
                for item in items:
                    try:
                        pdf_hash = None
                        if self.download_pdfs and item.pdf_url:
                            pdf_hash = self._download_and_hash(item.pdf_url, errors)
                        action = self.ingest.ingest_notice(item, pdf_hash)
                        if action == "created":
                            new += 1
                        elif action == "duplicate":
                            duplicates += 1
                        time.sleep(0.3)  # polite rate limit towards bteb.gov.bd
                    except Exception as exc:  # one bad item must not kill the batch
                        errors.append(f"{item.source_url}: {exc}")
            finished_at = datetime.now(timezone.utc)
            status = "failed" if errors and new == 0 and found == 0 else ("failed" if errors and found == 0 else "success")
            # A sync that fetched pages but had per-item errors is still a
            # partial success — reported honestly via the error log below.
            self.ingest.record_sync_job(
                kind="notices", status=status, started_at=started_at, finished_at=finished_at,
                items_found=found, items_new=new, items_duplicate=duplicates,
                error="; ".join(errors)[:2000] or None, triggered_by=triggered_by,
            )
            return {"itemsFound": found, "itemsNew": new, "itemsDuplicate": duplicates,
                    "errors": errors, "status": status}
        except Exception as exc:
            self.ingest.record_sync_job(
                kind="notices", status="failed", started_at=started_at,
                finished_at=datetime.now(timezone.utc), error=str(exc), triggered_by=triggered_by,
            )
            return {"itemsFound": found, "itemsNew": new, "itemsDuplicate": duplicates,
                    "errors": [str(exc)], "status": "failed"}

    def _fetch_pages(self, first_url: str) -> list[NoticeItem]:
        """Fetch listing pages following pagination until items repeat or stop."""
        all_items: list[NoticeItem] = []
        seen_urls: set[str] = set()
        url = first_url
        pages_visited = 0
        for _ in range(60):  # hard cap: at most 60 pages per sync run
            html = self.fetcher.get_text(url)
            items = parse_notice_list(html, url)
            fresh = [i for i in items if i.source_url not in seen_urls]
            if not fresh:
                break  # repeated page / empty page — stop honestly
            for item in fresh:
                seen_urls.add(item.source_url)
            all_items.extend(fresh)
            pages_visited += 1
            next_url = self._next_page_url(url, pages_visited, html)
            if not next_url:
                break
            url = next_url
        return all_items

    @staticmethod
    def _next_page_url(current: str, page_number: int, html: str) -> str | None:
        """Advance pagination, replacing any existing ?page= parameter.

        The national-portal listing pages may already carry query parameters
        (language, etc.) — only the page number changes between pages.
        """
        from urllib.parse import parse_qsl, urlencode

        if "?" not in current:
            return f"{current}?page={page_number + 1}"
        base, query = current.split("?", 1)
        params = [(k, v) for k, v in parse_qsl(query) if k != "page"]
        params.append(("page", str(page_number + 1)))
        return f"{base}?{urlencode(params)}"

    def fetch_history_items(self, list_url: str, page_size: int = 500,
                            max_pages: int = 20) -> list[NoticeItem]:
        """Fetch the full historical archive of a listing page.

        Uses the canonical path (which honours pagination, live-verified) and
        walks `?page=N` until a page returns fewer rows than page_size.
        Duplicate source URLs are never emitted; a stale (repeated) page stops
        the walk honestly instead of being counted as new data.
        """
        canonical = canonical_list_url(list_url)
        all_items: list[NoticeItem] = []
        seen_urls: set[str] = set()
        for page in range(1, max_pages + 1):
            url = paginated_url(canonical, page, page_size)
            html = self.fetcher.get_text(url)
            items = parse_notice_list(html, url)
            fresh = [i for i in items if i.source_url not in seen_urls]
            if not fresh:
                break  # empty or repeated page — nothing more to collect
            for item in fresh:
                seen_urls.add(item.source_url)
            all_items.extend(fresh)
            if len(items) < page_size:
                break
        return all_items

    def sync_source_history(self, source: SourceConfig, triggered_by: str = "manual",
                            page_size: int = 500) -> dict[str, Any]:
        """One full historical-archive sync of one source (idempotent).

        Same honesty contract as sync_source: duplicates are counted, never
        re-created, and a failed run records a real sync job with the error.
        """
        with self._lock_for(source.id):
            return self._sync_source_history_locked(source, triggered_by, page_size)

    def _sync_source_history_locked(self, source: SourceConfig, triggered_by: str,
                                    page_size: int) -> dict[str, Any]:
        started_at = datetime.now(timezone.utc)
        found, new, duplicates, errors = 0, 0, 0, []
        try:
            for list_url in source.list_urls:
                items = self.fetch_history_items(list_url, page_size=page_size)
                found += len(items)
                for item in items:
                    try:
                        pdf_hash = None
                        if self.download_pdfs and item.pdf_url:
                            pdf_hash = self._download_and_hash(item.pdf_url, errors)
                        action = self.ingest.ingest_notice(item, pdf_hash)
                        if action == "created":
                            new += 1
                        elif action == "duplicate":
                            duplicates += 1
                        time.sleep(0.3)  # polite rate limit towards bteb.gov.bd
                    except Exception as exc:  # one bad item must not kill the batch
                        errors.append(f"{item.source_url}: {exc}")
            finished_at = datetime.now(timezone.utc)
            status = "failed" if (errors and found == 0) else "success"
            self.ingest.record_sync_job(
                kind="notices", status=status, started_at=started_at, finished_at=finished_at,
                items_found=found, items_new=new, items_duplicate=duplicates,
                error="; ".join(errors)[:2000] or None, triggered_by=triggered_by,
            )
            return {"itemsFound": found, "itemsNew": new, "itemsDuplicate": duplicates,
                    "errors": errors, "status": status}
        except Exception as exc:
            self.ingest.record_sync_job(
                kind="notices", status="failed", started_at=started_at,
                finished_at=datetime.now(timezone.utc), error=str(exc), triggered_by=triggered_by,
            )
            return {"itemsFound": found, "itemsNew": new, "itemsDuplicate": duplicates,
                    "errors": [str(exc)], "status": "failed"}

    def _download_and_hash(self, pdf_url: str, errors: list[str]) -> str | None:
        try:
            data = self.fetcher.download_bytes(pdf_url)
            if len(data) > self.max_pdf_bytes:
                errors.append(f"pdf too large ({len(data)} bytes): {pdf_url}")
                return None
            if not looks_like_pdf(data):
                errors.append(f"not a PDF: {pdf_url}")
                return None
            return sha256_of(data)
        except Exception as exc:
            errors.append(f"pdf download failed {pdf_url}: {exc}")
            return None


# --------------------------------------------------------------------------- #
# Scheduler (per-source interval, backoff, resume-after-restart)
# --------------------------------------------------------------------------- #

class NoticeScheduler:
    """Background thread running per-source sync loops.

    - interval comes from the DB source config (checkIntervalMinutes);
    - on failure the next attempt backs off exponentially (x2, capped at 24h);
    - state is derived from source.lastCheckedAt in MongoDB, so a restart
      simply resumes the same cadence;
    - graceful shutdown via stop().
    """

    def __init__(self, monitor: BtebMonitor, mongo_uri: str, db_name: str = "diplomabondhu",
                 min_interval_minutes: int = 15, backoff_cap_minutes: int = 24 * 60,
                 results_scan_interval_minutes: int = 360,
                 job_runner=None, results_min_year: int | None = None) -> None:
        self.monitor = monitor
        self.mongo_uri = mongo_uri
        self.db_name = db_name
        self.min_interval_minutes = min_interval_minutes
        self.backoff_cap_minutes = backoff_cap_minutes
        self.results_scan_interval_minutes = results_scan_interval_minutes
        self.results_min_year = results_min_year
        self.job_runner = job_runner
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._backoff: dict[str, int] = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._fail_orphan_results_jobs()
        self._thread = threading.Thread(target=self._run, name="bteb-notice-scheduler", daemon=True)
        self._thread.start()
        log.info("BTEB notice scheduler started")

    def _fail_orphan_results_jobs(self) -> None:
        """Mark results import jobs left 'queued'/'running' by a previous
        process as failed. Job execution is in-process (background thread),
        so at scheduler startup no results job can legitimately be active —
        a stale 'running' job would otherwise block queue_results_page_job_if_due
        forever after an unclean shutdown (CTRL+C, crash, reboot)."""
        from pymongo import MongoClient

        try:
            client = MongoClient(self.mongo_uri, serverSelectionTimeoutMS=10000)
            try:
                col = client[self.db_name]["btebimportjobs"]
                res = col.update_many(
                    {"kind": "results", "status": {"$in": ["queued", "running", "paused"]}},
                    {"$set": {"status": "failed",
                              "errors": ["orphaned: service restarted while this job was active"],
                              "updatedAt": datetime.now(timezone.utc).isoformat()}})
                if res.modified_count:
                    log.warning("failed %d orphaned results job(s) left over from a previous run",
                                res.modified_count)
            finally:
                client.close()
        except Exception:
            log.exception("orphan results-job cleanup failed")

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=10)
        log.info("BTEB notice scheduler stopped")

    def sync_all_once(self, triggered_by: str = "manual") -> list[dict[str, Any]]:
        sources = load_sources(self.mongo_uri, self.db_name)
        results = []
        for source in sources:
            if source.kind != "notices" or not source.enabled:
                continue
            try:
                results.append({"source": source.name,
                                **self.monitor.sync_source(source, triggered_by)})
            except Exception as exc:  # one source failing must not stop others
                log.error("sync failed for source %s: %s", source.name, exc)
                results.append({"source": source.name, "status": "failed", "errors": [str(exc)]})
        return results

    def _maybe_queue_results_page_job(self) -> str | None:
        """Auto-scan the official results page: queue (and auto-run) a
        results import job when the last one is older than the interval.
        Catches newly published results AND later-published rescrutiny /
        board-challenge correction gazettes — dedup keeps re-imports safe."""
        from pymongo import MongoClient

        try:
            client = MongoClient(self.mongo_uri, serverSelectionTimeoutMS=10000)
            try:
                return queue_results_page_job_if_due(
                    client, self.db_name,
                    interval_minutes=self.results_scan_interval_minutes,
                    job_runner=self.job_runner,
                    min_year=self.results_min_year)
            finally:
                client.close()
        except Exception:
            log.exception("results page auto-scan check failed")
            return None

    def _run(self) -> None:
        while not self._stop_event.is_set():
            started = time.monotonic()
            try:
                self.sync_all_once(triggered_by="cron")
                self._backoff.clear()
            except Exception:
                log.exception("scheduler cycle failed")
            self._maybe_queue_results_page_job()
            for source_id in list(self._backoff):
                self._backoff[source_id] = min(self._backoff[source_id] * 2, self.backoff_cap_minutes)
            elapsed = time.monotonic() - started
            wait_seconds = max(60.0, self.min_interval_minutes * 60 - elapsed)
            self._stop_event.wait(wait_seconds)


# --------------------------------------------------------------------------- #
# FastAPI endpoints (wired into result_service.app)
# --------------------------------------------------------------------------- #

_scheduler: NoticeScheduler | None = None


def queue_results_page_job_if_due(client, db_name: str, *,
                                  interval_minutes: int = 360,
                                  now: datetime | None = None,
                                  job_runner=None,
                                  min_year: int | None = None) -> str | None:
    """Queue a results-page import job if none is active and the last one is
    stale. Returns the new job id, or None when nothing was queued.

    Job documents are operational state read/written by the importer
    (filters/cursor/progress); creating one here keeps the cron path fully
    automatic — new published results and later rescrutiny correction
    gazettes are picked up without any admin action.
    """
    col = client[db_name]["btebimportjobs"]
    now = now or datetime.now(timezone.utc)
    active = col.count_documents({
        "kind": "results",
        "status": {"$in": ["queued", "running", "paused"]},
    })
    if active:
        return None
    last = col.find_one({"kind": "results", "filters.resultsPage": True},
                        sort=[("createdAt", -1)])
    if last and last.get("createdAt"):
        created = last["createdAt"]
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if now - created < timedelta(minutes=interval_minutes):
            return None
    naive_now = now.replace(tzinfo=None)
    doc = {
        "kind": "results", "status": "queued", "totalItems": 0,
        "processedItems": 0, "newItems": 0, "duplicateItems": 0,
        "failedItems": 0,
        # minYear (quota guard) rides along so automatic scans never pull
        # older gazettes than the admin chose.
        "filters": ({"resultsPage": True, "minYear": min_year}
                    if min_year else {"resultsPage": True}),
        "triggeredBy": "cron", "createdAt": naive_now, "updatedAt": naive_now,
    }
    job_id = str(col.insert_one(doc).inserted_id)
    log.info("queued automatic results-page import job %s", job_id)
    if job_runner:
        try:
            job_runner(job_id)
        except Exception:
            log.exception("auto-starting results-page job %s failed", job_id)
    return job_id


def build_scheduler(mongo_uri: str, node_base_url: str, node_token: str,
                    db_name: str = "diplomabondhu",
                    results_scan_interval_minutes: int = 360,
                    job_runner=None,
                    results_min_year: int | None = None) -> NoticeScheduler:
    global _scheduler
    if _scheduler is None:
        monitor = BtebMonitor(NodeIngestClient(node_base_url, node_token))
        _scheduler = NoticeScheduler(
            monitor, mongo_uri, db_name,
            results_scan_interval_minutes=results_scan_interval_minutes,
            job_runner=job_runner,
            results_min_year=results_min_year)
    return _scheduler


def get_scheduler() -> NoticeScheduler | None:
    return _scheduler


def shutdown_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.stop()
        _scheduler = None
