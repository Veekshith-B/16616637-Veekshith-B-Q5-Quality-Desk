"""Core service layer: all business rules and SQLite transactions."""

from __future__ import annotations

import functools
import json
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .db import (
    OPEN_STATUSES,
    PASS,
    REWORK,
    SCRAP,
    connect,
    init_db,
    write_tx,
)
from .domain import (
    DeskError,
    classify,
    decimal_text,
    is_outlier,
    parse_measurement,
)

USERS: dict[str, dict[str, str]] = {
    "deepa": {"user": "Deepa", "role": "inspector", "pin": "1111"},
    "sanjay": {"user": "Sanjay", "role": "production_lead", "pin": "2222"},
    "vikram": {"user": "Vikram", "role": "quality_head", "pin": "3333"},
}

SESSION_TTL_HOURS = 8
VOID_WINDOW_SECONDS = 600


def _serialized(method):
    """Keep DB commit and dispatch-cache refresh in the same serialized order."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._mutation_lock:
            return method(self, *args, **kwargs)

    return wrapper


class DeskService:
    def __init__(
        self,
        db_path: str | os.PathLike[str],
        *,
        api_key: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
        void_window_seconds: int = VOID_WINDOW_SECONDS,
    ) -> None:
        self.db_path = str(db_path)
        self.api_key = api_key or os.getenv("DISPATCH_API_KEY", "dispatch-scanner-key")
        self.now_fn = now_fn
        self.void_window_seconds = void_window_seconds
        self._sessions: dict[str, dict[str, Any]] = {}
        self._sessions_lock = threading.RLock()
        self._mutation_lock = threading.RLock()
        self.dispatch_cache: dict[str, dict[str, Any]] | None = {}
        self._cache_ok = False
        self._cache_lock = threading.RLock()
        init_db(self.db_path)
        self.rebuild_dispatch_cache()

    # ------------------------------------------------------------------ time
    def _now(self) -> datetime:
        dt = self.now_fn() if self.now_fn else datetime.now(timezone.utc)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def _ts(self) -> str:
        return self._now().isoformat()

    # ------------------------------------------------------------------ auth
    def login(self, user: str, pin: str) -> dict[str, Any]:
        record = USERS.get(str(user).strip().lower())
        if record is None or not secrets.compare_digest(str(pin), record["pin"]):
            raise DeskError(401, "INVALID_CREDENTIALS", "Invalid user or PIN")
        token = secrets.token_urlsafe(24)
        expires = self._now() + timedelta(hours=SESSION_TTL_HOURS)
        with self._sessions_lock:
            self._sessions[token] = {
                "user": record["user"],
                "role": record["role"],
                "expires_at": expires,
            }
        return {"user": record["user"], "role": record["role"], "token": token}

    def get_session(self, token: str | None) -> dict[str, str] | None:
        if not token:
            return None
        with self._sessions_lock:
            session = self._sessions.get(token)
            if session is None:
                return None
            if session["expires_at"] <= self._now():
                self._sessions.pop(token, None)
                return None
            return {"user": session["user"], "role": session["role"], "token": token}

    def logout(self, token: str | None) -> None:
        if token:
            with self._sessions_lock:
                self._sessions.pop(token, None)

    # ------------------------------------------------------------- serializers
    @staticmethod
    def _lot_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["dispatch_blocked"] = bool(data["dispatch_blocked"])
        data["held_qty"] = (
            data["in_process_qty"]
            + data["good_qty"]
            + data["rework_qty"]
            + data["scrap_qty"]
        )
        data["dispatchable"] = (
            data["status"] == "RELEASED" and not data["dispatch_blocked"]
        )
        return data

    @staticmethod
    def _reading_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["outlier"] = bool(data["outlier"])
        data["voided"] = bool(data["voided"])
        return data

    @staticmethod
    def _get_lot(conn: sqlite3.Connection, lot_id: str) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM lots WHERE lot_id = ?", (lot_id,)).fetchone()
        if row is None:
            raise DeskError(404, "LOT_NOT_FOUND", f"Lot {lot_id} not found")
        return dict(row)

    @staticmethod
    def _get_spec(conn: sqlite3.Connection, part_no: str) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM part_specs WHERE part_no = ?", (part_no,)
        ).fetchone()
        if row is None:
            raise DeskError(404, "PART_NOT_FOUND", f"Part specification {part_no} not found")
        return dict(row)

    @staticmethod
    def _audit(
        conn: sqlite3.Connection,
        actor: str,
        event_type: str,
        lot_id: str | None,
        payload: dict[str, Any],
        ts: str,
    ) -> None:
        conn.execute(
            "INSERT INTO events (ts, actor, event_type, lot_id, payload) VALUES (?, ?, ?, ?, ?)",
            (ts, actor, event_type, lot_id, json.dumps(payload, default=str)),
        )

    @staticmethod
    def _next_counter(conn: sqlite3.Connection, name: str) -> int:
        row = conn.execute("SELECT value FROM counters WHERE name = ?", (name,)).fetchone()
        if row is None:
            value = 1
            conn.execute("INSERT INTO counters (name, value) VALUES (?, ?)", (name, value))
        else:
            value = int(row["value"]) + 1
            conn.execute("UPDATE counters SET value = ? WHERE name = ?", (value, name))
        return value

    @staticmethod
    def _check_conservation(conn: sqlite3.Connection, lot_ids: list[str]) -> None:
        for lot_id in lot_ids:
            row = conn.execute(
                "SELECT * FROM lots WHERE lot_id = ?", (lot_id,)
            ).fetchone()
            if row is None:
                continue
            child_sum = conn.execute(
                "SELECT COALESCE(SUM(original_qty), 0) AS s FROM lots WHERE parent_id = ?",
                (lot_id,),
            ).fetchone()["s"]
            total = (
                int(row["in_process_qty"])
                + int(row["good_qty"])
                + int(row["rework_qty"])
                + int(row["scrap_qty"])
                + int(child_sum)
            )
            if total != int(row["original_qty"]):
                raise DeskError(
                    500,
                    "CONSERVATION_VIOLATION",
                    f"Part conservation violated for {lot_id}",
                    lot_id=lot_id,
                    original_qty=int(row["original_qty"]),
                    accounted_qty=total,
                )

    # ---------------------------------------------------------- child creation
    @staticmethod
    def _next_child_id(conn: sqlite3.Connection, parent_id: str, kind: str) -> str:
        prefix = {"good": "A", "rework": "RW", "scrap": "S"}[kind]
        n = 1
        while True:
            candidate = f"{parent_id}-{prefix}{n}"
            exists = conn.execute(
                "SELECT 1 FROM lots WHERE lot_id = ?", (candidate,)
            ).fetchone()
            if exists is None:
                return candidate
            n += 1

    def _create_child(
        self,
        conn: sqlite3.Connection,
        parent: dict[str, Any],
        kind: str,
        qty: int,
        ts: str,
    ) -> dict[str, Any]:
        if qty <= 0:
            raise DeskError(422, "INVALID_QUANTITY", "Child quantity must be positive")
        new_cycle = int(parent["rework_cycle"])
        if kind == "rework":
            new_cycle += 1
            if new_cycle > 2:
                raise DeskError(
                    409,
                    "REWORK_CAP_REACHED",
                    "Maximum 2 rework cycles reached; remaining parts must be scrapped",
                )
        child_id = self._next_child_id(conn, parent["lot_id"], kind)
        if kind == "good":
            status, blocked = "IN_PROCESS", 0
            buckets = {"in_process_qty": 0, "good_qty": qty, "rework_qty": 0, "scrap_qty": 0}
        elif kind == "rework":
            status, blocked = "IN_REWORK", 0
            buckets = {"in_process_qty": 0, "good_qty": 0, "rework_qty": qty, "scrap_qty": 0}
        elif kind == "scrap":
            status, blocked = "SCRAPPED", 1
            buckets = {"in_process_qty": 0, "good_qty": 0, "rework_qty": 0, "scrap_qty": qty}
        else:
            raise DeskError(500, "INVALID_CHILD_KIND", f"Unknown child kind {kind}")
        conn.execute(
            """
            INSERT INTO lots (
                lot_id, root_id, parent_id, part_no, machine, original_qty,
                in_process_qty, good_qty, rework_qty, scrap_qty, rework_cycle,
                status, dispatch_blocked, version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                child_id,
                parent["root_id"],
                parent["lot_id"],
                parent["part_no"],
                parent["machine"],
                qty,
                buckets["in_process_qty"],
                buckets["good_qty"],
                buckets["rework_qty"],
                buckets["scrap_qty"],
                new_cycle,
                status,
                blocked,
                ts,
                ts,
            ),
        )
        return self._get_lot(conn, child_id)

    # -------------------------------------------------------------- quarantine
    def _quarantine_lineage_tx(
        self,
        conn: sqlite3.Connection,
        trigger_lot: dict[str, Any],
        *,
        reason: str,
        actor: str,
        ts: str,
        trigger_type: str,
    ) -> tuple[list[str], list[str]]:
        rows = conn.execute(
            "SELECT * FROM lots WHERE root_id = ? ORDER BY created_at, lot_id",
            (trigger_lot["root_id"],),
        ).fetchall()
        quarantined: list[str] = []
        released_exempt: list[str] = []
        for row in rows:
            if row["status"] in OPEN_STATUSES:
                conn.execute(
                    """
                    UPDATE lots
                    SET status = 'QUARANTINED', dispatch_blocked = 1,
                        quarantine_reason = ?, quarantined_at = ?, quarantine_source = ?,
                        version = version + 1, updated_at = ?
                    WHERE lot_id = ?
                    """,
                    (
                        reason,
                        ts,
                        trigger_lot["lot_id"],
                        ts,
                        row["lot_id"],
                    ),
                )
                quarantined.append(row["lot_id"])
            elif row["status"] == "RELEASED":
                released_exempt.append(row["lot_id"])
        self._audit(
            conn,
            actor,
            "quarantine_triggered",
            trigger_lot["root_id"],
            {
                "trigger_type": trigger_type,
                "trigger_lot_id": trigger_lot["lot_id"],
                "reason": reason,
                "quarantined_lots": quarantined,
                "released_exempt": released_exempt,
            },
            ts,
        )
        return quarantined, released_exempt

    # ------------------------------------------------------------------- lots
    @_serialized
    def create_lot(
        self,
        lot_id: str,
        part_no: str,
        machine: str,
        qty: int,
        user: dict[str, str],
    ) -> dict[str, Any]:
        lot_id = str(lot_id).strip()
        machine = str(machine).strip()
        if not lot_id or len(lot_id) > 64:
            raise DeskError(422, "INVALID_LOT_ID", "lot_id is required (max 64 chars)")
        if not machine:
            raise DeskError(422, "INVALID_MACHINE", "machine is required")
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            raise DeskError(422, "INVALID_QTY", "qty must be a positive integer")
        ts = self._ts()
        with write_tx(self.db_path) as conn:
            self._get_spec(conn, part_no)
            existing = conn.execute(
                "SELECT 1 FROM lots WHERE lot_id = ?", (lot_id,)
            ).fetchone()
            if existing is not None:
                raise DeskError(409, "LOT_EXISTS", f"Lot {lot_id} already exists")
            conn.execute(
                """
                INSERT INTO lots (
                    lot_id, root_id, parent_id, part_no, machine, original_qty,
                    in_process_qty, good_qty, rework_qty, scrap_qty, rework_cycle,
                    status, dispatch_blocked, version, created_at, updated_at
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, 0, 0, 0, 0,
                          'IN_PROCESS', 0, 1, ?, ?)
                """,
                (lot_id, lot_id, part_no, machine, qty, qty, ts, ts),
            )
            self._audit(
                conn,
                user["user"],
                "lot_created",
                lot_id,
                {"part_no": part_no, "machine": machine, "qty": qty},
                ts,
            )
            self._check_conservation(conn, [lot_id])
            lot = self._lot_dict(self._get_lot(conn, lot_id))
        self._refresh_cache([lot_id])
        return lot

    def list_lots(self) -> list[dict[str, Any]]:
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM lots ORDER BY created_at, lot_id"
            ).fetchall()
            return [self._lot_dict(r) for r in rows]
        finally:
            conn.close()

    def get_lot(self, lot_id: str) -> dict[str, Any]:
        conn = connect(self.db_path)
        try:
            lot = self._get_lot(conn, lot_id)
            children = conn.execute(
                "SELECT * FROM lots WHERE parent_id = ? ORDER BY lot_id", (lot_id,)
            ).fetchall()
            readings = conn.execute(
                "SELECT * FROM readings WHERE lot_id = ? ORDER BY seq", (lot_id,)
            ).fetchall()
            lineage = conn.execute(
                "SELECT lot_id, root_id, parent_id, status, rework_cycle, original_qty "
                "FROM lots WHERE root_id = ? ORDER BY created_at, lot_id",
                (lot["root_id"],),
            ).fetchall()
            result = self._lot_dict(lot)
            result["children"] = [self._lot_dict(c) for c in children]
            result["readings"] = [self._reading_dict(r) for r in readings]
            result["lineage"] = [dict(r) for r in lineage]
            return result
        finally:
            conn.close()

    # --------------------------------------------------------------- readings
    @_serialized
    def record_reading(
        self,
        lot_id: str,
        measured_mm: Any,
        *,
        user: dict[str, str],
        sample_no: int | None = None,
        confirm_outlier: bool = False,
    ) -> dict[str, Any]:
        measured = parse_measurement(measured_mm)
        ts = self._ts()
        quarantined_ids: list[str] = []
        released_exempt: list[str] = []
        with write_tx(self.db_path) as conn:
            lot = self._get_lot(conn, lot_id)
            if lot["status"] not in OPEN_STATUSES:
                if lot["status"] == "QUARANTINED":
                    raise DeskError(
                        409,
                        "LOT_QUARANTINED",
                        "Lot is quarantined; quality_head containment sign-off is required",
                        status=lot["status"],
                    )
                raise DeskError(
                    409,
                    "LOT_NOT_INSPECTABLE",
                    f"Lot status {lot['status']} does not accept readings",
                    status=lot["status"],
                )
            spec = self._get_spec(conn, lot["part_no"])
            classification = classify(spec, measured)
            outlier = is_outlier(spec, measured)
            if outlier and not confirm_outlier:
                raise DeskError(
                    422,
                    "OUTLIER_CONFIRMATION_REQUIRED",
                    "Measurement is far outside the specification; resend with confirm_outlier=true",
                    measured_mm=decimal_text(measured),
                    classification=classification,
                    requires_confirmation=True,
                )
            if sample_no is not None and (
                not isinstance(sample_no, int) or isinstance(sample_no, bool) or sample_no <= 0
            ):
                raise DeskError(422, "INVALID_SAMPLE_NO", "sample_no must be a positive integer")
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS seq, COALESCE(MAX(sample_no), 0) AS sample "
                "FROM readings WHERE lot_id = ?",
                (lot_id,),
            ).fetchone()
            seq = int(row["seq"]) + 1
            if sample_no is None:
                sample_no = int(row["sample"]) + 1
            insp_num = self._next_counter(conn, "insp")
            insp_id = f"INSP-{insp_num:04d}"
            conn.execute(
                """
                INSERT INTO readings (
                    insp_id, lot_id, seq, sample_no, measured_mm, inspector, ts,
                    classification, outlier, voided
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    insp_id,
                    lot_id,
                    seq,
                    sample_no,
                    decimal_text(measured),
                    user["user"],
                    ts,
                    classification,
                    1 if outlier else 0,
                ),
            )
            self._audit(
                conn,
                user["user"],
                "reading_recorded",
                lot_id,
                {
                    "insp_id": insp_id,
                    "sample_no": sample_no,
                    "measured_mm": decimal_text(measured),
                    "classification": classification,
                    "outlier": outlier,
                },
                ts,
            )
            active = conn.execute(
                "SELECT classification FROM readings "
                "WHERE lot_id = ? AND voided = 0 ORDER BY seq DESC",
                (lot_id,),
            ).fetchall()
            streak = 0
            for r in active:
                if r["classification"] == SCRAP:
                    streak += 1
                else:
                    break
            if streak >= 2:
                quarantined_ids, released_exempt = self._quarantine_lineage_tx(
                    conn,
                    lot,
                    reason=f"2 consecutive SCRAP readings (trigger {insp_id})",
                    actor=user["user"],
                    ts=ts,
                    trigger_type="consecutive_scrap",
                )
            reading_row = conn.execute(
                "SELECT * FROM readings WHERE insp_id = ?", (insp_id,)
            ).fetchone()
            lot_final = self._lot_dict(self._get_lot(conn, lot_id))
            result = {
                "reading": self._reading_dict(reading_row),
                "classification": classification,
                "outlier": outlier,
                "streak": streak,
                "quarantine_triggered": bool(quarantined_ids),
                "quarantined_lots": quarantined_ids,
                "released_exempt": released_exempt,
                "lot": lot_final,
            }
        if quarantined_ids:
            self._refresh_cache([lot_id, *quarantined_ids])
        return result

    @_serialized
    def void_reading(
        self,
        lot_id: str,
        insp_id: str,
        reason: str,
        *,
        user: dict[str, str],
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        reason_text = (reason or "").strip()
        if not reason_text:
            raise DeskError(422, "REASON_REQUIRED", "A non-empty void reason is required")
        now = self._now()
        ts = now.isoformat()
        with write_tx(self.db_path) as conn:
            lot = self._get_lot(conn, lot_id)
            if expected_version is not None and int(lot["version"]) != expected_version:
                raise DeskError(
                    409,
                    "STALE_VERSION",
                    "Lot was modified by another request",
                    current_version=int(lot["version"]),
                )
            if lot["status"] == "QUARANTINED":
                raise DeskError(
                    409,
                    "CONTAINMENT_REQUIRED",
                    "Quarantined lots cannot be edited by voiding; containment sign-off is required",
                )
            if lot["status"] not in OPEN_STATUSES:
                raise DeskError(
                    409,
                    "LOT_NOT_EDITABLE",
                    f"Lot status {lot['status']} does not allow voiding readings",
                )
            row = conn.execute(
                "SELECT * FROM readings WHERE insp_id = ? AND lot_id = ?",
                (insp_id, lot_id),
            ).fetchone()
            if row is None:
                raise DeskError(404, "READING_NOT_FOUND", f"Reading {insp_id} not found on {lot_id}")
            if row["voided"]:
                raise DeskError(409, "ALREADY_VOIDED", "Reading is already voided")
            latest = conn.execute(
                "SELECT MAX(seq) AS seq FROM readings WHERE lot_id = ? AND voided = 0",
                (lot_id,),
            ).fetchone()["seq"]
            if int(row["seq"]) != int(latest):
                raise DeskError(
                    409,
                    "NOT_LATEST_READING",
                    "Only the latest active reading on a lot can be voided",
                )
            if user["role"] == "inspector" and row["inspector"] != user["user"]:
                raise DeskError(
                    403,
                    "FORBIDDEN",
                    "Inspectors may only void readings they recorded",
                )
            reading_ts = datetime.fromisoformat(row["ts"])
            if reading_ts.tzinfo is None:
                reading_ts = reading_ts.replace(tzinfo=timezone.utc)
            elapsed = (now - reading_ts).total_seconds()
            if elapsed < 0 or elapsed > self.void_window_seconds:
                raise DeskError(
                    409,
                    "VOID_WINDOW_EXPIRED",
                    f"Reading can only be voided within {self.void_window_seconds // 60} minutes",
                )
            conn.execute(
                """
                UPDATE readings
                SET voided = 1, void_reason = ?, voided_by = ?, voided_at = ?
                WHERE insp_id = ?
                """,
                (reason_text, user["user"], ts, insp_id),
            )
            self._audit(
                conn,
                user["user"],
                "reading_voided",
                lot_id,
                {"insp_id": insp_id, "reason": reason_text},
                ts,
            )
            active = conn.execute(
                "SELECT classification FROM readings "
                "WHERE lot_id = ? AND voided = 0 ORDER BY seq DESC",
                (lot_id,),
            ).fetchall()
            streak = 0
            for r in active:
                if r["classification"] == SCRAP:
                    streak += 1
                else:
                    break
            updated = conn.execute(
                "SELECT * FROM readings WHERE insp_id = ?", (insp_id,)
            ).fetchone()
            return {
                "reading": self._reading_dict(updated),
                "streak": streak,
                "lot": self._lot_dict(lot),
            }

    # -------------------------------------------------------- final inspection
    @_serialized
    def final_inspection(
        self,
        lot_id: str,
        result: str,
        note: str,
        *,
        user: dict[str, str],
    ) -> dict[str, Any]:
        result = str(result).upper().strip()
        if result not in ("PASS", "FAIL"):
            raise DeskError(422, "INVALID_RESULT", "result must be PASS or FAIL")
        ts = self._ts()
        quarantined_ids: list[str] = []
        released_exempt: list[str] = []
        forced_scrap = False
        affected: list[str] = [lot_id]
        with write_tx(self.db_path) as conn:
            lot = self._get_lot(conn, lot_id)
            if lot["status"] == "QUARANTINED":
                raise DeskError(
                    409,
                    "CONTAINMENT_REQUIRED",
                    "Quarantined lots require quality_head containment sign-off",
                )
            if lot["status"] not in OPEN_STATUSES:
                raise DeskError(
                    409,
                    "LOT_NOT_INSPECTABLE",
                    f"Lot status {lot['status']} does not allow final inspection",
                )
            if result == "FAIL":
                if int(lot["rework_cycle"]) >= 2:
                    held = (
                        int(lot["in_process_qty"])
                        + int(lot["good_qty"])
                        + int(lot["rework_qty"])
                        + int(lot["scrap_qty"])
                    )
                    conn.execute(
                        """
                        UPDATE lots
                        SET in_process_qty = 0, good_qty = 0, rework_qty = 0,
                            scrap_qty = ?, status = 'SCRAPPED', dispatch_blocked = 1,
                            version = version + 1, updated_at = ?
                        WHERE lot_id = ?
                        """,
                        (held, ts, lot_id),
                    )
                    self._audit(
                        conn,
                        user["user"],
                        "final_inspection_failed",
                        lot_id,
                        {"result": "FAIL", "note": note or "", "forced_scrap": True},
                        ts,
                    )
                    self._audit(
                        conn,
                        user["user"],
                        "forced_scrap",
                        lot_id,
                        {"reason": "Final inspection failed after 2 rework cycles"},
                        ts,
                    )
                    forced_scrap = True
                else:
                    self._audit(
                        conn,
                        user["user"],
                        "final_inspection_failed",
                        lot_id,
                        {"result": "FAIL", "note": note or ""},
                        ts,
                    )
                    quarantined_ids, released_exempt = self._quarantine_lineage_tx(
                        conn,
                        lot,
                        reason=f"Failed final inspection on {lot_id}",
                        actor=user["user"],
                        ts=ts,
                        trigger_type="final_inspection_fail",
                    )
                    affected.extend(quarantined_ids)
            else:
                if int(lot["scrap_qty"]) > 0:
                    raise DeskError(
                        409,
                        "SCRAP_MUST_BE_SPLIT",
                        "Split scrap quantity into a scrap child lot before release",
                    )
                new_good = (
                    int(lot["good_qty"])
                    + int(lot["in_process_qty"])
                    + int(lot["rework_qty"])
                )
                if new_good <= 0:
                    raise DeskError(409, "NOTHING_TO_RELEASE", "Lot has no releasable quantity")
                conn.execute(
                    """
                    UPDATE lots
                    SET in_process_qty = 0, good_qty = ?, rework_qty = 0, scrap_qty = 0,
                        status = 'RELEASED', dispatch_blocked = 0,
                        version = version + 1, updated_at = ?
                    WHERE lot_id = ?
                    """,
                    (new_good, ts, lot_id),
                )
                self._audit(
                    conn,
                    user["user"],
                    "final_inspection_passed",
                    lot_id,
                    {"result": "PASS", "note": note or "", "released_qty": new_good},
                    ts,
                )
            self._check_conservation(conn, affected)
            lot_final = self._lot_dict(self._get_lot(conn, lot_id))
            out = {
                "result": result,
                "forced_scrap": forced_scrap,
                "quarantine_triggered": bool(quarantined_ids),
                "quarantined_lots": quarantined_ids,
                "released_exempt": released_exempt,
                "lot": lot_final,
            }
        if affected:
            self._refresh_cache(affected)
        return out

    # ------------------------------------------------------------------ split
    @_serialized
    def split_lot(
        self,
        lot_id: str,
        *,
        user: dict[str, str],
        source_bucket: str = "in_process",
        good_qty: int = 0,
        rework_qty: int = 0,
        scrap_qty: int = 0,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        bucket_map = {
            "in_process": "in_process_qty",
            "good": "good_qty",
            "rework": "rework_qty",
            "scrap": "scrap_qty",
        }
        if source_bucket not in bucket_map:
            raise DeskError(422, "INVALID_BUCKET", "source_bucket must be in_process, good, rework, or scrap")
        counts = {"good": good_qty, "rework": rework_qty, "scrap": scrap_qty}
        for kind, qty in counts.items():
            if not isinstance(qty, int) or isinstance(qty, bool) or qty < 0:
                raise DeskError(422, "INVALID_QUANTITY", f"{kind}_qty must be a non-negative integer")
        total = sum(counts.values())
        if total <= 0:
            raise DeskError(422, "INVALID_SPLIT", "At least one child quantity must be positive")
        ts = self._ts()
        affected: list[str] = [lot_id]
        with write_tx(self.db_path) as conn:
            lot = self._get_lot(conn, lot_id)
            if expected_version is not None and int(lot["version"]) != expected_version:
                raise DeskError(
                    409,
                    "STALE_VERSION",
                    "Lot was modified by another request",
                    current_version=int(lot["version"]),
                )
            if lot["status"] not in OPEN_STATUSES:
                raise DeskError(
                    409,
                    "LOT_NOT_SPLITTABLE",
                    f"Lot status {lot['status']} cannot be split",
                    status=lot["status"],
                )
            source_col = bucket_map[source_bucket]
            available = int(lot[source_col])
            if total > available:
                raise DeskError(
                    409,
                    "INSUFFICIENT_QUANTITY",
                    f"Only {available} parts in {source_bucket} bucket",
                    available=available,
                    requested=total,
                )
            if rework_qty > 0 and int(lot["rework_cycle"]) + 1 > 2:
                raise DeskError(
                    409,
                    "REWORK_CAP_REACHED",
                    "Maximum 2 rework cycles reached; remaining parts must be scrapped",
                )
            children: list[dict[str, Any]] = []
            for kind in ("good", "rework", "scrap"):
                qty = counts[kind]
                if qty > 0:
                    child = self._create_child(conn, lot, kind, qty, ts)
                    children.append(self._lot_dict(child))
                    affected.append(child["lot_id"])
            remaining = available - total
            new_status = lot["status"]
            new_blocked = int(lot["dispatch_blocked"])
            bucket_sum = (
                remaining
                + int(lot["in_process_qty"])
                + int(lot["good_qty"])
                + int(lot["rework_qty"])
                + int(lot["scrap_qty"])
                - available
            )
            if bucket_sum == 0:
                new_status = "CLOSED"
                new_blocked = 1
            conn.execute(
                f"""
                UPDATE lots
                SET {source_col} = ?, status = ?, dispatch_blocked = ?,
                    version = version + 1, updated_at = ?
                WHERE lot_id = ?
                """,
                (remaining, new_status, new_blocked, ts, lot_id),
            )
            self._check_conservation(conn, affected)
            self._audit(
                conn,
                user["user"],
                "lot_split",
                lot_id,
                {
                    "source_bucket": source_bucket,
                    "good_qty": good_qty,
                    "rework_qty": rework_qty,
                    "scrap_qty": scrap_qty,
                    "children": [c["lot_id"] for c in children],
                },
                ts,
            )
            parent = self._lot_dict(self._get_lot(conn, lot_id))
            out = {
                "parent": parent,
                "source_bucket": source_bucket,
                "children": children,
            }
        self._refresh_cache(affected)
        return out

    # ------------------------------------------------------------- containment
    @_serialized
    def containment_signoff(
        self,
        lot_id: str,
        *,
        user: dict[str, str],
        good_qty: int,
        rework_qty: int,
        scrap_qty: int,
        note: str,
    ) -> dict[str, Any]:
        if user["role"] != "quality_head":
            raise DeskError(403, "FORBIDDEN", "Only quality_head can sign off containment")
        for name, qty in (("good_qty", good_qty), ("rework_qty", rework_qty), ("scrap_qty", scrap_qty)):
            if not isinstance(qty, int) or isinstance(qty, bool) or qty < 0:
                raise DeskError(422, "INVALID_QUANTITY", f"{name} must be a non-negative integer")
        note_text = (note or "").strip()
        if not note_text:
            raise DeskError(422, "NOTE_REQUIRED", "Containment sign-off requires a note")
        ts = self._ts()
        affected = [lot_id]
        with write_tx(self.db_path) as conn:
            lot = self._get_lot(conn, lot_id)
            if lot["status"] != "QUARANTINED":
                raise DeskError(
                    409,
                    "NOT_QUARANTINED",
                    f"Lot status {lot['status']} is not quarantined",
                    status=lot["status"],
                )
            held = (
                int(lot["in_process_qty"])
                + int(lot["good_qty"])
                + int(lot["rework_qty"])
                + int(lot["scrap_qty"])
            )
            allocated = good_qty + rework_qty + scrap_qty
            if allocated != held:
                raise DeskError(
                    422,
                    "ALLOCATION_MISMATCH",
                    f"Sort allocation must equal held quantity ({held})",
                    held_qty=held,
                    allocated_qty=allocated,
                )
            if held <= 0:
                raise DeskError(409, "NOTHING_TO_SORT", "Lot holds no quantity to sort")
            if rework_qty > 0 and int(lot["rework_cycle"]) + 1 > 2:
                raise DeskError(
                    409,
                    "REWORK_CAP_REACHED",
                    "Maximum 2 rework cycles reached; rework quantity must be scrapped",
                )
            children: list[dict[str, Any]] = []
            if rework_qty > 0:
                child = self._create_child(conn, lot, "rework", rework_qty, ts)
                children.append(self._lot_dict(child))
                affected.append(child["lot_id"])
            if scrap_qty > 0:
                child = self._create_child(conn, lot, "scrap", scrap_qty, ts)
                children.append(self._lot_dict(child))
                affected.append(child["lot_id"])
            if good_qty > 0:
                new_status = "RELEASED"
                new_blocked = 0
            else:
                new_status = "CLOSED"
                new_blocked = 1
            conn.execute(
                """
                UPDATE lots
                SET in_process_qty = 0, good_qty = ?, rework_qty = 0, scrap_qty = 0,
                    status = ?, dispatch_blocked = ?, version = version + 1,
                    updated_at = ?, quarantine_reason = NULL,
                    quarantined_at = NULL, quarantine_source = NULL
                WHERE lot_id = ?
                """,
                (good_qty, new_status, new_blocked, ts, lot_id),
            )
            conn.execute(
                """
                INSERT INTO containment_actions
                (lot_id, quality_head, good_qty, rework_qty, scrap_qty, note, ts)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (lot_id, user["user"], good_qty, rework_qty, scrap_qty, note_text, ts),
            )
            self._check_conservation(conn, affected)
            self._audit(
                conn,
                user["user"],
                "containment_signoff",
                lot_id,
                {
                    "good_qty": good_qty,
                    "rework_qty": rework_qty,
                    "scrap_qty": scrap_qty,
                    "note": note_text,
                    "created_children": [c["lot_id"] for c in children],
                    "released": good_qty > 0,
                },
                ts,
            )
            lot_final = self._lot_dict(self._get_lot(conn, lot_id))
            out = {
                "lot": lot_final,
                "children": children,
                "containment": {
                    "quality_head": user["user"],
                    "good_qty": good_qty,
                    "rework_qty": rework_qty,
                    "scrap_qty": scrap_qty,
                    "note": note_text,
                    "ts": ts,
                },
            }
        self._refresh_cache(affected)
        return out

    # ---------------------------------------------------------- dispatch gate
    @staticmethod
    def _decision(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        status = row["status"]
        blocked = bool(row["dispatch_blocked"])
        if status == "RELEASED" and not blocked:
            allowed, reason = True, "released"
        elif status == "QUARANTINED":
            allowed, reason = False, "quarantined"
        elif blocked:
            allowed, reason = False, "blocked"
        else:
            allowed, reason = False, "not_released"
        return {"allowed": allowed, "status": status, "reason": reason}

    def rebuild_dispatch_cache(self) -> None:
        conn = connect(self.db_path)
        try:
            rows = conn.execute("SELECT * FROM lots").fetchall()
            cache = {row["lot_id"]: self._decision(row) for row in rows}
        finally:
            conn.close()
        with self._cache_lock:
            self.dispatch_cache = cache
            self._cache_ok = True

    def _refresh_cache(self, lot_ids: list[str]) -> None:
        ids = list(dict.fromkeys(lot_ids))
        if not ids:
            return
        try:
            conn = connect(self.db_path)
            try:
                placeholders = ",".join("?" for _ in ids)
                rows = conn.execute(
                    f"SELECT * FROM lots WHERE lot_id IN ({placeholders})", ids
                ).fetchall()
                decisions = {row["lot_id"]: self._decision(row) for row in rows}
            finally:
                conn.close()
            with self._cache_lock:
                if isinstance(self.dispatch_cache, dict):
                    self.dispatch_cache.update(decisions)
        except Exception:
            with self._cache_lock:
                if isinstance(self.dispatch_cache, dict):
                    for lot_id in ids:
                        self.dispatch_cache[lot_id] = {
                            "allowed": False,
                            "status": "UNKNOWN",
                            "reason": "cache_error",
                        }

    def dispatch_check(self, lot_id: str) -> dict[str, Any]:
        if not self._cache_ok or not isinstance(self.dispatch_cache, dict):
            raise RuntimeError("Dispatch cache unavailable")
        with self._cache_lock:
            entry = self.dispatch_cache.get(lot_id)
            if entry is None:
                return {
                    "lot_id": lot_id,
                    "allowed": False,
                    "status": "UNKNOWN",
                    "reason": "unknown_lot",
                }
            if not isinstance(entry, dict) or not isinstance(entry.get("allowed"), bool):
                return {
                    "lot_id": lot_id,
                    "allowed": False,
                    "status": "UNKNOWN",
                    "reason": "ambiguous_state",
                }
            return {"lot_id": lot_id, **entry}
