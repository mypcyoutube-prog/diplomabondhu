"""Tests for the BTEB notice monitor (Phase B).

Uses synthetic HTML fixtures (allowed by the directive) — production data is
never faked. Real bteb.gov.bd connectivity is marked VERIFIED PENDING and must
be validated with a live fetch.
"""

from __future__ import annotations

import threading
import time

import pytest

from result_service.bteb_monitor import (
    BtebFetcher, BtebMonitor, NoticeItem, NodeIngestClient,
    classify_notice, parse_bteb_date, parse_notice_list,
)

HTML_ONE_PAGE = """
<html><body><table id="noticeTable"><tbody>
<tr class="table-tr">
  <td class="table-td" data-column="id">১</td>
  <td class="table-td" data-column="title">ডিপ্লোমা ইঞ্জিনিয়ারিং ৫ম পর্ব ফলাফল প্রকাশ সংক্রান্ত বিজ্ঞপ্তি</td>
  <td class="table-td">12/3/2026</td>
  <td class="table-td" data-column="title">ডিপ্লোমা ইঞ্জিনিয়ারিং ৫ম পর্ব ফলাফল প্রকাশ সংক্রান্ত বিজ্ঞপ্তি</td>
  <td class="table-td" data-column="files"><a href="https://objectstorage.example.com/office-bteb/notice-a.pdf" target="_blank"><i class="ph ph-file-pdf"></i></a></td>
  <td class="table-td" data-column="image"></td>
  <td class="table-td" data-column="publish_date"><span>০৩-১২-২০২৬</span></td>
  <td class="table-td centered"><a href="/pages/notices/notice-a-detail">দেখুন</a></td>
</tr>
<tr class="table-tr">
  <td class="table-td" data-column="id">২</td>
  <td class="table-td" data-column="title">ফরম ফিলআপ সংক্রান্ত জরুরি বিজ্ঞপ্তি সকল প্রতিষ্ঠানের জন্য</td>
  <td class="table-td">12/2/2026</td>
  <td class="table-td" data-column="title">ফরম ফিলআপ সংক্রান্ত জরুরি বিজ্ঞপ্তি সকল প্রতিষ্ঠানের জন্য</td>
  <td class="table-td" data-column="files"></td>
  <td class="table-td" data-column="image"></td>
  <td class="table-td" data-column="publish_date"><span>০২-১২-২০২৬</span></td>
  <td class="table-td centered"><a href="/pages/notices/notice-b-detail">দেখুন</a></td>
</tr>
</tbody></table></body></html>
"""

HTML_SECOND_PAGE = HTML_ONE_PAGE.replace("notice-a-detail", "notice-c-detail").replace("notice-a.pdf", "notice-c.pdf")


class FakeFetcher:
    """Offline stand-in for BtebFetcher (no network in unit tests)."""

    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.downloads: dict[str, bytes] = {}

    def get_text(self, url: str) -> str:
        if url not in self.pages:
            raise RuntimeError(f"unexpected fetch: {url}")
        return self.pages[url]

    def download_bytes(self, url: str) -> bytes:
        if url not in self.downloads:
            raise RuntimeError(f"unexpected download: {url}")
        return self.downloads[url]

    def close(self) -> None:
        pass


class FakeIngest:
    def __init__(self) -> None:
        self.notices: list[NoticeItem] = []
        self.jobs: list[dict] = []

    def ingest_notice(self, item: NoticeItem, pdf_sha256: str | None) -> str:
        if any(n.source_url == item.source_url for n in self.notices):
            return "duplicate"
        self.notices.append(item)
        return "created"

    def record_sync_job(self, **kwargs) -> None:
        self.jobs.append(kwargs)

    def close(self) -> None:
        pass


# ---- date / classification -------------------------------------------------

def test_bengali_date_parsing():
    assert parse_bteb_date("০৩-১২-২০২৬") == "2026-12-03"
    assert parse_bteb_date("১৩-০১-২০২৫") == "2025-01-13"
    assert parse_bteb_date("৩১-০২-২০২৬") is None  # impossible date -> None, never invented
    assert parse_bteb_date("") is None
    assert parse_bteb_date(None) is None


def test_notice_classification():
    assert classify_notice("ডিপ্লোমা ইঞ্জিনিয়ারিং ৫ম পর্ব ফলাফল প্রকাশ") == "result_notice"
    assert classify_notice("রেজাল্ট পুনঃনিরীক্ষণ সংক্রান্ত বিজ্ঞপ্তি") == "rescrutiny_notice"
    assert classify_notice("ফরম ফিলআপ সংক্রান্ত বিজ্ঞপ্তি") == "form_fillup_notice"
    assert classify_notice("সকল প্রতিষ্ঠানের ভর্তি সংক্রান্ত") == "admission_notice"
    assert classify_notice("শুভেচ্ছা বার্তা") == "other_official_notice"


# ---- HTML parsing -----------------------------------------------------------

def test_notice_list_parsing_extracts_title_date_and_pdf():
    items = parse_notice_list(HTML_ONE_PAGE, "https://bteb.gov.bd/site/view/notices")
    assert len(items) == 2
    first = items[0]
    assert first.title.startswith("ডিপ্লোমা ইঞ্জিনিয়ারিং ৫ম পর্ব ফলাফল")
    assert first.source_url == "https://bteb.gov.bd/pages/notices/notice-a-detail"
    assert first.pdf_url == "https://objectstorage.example.com/office-bteb/notice-a.pdf"
    assert first.published_iso() == "2026-12-03"
    second = items[1]
    assert second.pdf_url is None
    assert second.published_iso() == "2026-12-02"


def test_notice_list_parsing_ignores_header_and_pager_rows():
    items = parse_notice_list(HTML_ONE_PAGE, "https://bteb.gov.bd/site/view/notices")
    assert all(len(item.title) > 8 for item in items)


# ---- sync engine ------------------------------------------------------------

def test_sync_dedupes_across_pages_and_counts_duplicates_honestly():
    fetcher = FakeFetcher({
        "https://bteb.gov.bd/site/view/notices": HTML_ONE_PAGE,
        "https://bteb.gov.bd/site/view/notices?page=2": HTML_SECOND_PAGE,
        "https://bteb.gov.bd/site/view/notices?page=3": HTML_ONE_PAGE,  # repeated -> stop
    })
    ingest = FakeIngest()
    monitor = BtebMonitor(ingest, fetcher, download_pdfs=False)
    result = monitor.sync_source(
        source=type("S", (), {
            "id": "s1", "name": "BTEB Notices", "kind": "notices",
            "base_url": "https://bteb.gov.bd",
            "list_urls": ["https://bteb.gov.bd/site/view/notices"],
            "check_interval_minutes": 180, "enabled": True,
        })(),
        triggered_by="manual",
    )
    assert result["status"] == "success"
    assert result["itemsNew"] == 3
    assert len(ingest.notices) == 3
    assert ingest.jobs and ingest.jobs[0]["status"] == "success"

    # Second run: everything is a duplicate, no new rows.
    result2 = monitor.sync_source(
        source=type("S", (), {
            "id": "s1", "name": "BTEB Notices", "kind": "notices",
            "base_url": "https://bteb.gov.bd",
            "list_urls": ["https://bteb.gov.bd/site/view/notices"],
            "check_interval_minutes": 180, "enabled": True,
        })(),
        triggered_by="manual",
    )
    assert result2["itemsNew"] == 0
    assert result2["itemsDuplicate"] == 3
    assert len(ingest.notices) == 3


def test_sync_failure_is_recorded_honestly():
    class FailingFetcher(FakeFetcher):
        def get_text(self, url: str) -> str:
            raise RuntimeError("connection timeout")

    ingest = FakeIngest()
    monitor = BtebMonitor(ingest, FailingFetcher({}), download_pdfs=False)
    result = monitor.sync_source(
        source=type("S", (), {
            "id": "s2", "name": "Broken", "kind": "notices",
            "base_url": "https://bteb.gov.bd",
            "list_urls": ["https://bteb.gov.bd/site/view/notices"],
            "check_interval_minutes": 180, "enabled": True,
        })(),
        triggered_by="cron",
    )
    assert result["status"] == "failed"
    assert ingest.jobs and ingest.jobs[0]["status"] == "failed"
    assert "connection timeout" in (ingest.jobs[0]["error"] or "")


def test_pdf_download_validates_magic_bytes_and_hashes():
    ingest = FakeIngest()
    fetcher = FakeFetcher({"https://bteb.gov.bd/site/view/notices": HTML_ONE_PAGE})
    fetcher.downloads["https://objectstorage.example.com/office-bteb/notice-a.pdf"] = b"%PDF-1.7 fake pdf bytes"
    fetcher.downloads["https://objectstorage.example.com/office-bteb/notice-b.pdf"] = b"<html>not a pdf</html>"
    monitor = BtebMonitor(ingest, fetcher, download_pdfs=True)
    import hashlib
    good = monitor._download_and_hash("https://objectstorage.example.com/office-bteb/notice-a.pdf", [])
    assert good == hashlib.sha256(b"%PDF-1.7 fake pdf bytes").hexdigest()
    bad: list[str] = []
    assert monitor._download_and_hash("https://objectstorage.example.com/office-bteb/notice-b.pdf", bad) is None
    assert bad and "not a PDF" in bad[0]


# ---- scheduler ---------------------------------------------------------------

def test_scheduler_job_lock_prevents_concurrent_same_source_sync():
    monitor = BtebMonitor(FakeIngest(), FakeFetcher({}), download_pdfs=False)
    source = type("S", (), {"id": "s9", "name": "L", "kind": "notices", "base_url": "",
                            "list_urls": [], "check_interval_minutes": 180, "enabled": True})()
    gate = threading.Event()
    release = threading.Event()
    timings: list[str] = []

    original = monitor._sync_source_locked

    def slow_locked(src, triggered_by):  # emulate a long-running sync
        timings.append("start")
        gate.set()
        release.wait(timeout=5)
        timings.append("end")
        return original(src, triggered_by)

    monitor._sync_source_locked = slow_locked  # type: ignore[method-assign]

    thread = threading.Thread(target=lambda: monitor.sync_source(source))
    thread.start()
    gate.wait(timeout=5)
    monitor.sync_source(source)  # must block until the first finishes
    release.set()
    thread.join(timeout=5)
    assert timings == ["start", "end", "start", "end"]


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        import httpx

        if self.status_code >= 400:
            request = httpx.Request("POST", "http://node.invalid/x")
            raise httpx.HTTPStatusError(
                f"error {self.status_code}", request=request,
                response=httpx.Response(self.status_code, request=request)
            )

    def json(self) -> dict:
        return self._payload


class _FlakyBackend:
    """First POST returns a transient 500 (local Mongo strain), second succeeds."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def post(self, url: str, json: dict, headers: dict):  # noqa: A002
        self.calls.append(url)
        if len(self.calls) == 1:
            return _FakeResponse(500, {"success": False})
        return _FakeResponse(200, {"success": True, "data": {"action": "created"}})


def test_ingest_client_retries_once_on_transient_500(monkeypatch):
    monkeypatch.setattr("result_service.bteb_monitor.time.sleep", lambda *_: None)
    client = NodeIngestClient("http://node.invalid", "t")
    flaky = _FlakyBackend()
    client._client = flaky  # type: ignore[assignment]
    data = client._post("/api/v1/bteb/ingest/result-file", {"sourceUrl": "u", "sha256": "h"})
    assert data == {"action": "created"}
    assert len(flaky.calls) == 2  # exactly one retry, no more
