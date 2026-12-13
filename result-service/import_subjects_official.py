#!/usr/bin/env python3
"""Populate the SUBJECT CATALOGUE (bteb_subjects) from the OFFICIAL BTEB result books.

Per the owner's current instruction: NO result records are imported here — only
subject code / name / details. Results will be added later via
import_missing_official.py.

Why the official books and not btebresultszone.com: the zone site displays the
SAME official data (verified stats match) but every subject/curriculum page
there is bot-protected (403) with no public API. The official result books on
bteb.gov.bd (Google Drive) are public and our parser already extracts subject
codes/names from them — so the catalogue is harvested from the books.

How it works:
  1. walk the official results page + all Drive folders (depth 6)
  2. group the PDFs by (curriculumSlug, semester) from the gazette title
  3. per group, download + parse up to --books-per-group representative books
  4. harvest every subject {code, name, type} found in the parsed records
  5. upsert into the `bteb_subjects` collection DIRECTLY via pymongo
     (no backend needed), keyed exactly like the model's unique index:
     {regulation, technologySlug, semester, code}

Safety:
  * default is DRY-RUN — prints the plan + sample subjects, writes nothing
  * --go performs the upserts (idempotent; a real subject name is never
    overwritten by an unknown-name placeholder, only the reverse)
  * books whose title has no curriculum keyword are listed and skipped
    (honest: never guessed)
  * regulation: read from the title ("2010/2016/2022 probidhan|regulation");
    books without a regulation hint default to 2022 and are counted separately

Usage (from result-service/):
    python import_subjects_official.py                 # dry-run
    python import_subjects_official.py --limit 3       # smoke test (3 groups)
    python import_subjects_official.py --go            # write the catalogue
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pymongo import MongoClient  # noqa: E402

from result_service.bteb_monitor import BtebFetcher  # noqa: E402
from result_service.bteb_results_page import (  # noqa: E402
    download_result_pdf, discover_result_pdfs, parse_gazette_title)
from result_service.parser import parse_pdf  # noqa: E402

COLLECTION = "bteb_subjects"  # exact model collection name (mongoose 3rd arg)

TECH_NAMES = {
    "diploma-in-engineering": "Diploma in Engineering",
    "diploma-in-textile": "Diploma in Textile Engineering",
    "diploma-in-agriculture": "Diploma in Agriculture",
    "diploma-in-fisheries": "Diploma in Fisheries",
    "diploma-in-livestock": "Diploma in Livestock",
    "diploma-in-forestry": "Diploma in Forestry",
    "diploma-in-medical-technology": "Diploma in Medical Technology",
}

_REGULATION_RE = re.compile(r"(20[0-2]\d)[\s_-]*(?:years?[\s_-]*)?(?:probidhan|regulation)", re.I)
_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{2,9}$")
_TYPE_MAP = {"T": "theory", "P": "practical",
             "THEORY": "theory", "PRACTICAL": "practical"}


def read_env_value(path: Path, key: str) -> str | None:
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def find_db(mongo_uri: str):
    """Database from the URI path first, else scan (wipe_results may have
    dropped btebresultfiles, so that collection is NOT a reliable marker)."""
    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=15000)
    path = urlsplit(mongo_uri).path.strip("/")
    if path:
        name = path.split("?")[0]
        print(f"database: {name}")
        return client, client[name]
    for name in client.list_database_names():
        probe = client[name]
        if "btebnotices" in probe.list_collection_names():
            print(f"database: {name}")
            return client, probe
    print("ERROR: could not locate the diplomabondhu database")
    sys.exit(1)


def infer_regulation(title: str) -> tuple[int, bool]:
    m = _REGULATION_RE.search(title or "")
    if m:
        return int(m.group(1)), False
    return 2022, True  # fallback, counted honestly


def harvest_records(parse_result, title_semester: int | None, regulation: int,
                    slug: str, catalogue: dict, stats: dict) -> None:
    """Merge every subject of every parsed record into the catalogue dict."""
    for rec in parse_result.records:
        for s in rec.subjects or []:
            code = str(s.get("code") or "").strip().upper()
            if not _CODE_RE.match(code) or not any(ch.isdigit() for ch in code):
                stats["bad_code"] += 1
                continue
            semester = title_semester or rec.exam_semester
            if not semester:
                stats["semester_unknown"] += 1
                continue
            name = re.sub(r"\s+", " ", str(s.get("name") or "")).strip() or None
            stype = _TYPE_MAP.get(str(s.get("type") or "").strip().upper())
            key = (regulation, slug, int(semester), code)
            entry = catalogue.get(key)
            if entry is None:
                catalogue[key] = {"name": name, "type": stype}
                stats["new"] += 1
            else:
                if name and not entry["name"]:
                    entry["name"] = name
                    stats["name_added"] += 1
                if stype and not entry["type"]:
                    entry["type"] = stype


def main() -> int:
    ap = argparse.ArgumentParser(description="Populate bteb_subjects from official result books (NO results)")
    ap.add_argument("--go", action="store_true", help="actually upsert (default: dry-run)")
    ap.add_argument("--limit", type=int, default=None, help="process only the first N groups (smoke test)")
    ap.add_argument("--books-per-group", type=int, default=2,
                    help="max books parsed per (curriculum, semester) group (default: 2)")
    ap.add_argument("--ocr", action="store_true",
                    help="OCR scanned pages too (much slower; text-layer books work without it)")
    args = ap.parse_args()

    here = Path(__file__).resolve().parent
    mongo_uri = read_env_value(here.parent / "backend" / ".env", "MONGODB_URI")
    if not mongo_uri:
        print("ERROR: MONGODB_URI not found in ../backend/.env")
        return 1
    client, db = find_db(mongo_uri)

    print("walking the official BTEB results page + all linked Drive folders (depth 6)...")
    fetcher = BtebFetcher()
    items = discover_result_pdfs(fetcher, max_depth=6, progress=lambda msg: print(f"  [walk] {msg}"))
    print(f"discovered: {len(items)} candidate PDFs")

    groups: dict[tuple[str | None, int | None], list] = {}
    no_curriculum = []
    for item in items:
        meta = parse_gazette_title(item.title)
        if not meta["curriculumSlug"]:
            no_curriculum.append(item.title)
            continue
        groups.setdefault((meta["curriculumSlug"], meta["semester"]), []).append(item)
    keys = sorted(groups, key=lambda k: (k[0] or "", k[1] or 0))
    if args.limit:
        keys = keys[:args.limit]
    print(f"groups: {len(keys)} (curriculum x semester) | skipped no-curriculum books: {len(no_curriculum)}")

    catalogue: dict[tuple[int, str, int, str], dict] = {}
    stats = {"new": 0, "name_added": 0, "bad_code": 0, "semester_unknown": 0}
    reg_fallback_books = 0
    failed: list[str] = []
    books_parsed = 0

    for gi, (slug, sem) in enumerate(keys, 1):
        label = f"{slug} sem={sem or '?'}"
        used = 0
        for item in groups[(slug, sem)]:
            if used >= args.books_per_group:
                break
            regulation, is_fallback = infer_regulation(item.title)
            try:
                data = download_result_pdf(fetcher, item)
            except Exception as exc:
                failed.append(f"{item.url} → {exc}")
                continue
            if data[:5] != b"%PDF-":
                failed.append(f"{item.url} → not a PDF")
                continue
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp.write(data)
                tmp_path = tmp.name
            try:
                parsed = parse_pdf(tmp_path, ocr=args.ocr)
            except Exception as exc:
                failed.append(f"{item.title} → {str(exc)[:120]}")
                continue
            finally:
                Path(tmp_path).unlink(missing_ok=True)
            if not parsed.records:
                continue  # notice letter / not a result book — try the next candidate
            reg_fallback_books += int(is_fallback)
            books_parsed += 1
            used += 1
            harvest_records(parsed, sem, regulation, slug, catalogue, stats)
        print(f"[{gi}/{len(keys)}] {label}: books used {used} | catalogue so far {len(catalogue):,}")

    fetcher.close()
    print("\n==== SUBJECT CATALOGUE SUMMARY ====")
    print(f"books parsed: {books_parsed} | unique subjects: {len(catalogue):,}")
    print(f"name unknown (code used as placeholder): {sum(1 for e in catalogue.values() if not e['name']):,}")
    print(f"codes rejected: {stats['bad_code']:,} | subjects without semester: {stats['semester_unknown']:,}")
    print(f"books with regulation fallback 2022: {reg_fallback_books}")
    by_slug: dict[str, int] = {}
    for (reg, s, _sem, _c) in catalogue:
        by_slug[s] = by_slug.get(s, 0) + 1
    for s, n in sorted(by_slug.items()):
        print(f"  {s}: {n:,} subjects")
    if no_curriculum:
        print("\nSKIPPED (no curriculum keyword in title) — first 10:")
        for t in no_curriculum[:10]:
            print(f"  {t}")
    if failed:
        print(f"\nFAILED downloads/parses: {len(failed)}")
        for f in failed[:10]:
            print(f"  {f}")

    if not args.go:
        print("\nDRY-RUN — nothing was written. Run again with --go to upsert the catalogue.")
        print("Sample subjects:")
        for key in sorted(catalogue)[:12]:
            print(f"  {key} → {catalogue[key]}")
        return 0

    coll = db[COLLECTION]
    now = datetime.now(timezone.utc)
    upserted = 0
    for (reg, slug, sem, code), entry in sorted(catalogue.items()):
        base = {
            "technology": TECH_NAMES.get(slug, slug),
            "technologySlug": slug,
            "regulation": reg,
            "semester": sem,
            "groupCode": None,
            "groupLabel": None,
            "credits": None,
            "theoryMaxMarks": None,
            "practicalMaxMarks": None,
            "ppwTheory": None,
            "ppwPractical": None,
        }
        set_doc = {**base, "updatedAt": now}
        if entry["name"]:
            set_doc["name"] = entry["name"]  # a real name may overwrite a placeholder
        if entry["type"]:
            set_doc["type"] = entry["type"]
        on_insert = {"name": entry["name"] or code, "type": entry["type"],
                     "code": code, "createdAt": now}
        # A key must never appear in BOTH $set and $setOnInsert — MongoDB
        # rejects that with "would create a conflict" (code 40).
        for k in list(on_insert):
            if k in set_doc:
                del on_insert[k]
        coll.update_one(
            {"regulation": reg, "technologySlug": slug, "semester": sem, "code": code},
            {"$set": set_doc, "$setOnInsert": on_insert},
            upsert=True)
        upserted += 1
    print(f"\nDONE: upserted {upserted:,} subjects into {COLLECTION} "
          f"(collection now: {coll.count_documents({}):,} docs)")
    print("Next: results stay EMPTY per your instruction — import later with import_missing_official.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
