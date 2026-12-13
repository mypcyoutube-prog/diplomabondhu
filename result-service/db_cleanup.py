"""Database cleanup audit — find and delete UNNECESSARY data/collections on Atlas.

Read-only by default (safe):
    python db_cleanup.py            # audit only — prints every collection + verdict

Deletion (only what is explicitly asked):
    python db_cleanup.py --go       # drop EMPTY result collections left over after the wipe
    python db_cleanup.py --drop NAME[,NAME...]   # drop exactly these collections
                                                 # (never the protected KEEP list)
    python db_cleanup.py --prune-english-subjects --go   # delete the old English
                                                 # admin-imported subject docs (slug
                                                 # ends with a year, e.g. civil-technology-2022)

Protected (never dropped by --go): bteb_subjects, btebnotices, btebsources, users,
refreshtokens, auditlogs, exams, records, appsettings.
Reads the Mongo URI from ../backend/.env (same as the other importers).
"""
from __future__ import annotations

import os
import re
import sys

# Collections the live backend needs — NEVER touched by --go.
KEEP = {
    "bteb_subjects": "সাবজেক্ট ক্যাটালগ (zone Bangla + official + old English) — দরকারি",
    "btebnotices": "বোর্ড নোটিশ — দরকারি",
    "btebsources": "BTEB সোর্স কনফিগ (admin প্যানেল) — দরকারি",
    "users": "ইউজার অ্যাকাউন্ট — দরকারি",
    "refreshtokens": "লগইন টোকেন — দরকারি",
    "auditlogs": "অডিট লগ (TTL 180 দিনে auto-delete) — রাখা ভালো",
    "exams": "রেজাল্ট সার্চ ইঞ্জিনের exam index — দরকারি",
    "records": "রেজাল্ট সার্চ ইঞ্জিনের record collection — দরকারি",
    "appsettings": "অ্যাপ সেটিংস — দরকারি",
}

# Empty leftovers that are safe to drop (backend may recreate them empty on start).
DROP_IF_EMPTY = {"btebresultrecords", "btebresultfiles", "btebsubjects"}

YEAR_SLUG_RE = re.compile(r"-20\d\d$")


def load_env(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    if not os.path.exists(path):
        return values
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def find_uri() -> str:
    root = os.path.dirname(os.path.abspath(__file__))
    env = {**load_env(os.path.join(root, "result_service", ".env")),
           **load_env(os.path.join(root, "..", "backend", ".env")),
           **os.environ}
    uri = (env.get("MONGODB_URI") or env.get("MONGO_URI")
           or env.get("RESULT_SERVICE_MONGO_URI") or "")
    if not uri:
        print("Mongo URI পাওয়া যায়নি — backend/.env এ MONGODB_URI আছে কিনা দেখো")
        sys.exit(1)
    return uri


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:,.1f} GB"


def dbstats(db) -> tuple[float, float]:
    s = db.command("dbstats")
    return float(s.get("dataSize", 0)), float(s.get("indexSize", 0))


def audit(db) -> None:
    data, idx = dbstats(db)
    print(f"database: {db.name}  |  data={human(data)}  index={human(idx)}\n")

    rows = []
    for name in sorted(db.list_collection_names()):
        if name.startswith("system."):
            continue
        try:
            s = db.command("collstats", name)
        except Exception as exc:
            print(f"  {name}: স্কিপ ({exc})")
            continue
        rows.append((s.get("size", 0), name, s))

    print(f"{'collection':30s} {'docs':>10s} {'data':>12s} {'disk':>12s} {'index':>10s}  verdict")
    print("-" * 110)
    for _, name, s in sorted(rows, reverse=True):
        count = s.get("count", 0)
        if name in KEEP:
            verdict = "✅ KEEP — " + KEEP[name]
        elif name in DROP_IF_EMPTY:
            verdict = ("🧹 ফাঁকা leftover — --go দিলে drop হবে" if count == 0
                       else "⚠️ ফাঁকা নয়! ডিলিট করতে চাইলে আগে আমাকে জানাও")
        else:
            verdict = "❓ অপরিচিত — output টা আমাকে পাঠাও, তারপর সিদ্ধান্ত"
        print(f"{name:30s} {count:>10,} {human(s.get('size', 0)):>12} "
              f"{human(s.get('storageSize', 0)):>12} {human(s.get('totalIndexSize', 0)):>10}  {verdict}")

    # ---- subject catalogue deep-dive -------------------------------------
    subs = db["bteb_subjects"]
    total = subs.count_documents({})
    if total:
        print("\n---- bteb_subjects ভাঙানো (unnecessary আছে কিনা) ----")
        eng = subs.count_documents({"technologySlug": YEAR_SLUG_RE})
        zone = total - eng
        placeholders = subs.count_documents({"$expr": {"$eq": ["$name", "$code"]}})
        print(f"  মোট: {total:,}")
        print(f"  পুরনো English admin-import (slug-এ সাল আছে, যেমন civil-technology-2022): {eng:,}")
        print(f"  zone Bangla (slug-এ সাল নেই, যেমন civil-technology): {zone:,}")
        print(f"  নাম নেই (নাম=কোড placeholder): {placeholders:,}")
        regs = list(subs.aggregate([
            {"$group": {"_id": "$regulation", "count": {"$sum": 1}}},
            {"$sort": {"_id": 1}},
        ]))
        for r in regs:
            print(f"    regulation {r['_id']}: {r['count']:,} subjects")
        if eng:
            print("  👉 দুই সেটই কোড দিয়ে match হয় (resolveSubjectNames), তাই English "
                  "সেট রাখলেও অ্যাপ ঠিকভাবে কাজ করবে। ডিলিট করতে চাইলে: "
                  "--prune-english-subjects --go")

    # ---- auditlogs age ---------------------------------------------------
    logs = db["auditlogs"]
    if "auditlogs" in db.list_collection_names():
        oldest = logs.find_one(sort=[("createdAt", 1)])
        print(f"\nauditlogs: {logs.count_documents({}):,} docs"
              + (f" | পুরনোটা: {oldest.get('createdAt')}" if oldest else ""))

    print("\nDRY-RUN — কিছুই ডিলিট হয়নি। ডিলিট করতে হলে উপরের নির্দেশ অনুযায়ী "
          "--go / --drop ব্যবহার করো।")


def main() -> int:
    args = sys.argv[1:]
    go = "--go" in args
    prune_english = "--prune-english-subjects" in args

    drop: list[str] = []
    for i, a in enumerate(args):
        if a == "--drop" and i + 1 < len(args):
            drop = [x.strip() for x in args[i + 1].split(",") if x.strip()]

    from pymongo import MongoClient
    client = MongoClient(find_uri(), serverSelectionTimeoutMS=15000)
    db = client["diplomabondhu"]

    if not go and not drop and not prune_english:
        audit(db)
        client.close()
        return 0

    if not go:
        print("--drop / --prune-english-subjects একা দিলে হবে না — নিরাপত্তার জন্য "
              "সাথে --go দিতে হবে।")
        client.close()
        return 1

    before = dbstats(db)

    # 1) empty leftover result collections
    for name in sorted(DROP_IF_EMPTY):
        if name not in db.list_collection_names():
            print(f"skip: {name} — ডাটাবেজে নেই")
            continue
        count = db[name].count_documents({})
        if count == 0:
            db.drop_collection(name)
            print(f"dropped (ফাঁকা ছিল): {name}")
        else:
            print(f"skip: {name} — {count:,} docs আছে, ফাঁকা নয় (--drop দিয়ে আলাদাভাবে দাও)")

    # 2) explicitly named collections (protected ones refused)
    for name in drop:
        if name in KEEP:
            print(f"REFUSED: {name} — প্রোটেক্টেড লিস্টে, ডিলিট করা যাবে না")
            continue
        if name not in db.list_collection_names():
            print(f"skip: {name} — ডাটাবেজে নেই")
            continue
        count = db[name].count_documents({})
        db.drop_collection(name)
        print(f"dropped: {name} ({count:,} docs)")

    # 3) optional: old English admin-imported subject docs
    if prune_english:
        subs = db["bteb_subjects"]
        filt = {"technologySlug": YEAR_SLUG_RE}
        count = subs.count_documents(filt)
        subs.delete_many(filt)
        print(f"pruned english-subject docs: {count:,} (bteb_subjects এখন "
              f"{subs.count_documents({}):,})")

    data_a, idx_a = dbstats(db)
    freed_data, freed_idx = before[0] - data_a, before[1] - idx_a
    print(f"\nbefore: data={human(before[0])} index={human(before[1])}")
    print(f"after:  data={human(data_a)} index={human(idx_a)}  "
          f"(freed ~{human(freed_data)} data + {human(freed_idx)} index)")
    client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
