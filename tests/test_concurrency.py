from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from app.domain import DeskError
from app.service import DeskService


def make_service(tmp_path) -> DeskService:
    return DeskService(tmp_path / "desk.db", api_key="test-key")


def actor(role="inspector", user="Deepa"):
    return {"user": user, "role": role}


def test_concurrent_splits_conserve_parts(tmp_path):
    service = make_service(tmp_path)
    service.create_lot("LOT-901", "PN-20417", "M05", 100, actor())

    def attempt():
        try:
            service.split_lot("LOT-901", user=actor(), good_qty=60)
            return "ok"
        except DeskError as exc:
            return exc.detail["code"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))

    assert sorted(results) == ["INSUFFICIENT_QUANTITY", "ok"]
    detail = service.get_lot("LOT-901")
    assert detail["in_process_qty"] == 40
    assert len(detail["children"]) == 1
    assert detail["children"][0]["original_qty"] == 60
    assert detail["original_qty"] == (
        detail["in_process_qty"] + detail["good_qty"] + detail["rework_qty"]
        + detail["scrap_qty"] + sum(c["original_qty"] for c in detail["children"])
    )


def test_concurrent_optimistic_version_rejects_stale(tmp_path):
    service = make_service(tmp_path)
    service.create_lot("LOT-901", "PN-20417", "M05", 100, actor())

    def attempt():
        try:
            service.split_lot(
                "LOT-901", user=actor(), good_qty=10, expected_version=1
            )
            return "ok"
        except DeskError as exc:
            return exc.detail["code"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))

    assert sorted(results) == ["STALE_VERSION", "ok"]
    detail = service.get_lot("LOT-901")
    assert detail["in_process_qty"] == 90
    assert detail["version"] == 2


def test_concurrent_readings_trigger_single_quarantine(tmp_path):
    service = make_service(tmp_path)
    service.create_lot("LOT-901", "PN-20417", "M05", 100, actor())
    # One scrap already recorded; the next scrap must trigger quarantine.
    service.record_reading("LOT-901", "25.028", user=actor())

    def attempt():
        try:
            out = service.record_reading("LOT-901", "25.028", user=actor())
            return "quarantine" if out["quarantine_triggered"] else "accepted"
        except DeskError as exc:
            return exc.detail["code"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))

    # First commits and quarantines; second must either see quarantine or be rejected,
    # never leave the lot dispatchable or break conservation.
    assert "quarantine" in results
    detail = service.get_lot("LOT-901")
    assert detail["status"] == "QUARANTINED"
    assert service.dispatch_check("LOT-901")["allowed"] is False
