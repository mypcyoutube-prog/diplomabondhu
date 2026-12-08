"""Tests for the board "gpa-map" institute-wise result-sheet format.

Real board result PDFs of this format (e.g. Diploma in Engineering 7th
Semester, 2022 Regulation) place each record as:

    11044 - Himaloy Polytechnic Institute, Panchagarh
    700014 (gpa7: 3.73, gpa6: 3.61, ...)
    700022 { gpa7: ref, gpa6: 3.44, ..., ref_sub: 27061(T), 27073(T) }

Records wrap across lines, a new record can start on the same line where the
previous record's closing bracket landed, a roll can sit alone on a page
boundary, and the intro paragraph above a block (passed / promoted to next
semester / declared dropped out) gives the outcome class.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from result_service.parser import (
    _map_closed,
    _parse_map_record,
    parse_pdf,
    to_batch,
)


def _rec(text: str, intro: str | None = None):
    return _parse_map_record(text, intro)


def test_pass_record_single_line() -> None:
    rec = _rec("700014 (gpa7: 3.73, gpa6: 3.61)")
    assert rec is not None
    assert rec.roll == "700014"
    assert rec.gpa == 3.73
    assert rec.status == "pass"
    assert rec.exam_semester == 7
    assert rec.semester_gpas["gpa6"] == 3.61


def test_cgpa_extracted_when_printed() -> None:
    """8th-semester sheets may print a cumulative cgpa next to the gpa map."""
    rec = _rec("700014 (cgpa: 3.45 ( gpa8: 3.50, gpa7: 3.73))")
    assert rec is not None
    assert rec.cgpa == 3.45
    assert rec.exam_semester == 8
    assert rec.semester_gpas == {"gpa8": 3.5, "gpa7": 3.73}


def test_cgpa_absent_is_none() -> None:
    rec = _rec("700014 (gpa7: 3.73, gpa6: 3.61)")
    assert rec is not None
    assert rec.cgpa is None


def test_cgpa_not_confused_with_gpa_tokens() -> None:
    rec = _rec("700014 (cgpa: 3.72 (gpa8: 3.72))")
    assert rec is not None
    assert rec.cgpa == 3.72 and rec.gpa == 3.72


def test_to_batch_exports_cgpa() -> None:
    rec = _rec("700014 (cgpa: 3.45 ( gpa8: 3.50))")
    assert rec is not None
    batch = to_batch([rec], {"examId": "x"})
    assert batch["records"][0]["cgpa"] == 3.45


def test_referred_record_multiline_with_ref_subjects() -> None:
    rec = _rec(
        "745547 { gpa7: ref, gpa6: ref, gpa5: ref, gpa4: "
        "3.30, gpa3: 3.18, gpa2: 3.60, gpa1: 3.20, ref_sub: "
        "25853(T), 28553(T), 28561(T) }",
        intro="referred",
    )
    assert rec is not None
    assert rec.roll == "745547"
    assert rec.gpa is None
    assert rec.status == "referred"
    assert [s["code"] for s in rec.subjects] == ["25853", "28553", "28561"]
    assert rec.semester_gpas["gpa4"] == 3.30


def test_small_gpa_map_pdf_routes_to_the_gpa_map_parser(tmp_path) -> None:
    """End-to-end regression: a SMALL (≤60 pages) institute-wise gpa-map book
    used to fall into the pdfplumber table parser, which garbled every record
    (no gpaN map, no ref_sub codes, wrong gpa, status None). The router must
    probe for the `gpaN:` format and use the gpa-map text parser."""
    from reportlab.pdfgen import canvas

    path = tmp_path / "small_gpa_map_book.pdf"
    c = canvas.Canvas(str(path))
    c.setFont("Courier", 7)
    lines = [
        "Bangladesh Technical Education Board",
        "Diploma in Engineering 7th Semester Examination 2026",
        "11044 - Himaloy Polytechnic Institute, Panchagarh",
        "It is to be notified all concerned that roll numbers who have passed in all subjects in the",
        "7th semester examination are listed below in accordance with the regulation of the Board.",
        "700014 ( gpa7: 3.73, gpa6: 3.61, gpa5: 3.20, gpa4: 3.10, gpa3: 3.33, gpa2: 3.12, gpa1: 3.30 )",
        "700022 ( gpa7: ref, gpa6: 3.44, gpa5: 3.20, ref_sub: 27061(T), 27073(T) )",
        "712990 ( gpa7: 3.54, gpa6: 3.45, gpa5: ref, gpa4: 3.18, gpa3: 3.33, gpa2: 3.12, gpa1: 3.30,",
        "ref_sub: 28553(T) )",
    ]
    y = 800
    for ln in lines:
        c.drawString(40, y, ln)
        y -= 11
    c.save()

    result = parse_pdf(str(path), ocr=False)
    assert result.records, f"no records parsed: {result.warnings}"
    by_roll = {r.roll: r for r in result.records}
    assert set(by_roll) == {"700014", "700022", "712990"}

    r990 = by_roll["712990"]
    assert r990.status == "pass"
    assert r990.gpa == 3.54
    assert r990.exam_semester == 7
    assert r990.semester_gpas == {
        "gpa1": 3.3, "gpa2": 3.12, "gpa3": 3.33, "gpa4": 3.18,
        "gpa5": "ref", "gpa6": 3.45, "gpa7": 3.54,
    }
    assert [s["code"] for s in r990.subjects] == ["28553"]

    r022 = by_roll["700022"]
    assert r022.status == "referred"
    assert r022.semester_gpas["gpa7"] == "ref"
    assert [s["code"] for s in r022.subjects] == ["27061", "27073"]


def test_ref_tokens_kept_verbatim_in_semester_gpas() -> None:
    # 'ref' must survive as the board's own token — collapsing it to None
    # would erase the pass/fail distinction the marksheet needs.
    rec = _rec("712990 { gpa7: 3.54, gpa5: ref, gpa1: 3.30, ref_sub: 28553(T) }")
    assert rec is not None
    assert rec.semester_gpas["gpa7"] == 3.54
    assert rec.semester_gpas["gpa5"] == "ref"
    assert rec.semester_gpas["gpa1"] == 3.30
    assert rec.exam_semester == 7


def test_dropped_section_marks_dropped_status() -> None:
    rec = _rec("718315 { gpa7: 3.19, gpa6: ref, gpa5: 2.91, ref_sub: 25841(T) }", intro="dropped")
    assert rec is not None
    assert rec.status == "dropped"
    assert rec.gpa == 3.19


def test_expelled_record_has_status_and_codes() -> None:
    rec = _rec("764170 ( Expelled_sub - 28563)")
    assert rec is not None
    assert rec.status == "expelled"
    assert rec.subjects == [{"code": "28563"}]


def test_ref_subject_only_record_is_referred() -> None:
    rec = _rec("777014 { 25851(T), 25853(T), 26976(P) }", intro="referred")
    assert rec is not None
    assert rec.status == "referred"
    assert rec.gpa is None
    assert rec.subjects[-1] == {"code": "26976", "type": "P"}


def test_record_without_gpa_or_subjects_is_rejected() -> None:
    assert _rec("729895") is None


def test_map_closed_balances_both_bracket_styles() -> None:
    assert _map_closed("(gpa7: 3.00)")
    assert _map_closed("{ gpa7: ref (x?) }")
    assert not _map_closed("{ gpa7: ref, gpa4:")
    assert not _map_closed("(gpa7: 3.00, ref_sub: 12345(T")


def test_phone_line_never_becomes_a_roll() -> None:
    rec = _rec("Phone: 02-55006525")
    assert rec is None


BIG_PDF = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "research"
    / "real-pdfs"
    / "bteb-2026-eng-7th-2022-regulation-result.pdf"
)


def test_real_gpa_map_pdf_parses_sanely() -> None:
    if not BIG_PDF.exists():
        pytest.skip(f"fixture missing: {BIG_PDF.name}")
    result = parse_pdf(str(BIG_PDF), max_pages=120)
    records = result.records
    assert len(records) > 300
    statuses = {r.status for r in records}
    assert statuses <= {"pass", "referred", "dropped", "fail", "expelled", None}
    rolls = [r.roll for r in records]
    assert len(rolls) == len(set(rolls))
    for r in records:
        assert r.roll.isascii() and r.roll.isdigit()
        assert r.gpa is None or 0.0 <= r.gpa <= 5.0
    assert any(r.institute for r in records)
    batch = to_batch(records, {"examId": "test-exam"})
    assert batch["count"] == len(records)
    sample = batch["records"][0]
    assert "semesterGpas" in sample and "instituteCode" in sample
