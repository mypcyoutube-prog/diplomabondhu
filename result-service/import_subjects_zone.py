#!/usr/bin/env python3
"""Populate the SUBJECT CATALOGUE (bteb_subjects) from btebresultszone.com booklists.

The zone site's "বইয়ের তালিকা" pages carry the FULL subject details per
technology and regulation: code, name, credits, theory/practical periods per
week and marks — exactly what the official result books DON'T have (they give
codes only). These pages are public HTML (the result/subject listing pages are
bot-protected, the booklists are not), so this importer reads them politely,
one page per technology+regulation.

What it writes (direct pymongo, no backend needed):
  technology / technologySlug (e.g. civil-technology) / regulation (2016|2022
  from the page slug) / semester / code (5-digit) / name (Bangla) / credits /
  ppwTheory / ppwPractical / theoryMaxMarks+practicalMaxMarks (only when the
  row shows a single component — never guessed) / type.

Safety:
  * default is DRY-RUN — prints what it found, writes nothing
  * --go upserts, keyed exactly like the model's unique index
    {regulation, technologySlug, semester, code}
  * --limit N fetches only the first N booklist pages (smoke test)
  * 0.3s pause between requests (polite crawling)

Usage (from result-service/):
    python import_subjects_zone.py            # dry-run (fetches ~100 pages)
    python import_subjects_zone.py --limit 2  # smoke test
    python import_subjects_zone.py --go       # write the catalogue
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import unquote, urljoin
from urllib.request import Request, urlopen

BASE = "https://btebresultszone.com"
INDEX_URL = BASE + "/bn/booklists"
COLLECTION = "bteb_subjects"

BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_BN_NUM = r"([০-৯]+)"

_TECH_RE = re.compile(r"href=\"(/(?:bn/)?booklists/([a-z0-9%&-]+)-(\d{4}))\"")
_SEM_SPLIT_RE = re.compile(r"<h2[^>]*>(.*?)</h2>", re.S)
_BUTTON_RE = re.compile(r"<button\b.*?</button>", re.S)
_CODE_RE = re.compile(r"font-mono[^>]*>\s*[০-৯]+\s*<")
_CODE_VAL_RE = re.compile(r"font-mono[^>]*>\s*([০-৯]+)\s*<")
_NAME_RE = re.compile(r"font-medium[^>]*>([^<]+)<")
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def read_env_value(path, key):
    try:
        for line in open(path, encoding="utf-8", errors="ignore"):
            line = line.strip()
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def find_db(mongo_uri):
    from urllib.parse import urlsplit
    from pymongo import MongoClient
    client = MongoClient(mongo_uri, serverSelectionTimeoutMS=15000)
    path = urlsplit(mongo_uri).path.strip("/")
    if path:
        name = path.split("?")[0]
        print(f"database: {name}")
        return client, client[name]
    for name in client.list_database_names():
        if "btebnotices" in client[name].list_collection_names():
            print(f"database: {name}")
            return client, client[name]
    print("ERROR: could not locate the diplomabondhu database")
    sys.exit(1)


def fetch(url: str) -> str:
    req = Request(url, headers={
        "User-Agent": "DiplomaBondhu-SubjectCatalogue/1.0 (+public booklist sync)",
        "Accept-Language": "bn,en;q=0.8",
    })
    with urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def bn2int(s: str | None) -> int | None:
    s = (s or "").strip().translate(BN_DIGITS).replace(",", "")
    if not s or s in ("—", "-"):
        return None
    try:
        return int(s)
    except ValueError:
        return None


def tech_name(html_text: str, slug: str) -> str:
    m = _H1_RE.search(html_text)
    if m:
        text = _TAG_RE.sub("", m.group(1))
        name = re.split(r"-এর\s*বইয়ের", text)[0].strip()
        if name:
            return name
    return slug.replace("-", " ").title()


def parse_booklist(html_text: str, slug: str) -> dict:
    """{technology, subjects: [{semester, code, name, credits, ppwTheory,
    ppwPractical, marks}]}"""
    out = {"technology": tech_name(html_text, slug), "subjects": []}
    parts = _SEM_SPLIT_RE.split(html_text)
    for i in range(1, len(parts), 2):
        header = _TAG_RE.sub("", parts[i]).strip()
        if "সেমিস্টার" not in header:
            continue
        num = re.search(r"[০-৯]+", header)
        semester = bn2int(num.group(0)) if num else None
        if not semester:
            continue
        for button in _BUTTON_RE.findall(parts[i + 1]):
            code_m = _CODE_VAL_RE.search(button)
            name_m = _NAME_RE.search(button)
            if not code_m or not name_m:
                continue
            code = bn2int(code_m.group(1))
            if not code:
                continue

            def val(label: str) -> int | None:
                m = re.search(label + r"(?:<!-- -->)?\s*</span>(?:\s*<span[^>]*>)?\s*([০-৯—-]+)", button)
                return bn2int(m.group(1)) if m else None

            out["subjects"].append({
                "semester": int(semester),
                "code": str(code),
                "name": name_m.group(1).strip(),
                "credits": val("ক্রেডিট"),
                "ppwTheory": val("থিওরি/সপ্তাহ"),
                "ppwPractical": val("ব্যবহারিক/সপ্তাহ"),
                "marks": val("নম্বর"),
            })

        # 2016-regulation pages use a plain <table> per semester:
        # code + name only (no credits/marks on the site) — parse those too.
        if not any(s["semester"] == semester for s in out["subjects"]):
            for tr in re.findall(r"<tr[^>]*>.*?</tr>", parts[i + 1], re.S):
                cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
                if len(cells) < 2:
                    continue
                code_m = re.search(r"([০-৯]{4,6})", cells[0])
                name_m = re.search(r">([^<>]+)</", cells[1])
                if not code_m or not name_m:
                    continue
                code = bn2int(code_m.group(1))
                if not code:
                    continue
                out["subjects"].append({
                    "semester": int(semester),
                    "code": str(code),
                    "name": name_m.group(1).strip(),
                    "credits": None,
                    "ppwTheory": None,
                    "ppwPractical": None,
                    "marks": None,
                })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Import bteb_subjects from btebresultszone.com booklists (rich details)")
    ap.add_argument("--go", action="store_true", help="actually upsert (default: dry-run)")
    ap.add_argument("--limit", type=int, default=None, help="fetch only the first N booklist pages")
    ap.add_argument("--delay", type=float, default=0.3, help="pause between requests, seconds")
    args = ap.parse_args()

    here = __import__("pathlib").Path(__file__).resolve().parent
    mongo_uri = read_env_value(here.parent / "backend" / ".env", "MONGODB_URI")
    if not mongo_uri:
        print("ERROR: MONGODB_URI not found in ../backend/.env")
        return 1

    print(f"reading the booklist index: {INDEX_URL}")
    index_html = fetch(INDEX_URL)
    seen, pages = set(), []
    for href, slug_raw, year in _TECH_RE.findall(index_html):
        slug = unquote(slug_raw)
        if slug in seen:
            continue
        seen.add(slug)
        pages.append((slug, int(year), urljoin(BASE, href)))
    if args.limit:
        pages = pages[:args.limit]
    print(f"booklists found: {len(pages)}")

    catalogue = []  # rows ready for upsert
    failed = []
    for i, (slug, regulation, url) in enumerate(pages, 1):
        try:
            parsed = parse_booklist(fetch(url), slug)
        except Exception as exc:
            failed.append(f"{slug}-{regulation} → {str(exc)[:100]}")
            continue
        if not parsed["subjects"]:
            failed.append(f"{slug}-{regulation} → 0 subjects parsed")
            continue
        total = sum(s["marks"] or 0 for s in parsed["subjects"])
        print(f"[{i}/{len(pages)}] {parsed['technology']} ({regulation}): "
              f"{len(parsed['subjects'])} subjects in "
              f"{len({s['semester'] for s in parsed['subjects']})} semesters")
        for s in parsed["subjects"]:
            row = {
                "technology": parsed["technology"],
                "technologySlug": slug,
                "regulation": regulation,
                "semester": s["semester"],
                "groupCode": None,
                "groupLabel": None,
                "code": s["code"],
                "name": s["name"],
                "credits": s["credits"],
                "ppwTheory": s["ppwTheory"],
                "ppwPractical": s["ppwPractical"],
                "theoryMaxMarks": (s["marks"] if s["marks"] is not None and s["ppwPractical"] is None else None),
                "practicalMaxMarks": (s["marks"] if s["marks"] is not None and s["ppwTheory"] is None else None),
                "type": ("theory" if s["ppwTheory"] is not None and s["ppwPractical"] is None
                         else "practical" if s["ppwPractical"] is not None and s["ppwTheory"] is None
                         else "theory_practical" if s["ppwTheory"] is not None and s["ppwPractical"] is not None
                         else None),
            }
            catalogue.append(row)
        time.sleep(args.delay)

    # dedupe within the run (same key twice → keep the first, report rest)
    unique: dict[tuple, dict] = {}
    dup = 0
    for row in catalogue:
        key = (row["regulation"], row["technologySlug"], row["semester"], row["code"])
        if key in unique:
            dup += 1
            continue
        unique[key] = row

    print("\n==== ZONE CATALOGUE SUMMARY ====")
    print(f"rows: {len(catalogue):,} | unique: {len(unique):,} | duplicates inside site: {dup}")
    print(f"with real names: {sum(1 for r in unique.values() if r['name']):,}")
    by_reg: dict[int, int] = {}
    for r in unique.values():
        by_reg[r["regulation"]] = by_reg.get(r["regulation"], 0) + 1
    for reg, n in sorted(by_reg.items()):
        print(f"  regulation {reg}: {n:,} subjects")
    if failed:
        print(f"FAILED pages: {len(failed)}")
        for f in failed[:10]:
            print(f"  {f}")

    if not args.go:
        print("\nDRY-RUN — nothing was written. Run again with --go.")
        for key in sorted(unique)[:8]:
            print(f"  {key} → {unique[key]['name']} (credits={unique[key]['credits']})")
        return 0

    client, db = find_db(mongo_uri)
    coll = db[COLLECTION]
    now = datetime.now(timezone.utc)
    upserted = 0
    for key, row in sorted(unique.items()):
        coll.update_one(
            {"regulation": row["regulation"], "technologySlug": row["technologySlug"],
             "semester": row["semester"], "code": row["code"]},
            {"$set": {**row, "updatedAt": now},
             "$setOnInsert": {"createdAt": now}},
            upsert=True)
        upserted += 1
    print(f"\nDONE: upserted {upserted:,} subjects into {COLLECTION} "
          f"(collection now: {coll.count_documents({}):,} docs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
