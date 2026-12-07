"""Tests for the Phase C historical import engine (gazette parser + importer).

Synthetic fixtures only (directive Part 11): the gazette PDF fixture is a tiny
hand-written PDF with a real text layer, mirroring the live-verified BTEB
gazette layout:

    11077 - Greenland Fine Arts Institute ,Panchagarh
    258859 ( 4.00 ) 268650 ( 4.00 ) 268651 ( 4.00 ) 268654 ( 3.97 )
    268805 { 12111 (T), 12112 (T), 12113 (T) }
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from result_service import bteb_importer
from result_service.bteb_importer import BtebImporter, _Paused, _JobControls
from result_service.bteb_monitor import (
    BtebMonitor, NodeIngestClient, canonical_list_url, paginated_url,
)
from result_service.parser import normalize_status, parse_pdf

# --------------------------------------------------------------------------- #
# Minimal PDF writer (no dependencies): uncompressed single-page PDFs with a
# real text layer that pdfplumber/pypdfium2 can read.
# --------------------------------------------------------------------------- #

def make_text_pdf(path: Path, lines: list[str]) -> None:
    content_parts = ["BT /F1 12 Tf 50 750 Td 14 TL"]
    for line in lines:
        safe = line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        content_parts.append(f"({safe}) Tj T*")
    content_parts.append("ET")
    stream = " ".join(content_parts).encode("latin-1", "replace")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
         b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"),
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref_at = len(out)
    out += b"xref\n0 %d\n" % (len(objects) + 1)
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref_at)
    path.write_bytes(bytes(out))


GAZETTE_LINES = [
    "Bangladesh Technical Education Board",
    "Advanced Certificate Course (One Year) 1st Semester Result, 2026",
    "11077 - Greenland Fine Arts Institute ,Panchagarh",
    "1 It is to be notified all concerned that roll numbers with GPA who have passed in",
    "258859 ( 4.00 ) 268650 ( 4.00 ) 268651 ( 4.00 ) 268654 ( 3.97 )",
    "268655 ( 4.00 ) 268802 ( 3.91 )",
    "2 It is to be notified all concerned that roll numbers who have failed up to three subjects in the",
    "268805 { 12111 (T), 12112 (T), 12113 (T) } 268969 { 12212 (T) }",
    "3 It is to be notified all concerned that roll numbers who have failed in four or more subjects",
    "268870 { 12111 (T), 12112 (T), 12113 (T), 12114 (T) }",
]

# --------------------------------------------------------------------------- #
# Gazette parser
# --------------------------------------------------------------------------- #

def test_gazette_pdf_parsed_via_router(tmp_path: Path) -> None:
    pdf = tmp_path / "gazette.pdf"
    make_text_pdf(pdf, GAZETTE_LINES)
    result = parse_pdf(str(pdf))
    by_roll = {r.roll: r for r in result.records}
    # passed pairs with GPA and institute context
    assert by_roll["258859"].gpa == 4.00
    assert by_roll["258859"].status == "pass"
    assert by_roll["268802"].gpa == 3.91
    assert "Greenland" in (by_roll["258859"].institute or "")
    assert by_roll["258859"].institute_code == "11077"
    # failed-up-to-3 block -> fail with subject codes
    assert by_roll["268805"].status == "fail"
    assert {"code": "12111", "type": "T"} in by_roll["268805"].subjects
    # failed-4+ block -> refer
    assert by_roll["268870"].status == "refer"
    assert len(by_roll["268870"].subjects) == 4
    # no fabricated data: every record has a roll, nothing else invented
    for rec in result.records:
        assert rec.roll.isdigit() and rec.roll.isascii()


def test_gazette_detection_threshold(tmp_path: Path) -> None:
    from result_service.parser import _looks_like_gazette

    gazette = tmp_path / "gazette.pdf"
    make_text_pdf(gazette, GAZETTE_LINES)
    assert _looks_like_gazette(str(gazette)) is True

    # A notice-like PDF with phone/memo junk lines: (a) never gazette-routed,
    # (b) never yields records from cover-page junk.
    notice = tmp_path / "notice.pdf"
    make_text_pdf(notice, [
        "Memo No. 57.17.0000.304.35.012",
        "phone: 02-55074163, www.bteb.gov.bd",
        "Signed by the Controller of Examinations",
    ])
    assert _looks_like_gazette(str(notice)) is False
    assert parse_pdf(str(notice)).records == []


def test_normalize_status_mapping() -> None:
    assert normalize_status("pass") == "pass"
    assert normalize_status("referred") == "referred"
    assert normalize_status("refer") == "referred"
    assert normalize_status("expelled") == "fail"
    assert normalize_status("dropped") == "fail"
    assert normalize_status(None) is None
    assert normalize_status("weird") == "unknown"


# --------------------------------------------------------------------------- #
# Canonical pagination helpers
# --------------------------------------------------------------------------- #

def test_canonical_list_url_rewrites_site_view_path() -> None:
    assert canonical_list_url("https://bteb.gov.bd/site/view/notices") == "https://bteb.gov.bd/pages/notices"


def test_paginated_url_replaces_page_params() -> None:
    url = paginated_url("https://bteb.gov.bd/pages/notices?page=9&page_size=10&lang=bn", 2, 500)
    assert "page=2" in url and "page_size=500" in url and "lang=bn" in url
    assert "page=9" not in url


# --------------------------------------------------------------------------- #
# History fetch (monitor)
# --------------------------------------------------------------------------- #

class FakeFetcher:
    def __init__(self, pages: dict[str, str], downloads: dict[str, bytes] | None = None) -> None:
        self.pages = pages
        self.downloads = downloads or {}

    def get_text(self, url: str) -> str:
        if url not in self.pages:
            raise RuntimeError(f"unexpected fetch: {url}")
        return self.pages[url]

    def download_bytes(self, url: str) -> bytes:
        return self.downloads[url]

    def close(self) -> None:
        pass


def _notice_html(slug: str, n: int) -> str:
    rows = "".join(
        f"<tr><td data-column='id'>{i}</td>"
        f"<td data-column='title'>Notice {slug} {i} title text</td>"
        f"<td>12/3/2026</td>"
        f"<td data-column='title'>Notice {slug} {i} title text</td>"
        f"<td data-column='files'></td><td data-column='image'></td>"
        f"<td data-column='publish_date'><span>০৩-১২-২০২৬</span></td>"
        f"<td><a href='/pages/notices/{slug}-{i}-detail'>দেখুন</a></td></tr>"
        for i in range(n)
    )
    return f"<html><body><table>{rows}</table></body></html>"


def test_fetch_history_items_walks_pages_and_stops() -> None:
    pages = {
        "https://bteb.gov.bd/pages/notices?page=1&page_size=3": _notice_html("a", 3),
        "https://bteb.gov.bd/pages/notices?page=2&page_size=3": _notice_html("b", 2),  # shorter -> last page
    }
    monitor = BtebMonitor(NodeIngestClient("http://node.invalid", "t"), fetcher=FakeFetcher(pages),
                          download_pdfs=False)
    items = monitor.fetch_history_items("https://bteb.gov.bd/site/view/notices", page_size=3)
    assert len(items) == 5
    assert all(item.source_url.endswith("-detail") for item in items)


def test_fetch_history_items_stops_on_repeated_page() -> None:
    same = _notice_html("a", 3)
    pages = {
        "https://bteb.gov.bd/pages/notices?page=1&page_size=3": same,
        "https://bteb.gov.bd/pages/notices?page=2&page_size=3": same,  # stale page
    }
    monitor = BtebMonitor(NodeIngestClient("http://node.invalid", "t"), fetcher=FakeFetcher(pages),
                          download_pdfs=False)
    items = monitor.fetch_history_items("https://bteb.gov.bd/pages/notices", page_size=3)
    assert len(items) == 3  # repeated page is not double-counted


# --------------------------------------------------------------------------- #
# Importer: results flow with fakes (no network, no Mongo)
# --------------------------------------------------------------------------- #

class RecordingIngest:
    def __init__(self, duplicate_first: bool = False) -> None:
        self.duplicate_first = duplicate_first
        self.result_files: list[dict] = []
        self.record_batches: list[list[dict]] = []
        self.progress: list[tuple[str, dict]] = []
        self.errors: list[dict] = []
        self.file_statuses: list[dict] = []

    def ingest_result_file(self, *, source_url: str, sha256: str,
                           file_name: str | None = None,
                           curriculum_slug: str | None = None,
                           exam_year: int | None = None,
                           semester: int | None = None) -> tuple[str, str]:
        if self.duplicate_first and not self.result_files:
            return "duplicate", "00000000000000000000000d"
        rid = f"{'a' * 23}{len(self.result_files) + 1}"
        self.result_files.append({"sourceUrl": source_url, "sha256": sha256, "id": rid,
                                  "fileName": file_name, "curriculumSlug": curriculum_slug,
                                  "examYear": exam_year, "semester": semester})
        return "created", rid

    def ingest_records_bulk(self, records: list[dict]) -> dict:
        self.record_batches.append(records)
        return {"inserted": len(records), "duplicates": 0, "invalidFileRefs": 0}

    def update_result_file_status(self, result_file_id: str, *, status: str,
                                  record_count: int | None = None,
                                  error: str | None = None) -> None:
        self.file_statuses.append({"id": result_file_id, "status": status,
                                   "recordCount": record_count, "error": error})

    def update_import_job_progress(self, job_id: str, fields: dict) -> None:
        self.progress.append((job_id, fields))

    def record_processing_error(self, **kwargs) -> None:
        self.errors.append(kwargs)


class FakeControls:
    """In-memory stand-in for the read-only job-status polling."""

    def __init__(self, statuses: list[str], filters: dict | None = None) -> None:
        self.statuses = list(statuses)
        self.filters = filters or {}

    def get(self, job_id: str):
        return {"_id": job_id, "status": self.statuses[0], "kind": "results", "cursor": None,
                "filters": self.filters}

    def status(self, job_id: str) -> str | None:
        return self.statuses[0] if self.statuses else "running"

    def advance(self) -> None:
        if len(self.statuses) > 1:
            self.statuses.pop(0)

    def close(self) -> None:
        pass


@pytest.fixture()
def gazette_pdf_bytes(tmp_path: Path) -> bytes:
    pdf = tmp_path / "g.pdf"
    make_text_pdf(pdf, GAZETTE_LINES)
    return pdf.read_bytes()


def _notice_doc(pdf_url: str) -> dict:
    return {"_id": "5f1a" + "0" * 20, "title": "ডিপ্লোমা ফলাফল", "pdfUrl": pdf_url,
            "pdfSha256": None, "publishedAt": None}


def test_results_import_full_flow(monkeypatch, gazette_pdf_bytes: bytes) -> None:
    downloads = {"https://objectstorage.example.com/gazette.pdf": gazette_pdf_bytes}
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeFetcher({}, downloads), mongo_uri="mongodb://invalid",
                            db_name="test")

    monkeypatch.setattr(BtebImporter, "_discover_result_notices",
                        lambda self, job: [_notice_doc("https://objectstorage.example.com/gazette.pdf")])
    monkeypatch.setattr(bteb_importer, "_JobControls", lambda uri, db: FakeControls(["queued"]))

    summary = importer.run_job("5e0f" + "0" * 20)

    assert summary["status"] == "completed"
    assert summary["itemsNew"] == 1
    assert summary["recordsInserted"] == 8
    assert ingest.record_batches, "records must be ingested through the Node API"
    flat = [r for batch in ingest.record_batches for r in batch]
    rolls = {r["roll"] for r in flat}
    assert "258859" in rolls and "268805" in rolls
    fail_rec = next(r for r in flat if r["roll"] == "268805")
    assert fail_rec["status"] == "fail"
    assert all(r["resultFileId"] == ingest.result_files[0]["id"] for r in flat)
    statuses = [p.get("status") for _, p in ingest.progress if "status" in p]
    assert statuses[0] == "running" and statuses[-1] == "completed"


def test_results_import_duplicate_pdf_skips_parsing(monkeypatch) -> None:
    ingest = RecordingIngest(duplicate_first=True)
    importer = BtebImporter(ingest, fetcher=FakeFetcher({}, {}), mongo_uri="mongodb://invalid",
                            db_name="test")
    # The monitor recorded this PDF's hash at notice time -> duplicate detected
    # WITHOUT downloading the file again.
    notice = _notice_doc("https://objectstorage.example.com/x.pdf")
    notice["pdfSha256"] = "a" * 64
    monkeypatch.setattr(BtebImporter, "_discover_result_notices",
                        lambda self, job: [notice])
    monkeypatch.setattr(bteb_importer, "_JobControls", lambda uri, db: FakeControls(["queued"]))
    summary = importer.run_job("5e0f" + "1" * 20)
    assert summary["status"] == "completed"
    assert summary["itemsDuplicate"] == 1 and summary["itemsNew"] == 0
    assert ingest.record_batches == []


GRADE_GAZETTE_LINES = [
    "Bangladesh Technical Education Board",
    "National Skill Standard Basic Certificate Course (360 Hours) Result July-Sep, 2026",
    "Memo No. 57.17.0000.304.35.012.14.666(2063) Dated : 29-11-2026",
    "Institute: 20337 - Citizen Institute (C.I), Bogura",
    "Session: July - September",
    "Trade: 107 - Care Giving (Child & Old)",
    "3026058576( A+ ) 3026058577( F ) 3026058578( A+ )",
    "Trade: 120 - Animal Rearer",
    "3026058579( A ) 3026058580( F )",
]


def test_letter_grade_gazette_parsed_with_trade_and_grade(tmp_path: Path) -> None:
    # Live-verified format: skill-course gazettes print "roll ( LETTER )"
    # instead of "roll ( GPA )". F means failed; the trade line supplies the
    # course code/name carried on each record's subject entry.
    pdf = tmp_path / "grade.pdf"
    make_text_pdf(pdf, GRADE_GAZETTE_LINES)
    result = parse_pdf(str(pdf))
    assert result.warnings == [], f"unexpected warnings: {result.warnings}"
    by_roll = {r.roll: r for r in result.records}
    assert set(by_roll) == {"3026058576", "3026058577", "3026058578", "3026058579", "3026058580"}

    a_plus = by_roll["3026058576"]
    assert a_plus.status == "pass"
    assert a_plus.gpa is None  # no GPA exists in this format — never invented
    assert a_plus.subjects == [{"code": "107", "name": "Care Giving (Child & Old)", "grade": "A+"}]

    failed = by_roll["3026058577"]
    assert failed.status == "fail"
    assert failed.subjects[0]["grade"] == "F"

    other_trade = by_roll["3026058579"]
    assert other_trade.status == "pass"
    assert other_trade.subjects[0]["code"] == "120"
    assert other_trade.institute_code == "20337"


def test_results_import_reparse_reprocesses_duplicate(monkeypatch, gazette_pdf_bytes: bytes) -> None:
    # filters.reparse=true re-downloads and re-parses an already-known file so
    # improved parsing can fill in missed records; records upsert idempotently.
    from result_service.bteb_monitor import sha256_of

    ingest = RecordingIngest(duplicate_first=True)
    downloads = {"https://objectstorage.example.com/gazette.pdf": gazette_pdf_bytes}
    importer = BtebImporter(ingest, fetcher=FakeFetcher({}, downloads), mongo_uri="mongodb://invalid",
                            db_name="test")
    notice = _notice_doc("https://objectstorage.example.com/gazette.pdf")
    notice["pdfSha256"] = sha256_of(gazette_pdf_bytes)
    monkeypatch.setattr(BtebImporter, "_discover_result_notices",
                        lambda self, job: [notice])
    monkeypatch.setattr(bteb_importer, "_JobControls",
                        lambda uri, db: FakeControls(["queued"], filters={"reparse": True}))

    summary = importer.run_job("5e0f" + "2" * 20)

    assert summary["status"] == "completed"
    assert summary["itemsDuplicate"] == 1 and summary["itemsNew"] == 0
    assert ingest.record_batches, "reparse must still ingest records for a known file"
    flat = [r for batch in ingest.record_batches for r in batch]
    assert all(r["resultFileId"] == "00000000000000000000000d" for r in flat)


def test_deep_scan_skips_notice_pdfs(monkeypatch, tmp_path: Path) -> None:
    # Deep scan (filters.deepScan=true) probes every notice PDF; a notice
    # letter with no gazette grammar must be skipped WITHOUT creating a
    # result file or ingesting any records.
    notice_pdf = tmp_path / "notice.pdf"
    make_text_pdf(notice_pdf, [
        "Bangladesh Technical Education Board",
        "Memo No: bteb/2026/111 , phone 555-0100",
        "This is a general instruction letter for institutes.",
    ])
    downloads = {"https://objectstorage.example.com/notice.pdf": notice_pdf.read_bytes()}
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeFetcher({}, downloads), mongo_uri="mongodb://invalid",
                            db_name="test")
    notice = _notice_doc("https://objectstorage.example.com/notice.pdf")
    notice["category"] = "examination_notice"
    monkeypatch.setattr(BtebImporter, "_discover_result_notices",
                        lambda self, job: [notice])
    monkeypatch.setattr(bteb_importer, "_JobControls",
                        lambda uri, db: FakeControls(["queued"], filters={"deepScan": True}))

    summary = importer.run_job("5e0f" + "3" * 20)

    assert summary["status"] == "completed"
    assert ingest.result_files == [], "a notice letter must never become a result file"
    assert ingest.record_batches == []
    assert summary["skippedItems"] == 1


def test_deep_scan_imports_gazette_attached_to_other_category(monkeypatch, gazette_pdf_bytes: bytes) -> None:
    # A real gazette attached to an examination/other notice must be found
    # and imported by the deep scan (default discovery only looks at
    # result_notice items).
    downloads = {"https://objectstorage.example.com/gazette.pdf": gazette_pdf_bytes}
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeFetcher({}, downloads), mongo_uri="mongodb://invalid",
                            db_name="test")
    notice = _notice_doc("https://objectstorage.example.com/gazette.pdf")
    notice["category"] = "examination_notice"
    monkeypatch.setattr(BtebImporter, "_discover_result_notices",
                        lambda self, job: [notice])
    monkeypatch.setattr(bteb_importer, "_JobControls",
                        lambda uri, db: FakeControls(["queued"], filters={"deepScan": True}))

    summary = importer.run_job("5e0f" + "4" * 20)

    assert summary["status"] == "completed"
    assert summary["itemsNew"] == 1 and summary["skippedItems"] == 0
    assert len(ingest.result_files) == 1
    assert ingest.file_statuses[-1]["status"] == "processed"


def test_results_import_download_failure_recorded_honestly(monkeypatch) -> None:
    class FailingFetcher:
        def download_bytes(self, url: str) -> bytes:
            raise RuntimeError("connection reset")

        def close(self) -> None:
            pass

    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FailingFetcher(), mongo_uri="mongodb://invalid",
                            db_name="test")
    monkeypatch.setattr(BtebImporter, "_discover_result_notices",
                        lambda self, job: [_notice_doc("https://objectstorage.example.com/x.pdf")])
    monkeypatch.setattr(bteb_importer, "_JobControls", lambda uri, db: FakeControls(["queued"]))
    summary = importer.run_job("5e0f" + "2" * 20)
    assert summary["status"] == "failed"
    assert summary["failedItems"] == 1
    assert ingest.errors and ingest.errors[0]["stage"] == "import"


def test_results_import_respects_pause_between_items(monkeypatch, gazette_pdf_bytes: bytes) -> None:
    downloads = {"https://objectstorage.example.com/gazette.pdf": gazette_pdf_bytes,
                 "https://objectstorage.example.com/gazette2.pdf": gazette_pdf_bytes}
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeFetcher({}, downloads), mongo_uri="mongodb://invalid",
                            db_name="test")
    controls = FakeControls(["queued", "running", "paused"])
    monkeypatch.setattr(BtebImporter, "_discover_result_notices",
                        lambda self, job: [_notice_doc("https://objectstorage.example.com/gazette.pdf"),
                                           _notice_doc("https://objectstorage.example.com/gazette2.pdf")])
    monkeypatch.setattr(bteb_importer, "_JobControls", lambda uri, db: controls)
    # The admin pauses the job right after the first item completes (the
    # importer must honour it before starting the next item).
    original_progress = RecordingIngest.update_import_job_progress

    def pausing_progress(self, job_id: str, fields: dict) -> None:
        original_progress(self, job_id, fields)
        if "cursor" in fields:
            controls.statuses = ["paused"]

    monkeypatch.setattr(RecordingIngest, "update_import_job_progress", pausing_progress)
    summary = importer.run_job("5e0f" + "3" * 20)
    assert summary["status"] == "paused"
    assert len(ingest.result_files) == 1, "only the first item must complete before the pause"


def test_run_job_rejects_running_job(monkeypatch) -> None:
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeFetcher({}, {}), mongo_uri="mongodb://invalid",
                            db_name="test")

    class BusyControls(FakeControls):
        def get(self, job_id: str):
            return {"_id": job_id, "status": "running", "kind": "notices", "cursor": None, "filters": {}}

    monkeypatch.setattr(bteb_importer, "_JobControls", lambda uri, db: BusyControls([]))
    with pytest.raises(ValueError, match="running"):
        importer.run_job("5e0f" + "4" * 20)

# --------------------------------------------------------------------------- #
# Result-file status honesty: pending → processing → processed | failed
# --------------------------------------------------------------------------- #

def test_results_import_reports_processed_status(monkeypatch, gazette_pdf_bytes: bytes) -> None:
    downloads = {"https://objectstorage.example.com/gazette.pdf": gazette_pdf_bytes}
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeFetcher({}, downloads), mongo_uri="mongodb://invalid",
                            db_name="test")
    monkeypatch.setattr(BtebImporter, "_discover_result_notices",
                        lambda self, job: [_notice_doc("https://objectstorage.example.com/gazette.pdf")])
    monkeypatch.setattr(bteb_importer, "_JobControls", lambda uri, db: FakeControls(["queued"]))

    summary = importer.run_job("5e0f" + "5" * 20)

    assert summary["status"] == "completed"
    rid = ingest.result_files[0]["id"]
    statuses = [s for s in ingest.file_statuses if s["id"] == rid]
    assert [s["status"] for s in statuses] == ["processing", "processed"], statuses
    assert statuses[-1]["recordCount"] == 8
    assert statuses[-1]["error"] is None


def _make_image_only_pdf(path: Path) -> None:
    """A scanned-looking PDF: one page that is just a bitmap, no text layer."""
    import pypdfium2 as pdfium

    text_pdf = path.with_suffix(".text.pdf")
    make_text_pdf(text_pdf, GAZETTE_LINES)
    page = pdfium.PdfDocument(str(text_pdf))[0]
    pil_image = page.render(scale=2).to_pil().convert("RGB")
    pil_image.save(str(path), "PDF", resolution=150)


def test_scanned_pdf_without_ocr_fails_honestly(monkeypatch, tmp_path: Path) -> None:
    scanned = tmp_path / "scanned.pdf"
    _make_image_only_pdf(scanned)
    downloads = {"https://objectstorage.example.com/scanned.pdf": scanned.read_bytes()}
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeFetcher({}, downloads), mongo_uri="mongodb://invalid",
                            db_name="test")
    monkeypatch.setattr(BtebImporter, "_discover_result_notices",
                        lambda self, job: [_notice_doc("https://objectstorage.example.com/scanned.pdf")])
    monkeypatch.setattr(bteb_importer, "_JobControls", lambda uri, db: FakeControls(["queued"]))
    # OCR explicitly broken (e.g. tesseract not installed on the host).
    def broken_ocr(path: str, page_index: int) -> str:
        raise RuntimeError("tesseract not installed")
    monkeypatch.setattr("result_service.parser._ocr_page_text", broken_ocr)

    summary = importer.run_job("5e0f" + "6" * 20)

    # Honest outcome: the job completes (the item was processed), but the file
    # is marked failed WITH the reason — never a silent fake success.
    rid = ingest.result_files[0]["id"]
    statuses = [s for s in ingest.file_statuses if s["id"] == rid]
    assert [s["status"] for s in statuses] == ["processing", "failed"], statuses
    assert statuses[-1]["recordCount"] == 0
    assert "OCR" in (statuses[-1]["error"] or "")
    assert any("OCR" in (e.get("message") or "") for e in ingest.errors)


def test_scanned_pdf_with_ocr_extracts_records(monkeypatch, tmp_path: Path) -> None:
    scanned = tmp_path / "scanned.pdf"
    _make_image_only_pdf(scanned)
    downloads = {"https://objectstorage.example.com/scanned.pdf": scanned.read_bytes()}
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeFetcher({}, downloads), mongo_uri="mongodb://invalid",
                            db_name="test")
    monkeypatch.setattr(BtebImporter, "_discover_result_notices",
                        lambda self, job: [_notice_doc("https://objectstorage.example.com/scanned.pdf")])
    monkeypatch.setattr(bteb_importer, "_JobControls", lambda uri, db: FakeControls(["queued"]))
    # OCR works: it recovers the same gazette text from the page image.
    monkeypatch.setattr("result_service.parser._ocr_page_text",
                        lambda path, page_index: "\n".join(GAZETTE_LINES))

    summary = importer.run_job("5e0f" + "7" * 20)

    assert summary["recordsInserted"] == 8
    rid = ingest.result_files[0]["id"]
    statuses = [s for s in ingest.file_statuses if s["id"] == rid]
    assert statuses[-1]["status"] == "processed"
    assert statuses[-1]["recordCount"] == 8


def test_real_ocr_engine_reads_scanned_bteb_page(tmp_path: Path) -> None:
    """Live engine test (skipped only when RapidOCR is not installed): the
    actual OCR pipeline must recover roll+grade pairs from an image-only page
    of the real BTEB gazette layout."""
    import pytest

    try:
        import rapidocr  # noqa: F401  (v3) — or the legacy v1 package
    except ImportError:
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except Exception:
            pytest.skip("RapidOCR not installed")
    from result_service.parser import _ocr_page_text

    scanned = tmp_path / "scanned.pdf"
    _make_image_only_pdf(scanned)
    text = _ocr_page_text(str(scanned), 0)
    assert "258859" in text and "4.00" in text
