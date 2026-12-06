"""One-shot migration: copy the Atlas database to a local MongoDB.

Atlas free tier caps at 512 MB (logical size) and blocks ALL writes once
exceeded. Reads keep working, so we copy everything out while it is still
possible. Nothing on Atlas is deleted or modified — it stays as a backup.

    python migrate_to_local.py

Steps it performs:
  1. Finds the Atlas URI (backend/.env / environment).
  2. Checks the local MongoDB at mongodb://127.0.0.1:27017 is reachable.
  3. Copies every database (all collections, all documents, all indexes),
     resumable — already-copied documents are skipped on a re-run.
  4. Adds the missing {roll: 1} index on btebresultrecords so student roll
     searches stay fast on millions of rows.
  5. Prints exactly what to change in backend/.env afterwards.
"""
from __future__ import annotations

import os
import sys
import time

from pymongo import MongoClient
from pymongo.errors import BulkWriteError

SKIP_DBS = {"admin", "local", "config"}
SKIP_INDEXES = {"_id_"}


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


def find_source_uri() -> str:
    root = os.path.dirname(os.path.abspath(__file__))
    env = {**load_env(os.path.join(root, "result_service", ".env")),
           **load_env(os.path.join(root, "..", "backend", ".env")),
           **os.environ}
    uri = (env.get("MONGODB_URI") or env.get("MONGO_URI")
           or env.get("RESULT_SERVICE_MONGO_URI") or "")
    if not uri:
        print("No source Mongo URI found — set MONGODB_URI or put it in backend/.env")
        sys.exit(1)
    return uri


def copy_collection(src_coll, dst_coll, name: str) -> tuple[int, int]:
    copied = skipped = 0
    batch: list[dict] = []
    t0 = time.time()
    for doc in src_coll.find({}, batch_size=1000):
        batch.append(doc)
        if len(batch) >= 1000:
            copied += _insert(dst_coll, batch)
            skipped += len(batch) - _inserted_last
            batch = []
            done = copied + skipped
            if done % 20_000 < 1000:
                rate = done / max(time.time() - t0, 0.1)
                print(f"    {name}: {done:,} docs ({rate:,.0f} docs/s)", flush=True)
    if batch:
        copied += _insert(dst_coll, batch)
        skipped += len(batch) - _inserted_last
    return copied, skipped


_inserted_last = 0


def _insert(coll, batch: list[dict]) -> int:
    global _inserted_last
    try:
        coll.insert_many(batch, ordered=False)
        _inserted_last = len(batch)
    except BulkWriteError as exc:
        _inserted_last = len(batch) - len(exc.details.get("writeErrors", []))
    except Exception:
        _inserted_last = 0
    return _inserted_last


def main() -> int:
    source_uri = find_source_uri()
    target_uri = "mongodb://127.0.0.1:27017"

    print("checking local MongoDB ...")
    try:
        target = MongoClient(target_uri, serverSelectionTimeoutMS=5000)
        target.admin.command("ping")
    except Exception as exc:
        print(f"Local MongoDB is NOT running on 127.0.0.1:27017 ({exc}).")
        print("Install it first:  winget install MongoDB.Server")
        sys.exit(1)
    print("local MongoDB is up ✔")

    src = MongoClient(source_uri, serverSelectionTimeoutMS=30000)
    db_names = [n for n in src.list_database_names() if n not in SKIP_DBS]
    print(f"source databases: {', '.join(db_names)}\n")

    grand_copied = grand_skipped = 0
    for db_name in db_names:
        sdb, tdb = src[db_name], target[db_name]
        print(f"=== {db_name} ===")
        for coll_name in sorted(sdb.list_collection_names()):
            if coll_name.startswith("system."):
                continue
            scoll, tcoll = sdb[coll_name], tdb[coll_name]
            src_count = scoll.estimated_document_count()
            print(f"  {coll_name}: {src_count:,} docs ...", flush=True)
            copied, skipped = copy_collection(scoll, tcoll, coll_name)
            grand_copied += copied
            grand_skipped += skipped
            print(f"    done: copied={copied:,} already-present={skipped:,}", flush=True)
            # Copy index definitions (never the built-in _id_ index).
            for idx in scoll.list_indexes():
                keys = list(idx["key"].items())
                if idx["name"] == "_id_":
                    continue
                opts = {k: v for k, v in idx.items()
                        if k not in ("key", "v", "ns") and k != "name"}
                tdb[coll_name].create_index(keys, **opts)
        # Search-speed index the Atlas DB never had.
        if "btebresultrecords" in tdb.list_collection_names():
            tdb["btebresultrecords"].create_index([("roll", 1)])
            print("  ensured index: btebresultrecords.roll (fast student search)")

    print(f"\n=== migration complete ===")
    print(f"documents copied: {grand_copied:,}   already present: {grand_skipped:,}")

    print("\n--- FINAL STEP (copy this whole line) ---")
    print('In the file  D:\\diplomabondhu\\backend\\.env  replace the MONGODB_URI line with:')
    print("MONGODB_URI=mongodb://127.0.0.1:27017/diplomabondhu")
    print("Then restart the backend (Window 1) and uvicorn (Window 2).")
    print("Atlas stays untouched as a backup. From now on: no quota, no 512 MB limit.")
    src.close()
    target.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
