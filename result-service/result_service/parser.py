"""PDF parsing for BTEB result sheets.

BTEB publishes institute-wise result PDFs. Bangla text extraction from these
files is unreliable (subset fonts), but numbers (rolls, registration numbers,
GPAs, subject codes) extract cleanly - which is what roll-based lookup needs.

The parser is format-tolerant: it scans tables and text for student rows and
keeps unknown cells in `raw` so new formats can be tuned without data loss.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Callable

import pdfplumber

# The tesseract CLI must not be invoked concurrently from several threads.
_OCR_LOCK = threading.Lock()

# Pure-pip OCR (RapidOCR/onnxruntime, models bundled in the wheel) — needs no
# system binary, so a scanned PDF works after `pip install -r requirements.txt`
# alone. Tesseract is still preferred when installed because it is faster.
_OCR_ENGINE_MSG = (
    "run `pip install -r requirements.txt` from the result-service folder "
    "(installs RapidOCR OCR with zero system dependencies) or install the "
    "tesseract binary"
)
OCR_UNAVAILABLE_MSG = f"no text layer (scanned PDF) and OCR is unavailable: {_OCR_ENGINE_MSG}"

_rapidocr_engine: Any = None
# Set when the default onnxruntime backend fails at first use (models load
# lazily, so the failure can surface on the first inference call, not at
# construction) — the next engine build then forces OpenVINO.
_rapidocr_prefer_openvino = False

# ASCII digits only: Python's \d also matches Bangla numerals (০-৯), which
# appear in garbled Bangla text and must never be read as rolls/GPAs.
ROLL_RE = re.compile(r"\b([0-9]{6,10})\b")
GPA_RE = re.compile(r"(?:^|\s)([0-4]\.[0-9]{2})(?:\s|$)")
REG_RE = re.compile(r"\b([0-9]{10,14})\b")
GRADE_RE = re.compile(r"^[A-F][+-]?$")

# Institute-wise board result sheets ("gpa-map" format), e.g.:
#   11044 - Himaloy Polytechnic Institute, Panchagarh
#   745547 { gpa7: ref, gpa6: ref, gpa4:
#   3.30, gpa3: 3.18, ref_sub: 25853(T), 28553(T) }
# Records wrap across lines, and the intro paragraph above each record block
# (passed / promoted to next semester / declared dropped out) is the only
# place the board states the outcome class.
INSTITUTE_RE = re.compile(r"^([0-9]{5})\s*-\s*(.+)$")
REC_START_RE = re.compile(r"^([0-9]{6,10})\s*[\(\{](.+)$")
GPA_ENTRY_RE = re.compile(r"\bgpa([0-9]{1,2})\s*:\s*(ref|fail|[0-4]\.[0-9]{2})")
# Final-program sheets (e.g. 8th semester, 2016 regulation) print a cumulative
# CGPA alongside the per-semester map: "... cgpa: 3.45 ( gpa8: 4.00, ...".
CGPA_RE = re.compile(r"\bcgpa\s*:\s*([0-4]\.[0-9]{2})")
# Subject codes may appear as `12111(T)` or `12111 (T)` (the gazette format
# prints a space before the parenthesis) — both mean the same thing.
REF_SUBJECT_RE = re.compile(r"(?:^|[,\s])([0-9]{4,6})\s*\(([A-Za-z]{1,2})\)")
INTRO_PASSED_RE = re.compile(r"passed in all subjects", re.I)
INTRO_PROMOTED_RE = re.compile(r"promoted to\s*\n?\s*the next semester|promoted to next semester", re.I)
INTRO_DROPPED_RE = re.compile(r"dropped out on this semester", re.I)

# pdfplumber chokes on very large files; only use it for table-style PDFs
# below this page count.
DEFAULT_TABLE_PAGE_LIMIT = 60
# A record's roll can sit alone on the very last line of a page with its
# gpa-map starting on the next page.
BARE_ROLL_RE = re.compile(r"^[0-9]{6,10}$")
# Cover-page/notice lines that contain phone numbers, memo ids or emails must
# never be read as student records.
JUNK_LINE_RE = re.compile(r"phone|fax|e-?mail|www\.|@|memo no\.", re.I)
# A new record can begin on the same line where the previous record's closing
# bracket landed: "...(T) } 700209 { gpa7: ref, ..."
SEGMENT_SPLIT_RE = re.compile(r"(?<=[\)\}])\s+(?=[0-9]{6,10}\s*[\(\{])")

# Gazette ("copy of the published result") format, e.g. 8 result notices
# attached to bteb.gov.bd notices (live-verified 2026-12): passed students
# appear as plain roll + GPA pairs, four per line, grouped under an institute
# header line:
#   11077 - Greenland Fine Arts Institute ,Panchagarh
#   258859 ( 4.00 ) 268650 ( 4.00 ) 268651 ( 4.00 ) 268654 ( 3.97 )
# Failed students appear as roll + subject list instead of a GPA:
#   268805 { 12111 (T), 12112 (T), 12113 (T) }
GAZETTE_PAIR_RE = re.compile(r"\b([0-9]{6,10})\s*\(\s*([0-4]\.[0-9]{2})\s*\)")
# Trade/skill-course gazettes (e.g. National Skill Standard Basic Certificate
# Course) print letter grades instead of a GPA: "3026058576( A+ ) 3026058577( F )".
# Live-verified against the real 138-page skill-course gazette (4,490 pairs).
GAZETTE_GRADE_PAIR_RE = re.compile(r"\b([0-9]{6,10})\s*\(\s*(A\+|A-|[ABCD]|F)\s*\)")
# Skill-course gazettes group records under "Trade: 107 - Care Giving (Child & Old)"
TRADE_RE = re.compile(r"^Trade:\s*([0-9]{1,4})\s*-\s*(.+)$")
# Skill-course gazettes prefix the institute header with a label:
# "Institute: 20337 - Citizen Institute (C.I), Bogura"
LABELED_INSTITUTE_RE = re.compile(r"^Institute:\s*([0-9]{5})\s*-\s*(.+)$")
GAZETTE_FAIL_START_RE = re.compile(r"^([0-9]{6,10})\s*\{(.*)$")
# The gazette intro paragraphs state which block a roll belongs to. Only the
# passed block carries GPAs; the two failed blocks list subject codes.
GAZETTE_INTRO_FAIL3_RE = re.compile(r"failed up to three subjects", re.I)
GAZETTE_INTRO_FAIL4_RE = re.compile(r"failed in four or more subjects", re.I)


# A warning line explains WHERE (page) and WHY (reason + offending text
# snippet) a record was discarded — the admin must be able to see the cause,
# not just a bare count.
SNIPPET_LIMIT = 100


def _snippet(text: str, limit: int = SNIPPET_LIMIT) -> str:
    cleaned = re.sub(r"\s+", " ", text).strip()
    return cleaned[:limit] + "…" if len(cleaned) > limit else cleaned


def _warning_message(reason: str, page: int | None = None, text: str | None = None) -> str:
    prefix = f"page {page}: " if page else ""
    body = f'{reason}: "{_snippet(text)}"' if text else reason
    return prefix + body


@dataclass
class ParsedRecord:
    roll: str
    gpa: float | None = None
    cgpa: float | None = None
    registration_no: str | None = None
    name: str | None = None
    status: str | None = None
    subjects: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    institute_code: str | None = None
    institute: str | None = None
    semester_gpas: dict[str, Any] = field(default_factory=dict)
    exam_semester: int | None = None


@dataclass
class ParseResult:
    records: list[ParsedRecord]
    pages_scanned: int
    warnings: list[str] = field(default_factory=list)


def _clean(cell: Any) -> str:
    if cell is None:
        return ""
    return re.sub(r"\s+", " ", str(cell)).strip()


def _to_float(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


def _parse_row(row: list[Any]) -> ParsedRecord | None:
    cells = [_clean(c) for c in row]
    joined = " ".join(cells)

    roll_match = None
    for cell in cells:
        m = ROLL_RE.search(cell)
        if m:
            roll_match = m
            break
    if not roll_match:
        return None
    roll = roll_match.group(1)

    gpa = None
    for cell in cells:
        m = GPA_RE.search(cell)
        if m:
            gpa = _to_float(m.group(1))
            break

    registration_no = None
    for cell in cells:
        m = REG_RE.search(cell)
        if m and m.group(1) != roll:
            registration_no = m.group(1)
            break

    name = None
    for cell in cells:
        if ROLL_RE.search(cell) or GPA_RE.search(cell):
            continue
        text = cell
        if text and not re.fullmatch(r"[\d\s./-]+", text) and len(text) > 2:
            name = text
            break

    status = None
    lowered = joined.lower()
    if any(word in lowered for word in ("fail", "ফেল", "অকৃতকার্য")):
        status = "fail"
    elif any(word in lowered for word in ("pass", "পাস", "উত্তীর্ণ", "কৃতকার্য")):
        status = "pass"
    elif any(word in lowered for word in ("refer", "রেফার")):
        status = "referred"

    subjects: list[dict[str, Any]] = []
    for cell in cells:
        for token in re.findall(r"\b([A-Z]{2,4}-?\d{3,4})\b", cell):
            subjects.append({"code": token})

    return ParsedRecord(
        roll=roll,
        gpa=gpa,
        registration_no=registration_no,
        name=name,
        status=status,
        subjects=subjects,
        raw={"cells": cells},
    )


def _parse_text_line(line: str) -> ParsedRecord | None:
    # Cover-page/notice lines (phones, memo ids, URLs) must never be read as
    # student records, same rule the gpa-map text parser applies.
    if JUNK_LINE_RE.search(line):
        return None
    tokens = [t for t in re.split(r"\s{2,}", line) if t.strip()]
    if len(tokens) < 2:
        tokens = line.split()
    joined = " " + " ".join(tokens) + " "

    roll_match = ROLL_RE.search(joined)
    if not roll_match:
        return None

    gpa = None
    gpa_match = GPA_RE.search(joined)
    if gpa_match:
        gpa = _to_float(gpa_match.group(1))

    registration_no = None
    reg_match = REG_RE.search(joined)
    if reg_match and reg_match.group(1) != roll_match.group(1):
        registration_no = reg_match.group(1)

    name_tokens: list[str] = []
    for token in tokens:
        if ROLL_RE.search(token) or GPA_RE.search(token) or re.fullmatch(r"[\d\s./-]+", token):
            continue
        if GRADE_RE.match(token) or token.upper() in ("PASS", "FAIL", "REFERRED"):
            continue
        if len(token) > 1:
            name_tokens.append(token)
    name = " ".join(name_tokens) if name_tokens else None

    lowered = joined.lower()
    status = None
    if any(w in lowered for w in ("fail", "ফেল", "অকৃতকার্য")):
        status = "fail"
    elif any(w in lowered for w in ("pass", "পাস", "উত্তীর্ণ", "কৃতকার্য")):
        status = "pass"
    elif any(w in lowered for w in ("refer", "রেফার")):
        status = "referred"

    # A bare roll with nothing else attached (no GPA, name, registration,
    # status) is OCR/scan noise — a real record line always carries at least
    # one more field. Emitting roll-only records would put useless rows in
    # the database that then pollute result searches.
    if gpa is None and registration_no is None and name is None and status is None:
        return None

    return ParsedRecord(
        roll=roll_match.group(1),
        gpa=gpa,
        registration_no=registration_no,
        name=name,
        status=status,
        raw={"line": line[:300]},
    )


def _looks_like_gpa_map(path: str, probe_pages: int = 3) -> bool:
    """Detect the institute-wise cumulative format: `745547 { gpa7: ref, ... }`.

    These books are often SMALL (one institute per section, frequently under
    60 pages) — without this probe they fell into the pdfplumber table parser,
    which garbled them (wrong gpa, no ref_sub codes, no semester map)."""
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(path)
        hits = 0
        for page_no in range(min(probe_pages, len(pdf))):
            text = pdf[page_no].get_textpage().get_text_bounded() or ""
            hits += len(GPA_ENTRY_RE.findall(text))
            if hits >= 3:
                return True
        return False
    except Exception:
        return False


def _looks_like_gazette(path: str, probe_pages: int = 3) -> bool:
    """Detect the roll+GPA gazette format from the first content pages."""
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(path)
        pairs = 0
        for page_no in range(min(probe_pages, len(pdf))):
            text = pdf[page_no].get_textpage().get_text_bounded()
            pairs += len(GAZETTE_PAIR_RE.findall(text))
            pairs += len(GAZETTE_GRADE_PAIR_RE.findall(text))
            if pairs >= 3:
                return True
        return False
    except Exception:
        return False


def gazette_probe(path: str, probe_pages: int = 2, ocr: bool = True) -> bool:
    """Cheap first-pages check: does this PDF look like a student result
    gazette? Used by the deep-scan import so notice/instruction PDFs are
    skipped without paying for a full parse. Text layer is used when it is
    present; a scanned page falls back to OCR (slow — seconds per page).
    Live-verified: every real gazette carries >=2 roll+grade pairs on page 1,
    notice letters carry none."""
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(path)
    except Exception:
        return False
    for page_index in range(min(probe_pages, len(pdf))):
        text = _pdfium_page_text(pdf, page_index)
        if len(text.strip()) < 20 and ocr:
            try:
                text = _ocr_page_text(path, page_index)
            except Exception:
                continue
        if len(GAZETTE_PAIR_RE.findall(text)) + len(GAZETTE_GRADE_PAIR_RE.findall(text)) >= 2:
            return True
    return False


def parse_pdf(
    path: str,
    max_pages: int | None = None,
    table_page_limit: int | None = DEFAULT_TABLE_PAGE_LIMIT,
    on_page: Callable[[int, int], None] | None = None,
    on_warning: Callable[[str], None] | None = None,
    ocr: bool = True,
) -> ParseResult:
    """Router: table-style PDFs go to pdfplumber, large gpa-map-style board
    sheets are parsed from fast raw text (pdfplumber hangs on 1000+-page
    files; pypdfium2 reads them in seconds), and gazette-style "roll ( GPA )"
    files go to the gazette text parser.

    Pages with no text layer (scanned PDFs) fall back to OCR when tesseract
    is installed; otherwise an explicit warning is recorded so the admin can
    see exactly why a file produced zero records.

    ``on_page`` receives (pages_done, page_count) after every scanned page
    so hosts can surface live progress. ``on_warning`` receives each
    warning message the moment it is raised, for live display."""
    page_count = _pdfium_page_count(path)
    if on_page is not None:
        on_page(0, page_count)
    if _looks_like_gazette(path):
        return _parse_pdf_gazette_text(path, max_pages, page_count, on_page, on_warning, ocr)
    # Institute-wise cumulative gpa-map books must ALWAYS go to the gpa-map
    # text parser — many are well under 60 pages, and the pdfplumber table
    # parser silently garbles this format (no gpaN map, no ref_sub codes).
    if _looks_like_gpa_map(path):
        return _parse_pdf_gpa_map_text(path, max_pages, page_count, on_page, on_warning, ocr)
    if table_page_limit is not None and page_count <= table_page_limit:
        return _parse_pdf_pdfplumber(path, max_pages, on_page, on_warning, ocr)
    return _parse_pdf_gpa_map_text(path, max_pages, page_count, on_page, on_warning, ocr)


def _pdfium_page_count(path: str) -> int:
    import pypdfium2 as pdfium

    return len(pdfium.PdfDocument(path))


def _pdfium_page_text(pdf: Any, page_index: int) -> str:
    return pdf[page_index].get_textpage().get_text_bounded() or ""


def ocr_available() -> bool:
    """True when any OCR engine is usable (tesseract binary OR RapidOCR pip
    package)."""
    try:
        import pytesseract

        pytesseract.get_tesseract_version()
        return True
    except Exception:
        pass
    _ensure_pyclipper()
    try:
        import rapidocr  # noqa: F401  (v3, supports Pythons 3.8-3.15+)

        return True
    except Exception:
        pass
    try:
        import rapidocr_onnxruntime  # noqa: F401  (v1, older Pythons)

        return True
    except Exception:
        return False


def _ensure_pyclipper() -> None:
    """RapidOCR imports `pyclipper`, whose C extension ships wheels only up
    to CPython 3.14 — on newer Pythons (e.g. 3.15 on Windows) pip can only
    build it from source with MSVC, so RapidOCR installation fails. When
    pyclipper is missing, register a pure-Python stand-in (Shapely-based,
    vendored at vendor/pyclipper-shim, IoU 0.986 vs the C extension) so the
    import succeeds with zero extra setup."""
    try:
        import pyclipper  # noqa: F401

        return
    except Exception:
        pass
    import importlib.util
    import sys

    shim_dir = Path(__file__).resolve().parents[1] / "vendor" / "pyclipper-shim"
    init = shim_dir / "pyclipper" / "__init__.py"
    if not init.exists():
        return
    try:
        shim_spec = importlib.util.spec_from_file_location("pyclipper", init)
        assert shim_spec and shim_spec.loader
        module = importlib.util.module_from_spec(shim_spec)
        shim_spec.loader.exec_module(module)
        sys.modules["pyclipper"] = module
    except Exception:
        pass


def _load_rapidocr() -> Any:
    """Import RapidOCR from either package name: `rapidocr` (v3+, supports
    current Pythons) or `rapidocr_onnxruntime` (v1, older Pythons)."""
    _ensure_pyclipper()
    try:
        from rapidocr import RapidOCR  # type: ignore[no-redef]
    except ImportError:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore[no-redef]
    return RapidOCR


def _rapidocr_openvino_params() -> Any:
    """RapidOCR params forcing the OpenVINO inference engine — needed on
    Python >=3.15 where onnxruntime publishes no wheels. Returns None when
    the OpenVINO engine type cannot be loaded."""
    try:
        from rapidocr.utils.parse_parameters import EngineType

        ov = EngineType.OPENVINO
        return {
            "Det.engine_type": ov,
            "Cls.engine_type": ov,
            "Rec.engine_type": ov,
        }
    except Exception:
        return None


def _get_rapidocr_engine() -> Any:
    """Lazily create and reuse one RapidOCR engine (model load is expensive).

    Tries the default onnxruntime backend first; when onnxruntime is not
    installed (Python 3.15+) or the engine fails to init, retries with the
    OpenVINO backend, which ships wheels for every current Python."""
    global _rapidocr_engine
    if _rapidocr_engine is None:
        cls = _load_rapidocr()
        if _rapidocr_prefer_openvino:
            params = _rapidocr_openvino_params()
            _rapidocr_engine = cls(params=params) if params else cls()
        else:
            try:
                _rapidocr_engine = cls()
            except Exception:
                params = _rapidocr_openvino_params()
                if params is None:
                    raise
                _rapidocr_engine = cls(params=params)
    return _rapidocr_engine


def _rapidocr_text(pil_image: Any) -> str:
    """Read text from a page image with RapidOCR (pure pip, CPU)."""
    import numpy as np

    engine = _get_rapidocr_engine()
    with _OCR_LOCK:  # the shared engine is not safe for concurrent calls
        image = np.asarray(pil_image.convert("RGB"))
        try:
            out = engine(image)
        except Exception:
            # Models load lazily, so a missing onnxruntime can surface on the
            # first call — rebuild once with the OpenVINO backend and retry.
            global _rapidocr_engine, _rapidocr_prefer_openvino
            _rapidocr_prefer_openvino = True
            _rapidocr_engine = None
            engine = _get_rapidocr_engine()
            out = engine(image)
    # v1.x returns (result, elapse) with result items [box, text, score];
    # v3.x returns a RapidOCROutput with a `txts` tuple of the same texts.
    if isinstance(out, tuple):
        out = out[0]
    if out is None:
        return ""
    txts = getattr(out, "txts", None)
    if txts is not None:
        return "\n".join(str(t) for t in txts)
    if isinstance(out, list):
        return "\n".join(str(item[1]) for item in out)
    return ""


def _ocr_page_text(path: str, page_index: int) -> str:
    """OCR one page: pdfium renders it to a bitmap, then tesseract (if the
    binary is installed) or RapidOCR (pure pip) reads it. Raises when no
    engine is available — callers decide how to report that."""
    import pypdfium2 as pdfium

    page = pdfium.PdfDocument(path)[page_index]
    bitmap = page.render(scale=3)  # ~216 dpi: digits stay crisp
    pil_image = bitmap.to_pil()
    try:
        import pytesseract

        pytesseract.get_tesseract_version()  # raises when the binary is missing
        with _OCR_LOCK:
            return pytesseract.image_to_string(pil_image) or ""
    except Exception:
        pass
    return _rapidocr_text(pil_image)


def _page_text_with_fallback(
    pdf: Any,
    page_index: int,
    path: str,
    plumber_text: str | None = None,
    ocr: bool = True,
    warn: Callable[[str], None] | None = None,
) -> str:
    """Text for one page: pdfplumber (when the caller already opened it),
    then the pdfium text layer, then OCR for image-only (scanned) pages."""
    text = plumber_text if plumber_text is not None else ""
    if not text:
        text = _pdfium_page_text(pdf, page_index)
    if not text and ocr:
        try:
            text = _ocr_page_text(path, page_index)
        except Exception:
            if warn is not None:
                warn(f"page {page_index + 1}: {OCR_UNAVAILABLE_MSG}")
    return text


def _parse_pdf_pdfplumber(
    path: str,
    max_pages: int | None,
    on_page: Callable[[int, int], None] | None = None,
    on_warning: Callable[[str], None] | None = None,
    ocr: bool = True,
) -> ParseResult:
    records: list[ParsedRecord] = []
    warnings: list[str] = []

    def warn(msg: str) -> None:
        warnings.append(msg)
        if on_warning is not None:
            on_warning(msg)
    seen_rolls: set[str] = set()

    def add(record: ParsedRecord | None) -> None:
        if record is None or record.roll in seen_rolls:
            return
        seen_rolls.add(record.roll)
        records.append(record)

    with pdfplumber.open(path) as pdf:
        pages = pdf.pages if max_pages is None else pdf.pages[:max_pages]
        for page_no, page in enumerate(pages, start=1):
            if on_page is not None:
                on_page(page_no, len(pages))
            tables = page.extract_tables() or []
            table_records = 0
            for table in tables:
                for row in table:
                    before = len(records)
                    add(_parse_row(row))
                    table_records += len(records) - before
            if table_records == 0:
                text = page.extract_text() or ""
                if not text:
                    # plumber sometimes finds nothing where pdfium still reads a
                    # text layer; only a truly textless page goes to OCR.
                    import pypdfium2 as pdfium

                    text = _page_text_with_fallback(
                        pdfium.PdfDocument(path), page_no - 1, path,
                        plumber_text="", ocr=ocr, warn=warn)
                if not text:
                    warn(f"page {page_no}: {OCR_UNAVAILABLE_MSG}" if ocr else f"page {page_no}: no extractable content")
                    continue
                if len(GAZETTE_PAIR_RE.findall(text)) + len(GAZETTE_GRADE_PAIR_RE.findall(text)) >= 2:
                    # A scanned gazette page OCRs into gazette grammar — feed
                    # it through the same line parser, never the naive one.
                    _feed_gazette_text(text, add, {
                        "institute_code": None, "institute": None,
                        "failed_block": "fail", "trade": None,
                    })
                    continue
                for line in text.splitlines():
                    add(_parse_text_line(line))

    return ParseResult(records=records, pages_scanned=len(pages), warnings=warnings)


def _map_closed(text: str) -> bool:
    # A record buffer is closed only when its final character is the closing
    # bracket of its opener. Balanced inner pairs like `25853(T)` mid-record
    # must not close it early.
    stripped = text.rstrip()
    if not stripped or stripped[-1] not in ")}":
        return False
    return stripped.count("(") == stripped.count(")") and stripped.count("{") == stripped.count("}")


def _parse_map_record(text: str, intro: str | None) -> ParsedRecord | None:
    cleaned = re.sub(r"\s+", " ", text).strip()
    roll_match = ROLL_RE.search(cleaned)
    if roll_match is None:
        return None
    for open_ch, close_ch in (("{", "}"), ("(", ")")):
        if cleaned.count(open_ch) > cleaned.count(close_ch):
            return None

    ref_subjects = [
        {"code": m.group(1), "type": m.group(2).upper()}
        for m in REF_SUBJECT_RE.finditer(cleaned)
    ]
    expelled_span = re.search(r"Expelled_sub\s*-\s*(.*)", cleaned)
    if expelled_span:
        expelled_codes = re.findall(r"([0-9]{4,6})", expelled_span.group(1)[:120]) or []
        if not expelled_codes:
            return None
        return ParsedRecord(
            roll=roll_match.group(1),
            gpa=None,
            status="expelled",
            subjects=[{"code": c} for c in expelled_codes],
            raw={"line": cleaned[:300]},
        )
    if "gpa" not in cleaned.lower() and not ref_subjects:
        return None

    gpas: dict[int, float | None] = {}
    gpa_tokens: dict[int, str] = {}
    for match in GPA_ENTRY_RE.finditer(cleaned):
        semester = int(match.group(1))
        gpa_tokens[semester] = match.group(2)
        gpas[semester] = _to_float(match.group(2))
    exam_semester = max(gpas) if gpas else None
    gpa = gpas.get(exam_semester) if exam_semester else None
    exam_token = gpa_tokens.get(exam_semester, "") if exam_semester else ""
    if intro == "dropped":
        status = "dropped"
    elif exam_token == "ref" or not gpas:
        status = "referred"
    elif exam_token == "fail":
        status = "fail"
    else:
        status = "pass"
    if not gpas and not ref_subjects:
        return None

    cgpa_match = CGPA_RE.search(cleaned)
    # semester_gpas keeps the official token verbatim: a float for a real GPA,
    # "ref"/"fail" for a semester the board marks as not passed — NEVER a
    # collapsed null, which would lose the pass/fail distinction downstream.
    semester_gpas_out: dict[str, Any] = {
        f"gpa{k}": (gpa_tokens[k] if gpa_tokens[k] in ("ref", "fail") else gpas[k])
        for k in sorted(gpas)
    }
    return ParsedRecord(
        roll=roll_match.group(1),
        gpa=gpa,
        cgpa=float(cgpa_match.group(1)) if cgpa_match else None,
        status=status,
        subjects=ref_subjects,
        raw={"line": cleaned[:300]},
        semester_gpas=semester_gpas_out,
        exam_semester=exam_semester,
    )


def _parse_pdf_gpa_map_text(
    path: str,
    max_pages: int | None,
    page_count: int,
    on_page: Callable[[int, int], None] | None = None,
    on_warning: Callable[[str], None] | None = None,
    ocr: bool = True,
) -> ParseResult:
    import pypdfium2 as pdfium

    records: list[ParsedRecord] = []
    warnings: list[str] = []
    seen_rolls: set[str] = set()

    def add(record: ParsedRecord | None) -> None:
        if record is None or record.roll in seen_rolls:
            return
        seen_rolls.add(record.roll)
        records.append(record)

    limit = page_count if max_pages is None else min(max_pages, page_count)
    pdf = pdfium.PdfDocument(path)
    pages_scanned = 0
    if on_page is not None:
        on_page(0, limit)
    institute_code: str | None = None
    institute: str | None = None
    pending_intro: str | None = None
    # Stack of open record buffers: [text, intro, institute_code, institute].
    # Usually 0 or 1 open. Two bare rolls in a row are a board print artifact:
    # the older bare roll is discarded instead of being merged into the next
    # record's data. Board PDFs do not repeat stray rolls, so nothing is lost.
    open_bufs: list[list[Any]] = []

    def warn(reason: str, text: str | None = None) -> None:
        msg = _warning_message(reason, state["page"], text)
        warnings.append(msg)
        if on_warning is not None:
            on_warning(msg)

    state = {"page": 0}

    def close_top() -> None:
        text, intro, inst_code, inst = open_bufs.pop()
        record = _parse_map_record(text, intro)
        if record is None:
            warn("discarded malformed record buffer (text did not match any known record layout)", text)
            return
        record.institute_code = inst_code
        record.institute = inst
        add(record)

    for page_no in range(limit):
        text = _page_text_with_fallback(pdf, page_no, path, ocr=ocr, warn=warn)
        pages_scanned += 1
        state["page"] = pages_scanned
        if on_page is not None:
            on_page(pages_scanned, limit)
        for raw_line in text.splitlines():
            for segment in SEGMENT_SPLIT_RE.split(raw_line.strip()):
                line = segment.strip()
                if not line:
                    continue
                inst_match = INSTITUTE_RE.match(line)
                if inst_match:
                    institute_code = inst_match.group(1)
                    institute = inst_match.group(2).strip()
                    continue
                if INTRO_PASSED_RE.search(line):
                    pending_intro = "pass"
                    continue
                if INTRO_PROMOTED_RE.search(line):
                    pending_intro = "referred"
                    continue
                if INTRO_DROPPED_RE.search(line):
                    pending_intro = "dropped"
                    continue
                has_opener = bool(re.search(r"[\(\{]", line))
                is_start = REC_START_RE.match(line) is not None
                is_bare_roll = BARE_ROLL_RE.match(line) is not None
                if is_start or is_bare_roll:
                    if open_bufs and not re.search(r"[\(\{]", open_bufs[-1][0]):
                        open_bufs.pop()  # bare roll never got its map
                    if len(open_bufs) >= 2:
                        warn("discarded unclosed record buffer (a new roll started before the previous record's map arrived)", open_bufs[0][0])
                        open_bufs.pop(0)
                    open_bufs.append([line, pending_intro, institute_code, institute])
                    if _map_closed(open_bufs[-1][0]):
                        close_top()
                    continue
                if open_bufs:
                    last = open_bufs[-1]
                    last[0] = f"{last[0]} {line}"
                    if _map_closed(last[0]):
                        close_top()
                    continue
                if JUNK_LINE_RE.search(line):
                    continue
                add(_parse_text_line(line))

    pending = [b for b in open_bufs if "(" in b[0] or "{" in b[0]]
    if pending:
        warn(
            f"{len(pending)} record buffer(s) never closed (PDF text ended mid-record)",
            " | ".join(b[0] for b in pending),
        )
    return ParseResult(records=records, pages_scanned=pages_scanned, warnings=warnings)


def _parse_pdf_gazette_text(
    path: str,
    max_pages: int | None,
    page_count: int,
    on_page: Callable[[int, int], None] | None = None,
    on_warning: Callable[[str], None] | None = None,
    ocr: bool = True,
) -> ParseResult:
    """Parse gazette-style board result PDFs: "roll ( GPA )" pass pairs and
    "roll { subject codes }" fail lists, grouped under institute headers."""
    import pypdfium2 as pdfium

    records: list[ParsedRecord] = []
    warnings: list[str] = []
    seen_rolls: set[str] = set()

    def add(record: ParsedRecord | None) -> None:
        if record is None or record.roll in seen_rolls:
            return
        seen_rolls.add(record.roll)
        records.append(record)

    limit = page_count if max_pages is None else min(max_pages, page_count)
    pdf = pdfium.PdfDocument(path)
    pages_scanned = 0
    if on_page is not None:
        on_page(0, limit)
    institute_code: str | None = None
    institute: str | None = None
    failed_block: str = "fail"  # outcome class for non-GPA records
    trade: dict[str, str] | None = None  # skill-course gazette current trade

    def warn(reason: str, text: str | None = None) -> None:
        msg = _warning_message(reason, None, text)
        warnings.append(msg)
        if on_warning is not None:
            on_warning(msg)

    for page_no in range(limit):
        text = _page_text_with_fallback(pdf, page_no, path, ocr=ocr, warn=warn)
        pages_scanned += 1
        if on_page is not None:
            on_page(pages_scanned, limit)
        state = {
            "institute_code": institute_code,
            "institute": institute,
            "failed_block": failed_block,
            "trade": trade,
        }
        _feed_gazette_text(text, add, state)
        institute_code = state["institute_code"]
        institute = state["institute"]
        failed_block = state["failed_block"]
        trade = state["trade"]

    return ParseResult(records=records, pages_scanned=pages_scanned, warnings=warnings)


def _feed_gazette_text(text: str, add: Callable[[ParsedRecord | None], None],
                       state: dict[str, Any]) -> None:
    """Parse one text block with the gazette line grammar, carrying the
    block-to-block context (current institute, outcome block, trade) in
    ``state``. Shared by the dedicated gazette parser AND the OCR fallback
    path of the table parser (a scanned gazette page OCRs into gazette text)."""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if GAZETTE_INTRO_FAIL3_RE.search(line):
            state["failed_block"] = "fail"
            continue
        if GAZETTE_INTRO_FAIL4_RE.search(line):
            state["failed_block"] = "refer"
            continue
        inst_match = LABELED_INSTITUTE_RE.match(line) or INSTITUTE_RE.match(line)
        if inst_match:
            state["institute_code"] = inst_match.group(1)
            state["institute"] = inst_match.group(2).strip()
            continue
        trade_match = TRADE_RE.match(line)
        if trade_match:
            state["trade"] = {"code": trade_match.group(1), "name": trade_match.group(2).strip()}
            continue
        institute_code = state["institute_code"]
        institute = state["institute"]
        if JUNK_LINE_RE.search(line) and not GAZETTE_PAIR_RE.search(line) \
                and not GAZETTE_GRADE_PAIR_RE.search(line):
            continue
        # Passed pairs: several per line.
        pairs = GAZETTE_PAIR_RE.findall(line)
        if pairs:
            for roll, gpa in pairs:
                add(ParsedRecord(
                    roll=roll,
                    gpa=_to_float(gpa),
                    status="pass",
                    institute_code=institute_code,
                    institute=institute,
                    raw={"line": line[:300]},
                ))
            # A fail record can share the tail of the same line.
            stripped_pairs = GAZETTE_PAIR_RE.sub("", line)
            fail_match = GAZETTE_FAIL_START_RE.match(stripped_pairs.strip())
            if fail_match is None:
                continue
            line = stripped_pairs.strip()
        grade_pairs = GAZETTE_GRADE_PAIR_RE.findall(line)
        if grade_pairs:
            # Letter-grade gazettes carry no GPA — the real grade is kept
            # on the (single) trade subject entry; F means failed.
            trade = state["trade"]
            for roll, grade in grade_pairs:
                subjects: list[dict[str, Any]] = []
                if trade:
                    subjects.append({"code": trade["code"], "name": trade["name"], "grade": grade})
                else:
                    subjects.append({"grade": grade})
                add(ParsedRecord(
                    roll=roll,
                    status="fail" if grade == "F" else "pass",
                    subjects=subjects,
                    institute_code=institute_code,
                    institute=institute,
                    raw={"line": line[:300]},
                ))
            continue
        fail_match = GAZETTE_FAIL_START_RE.match(line)
        if fail_match:
            roll, body = fail_match.group(1), fail_match.group(2)
            subjects = [
                {"code": m.group(1), "type": m.group(2).upper()}
                for m in REF_SUBJECT_RE.finditer(body)
            ]
            add(ParsedRecord(
                roll=roll,
                status=state["failed_block"],
                subjects=subjects,
                institute_code=institute_code,
                institute=institute,
                raw={"line": line[:300]},
            ))


def normalize_status(status: str | None) -> str | None:
    """Map parser outcome labels onto the Node ingest enum
    (pass | fail | referred | unknown). The parser keeps its richer labels
    (referred / expelled / dropped) internally; the API contract is narrower."""
    if status is None:
        return None
    mapping = {
        "pass": "pass",
        "fail": "fail",
        "refer": "referred",
        "referred": "referred",
        "expelled": "fail",
        "dropped": "fail",
        "unknown": "unknown",
    }
    return mapping.get(status, "unknown")


def to_batch(records: list[ParsedRecord], meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "meta": meta,
        "count": len(records),
        "records": [
            {
                "roll": r.roll,
                "gpa": r.gpa,
                "cgpa": r.cgpa,
                "registrationNo": r.registration_no,
                "name": r.name,
                "status": r.status,
                "subjects": r.subjects,
                "instituteCode": r.institute_code,
                "institute": r.institute,
                "semesterGpas": r.semester_gpas,
                "examSemester": r.exam_semester,
                "raw": r.raw,
            }
            for r in records
        ],
    }
