"""SQLite schema, connection helpers, and seed data."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

PASS = "PASS"
REWORK = "REWORK"
SCRAP = "SCRAP"

OPEN_STATUSES = ("IN_PROCESS", "IN_REWORK")
ALL_STATUSES = (
    "IN_PROCESS",
    "IN_REWORK",
    "QUARANTINED",
    "RELEASED",
    "SCRAPPED",
    "CLOSED",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS part_specs (
    part_no TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    nominal TEXT NOT NULL,
    pass_low TEXT NOT NULL,
    pass_high TEXT NOT NULL,
    rework_low TEXT,
    rework_high TEXT,
    rework_method TEXT,
    is_flatness INTEGER NOT NULL DEFAULT 0 CHECK (is_flatness IN (0, 1))
);

CREATE TABLE IF NOT EXISTS lots (
    lot_id TEXT PRIMARY KEY,
    root_id TEXT NOT NULL,
    parent_id TEXT REFERENCES lots(lot_id),
    part_no TEXT NOT NULL REFERENCES part_specs(part_no),
    machine TEXT NOT NULL,
    original_qty INTEGER NOT NULL CHECK (original_qty > 0),
    in_process_qty INTEGER NOT NULL DEFAULT 0 CHECK (in_process_qty >= 0),
    good_qty INTEGER NOT NULL DEFAULT 0 CHECK (good_qty >= 0),
    rework_qty INTEGER NOT NULL DEFAULT 0 CHECK (rework_qty >= 0),
    scrap_qty INTEGER NOT NULL DEFAULT 0 CHECK (scrap_qty >= 0),
    rework_cycle INTEGER NOT NULL DEFAULT 0 CHECK (rework_cycle BETWEEN 0 AND 2),
    status TEXT NOT NULL CHECK (status IN (
        'IN_PROCESS', 'IN_REWORK', 'QUARANTINED', 'RELEASED', 'SCRAPPED', 'CLOSED'
    )),
    dispatch_blocked INTEGER NOT NULL DEFAULT 0 CHECK (dispatch_blocked IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    quarantine_reason TEXT,
    quarantined_at TEXT,
    quarantine_source TEXT
);

CREATE INDEX IF NOT EXISTS idx_lots_root ON lots(root_id);
CREATE INDEX IF NOT EXISTS idx_lots_parent ON lots(parent_id);

CREATE TABLE IF NOT EXISTS readings (
    insp_id TEXT PRIMARY KEY,
    lot_id TEXT NOT NULL REFERENCES lots(lot_id),
    seq INTEGER NOT NULL,
    sample_no INTEGER NOT NULL,
    measured_mm TEXT NOT NULL,
    inspector TEXT NOT NULL,
    ts TEXT NOT NULL,
    classification TEXT NOT NULL CHECK (classification IN ('PASS', 'REWORK', 'SCRAP')),
    outlier INTEGER NOT NULL DEFAULT 0 CHECK (outlier IN (0, 1)),
    voided INTEGER NOT NULL DEFAULT 0 CHECK (voided IN (0, 1)),
    void_reason TEXT,
    voided_by TEXT,
    voided_at TEXT,
    UNIQUE (lot_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_readings_lot_seq ON readings(lot_id, seq);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    lot_id TEXT,
    payload TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_lot ON events(lot_id, id);

CREATE TABLE IF NOT EXISTS containment_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lot_id TEXT NOT NULL REFERENCES lots(lot_id),
    quality_head TEXT NOT NULL,
    good_qty INTEGER NOT NULL CHECK (good_qty >= 0),
    rework_qty INTEGER NOT NULL CHECK (rework_qty >= 0),
    scrap_qty INTEGER NOT NULL CHECK (scrap_qty >= 0),
    note TEXT NOT NULL,
    ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS counters (
    name TEXT PRIMARY KEY,
    value INTEGER NOT NULL CHECK (value >= 0)
);
"""

SPECS = [
    {
        "part_no": "PN-20417",
        "description": "Hydraulic Valve Body",
        "nominal": "25.000",
        "pass_low": "24.985",
        "pass_high": "25.015",
        "rework_low": "24.960",
        "rework_high": "24.984",
        "rework_method": "Re-bore",
        "is_flatness": 0,
    },
    {
        "part_no": "PN-20533",
        "description": "Drive Shaft Pinion",
        "nominal": "42.000",
        "pass_low": "41.980",
        "pass_high": "42.020",
        "rework_low": "42.021",
        "rework_high": "42.080",
        "rework_method": "Re-grind",
        "is_flatness": 0,
    },
    {
        "part_no": "PN-20901",
        "description": "Flange Housing",
        "nominal": "0.000",
        "pass_low": "0.000",
        "pass_high": "0.030",
        "rework_low": "0.031",
        "rework_high": "0.060",
        "rework_method": "Lapping",
        "is_flatness": 1,
    },
]


def default_db_path() -> Path:
    env = os.getenv("DESK_DB")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent / "data" / "desk.db"


def connect(db_path: str | os.PathLike[str]) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def write_tx(db_path: str | os.PathLike[str]) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def init_db(db_path: str | os.PathLike[str]) -> None:
    path = Path(db_path)
    if str(db_path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        for spec in SPECS:
            conn.execute(
                """
                INSERT OR IGNORE INTO part_specs
                (part_no, description, nominal, pass_low, pass_high,
                 rework_low, rework_high, rework_method, is_flatness)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    spec["part_no"],
                    spec["description"],
                    spec["nominal"],
                    spec["pass_low"],
                    spec["pass_high"],
                    spec["rework_low"],
                    spec["rework_high"],
                    spec["rework_method"],
                    spec["is_flatness"],
                ),
            )
    finally:
        conn.close()
