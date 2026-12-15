from __future__ import annotations

from sqlite3 import connect as sqlite_connect

from tests.conftest import create_lot, dispatch


def record(client, lot_id, value, **extra):
    return client.post(f"/lots/{lot_id}/readings", json={"measured_mm": value, **extra})


def split(client, lot_id, **body):
    return client.post(f"/lots/{lot_id}/split", json=body)


def final(client, lot_id, result, note=""):
    return client.post(
        f"/lots/{lot_id}/final-inspection", json={"result": result, "note": note}
    )


def contain(client, lot_id, good, rework, scrap, note="100% containment sort"):
    return client.post(
        f"/lots/{lot_id}/containment",
        json={
            "good_qty": good,
            "rework_qty": rework,
            "scrap_qty": scrap,
            "note": note,
        },
    )


# --------------------------------------------------------------------- auth
def test_auth_and_roles(make_client, deepa, sanjay, vikram):
    anon = make_client()
    assert anon.get("/lots").status_code == 401
    assert anon.post("/auth/login", json={"user": "Deepa", "pin": "9999"}).status_code == 401
    assert deepa.get("/auth/me").json() == {"user": "Deepa", "role": "inspector"}
    assert dispatch(anon, "LOT-X").status_code == 200  # API key works without session
    assert dispatch(anon, "LOT-X", key=None).status_code == 401
    assert dispatch(anon, "LOT-X", key="wrong").status_code == 401
    # API key is not a login session.
    r = anon.get("/lots", headers={"X-API-Key": "test-scanner-key"})
    assert r.status_code == 401

    create_lot(deepa, "LOT-901")

    body = {"measured_mm": "25.004"}
    assert deepa.post("/lots/LOT-901/readings", json=body).status_code == 201
    assert sanjay.post("/lots/LOT-901/readings", json=body).status_code == 403
    assert vikram.post("/lots/LOT-901/readings", json=body).status_code == 201
    assert sanjay.get("/lots/LOT-901").status_code == 200
    assert split(sanjay, "LOT-901", good_qty=1).status_code == 200
    assert contain(deepa, "LOT-901", 1, 0, 0).status_code == 403
    r = contain(vikram, "LOT-901", 1, 0, 0)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "NOT_QUARANTINED"


def test_bearer_token_auth(make_client):
    client = make_client()
    login = client.post("/auth/login", json={"user": "Deepa", "pin": "1111"}).json()
    client.cookies.clear()
    r = client.get("/lots", headers={"Authorization": f"Bearer {login['token']}"})
    assert r.status_code == 200


# ------------------------------------------------------------- measurements
def test_reading_classifications_and_exact_storage(deepa):
    create_lot(deepa, "LOT-901")
    expected = [
        ("25.004", "PASS"),
        ("24.972", "REWORK"),
        ("25.028", "SCRAP"),
    ]
    for value, verdict in expected:
        r = record(deepa, "LOT-901", value)
        assert r.status_code == 201, r.text
        assert r.json()["classification"] == verdict
        assert r.json()["reading"]["measured_mm"] == value
    lot = deepa.get("/lots/LOT-901").json()
    assert [x["classification"] for x in lot["readings"]] == ["PASS", "REWORK", "SCRAP"]
    assert lot["readings"][0]["measured_mm"] == "25.004"


def test_negative_and_non_numeric_rejected(deepa):
    create_lot(deepa, "LOT-901")
    for value in (-0.001, "NaN", "abc", None):
        r = deepa.post("/lots/LOT-901/readings", json={"measured_mm": value})
        assert r.status_code == 422, (value, r.text)
        assert r.json()["detail"]["code"] == "INVALID_MEASUREMENT"


def test_outlier_requires_confirmation(deepa):
    create_lot(deepa, "LOT-901")
    r = record(deepa, "LOT-901", "250.04")
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail["code"] == "OUTLIER_CONFIRMATION_REQUIRED"
    assert detail["classification"] == "SCRAP"
    assert detail["requires_confirmation"] is True
    assert deepa.get("/lots/LOT-901").json()["readings"] == []

    r = record(deepa, "LOT-901", "250.04", confirm_outlier=True)
    assert r.status_code == 201
    assert r.json()["outlier"] is True
    assert r.json()["classification"] == "SCRAP"
    assert r.json()["streak"] == 1
    assert deepa.get("/lots/LOT-901").json()["status"] == "IN_PROCESS"


def test_sample_no_auto_increment_and_explicit(deepa):
    create_lot(deepa, "LOT-901")
    assert record(deepa, "LOT-901", "25.004").json()["reading"]["sample_no"] == 1
    assert record(deepa, "LOT-901", "25.004").json()["reading"]["sample_no"] == 2
    r = record(deepa, "LOT-901", "25.004", sample_no=10)
    assert r.json()["reading"]["sample_no"] == 10
    assert record(deepa, "LOT-901", "25.004").json()["reading"]["sample_no"] == 11


# ---------------------------------------------------------------- quarantine
def test_two_consecutive_scrap_quarantines(deepa):
    create_lot(deepa, "LOT-901")
    r1 = record(deepa, "LOT-901", "25.028")
    assert r1.status_code == 201
    assert r1.json()["streak"] == 1
    assert r1.json()["quarantine_triggered"] is False
    assert r1.json()["lot"]["status"] == "IN_PROCESS"

    r2 = record(deepa, "LOT-901", "24.959")
    assert r2.status_code == 201
    assert r2.json()["streak"] == 2
    assert r2.json()["quarantine_triggered"] is True
    assert r2.json()["quarantined_lots"] == ["LOT-901"]
    assert r2.json()["lot"]["status"] == "QUARANTINED"
    assert r2.json()["lot"]["dispatch_blocked"] is True

    # Hard-blocked and no more readings/final inspection.
    blocked = dispatch(deepa, "LOT-901")
    assert blocked.status_code == 200
    assert blocked.json()["allowed"] is False
    assert blocked.json()["reason"] == "quarantined"
    r = record(deepa, "LOT-901", "25.004")
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "LOT_QUARANTINED"
    assert final(deepa, "LOT-901", "PASS").status_code == 409


def test_pass_or_rework_resets_scrap_streak(deepa):
    create_lot(deepa, "LOT-901")
    assert record(deepa, "LOT-901", "25.028").json()["streak"] == 1
    assert record(deepa, "LOT-901", "24.972").json()["streak"] == 0
    r = record(deepa, "LOT-901", "25.028")
    assert r.json()["streak"] == 1
    assert r.json()["quarantine_triggered"] is False
    assert r.json()["lot"]["status"] == "IN_PROCESS"
    r = record(deepa, "LOT-901", "25.004")
    assert r.json()["streak"] == 0
    r = record(deepa, "LOT-901", "25.028")
    assert r.json()["quarantine_triggered"] is False


# ---------------------------------------------------------------- void rules
def test_void_latest_with_reason_and_recompute(deepa, clock):
    create_lot(deepa, "LOT-901")
    r = record(deepa, "LOT-901", "25.028")
    insp_id = r.json()["reading"]["insp_id"]
    clock["now"] = clock["now"].replace(minute=15)  # +5 minutes
    v = deepa.post(
        f"/lots/LOT-901/readings/{insp_id}/void", json={"reason": "Typed 25.028 instead of 25.008?"}
    )
    assert v.status_code == 200, v.text
    assert v.json()["reading"]["voided"] is True
    assert v.json()["reading"]["void_reason"]
    assert v.json()["reading"]["voided_by"] == "Deepa"
    assert v.json()["streak"] == 0
    # Still present in history.
    readings = deepa.get("/lots/LOT-901").json()["readings"]
    assert len(readings) == 1 and readings[0]["voided"] is True
    # New reading starts streak fresh.
    assert record(deepa, "LOT-901", "25.028").json()["streak"] == 1


def test_void_validation_rules(deepa, vikram, clock):
    create_lot(deepa, "LOT-901")
    first = record(deepa, "LOT-901", "25.028").json()["reading"]["insp_id"]
    second = record(deepa, "LOT-901", "25.004").json()["reading"]["insp_id"]

    # Not latest.
    r = deepa.post(f"/lots/LOT-901/readings/{first}/void", json={"reason": "typo"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "NOT_LATEST_READING"

    # Empty reason.
    r = deepa.post(f"/lots/LOT-901/readings/{second}/void", json={"reason": "   "})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "REASON_REQUIRED"

    # Expired window.
    clock["now"] = clock["now"].replace(minute=25)  # 15 minutes after reading
    r = deepa.post(f"/lots/LOT-901/readings/{second}/void", json={"reason": "typo"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "VOID_WINDOW_EXPIRED"

    # quality_head can void any reading; an inspector cannot void another's.
    clock["now"] = clock["now"].replace(minute=11)
    r = record(vikram, "LOT-901", "25.004")
    vikram_insp = r.json()["reading"]["insp_id"]
    assert vikram.post(
        f"/lots/LOT-901/readings/{vikram_insp}/void", json={"reason": "typo"}
    ).status_code == 200
    r = record(vikram, "LOT-901", "25.004")
    vikram_insp2 = r.json()["reading"]["insp_id"]
    r = deepa.post(f"/lots/LOT-901/readings/{vikram_insp2}/void", json={"reason": "typo"})
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "FORBIDDEN"


def test_void_rejected_after_quarantine(deepa):
    create_lot(deepa, "LOT-901")
    record(deepa, "LOT-901", "25.028")
    latest = record(deepa, "LOT-901", "25.028").json()["reading"]["insp_id"]
    r = deepa.post(f"/lots/LOT-901/readings/{latest}/void", json={"reason": "typo"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "CONTAINMENT_REQUIRED"
    assert deepa.get("/lots/LOT-901").json()["status"] == "QUARANTINED"


# -------------------------------------------------------------- splits / cap
def test_split_rework_example_and_conservation(deepa):
    create_lot(deepa, "LOT-901", qty=100)
    r = split(deepa, "LOT-901", rework_qty=3)
    assert r.status_code == 200, r.text
    out = r.json()
    parent = out["parent"]
    child = out["children"][0]
    assert parent["in_process_qty"] == 97
    assert parent["status"] == "IN_PROCESS"
    assert parent["version"] == 2
    assert child["lot_id"] == "LOT-901-RW1"
    assert child["parent_id"] == "LOT-901"
    assert child["root_id"] == "LOT-901"
    assert child["original_qty"] == 3
    assert child["rework_qty"] == 3
    assert child["rework_cycle"] == 1
    assert child["status"] == "IN_REWORK"
    detail = deepa.get("/lots/LOT-901").json()
    assert detail["original_qty"] == (
        detail["in_process_qty"]
        + detail["good_qty"]
        + detail["rework_qty"]
        + detail["scrap_qty"]
        + sum(c["original_qty"] for c in detail["children"])
    )
    assert [c["lot_id"] for c in detail["children"]] == ["LOT-901-RW1"]
    assert [x["lot_id"] for x in detail["lineage"]] == ["LOT-901", "LOT-901-RW1"]


def test_split_good_scrap_and_full_split(deepa):
    create_lot(deepa, "LOT-901", qty=100)
    r = split(deepa, "LOT-901", good_qty=40, scrap_qty=10)
    assert r.status_code == 200, r.text
    children = {c["lot_id"]: c for c in r.json()["children"]}
    assert set(children) == {"LOT-901-A1", "LOT-901-S1"}
    assert children["LOT-901-A1"]["status"] == "IN_PROCESS"
    assert children["LOT-901-A1"]["good_qty"] == 40
    assert children["LOT-901-S1"]["status"] == "SCRAPPED"
    assert children["LOT-901-S1"]["dispatch_blocked"] is True
    assert r.json()["parent"]["in_process_qty"] == 50
    # Scrap child is terminal; never dispatchable.
    assert dispatch(deepa, "LOT-901-S1").json()["allowed"] is False
    assert record(deepa, "LOT-901-S1", "25.004").status_code == 409

    r = split(deepa, "LOT-901", good_qty=50)
    assert r.status_code == 200
    assert r.json()["parent"]["status"] == "CLOSED"
    assert r.json()["parent"]["in_process_qty"] == 0
    assert r.json()["parent"]["dispatch_blocked"] is True
    assert r.json()["children"][0]["lot_id"] == "LOT-901-A2"


def test_split_errors_and_optimistic_version(deepa):
    create_lot(deepa, "LOT-901", qty=100)
    assert split(deepa, "LOT-901").status_code == 422
    r = split(deepa, "LOT-901", good_qty=101)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "INSUFFICIENT_QUANTITY"
    r = split(deepa, "LOT-901", good_qty=10, expected_version=1)
    assert r.status_code == 200
    r = split(deepa, "LOT-901", good_qty=10, expected_version=1)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "STALE_VERSION"
    assert split(deepa, "NO-SUCH-LOT", good_qty=1).status_code == 404


def test_split_from_specific_bucket(deepa):
    create_lot(deepa, "LOT-901", qty=10)
    split(deepa, "LOT-901", good_qty=10)
    child = "LOT-901-A1"
    r = split(deepa, child, source_bucket="good", scrap_qty=4)
    assert r.status_code == 200, r.text
    assert r.json()["parent"]["good_qty"] == 6
    assert r.json()["children"][0]["lot_id"] == f"{child}-S1"
    # Insufficient in non-default bucket.
    r = split(deepa, child, source_bucket="in_process", good_qty=1)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "INSUFFICIENT_QUANTITY"


def test_rework_cap_and_forced_scrap(deepa):
    create_lot(deepa, "LOT-901", qty=5)
    assert split(deepa, "LOT-901", rework_qty=5).status_code == 200
    rw1 = "LOT-901-RW1"
    assert split(deepa, rw1, source_bucket="rework", rework_qty=5).status_code == 200
    rw2 = f"{rw1}-RW1"
    lot = deepa.get(f"/lots/{rw2}").json()
    assert lot["rework_cycle"] == 2
    assert lot["status"] == "IN_REWORK"

    r = split(deepa, rw2, source_bucket="rework", rework_qty=1)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "REWORK_CAP_REACHED"

    # Failed final inspection on cycle 2 forces terminal SCRAP, not quarantine.
    r = final(deepa, rw2, "FAIL")
    assert r.status_code == 200, r.text
    assert r.json()["forced_scrap"] is True
    assert r.json()["quarantine_triggered"] is False
    assert r.json()["lot"]["status"] == "SCRAPPED"
    assert r.json()["lot"]["scrap_qty"] == 5
    assert dispatch(deepa, rw2).json()["allowed"] is False
    assert split(deepa, rw2, source_bucket="scrap", scrap_qty=1).status_code == 409


# ------------------------------------------------------------ final inspect
def test_final_inspection_pass_releases(deepa):
    create_lot(deepa, "LOT-901", qty=100)
    split(deepa, "LOT-901", scrap_qty=10)
    # Parent still holds 90 in process; release it.
    r = final(deepa, "LOT-901", "PASS", "ok")
    assert r.status_code == 200, r.text
    lot = r.json()["lot"]
    assert lot["status"] == "RELEASED"
    assert lot["good_qty"] == 90
    assert lot["in_process_qty"] == 0
    assert lot["dispatch_blocked"] is False
    d = dispatch(deepa, "LOT-901").json()
    assert d["allowed"] is True
    assert d["reason"] == "released"
    # Readings rejected after release.
    assert record(deepa, "LOT-901", "25.004").status_code == 409


def test_final_inspection_fail_quarantines(deepa):
    create_lot(deepa, "LOT-901", qty=100)
    r = final(deepa, "LOT-901", "FAIL", "visual crack")
    assert r.status_code == 200, r.text
    assert r.json()["quarantine_triggered"] is True
    assert r.json()["lot"]["status"] == "QUARANTINED"
    assert dispatch(deepa, "LOT-901").json()["allowed"] is False


def test_final_inspection_pass_on_rework_lot(deepa):
    create_lot(deepa, "LOT-901", qty=10)
    split(deepa, "LOT-901", rework_qty=4)
    rw1 = "LOT-901-RW1"
    r = final(deepa, rw1, "PASS")
    assert r.status_code == 200
    assert r.json()["lot"]["status"] == "RELEASED"
    assert r.json()["lot"]["good_qty"] == 4
    assert r.json()["lot"]["rework_qty"] == 0
    assert dispatch(deepa, rw1).json()["allowed"] is True


# ---------------------------------------------------------- cascade / exempt
def test_quarantine_cascade_protects_released_sub_lot(deepa):
    create_lot(deepa, "LOT-901", qty=100)
    split(deepa, "LOT-901", good_qty=40, rework_qty=5)
    good_child = "LOT-901-A1"
    rw_child = "LOT-901-RW1"
    r = final(deepa, good_child, "PASS")
    assert r.status_code == 200
    assert dispatch(deepa, good_child).json()["allowed"] is True

    record(deepa, "LOT-901", "25.028")
    r = record(deepa, "LOT-901", "25.028")
    assert r.status_code == 201
    body = r.json()
    assert body["quarantine_triggered"] is True
    assert "LOT-901" in body["quarantined_lots"]
    assert rw_child in body["quarantined_lots"]
    assert good_child not in body["quarantined_lots"]
    assert body["released_exempt"] == [good_child]

    assert deepa.get("/lots/LOT-901").json()["status"] == "QUARANTINED"
    assert deepa.get(f"/lots/{rw_child}").json()["status"] == "QUARANTINED"
    assert deepa.get(f"/lots/{good_child}").json()["status"] == "RELEASED"
    assert dispatch(deepa, "LOT-901").json()["allowed"] is False
    assert dispatch(deepa, rw_child).json()["allowed"] is False
    assert dispatch(deepa, good_child).json()["allowed"] is True


def test_quarantine_trigger_on_child_quarantines_open_root_lineage(deepa):
    create_lot(deepa, "LOT-901", qty=100)
    split(deepa, "LOT-901", rework_qty=10)
    child = "LOT-901-RW1"
    record(deepa, child, "25.028")
    r = record(deepa, child, "25.028")
    assert r.status_code == 201
    assert set(r.json()["quarantined_lots"]) == {"LOT-901", child}
    assert deepa.get("/lots/LOT-901").json()["status"] == "QUARANTINED"
    assert deepa.get(f"/lots/{child}").json()["status"] == "QUARANTINED"


# ---------------------------------------------------------------- containment
def test_containment_signoff_flow(deepa, vikram, app):
    create_lot(deepa, "LOT-901", qty=100)
    record(deepa, "LOT-901", "25.028")
    record(deepa, "LOT-901", "25.028")
    assert deepa.get("/lots/LOT-901").json()["status"] == "QUARANTINED"

    r = contain(vikram, "LOT-901", 90, 5, 4)  # sum 99 != 100
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "ALLOCATION_MISMATCH"
    r = contain(vikram, "LOT-901", 90, 5, 5, note="  ")
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "NOTE_REQUIRED"
    # Not quarantined lot cannot be signed off.
    create_lot(deepa, "LOT-999", qty=10)
    r = contain(vikram, "LOT-999", 10, 0, 0)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "NOT_QUARANTINED"

    r = contain(vikram, "LOT-901", 90, 5, 5, note="100% sorted")
    assert r.status_code == 200, r.text
    body = r.json()
    lot = body["lot"]
    assert lot["status"] == "RELEASED"
    assert lot["good_qty"] == 90
    assert lot["dispatch_blocked"] is False
    assert lot["quarantine_reason"] is None
    kids = {c["lot_id"]: c for c in body["children"]}
    assert set(kids) == {"LOT-901-RW1", "LOT-901-S1"}
    assert kids["LOT-901-RW1"]["status"] == "IN_REWORK"
    assert kids["LOT-901-RW1"]["rework_cycle"] == 1
    assert kids["LOT-901-RW1"]["rework_qty"] == 5
    assert kids["LOT-901-S1"]["status"] == "SCRAPPED"
    assert kids["LOT-901-S1"]["scrap_qty"] == 5

    detail = deepa.get("/lots/LOT-901").json()
    assert detail["original_qty"] == (
        detail["good_qty"] + detail["in_process_qty"] + detail["rework_qty"]
        + detail["scrap_qty"] + sum(c["original_qty"] for c in detail["children"])
    )
    assert dispatch(vikram, "LOT-901").json()["allowed"] is True
    assert dispatch(vikram, "LOT-901-RW1").json()["allowed"] is False
    assert dispatch(vikram, "LOT-901-S1").json()["allowed"] is False

    db = sqlite_connect(app.state.service.db_path)
    actions = db.execute("SELECT * FROM containment_actions WHERE lot_id='LOT-901'").fetchall()
    db.close()
    assert len(actions) == 1
    assert actions[0][2] == "Vikram"


def test_containment_respects_rework_cap(deepa, vikram):
    create_lot(deepa, "LOT-901", qty=5)
    split(deepa, "LOT-901", rework_qty=5)
    rw1 = "LOT-901-RW1"
    split(deepa, rw1, source_bucket="rework", rework_qty=5)
    rw2 = f"{rw1}-RW1"
    record(deepa, rw2, "25.028")
    record(deepa, rw2, "25.028")
    assert deepa.get(f"/lots/{rw2}").json()["status"] == "QUARANTINED"
    r = contain(vikram, rw2, 0, 1, 4)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "REWORK_CAP_REACHED"
    r = contain(vikram, rw2, 0, 0, 5)
    assert r.status_code == 200, r.text
    assert r.json()["lot"]["status"] == "CLOSED"
    assert r.json()["lot"]["dispatch_blocked"] is True
    assert r.json()["children"][0]["status"] == "SCRAPPED"
    assert dispatch(vikram, rw2).json()["allowed"] is False


# -------------------------------------------------------------- dispatch gate
def test_dispatch_gate_unknown_open_released_and_fail_closed(deepa, app):
    create_lot(deepa, "LOT-901", qty=10)
    r = dispatch(deepa, "DOES-NOT-EXIST")
    assert r.status_code == 200
    assert r.json() == {
        "lot_id": "DOES-NOT-EXIST",
        "allowed": False,
        "status": "UNKNOWN",
        "reason": "unknown_lot",
    }
    r = dispatch(deepa, "LOT-901")
    assert r.status_code == 200
    assert r.json()["allowed"] is False
    assert r.json()["reason"] == "not_released"

    final(deepa, "LOT-901", "PASS")
    assert dispatch(deepa, "LOT-901").json()["allowed"] is True

    # Explicit misconfiguration / cache failure must fail closed with 503.
    service = app.state.service
    service.dispatch_cache = None
    r = dispatch(deepa, "LOT-901")
    assert r.status_code == 503
    assert r.json()["allowed"] is False
    assert r.json()["reason"] == "service_unavailable"
    service._cache_ok = False
    service.dispatch_cache = {}
    r = dispatch(deepa, "LOT-901")
    assert r.status_code == 503
    assert r.json()["allowed"] is False
    service.rebuild_dispatch_cache()
    assert dispatch(deepa, "LOT-901").json()["allowed"] is True


def test_dispatch_latency_budget(deepa):
    import time

    create_lot(deepa, "LOT-901", qty=10)
    final(deepa, "LOT-901", "PASS")
    headers = {"X-API-Key": "test-scanner-key"}
    # Warm up.
    for _ in range(5):
        assert deepa.get("/dispatch/check/LOT-901", headers=headers).json()["allowed"] is True
    start = time.perf_counter()
    for _ in range(100):
        r = deepa.get("/dispatch/check/LOT-901", headers=headers)
        assert r.status_code == 200 and r.json()["allowed"] is True
    avg = (time.perf_counter() - start) / 100
    assert avg < 0.05, f"Average dispatch check latency {avg * 1000:.2f} ms exceeds 50 ms"


# ------------------------------------------------------------------ audit log
def test_audit_events_recorded(deepa, vikram, app):
    create_lot(deepa, "LOT-901", qty=10)
    r = record(deepa, "LOT-901", "25.028")
    insp_id = r.json()["reading"]["insp_id"]
    deepa.post(f"/lots/LOT-901/readings/{insp_id}/void", json={"reason": "typo"})
    split(deepa, "LOT-901", rework_qty=3)
    record(deepa, "LOT-901", "25.028")
    record(deepa, "LOT-901", "25.028")
    contain(vikram, "LOT-901", 4, 0, 3)
    conn = sqlite_connect(app.state.service.db_path)
    try:
        events = [r[0] for r in conn.execute("SELECT event_type FROM events ORDER BY id")]
    finally:
        conn.close()
    for expected in (
        "lot_created",
        "reading_recorded",
        "reading_voided",
        "lot_split",
        "quarantine_triggered",
        "containment_signoff",
    ):
        assert expected in events
