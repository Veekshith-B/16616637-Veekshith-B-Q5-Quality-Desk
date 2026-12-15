"""Seed demo lots (part specs are seeded automatically on database init)."""

from __future__ import annotations

from .db import default_db_path
from .domain import DeskError
from .service import DeskService


def seed_demo(db_path: str | None = None) -> list[str]:
    service = DeskService(db_path or default_db_path())
    actor = {"user": "seed", "role": "system"}
    created: list[str] = []
    for lot_id, part_no, machine, qty in (
        ("LOT-901", "PN-20417", "M05", 100),
        ("LOT-902", "PN-20533", "M09", 50),
    ):
        try:
            service.create_lot(lot_id, part_no, machine, qty, actor)
            created.append(lot_id)
        except DeskError as exc:
            if exc.detail.get("code") != "LOT_EXISTS":
                raise
    return created


if __name__ == "__main__":
    lots = seed_demo()
    print("Seeded lots:", ", ".join(lots) if lots else "(already present)")
