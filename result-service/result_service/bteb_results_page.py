"""Official BTEB results-page discovery and download.

The board publishes result gazettes on its official "ফলাফল" static page
(https://bteb.gov.bd/pages/static-pages/691997b2933eb65569dde217). Links point
to Google Drive folders/files and direct objectstorage PDFs; these gazettes
are NOT attached to notices, which is why the notice monitor never sees them.

Discovery:
  * direct links  -> objectstorage / any *.pdf URL, used verbatim
  * drive file    -> canonical https://drive.google.com/file/d/<id>/view
  * drive folder  -> recursively listed through the public
                     embeddedfolderview endpoint (no API key, no login)

Download:
  * direct URL -> plain GET
  * drive file -> uc?export=download, falling back to the
    drive.usercontent.google.com confirm-token flow for large files

Everything here is public, official data — no login, no CAPTCHA bypass.
"""

from __future__ import annotations

import html as html_module
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

RESULTS_PAGE_URL = "https://bteb.gov.bd/pages/static-pages/691997b2933eb65569dde217"

_EMBEDDED_LIST_URL = "https://drive.google.com/embeddedfolderview?id={fid}#list"
_DRIVE_UC_URL = "https://drive.google.com/uc?export=download&id={fid}"
_DRIVE_USERCONTENT_URL = "https://drive.usercontent.google.com/download"
_DRIVE_FILE_CANONICAL = "https://drive.google.com/file/d/{fid}/view"

_DRIVE_FOLDER_RE = re.compile(r"drive\.google\.com/(?:drive/)?folders/([a-zA-Z0-9_-]+)")
_DRIVE_FILE_RE = re.compile(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)")

_MAX_PDF_BYTES = 25 * 1024 * 1024


@dataclass
class ResultPdf:
    """One candidate result PDF discovered from the official results page."""

    title: str
    url: str        # canonical source URL (the dedup key stored as sourceUrl)
    origin: str     # human-readable location the link was found at


def _anchor_pairs(page_html: str) -> list[tuple[str, str]]:
    """(href, anchor text) pairs, deduplicated preserving order."""
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for m in re.finditer(r"<a\b[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", page_html, re.S):
        href = html_module.unescape(m.group(1)).strip()
        text = html_module.unescape(re.sub(r"<[^>]+>", " ", m.group(2)))
        text = re.sub(r"\s+", " ", text).strip()
        if not href.startswith("http"):
            continue
        key = (href, text)
        if key in seen:
            continue
        seen.add(key)
        pairs.append(key)
    return pairs


def extract_result_links(page_html: str) -> tuple[list[ResultPdf], list[tuple[str, str]]]:
    """Split the results page into direct PDF items and (folder id, title) pairs."""
    files: list[ResultPdf] = []
    folders: list[tuple[str, str]] = []
    seen_files: set[str] = set()
    seen_folders: set[str] = set()
    for href, text in _anchor_pairs(page_html):
        m = _DRIVE_FOLDER_RE.search(href)
        if m:
            fid = m.group(1)
            if fid not in seen_folders:
                seen_folders.add(fid)
                folders.append((fid, text))
            continue
        m = _DRIVE_FILE_RE.search(href)
        if m:
            fid = m.group(1)
            url = _DRIVE_FILE_CANONICAL.format(fid=fid)
            if url not in seen_files:
                seen_files.add(url)
                files.append(ResultPdf(title=text or fid, url=url, origin="results-page"))
            continue
        # any other direct PDF link (objectstorage, bteb.gov.bd/... .pdf, ...)
        path = urlsplit(href).path.lower()
        if "objectstorage" in href or path.endswith(".pdf"):
            if href not in seen_files:
                seen_files.add(href)
                files.append(ResultPdf(title=text or href.rsplit("/", 1)[-1],
                                       url=href, origin="results-page"))
    return files, folders


def drive_list_folder(fetcher, fid: str) -> list[tuple[str, str, str]]:
    """List a public Drive folder via embeddedfolderview.

    Returns (kind, id, name) with kind in {"file", "folder"}.
    """
    html_text = fetcher.get_text(_EMBEDDED_LIST_URL.format(fid=fid))
    items: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for m in re.finditer(
            r"href=\"(https://drive\.google\.com/(?:drive/)?(?:folders|file/d)/[a-zA-Z0-9_-]+(?:/view)?[^\"]*)\""
            r"[\s\S]{0,800}?flip-entry-title\">([^<]*)<", html_text):
        href = m.group(1)
        kind = "folder" if "/folders/" in href else "file"
        item_id = (href.split("/folders/")[-1] if kind == "folder"
                   else href.split("/file/d/")[-1].split("/")[0])
        if item_id in seen:
            continue
        seen.add(item_id)
        items.append((kind, item_id, html_module.unescape(m.group(2)).strip()))
    return items


def discover_result_pdfs(fetcher, page_url: str = RESULTS_PAGE_URL,
                         max_depth: int = 6, pause_seconds: float = 0.2,
                         progress=None, max_workers: int = 8) -> list[ResultPdf]:
    """Discover every result PDF reachable from the official results page."""
    page_html = fetcher.get_text(page_url)
    files, folders = extract_result_links(page_html)
    if progress:
        progress(f"results page: {len(files)} direct PDFs, {len(folders)} drive folders")

    seen_files = {f.url for f in files}

    # Depth must cover the real Drive tree: several official publications
    # (e.g. the 2022-probidhan 7th/8th semester result books) sit 4-5 levels
    # deep, which max_depth=3 silently never reached.
    # Level-synchronized BFS fetched in parallel: the official tree is
    # hundreds of folders, and a serial walk takes longer than the scan
    # interval (the monitor was effectively scanning non-stop). A small
    # worker pool keeps ~8 requests in flight — still far below anything
    # Drive would throttle.
    def fetch_one(entry: tuple[str, str, int]):
        fid, context, depth = entry
        # Retry once: a transient Drive throttle used to silently drop whole
        # subtrees (and with them, entire batches of result books).
        items = None
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                items = drive_list_folder(fetcher, fid)
                break
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(1.0)
        return fid, context, depth, items, last_exc

    frontier = [(fid, title, 1) for fid, title in folders]
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        while frontier:
            results = list(pool.map(fetch_one, frontier))
            time.sleep(pause_seconds)
            next_frontier: list[tuple[str, str, int]] = []
            for fid, context, depth, items, exc in results:
                if items is None:
                    if progress:
                        progress(f"drive folder {fid} failed: {exc}")
                    continue
                for kind, item_id, name in items:
                    if kind == "folder":
                        if depth + 1 <= max_depth:
                            next_frontier.append(
                                (item_id, f"{context}/{name}" if context else name, depth + 1))
                        continue
                    url = _DRIVE_FILE_CANONICAL.format(fid=item_id)
                    if url in seen_files:
                        continue
                    seen_files.add(url)
                    files.append(ResultPdf(
                        title=f"{context}/{name}" if context else name,
                        url=url, origin=f"drive-folder:{fid}"))
            frontier = next_frontier
    return files


def _drive_confirm_params(html_text: str) -> dict[str, str]:
    """Extract the hidden form fields of a Drive virus-scan interstitial."""
    params: dict[str, str] = {}
    for m in re.finditer(r"<input[^>]*name=\"([a-zA-Z]+)\"[^>]*value=\"([^\"]*)\"", html_text):
        params[m.group(1)] = html_module.unescape(m.group(2))
    return params


def download_result_pdf(fetcher, item: ResultPdf) -> bytes:
    """Download one result PDF, handling the Drive confirm-token flow."""
    if "drive.google.com" not in item.url:
        data = fetcher.download_bytes(item.url)
        if len(data) > _MAX_PDF_BYTES:
            raise ValueError(f"pdf too large ({len(data)} bytes)")
        return data

    fid = _DRIVE_FILE_RE.search(item.url).group(1)
    data = fetcher.download_bytes(_DRIVE_UC_URL.format(fid=fid))
    if data[:5] == b"%PDF-":
        if len(data) > _MAX_PDF_BYTES:
            raise ValueError(f"pdf too large ({len(data)} bytes)")
        return data
    # Interstitial page: prefer its form action/hidden fields, else confirm=t.
    text = data.decode("utf-8", "replace")
    params = _drive_confirm_params(text)
    if "id" not in params:
        params = {"id": fid, "export": "download", "confirm": "t"}
    query = urlencode(params)
    data = fetcher.download_bytes(f"{_DRIVE_USERCONTENT_URL}?{query}")
    if data[:5] != b"%PDF-":
        raise ValueError("drive download did not return a PDF")
    if len(data) > _MAX_PDF_BYTES:
        raise ValueError(f"pdf too large ({len(data)} bytes)")
    return data


# --------------------------------------------------------------------------- #
# Gazette title metadata (year / semester / curriculum) for DB stamping
# --------------------------------------------------------------------------- #

# Only slugs whose keyword match is unambiguous; anything else stays unset
# (honest: absent in DB, never guessed).
_CURRICULUM_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("diploma-in-engineering", ("engineering", "ইঞ্জিনিয়ারিং")),
    ("diploma-in-textile", ("textile", "টেক্সটাইল")),
    ("diploma-in-agriculture", ("agriculture", "কৃষি")),
    ("diploma-in-fisheries", ("fisheries", "মৎস্য")),
    ("diploma-in-livestock", ("livestock", "পশু")),
    ("diploma-in-forestry", ("forestry", "বন")),
    ("diploma-in-medical-technology", ("medical", "মেডিকেল")),
]


# Year/semester patterns use lookarounds instead of \b: in gazette file names
# like "FORESTRY_RESULT_2026.pdf" the digits sit next to underscores, and \b
# treats "_" as a word character — so "2026"/"3rd" were silently never found.
_YEAR_RE = re.compile(r"(?<![0-9])(20[0-2]\d)(?![0-9])")
_ORDINAL_RE = re.compile(r"(?<![0-9a-zA-Z])([1-8])(?:st|nd|rd|th)(?![0-9a-zA-Z])", re.IGNORECASE)


def parse_gazette_title(title: str) -> dict:
    """Extract exam metadata from a results-page item title.

    Titles look like "Diploma in Engineering Result, 2019/Semester 1/RESULT_2nd.pdf".
    Regulation years can also appear in folder names ("2016 Regulation"), so the
    exam year is the LATEST year mentioned (file names count — they often carry
    the real exam year). The curriculum keyword is matched on the file name
    FIRST (folders are often shared across curriculums), then on the whole
    title. Unknown parts stay None — never guessed.
    """
    text = title or ""
    years = [int(y) for y in _YEAR_RE.findall(text)]
    exam_year = max(years) if years else None
    semester = None
    match = (re.search(r"([1-8])(?:st|nd|rd|th)?[-\s]+Semester", text, re.IGNORECASE)
             or re.search(r"Semester[-\s]*([1-8])", text, re.IGNORECASE)
             # bare file-name ordinals: "RESULT_3rd_Marine_Trade.pdf" → 3
             or _ORDINAL_RE.search(text))
    if match:
        semester = int(match.group(1))
    lower = text.lower()
    file_name = text.rsplit("/", 1)[-1].strip() or None
    curriculum_slug = None
    scopes = ([file_name.lower()] if file_name else []) + [lower]
    for scope_lower in scopes:
        for slug, keywords in _CURRICULUM_KEYWORDS:
            if any(keyword in scope_lower for keyword in keywords):
                curriculum_slug = slug
                break
        if curriculum_slug:
            break
    return {
        "examYear": exam_year,
        "semester": semester,
        "curriculumSlug": curriculum_slug,
        "fileName": file_name,
    }
