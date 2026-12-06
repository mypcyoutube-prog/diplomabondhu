"""Export the whole database to JSON files — a full backup on your own PC.

    python export_database.py

Writes one .ndjson file per collection into  D:\\diplomabondhu\\backup-<timestamp>\\
Reads only — nothing in the database is touched. Safe to run any time.
"""
from __future__ import annotations

import datetime
import json
import os
import sys

from bson import ObjectId
from pymongo import MongoClient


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


def json_default(obj):
    if isinstance(obj, ObjectId):
        return str(obj)
    if isinstance(obj, (datetime.datetime, datetime.date)):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return obj.hex()
    return str(obj)


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:,.1f} GB"


def main() -> int:
    root = os.path.dirname(os.path.abspath(__file__))
    env = {**load_env(os.path.join(root, "result_service", ".env")),
           **load_env(os.path.join(root, "..", "backend", ".env")),
           **os.environ}
    uri = (env.get("MONGODB_URI") or env.get("MONGO_URI")
           or env.get("RESULT_SERVICE_MONGO_URI") or "")
    if not uri:
        raise SystemExit("No Mongo URI found — set MONGODB_URI or put it in backend/.env")

    out_dir = os.path.normpath(os.path.join(
        root, "..", f"backup-{datetime.datetime.now():%Y%m%d-%H%M%S}"))
    os.makedirs(out_dir, exist_ok=True)

    client = MongoClient(uri, serverSelectionTimeoutMS=30000)
    db_names = [n for n in client.list_database_names() if n not in ("admin", "local", "config")]
    grand_total = 0
    for db_name in db_names:
        db = client[db_name]
        for coll_name in sorted(db.list_collection_names()):
            if coll_name.startswith("system."):
                continue
            coll = db[coll_name]
            out_path = os.path.join(out_dir, f"{db_name}__{coll_name}.ndjson")
            count = 0
            with open(out_path, "w", encoding="utf-8") as fh:
                for doc in coll.find({}, batch_size=1000):
                    fh.write(json.dumps(doc, default=json_default, ensure_ascii=False) + "\n")
                    count += 1
            grand_total += count
            size = os.path.getsize(out_path)
            print(f"  {db_name}__{coll_name}: {count:,} docs ({human(size)})")

    print(f"\nBackup complete: {grand_total:,} documents")
    print(f"Location: {out_dir}")
    print("Keep this folder safe — it is your full database backup.")
    client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
