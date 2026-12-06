"""Tests for the automatic results-page job scheduling (cron path).

Uses a minimal in-memory stub of the pymongo collection API — no live DB.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from result_service.bteb_monitor import queue_results_page_job_if_due


class FakeCollection:
    def __init__(self) -> None:
        self.docs: list[dict] = []
        self._next = 1

    def count_documents(self, query: dict) -> int:
        statuses = query.get("status", {}).get("$in")
        return sum(1 for d in self.docs
                   if d.get("kind") == query.get("kind")
                   and (statuses is None or d.get("status") in statuses))

    def find_one(self, query: dict, sort=None):
        matches = [d for d in self.docs
                   if d.get("kind") == query.get("kind")
                   and (d.get("filters") or {}).get("resultsPage") == query.get("filters.resultsPage")]
        if not matches:
            return None
        key = sort[0][0] if sort else "createdAt"
        return sorted(matches, key=lambda d: d.get(key) or datetime.min, reverse=True)[0]

    def insert_one(self, doc: dict):
        doc = dict(doc)
        doc["_id"] = f"id{self._next}"
        self._next += 1
        self.docs.append(doc)
        return type("R", (), {"inserted_id": doc["_id"]})()


class FakeDb:
    def __init__(self) -> None:
        self.btebimportjobs = FakeCollection()

    def __getitem__(self, name: str):
        return getattr(self, name)


class FakeClient:
    def __init__(self) -> None:
        self.db = FakeDb()

    def __getitem__(self, name: str):
        return self.db


def _naive(dt: datetime) -> datetime:
    return dt.replace(tzinfo=None)


def test_queues_first_results_page_job_and_auto_runs() -> None:
    client = FakeClient()
    ran: list[str] = []
    job_id = queue_results_page_job_if_due(
        client, "db", now=datetime(2026, 12, 6, tzinfo=timezone.utc),
        job_runner=ran.append)
    assert job_id is not None
    assert ran == [job_id]
    doc = client.db.btebimportjobs.docs[0]
    assert doc["filters"] == {"resultsPage": True}
    assert doc["status"] == "queued"
    assert doc["triggeredBy"] == "cron"


def test_skips_when_another_results_job_is_active() -> None:
    client = FakeClient()
    client.db.btebimportjobs.docs.append({
        "kind": "results", "status": "running", "filters": {"resultsPage": True},
    })
    ran: list[str] = []
    job_id = queue_results_page_job_if_due(
        client, "db", now=datetime(2026, 12, 6, tzinfo=timezone.utc), job_runner=ran.append)
    assert job_id is None
    assert ran == []


def test_skips_when_last_scan_is_recent() -> None:
    client = FakeClient()
    recent = datetime(2026, 12, 6, tzinfo=timezone.utc) - timedelta(minutes=60)
    client.db.btebimportjobs.docs.append({
        "kind": "results", "status": "completed",
        "filters": {"resultsPage": True}, "createdAt": _naive(recent),
    })
    job_id = queue_results_page_job_if_due(
        client, "db", now=datetime(2026, 12, 6, tzinfo=timezone.utc),
        interval_minutes=360)
    assert job_id is None


def test_queues_again_when_last_scan_is_stale() -> None:
    client = FakeClient()
    stale = datetime(2026, 12, 6, tzinfo=timezone.utc) - timedelta(hours=7)
    client.db.btebimportjobs.docs.append({
        "kind": "results", "status": "completed",
        "filters": {"resultsPage": True}, "createdAt": _naive(stale),
    })
    job_id = queue_results_page_job_if_due(
        client, "db", now=datetime(2026, 12, 6, tzinfo=timezone.utc),
        interval_minutes=360)
    assert job_id is not None


def test_naive_and_aware_timestamps_both_handled() -> None:
    # Mongo returns naive UTC datetimes; the comparison must not crash.
    client = FakeClient()
    client.db.btebimportjobs.docs.append({
        "kind": "results", "status": "completed",
        "filters": {"resultsPage": True},
        "createdAt": datetime(2026, 12, 6, 0, 0),  # naive
    })
    job_id = queue_results_page_job_if_due(
        client, "db", now=datetime(2026, 12, 6, 1, 0, tzinfo=timezone.utc),
        interval_minutes=360)
    assert job_id is None  # 1h < 6h interval


def test_queue_ride_along_min_year_guard():
    """Automatic cron jobs must carry the minYear quota guard."""
    from result_service.bteb_monitor import queue_results_page_job_if_due

    client = FakeClient()
    job_id = queue_results_page_job_if_due(
        client, "diplomabondhu", job_runner=None, min_year=2023)
    assert job_id is not None
    doc = client.db.btebimportjobs.docs[0]
    assert doc["filters"]["resultsPage"] is True
    assert doc["filters"]["minYear"] == 2023
