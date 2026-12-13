"""Tests for the official BTEB results-page discovery + importer flow.

All fixtures are synthetic HTML/bytes (directive Part 11) mirroring the
live-verified structures of bteb.gov.bd's "ফলাফল" page, Google Drive
embeddedfolderview listings, and the Drive confirm-token interstitial.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from result_service import bteb_importer
from result_service.bteb_importer import BtebImporter
from result_service.bteb_results_page import (
    ResultPdf,
    discover_result_pdfs,
    download_result_pdf,
    drive_list_folder,
    extract_result_links,
)
from test_bteb_importer import (  # noqa: E402  (shared fixtures/helpers)
    GAZETTE_LINES,
    FakeControls,
    RecordingIngest,
    make_text_pdf,
)

# --------------------------------------------------------------------------- #
# extract_result_links
# --------------------------------------------------------------------------- #

PAGE_HTML = """
<html><body>
<a href="https://drive.google.com/drive/folders/AAAfolder111" target="_blank">Diploma in Engineering Result, 2019</a>
<a href="https://drive.google.com/file/d/AAAfile222/view?usp=sharing">DIPLOMA IN ENGINEERING (NAVAL) Exam - 2024</a>
<a href="https://objectstorage.ap-dcc-gazipur-1.oraclecloud15.com/n/x/b/V2Ministry/o/office-bteb/2024/12/58f9e94a12404.pdf">Diploma in Agriculture Examination, 2024</a>
<a href="https://bteb.gov.bd/pages/notices/xyz">a plain notice link</a>
<a href="#top">top</a>
</body></html>
"""


def test_extract_result_links_classifies_all_types() -> None:
    files, folders = extract_result_links(PAGE_HTML)
    assert folders == [("AAAfolder111", "Diploma in Engineering Result, 2019")]
    urls = {f.url for f in files}
    assert urls == {
        "https://drive.google.com/file/d/AAAfile222/view",
        "https://objectstorage.ap-dcc-gazipur-1.oraclecloud15.com/n/x/b/V2Ministry/o/office-bteb/2024/12/58f9e94a12404.pdf",
    }
    by_url = {f.url: f for f in files}
    drive = by_url["https://drive.google.com/file/d/AAAfile222/view"]
    assert drive.title == "DIPLOMA IN ENGINEERING (NAVAL) Exam - 2024"
    assert drive.origin == "results-page"


def test_extract_result_links_deduplicates() -> None:
    files, folders = extract_result_links(PAGE_HTML + PAGE_HTML)
    assert len(folders) == 1
    assert len(files) == 2


# --------------------------------------------------------------------------- #
# Drive folder listing + recursive discovery
# --------------------------------------------------------------------------- #

FOLDER_MAIN_ID = "AAAfolder111"
FOLDER_SUB_ID = "BBBsubfolder"
EMBEDDED_URL = "https://drive.google.com/embeddedfolderview?id={fid}#list"

FOLDER_MAIN_HTML = """
<html><body>
<div class="flip-entry" id="entry-BBBsubfolder"><a href="https://drive.google.com/drive/folders/BBBsubfolder"><div class="flip-entry-title">Semester 1</div></a></div>
<div class="flip-entry" id="entry-CCCfile1"><a href="https://drive.google.com/file/d/CCCfile1/view"><div class="flip-entry-title">re_RESULT_1st_2022_Regulation.pdf</div></a></div>
</body></html>
"""
FOLDER_SUB_HTML = """
<html><body>
<div class="flip-entry" id="entry-DDDfile2"><a href="https://drive.google.com/file/d/DDDfile2/view"><div class="flip-entry-title">RESULT_2nd.pdf</div></a></div>
</body></html>
"""


class FakeResultsFetcher:
    def __init__(self, pages: dict[str, str], downloads: dict[str, bytes]) -> None:
        self.pages = pages
        self.downloads = downloads
        self.fetched: list[str] = []

    def get_text(self, url: str) -> str:
        self.fetched.append(url)
        return self.pages[url]

    def download_bytes(self, url: str) -> bytes:
        if url not in self.downloads:
            raise RuntimeError(f"unexpected download: {url}")
        return self.downloads[url]

    def close(self) -> None:
        pass


def test_drive_list_folder_parses_files_and_folders() -> None:
    fetcher = FakeResultsFetcher({EMBEDDED_URL.format(fid=FOLDER_MAIN_ID): FOLDER_MAIN_HTML}, {})
    items = drive_list_folder(fetcher, FOLDER_MAIN_ID)
    assert items == [
        ("folder", "BBBsubfolder", "Semester 1"),
        ("file", "CCCfile1", "re_RESULT_1st_2022_Regulation.pdf"),
    ]


def test_discover_walks_folders_recursively() -> None:
    fetcher = FakeResultsFetcher(
        {
            "https://results.page/": PAGE_HTML,
            EMBEDDED_URL.format(fid=FOLDER_MAIN_ID): FOLDER_MAIN_HTML,
            EMBEDDED_URL.format(fid=FOLDER_SUB_ID): FOLDER_SUB_HTML,
        },
        {},
    )
    items = discover_result_pdfs(fetcher, page_url="https://results.page/", pause_seconds=0)
    urls = {i.url for i in items}
    assert urls == {
        "https://drive.google.com/file/d/AAAfile222/view",
        "https://objectstorage.ap-dcc-gazipur-1.oraclecloud15.com/n/x/b/V2Ministry/o/office-bteb/2024/12/58f9e94a12404.pdf",
        "https://drive.google.com/file/d/CCCfile1/view",
        "https://drive.google.com/file/d/DDDfile2/view",
    }
    nested = [i for i in items if i.url.endswith("DDDfile2/view")][0]
    assert nested.title == "Diploma in Engineering Result, 2019/Semester 1/RESULT_2nd.pdf"
    assert nested.origin == f"drive-folder:{FOLDER_SUB_ID}"


def test_discover_respects_max_depth() -> None:
    fetcher = FakeResultsFetcher(
        {
            "https://results.page/": PAGE_HTML,
            EMBEDDED_URL.format(fid=FOLDER_MAIN_ID): FOLDER_MAIN_HTML,
            EMBEDDED_URL.format(fid=FOLDER_SUB_ID): FOLDER_SUB_HTML,
        },
        {},
    )
    items = discover_result_pdfs(fetcher, page_url="https://results.page/",
                                 max_depth=1, pause_seconds=0)
    urls = {i.url for i in items}
    assert "https://drive.google.com/file/d/CCCfile1/view" in urls
    assert "https://drive.google.com/file/d/DDDfile2/view" not in urls


# --------------------------------------------------------------------------- #
# Download (confirm-token flow)
# --------------------------------------------------------------------------- #

CONFIRM_HTML = (
    b"<html><form action=\"https://drive.usercontent.google.com/download\""
    b"<input type=\"hidden\" name=\"id\" value=\"CCCfile1\">"
    b"<input type=\"hidden\" name=\"export\" value=\"download\">"
    b"<input type=\"hidden\" name=\"confirm\" value=\"tAb\">"
    b"<input type=\"hidden\" name=\"uuid\" value=\"u-123\">"
    b"</form></html>"
)


def test_download_direct_pdf() -> None:
    item = ResultPdf(title="direct", url="https://objectstorage.example.com/x.pdf", origin="t")
    fetcher = FakeResultsFetcher({}, {"https://objectstorage.example.com/x.pdf": b"%PDF-1.4 data"})
    assert download_result_pdf(fetcher, item) == b"%PDF-1.4 data"


def test_download_drive_pdf_with_confirm_fallback() -> None:
    item = ResultPdf(title="drive", url="https://drive.google.com/file/d/CCCfile1/view", origin="t")
    fetcher = FakeResultsFetcher(
        {},
        {
            "https://drive.google.com/uc?export=download&id=CCCfile1": CONFIRM_HTML,
            "https://drive.usercontent.google.com/download?id=CCCfile1&export=download&confirm=tAb&uuid=u-123": b"%PDF-1.4 gazette",
        },
    )
    assert download_result_pdf(fetcher, item) == b"%PDF-1.4 gazette"


def test_download_drive_pdf_rejects_non_pdf_final_response() -> None:
    item = ResultPdf(title="drive", url="https://drive.google.com/file/d/CCCfile1/view", origin="t")
    fetcher = FakeResultsFetcher(
        {},
        {
            "https://drive.google.com/uc?export=download&id=CCCfile1": b"not a pdf",
            "https://drive.usercontent.google.com/download?id=CCCfile1&export=download&confirm=t": b"still not a pdf",
        },
    )
    with pytest.raises(ValueError):
        download_result_pdf(fetcher, item)


# --------------------------------------------------------------------------- #
# Importer flow (filters.resultsPage = true)
# --------------------------------------------------------------------------- #

def _results_page_item(url: str, title: str = "gazette") -> ResultPdf:
    return ResultPdf(title=title, url=url, origin="test")


def test_results_page_import_skips_non_gazette_and_imports_gazette(monkeypatch, tmp_path: Path) -> None:
    notice_pdf = tmp_path / "notice.pdf"
    make_text_pdf(notice_pdf, [
        "Bangladesh Technical Education Board",
        "Memo No: bteb/2019/44 , phone 555-0100",
        "General instruction letter, not a gazette.",
    ])
    gazette_pdf = tmp_path / "gazette.pdf"
    make_text_pdf(gazette_pdf, GAZETTE_LINES)
    gazette_url = "https://drive.google.com/file/d/CCCfile1/view"
    notice_url = "https://objectstorage.example.com/letter.pdf"
    downloads = {
        notice_url: notice_pdf.read_bytes(),
        "https://drive.google.com/uc?export=download&id=CCCfile1": gazette_pdf.read_bytes(),
    }
    items = [_results_page_item(notice_url, "letter"), _results_page_item(gazette_url)]

    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeResultsFetcher({}, downloads),
                            mongo_uri="mongodb://invalid", db_name="test")
    monkeypatch.setattr(bteb_importer.results_page, "discover_result_pdfs",
                        lambda fetcher, **kw: items)
    monkeypatch.setattr(bteb_importer, "_JobControls",
                        lambda uri, db: FakeControls(["queued"],
                                                     filters={"resultsPage": True}))

    summary = importer.run_job("5e0c" + "5" * 20)

    assert summary["status"] == "completed"
    assert summary["skippedItems"] == 1, "non-gazette PDFs must not become result files"
    assert summary["itemsNew"] == 1
    assert len(ingest.result_files) == 1
    assert ingest.result_files[0]["sourceUrl"] == gazette_url
    assert ingest.file_statuses[-1]["status"] == "processed"
    assert ingest.record_batches and len(ingest.record_batches[0]) >= 2


def test_results_page_duplicate_not_reparsed(monkeypatch, tmp_path: Path) -> None:
    gazette_pdf = tmp_path / "gazette.pdf"
    make_text_pdf(gazette_pdf, GAZETTE_LINES)
    gazette_url = "https://drive.google.com/file/d/CCCfile1/view"
    items = [_results_page_item(gazette_url)]

    ingest = RecordingIngest(duplicate_first=True)
    importer = BtebImporter(
        ingest,
        fetcher=FakeResultsFetcher(
            {}, {"https://drive.google.com/uc?export=download&id=CCCfile1": gazette_pdf.read_bytes()}),
        mongo_uri="mongodb://invalid", db_name="test")
    # The stored file is cleanly processed -> duplicate is skipped, not re-parsed.
    monkeypatch.setattr(BtebImporter, "_result_file_status", lambda self, rid: "processed")
    monkeypatch.setattr(bteb_importer.results_page, "discover_result_pdfs",
                        lambda fetcher, **kw: items)
    monkeypatch.setattr(bteb_importer, "_JobControls",
                        lambda uri, db: FakeControls(["queued"],
                                                     filters={"resultsPage": True}))

    summary = importer.run_job("5e0c" + "6" * 20)

    assert summary["status"] == "completed"
    assert summary["itemsDuplicate"] == 1
    assert summary["itemsNew"] == 0
    assert ingest.record_batches == []


def test_results_page_stuck_processing_duplicate_is_reparsed(monkeypatch, tmp_path: Path) -> None:
    """A registered file stuck in 'processing' (e.g. the board published a
    PDF that used to crash the parser) must be re-parsed by scheduled scans:
    a board-side fix auto-imports instead of being skipped forever."""
    gazette_pdf = tmp_path / "gazette.pdf"
    make_text_pdf(gazette_pdf, GAZETTE_LINES)
    gazette_url = "https://drive.google.com/file/d/CCCfile1/view"
    items = [_results_page_item(gazette_url)]

    ingest = RecordingIngest(duplicate_first=True)
    importer = BtebImporter(
        ingest,
        fetcher=FakeResultsFetcher(
            {}, {"https://drive.google.com/uc?export=download&id=CCCfile1": gazette_pdf.read_bytes()}),
        mongo_uri="mongodb://invalid", db_name="test")
    monkeypatch.setattr(BtebImporter, "_result_file_status", lambda self, rid: "processing")
    monkeypatch.setattr(bteb_importer.results_page, "discover_result_pdfs",
                        lambda fetcher, **kw: items)
    monkeypatch.setattr(bteb_importer, "_JobControls",
                        lambda uri, db: FakeControls(["queued"],
                                                     filters={"resultsPage": True}))

    summary = importer.run_job("5e0c" + "a" * 20)

    assert summary["status"] == "completed"
    assert summary["itemsDuplicate"] == 1
    assert ingest.record_batches, "stuck 'processing' duplicates must be re-parsed"
    assert ingest.file_statuses[-1]["status"] == "processed"


def test_results_page_failed_duplicate_retried_and_marked_failed(monkeypatch, tmp_path: Path) -> None:
    """A retried duplicate whose parse still fails must be marked 'failed'
    (honest status) instead of sitting in 'processing' forever."""
    gazette_pdf = tmp_path / "gazette.pdf"
    make_text_pdf(gazette_pdf, GAZETTE_LINES)
    gazette_url = "https://drive.google.com/file/d/CCCfile1/view"
    items = [_results_page_item(gazette_url)]

    ingest = RecordingIngest(duplicate_first=True)
    importer = BtebImporter(
        ingest,
        fetcher=FakeResultsFetcher(
            {}, {"https://drive.google.com/uc?export=download&id=CCCfile1": gazette_pdf.read_bytes()}),
        mongo_uri="mongodb://invalid", db_name="test")
    monkeypatch.setattr(BtebImporter, "_result_file_status", lambda self, rid: "failed")
    monkeypatch.setattr(BtebImporter, "_parse_pdf_bytes",
                        lambda self, data: (_ for _ in ()).throw(ValueError("broken oracle pdf")))
    monkeypatch.setattr(bteb_importer.results_page, "discover_result_pdfs",
                        lambda fetcher, **kw: items)
    monkeypatch.setattr(bteb_importer, "_JobControls",
                        lambda uri, db: FakeControls(["queued"],
                                                     filters={"resultsPage": True}))

    summary = importer.run_job("5e0c" + "b" * 20)

    assert summary["failedItems"] == 1
    assert ingest.file_statuses[-1]["status"] == "failed"
    assert "broken oracle pdf" in (ingest.file_statuses[-1].get("error") or "")


def test_results_page_discovery_failure_marks_job_failed(monkeypatch) -> None:
    class BoomFetcher:
        def get_text(self, url: str) -> str:
            raise RuntimeError("site down")

        def close(self) -> None:
            pass

    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=BoomFetcher(),
                            mongo_uri="mongodb://invalid", db_name="test")
    monkeypatch.setattr(bteb_importer, "_JobControls",
                        lambda uri, db: FakeControls(["queued"],
                                                     filters={"resultsPage": True}))

    summary = importer.run_job("5e0c" + "7" * 20)

    assert summary["status"] == "failed"
    assert "discovery failed" in summary["error"]


def test_results_page_known_urls_skipped_before_download(monkeypatch, tmp_path: Path) -> None:
    """Registered sourceUrls must never be re-downloaded by scheduled scans."""
    gazette_pdf = tmp_path / "gazette.pdf"
    make_text_pdf(gazette_pdf, GAZETTE_LINES)
    known_url = "https://drive.google.com/file/d/CCCfile111111111/view"
    items = [_results_page_item(known_url)]
    # No download configured: any download attempt raises via FakeResultsFetcher.
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeResultsFetcher({}, {}),
                            mongo_uri="mongodb://invalid", db_name="test")
    monkeypatch.setattr(BtebImporter, "_known_result_source_urls",
                        lambda self: {"CCCfile111111111"})
    monkeypatch.setattr(bteb_importer.results_page, "discover_result_pdfs",
                        lambda fetcher, **kw: items)
    monkeypatch.setattr(
        bteb_importer, "_JobControls",
        lambda uri, db: FakeControls(["queued"], filters={"resultsPage": True}))

    summary = importer.run_job("5e0c" + "9" * 20)

    assert summary["status"] == "completed"
    assert summary["itemsDuplicate"] == 1
    assert summary["itemsNew"] == 0
    assert ingest.result_files == [], "known files must be skipped before ingest"


def test_results_page_known_urls_reparsed_when_requested(monkeypatch, tmp_path: Path) -> None:
    """filters.reparse=true must bypass the registered-URL pre-check."""
    gazette_pdf = tmp_path / "gazette.pdf"
    make_text_pdf(gazette_pdf, GAZETTE_LINES)
    known_url = "https://drive.google.com/file/d/CCCfile111111111/view"
    items = [_results_page_item(known_url)]
    ingest = RecordingIngest(duplicate_first=True)
    importer = BtebImporter(
        ingest,
        fetcher=FakeResultsFetcher(
            {}, {"https://drive.google.com/uc?export=download&id=CCCfile111111111": gazette_pdf.read_bytes()}),
        mongo_uri="mongodb://invalid", db_name="test")
    monkeypatch.setattr(BtebImporter, "_known_result_source_urls",
                        lambda self: {"CCCfile111111111"})
    monkeypatch.setattr(bteb_importer.results_page, "discover_result_pdfs",
                        lambda fetcher, **kw: items)
    monkeypatch.setattr(
        bteb_importer, "_JobControls",
        lambda uri, db: FakeControls(["queued"],
                                     filters={"resultsPage": True, "reparse": True}))

    summary = importer.run_job("5e0c" + "8" * 20)

    assert summary["status"] == "completed"
    assert summary["itemsDuplicate"] == 1
    assert len(ingest.record_batches) == 1, "reparse must re-download and re-parse"


def test_results_page_unknown_year_skipped_when_min_year_set(monkeypatch, tmp_path: Path) -> None:
    """Year-less titles (manuals, focal-point lists) never import once minYear
    is set — same honest rule as import_missing_official.py."""
    gazette_pdf = tmp_path / "gazette.pdf"
    make_text_pdf(gazette_pdf, GAZETTE_LINES)
    manual_url = "https://drive.google.com/file/d/EEEfile5/view"
    items = [_results_page_item(manual_url, "Diploma-in-Engineering Manual Result/BOOK.pdf")]
    ingest = RecordingIngest()
    importer = BtebImporter(
        ingest,
        fetcher=FakeResultsFetcher(
            {}, {"https://drive.google.com/uc?export=download&id=EEEfile5": gazette_pdf.read_bytes()}),
        mongo_uri="mongodb://invalid", db_name="test")
    monkeypatch.setattr(BtebImporter, "_known_result_source_urls", lambda self: set())
    monkeypatch.setattr(bteb_importer.results_page, "discover_result_pdfs",
                        lambda fetcher, **kw: items)
    monkeypatch.setattr(
        bteb_importer, "_JobControls",
        lambda uri, db: FakeControls(["queued"],
                                     filters={"resultsPage": True, "minYear": 2022}))

    summary = importer.run_job("5e0c" + "7" * 20)

    assert summary["status"] == "completed"
    assert summary["skippedItems"] == 1
    assert summary["itemsNew"] == 0
    assert ingest.result_files == []


def test_results_page_min_year_skips_older_gazettes(monkeypatch, tmp_path: Path) -> None:
    gazette_pdf = tmp_path / "gazette.pdf"
    make_text_pdf(gazette_pdf, GAZETTE_LINES)
    old_url = "https://drive.google.com/uc?export=download&id=CCCfile1"
    new_url = "https://objectstorage.example.com/2023-gaz.pdf"
    downloads = {old_url: gazette_pdf.read_bytes(), new_url: gazette_pdf.read_bytes()}
    items = [
        _results_page_item(old_url, "Diploma in Engineering Result, 2019/Semester 1/RESULT_2nd.pdf"),
        _results_page_item(new_url,
                           "Diploma in Engineering Result, 2023/Semester 1/RESULT.pdf"),
    ]
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeResultsFetcher({}, downloads),
                            mongo_uri="mongodb://invalid", db_name="test")
    monkeypatch.setattr(bteb_importer.results_page, "discover_result_pdfs",
                        lambda fetcher, **kw: items)
    monkeypatch.setattr(
        bteb_importer, "_JobControls",
        lambda uri, db: FakeControls(["queued"],
                                     filters={"resultsPage": True, "minYear": 2022}))

    summary = importer.run_job("5e0c" + "5" * 20)

    assert summary["status"] == "completed"
    assert summary["skippedItems"] == 1, "2019 gazette must be skipped by minYear"
    assert summary["itemsNew"] == 1, "the 2023 gazette must still import"
    assert all(f["sourceUrl"] != old_url for f in ingest.result_files)


# --------------------------------------------------------------------------- #
# Gazette title metadata parsing (exam year / semester / curriculum)
# --------------------------------------------------------------------------- #

def test_parse_gazette_title_extracts_year_semester_and_curriculum() -> None:
    from result_service.bteb_results_page import parse_gazette_title

    meta = parse_gazette_title(
        "Diploma in Engineering Result, 2019/Semester 1/RESULT_2nd.pdf")
    assert meta["examYear"] == 2019
    assert meta["semester"] == 1
    assert meta["curriculumSlug"] == "diploma-in-engineering"
    assert meta["fileName"] == "RESULT_2nd.pdf"


def test_parse_gazette_title_prefers_latest_year_and_handles_suffix_semesters() -> None:
    from result_service.bteb_results_page import parse_gazette_title

    meta = parse_gazette_title(
        "2016 Regulation/Diploma in Engineering Result, 2023/4th Semester/final.pdf")
    assert meta["examYear"] == 2023, "regulation years must not override the exam year"
    assert meta["semester"] == 4

    assert parse_gazette_title("some untitled gazette")["examYear"] is None


def test_parse_gazette_title_handles_underscore_file_names() -> None:
    """Real results-page items seen in production: the year/ordinal sits next to
    underscores in the file name, which \\b never matched."""
    from result_service.bteb_results_page import parse_gazette_title

    meta = parse_gazette_title(
        "Diploma in Marine Trade Result 2026/RESULT_3rd_Marine_Trade.pdf")
    assert meta["examYear"] == 2026
    assert meta["semester"] == 3, "bare file-name ordinals must count as semester"

    meta = parse_gazette_title(
        "Diploma in Forestry Result 2025/FORESTRY_RESULT_2026.pdf")
    assert meta["examYear"] == 2026, "year inside the file name must be found"

    meta = parse_gazette_title(
        "Diploma in Engineering Result 2026/RESULT_1st_2022_Regulation.pdf")
    assert meta["examYear"] == 2026
    assert meta["semester"] == 1


def test_parse_gazette_title_matches_curriculum_on_file_name_first() -> None:
    """Shared folders list every curriculum — the file name is the truthful one."""
    from result_service.bteb_results_page import parse_gazette_title

    meta = parse_gazette_title(
        "Diploma in Agriculture Result 2025/LIVESTOCK_RESULT_2025.pdf")
    assert meta["curriculumSlug"] == "diploma-in-livestock"

    meta = parse_gazette_title(
        "Diploma in Agriculture Result 2025/FORESTRY_RESULT_2026.pdf")
    assert meta["curriculumSlug"] == "diploma-in-forestry"

    # No keyword in the file name → fall back to the folder title.
    meta = parse_gazette_title(
        "Diploma in Fisheries Result 2024/RESULT_final.pdf")
    assert meta["curriculumSlug"] == "diploma-in-fisheries"


def test_results_page_import_stamps_exam_metadata(monkeypatch, tmp_path: Path) -> None:
    gazette_pdf = tmp_path / "gazette.pdf"
    make_text_pdf(gazette_pdf, GAZETTE_LINES)
    gazette_url = "https://drive.google.com/file/d/CCCfile1/view"
    downloads = {"https://drive.google.com/uc?export=download&id=CCCfile1": gazette_pdf.read_bytes()}
    items = [_results_page_item(
        gazette_url, "Diploma in Engineering Result, 2023/Semester 1/RESULT.pdf")]
    ingest = RecordingIngest()
    importer = BtebImporter(ingest, fetcher=FakeResultsFetcher({}, downloads),
                            mongo_uri="mongodb://invalid", db_name="test")
    monkeypatch.setattr(bteb_importer.results_page, "discover_result_pdfs",
                        lambda fetcher, **kw: items)
    monkeypatch.setattr(bteb_importer, "_JobControls",
                        lambda uri, db: FakeControls(["queued"],
                                                     filters={"resultsPage": True}))
    summary = importer.run_job("5e0c" + "5" * 20)
    assert summary["status"] == "completed"
    registered = ingest.result_files[0]
    assert registered.get("examYear") == 2023
    assert registered.get("semester") == 1
    assert registered.get("curriculumSlug") == "diploma-in-engineering"
    assert registered.get("fileName") == "RESULT.pdf"
    assert all(row.get("examYear") == 2023 for row in ingest.record_batches[0])
