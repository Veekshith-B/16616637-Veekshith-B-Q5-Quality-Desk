# Design — Quality Inspection & Scrap Containment Desk

Reference: `Q5 Quality Desk Candidate Brief.pdf` (Unit-2, LAN-only, port `:8080`).

## 1. Goal & Scope

Build a small, reliable vertical slice for one plant desk:

- scan/enter a production lot and a measured value, get an automatic **PASS / REWORK / SCRAP** decision from the part specification;
- split lots into good, rework, and scrap children while conserving every part;
- auto-quarantine a lot lineage on **2 consecutive SCRAP readings** or a **FAILED final inspection**;
- let a **Quality Head** sign off a 100% containment sort before anything is released;
- answer `GET /dispatch/check/{lot_id}` in **<50 ms**, **fail-closed**.

One single-process Python 3.12 + FastAPI + SQLite (WAL) service serves both the JSON API and a minimal HTML/JS UI on `0.0.0.0:8080`. No external services, no message queue, no Docker requirement.

## 2. Resolving the Stakeholder Conflicts

| Conflict | Decision |
|---|---|
| **Vikram** wants the whole remaining lot quarantined; **Sanjay** wants an already-verified good sub-lot to ship. | Quarantine applies to the **root lineage's open lots** (root + all descendants in `IN_PROCESS` / `IN_REWORK`). Descendants already `RELEASED` before the trigger remain dispatchable and are recorded in the quarantine event for traceability. |
| **Sanjay** wants typos voided; **Vikram** fears erased scrap readings. | Readings are **append-only**. An inspector may void only the **latest active reading**, within **10 minutes**, and only while the lot is **not quarantined**, with a mandatory reason. The reading remains in history, is excluded from classification/streak, and the streak is recomputed. Once quarantined, a void cannot release a lot; only Quality Head containment sign-off can. |
| **Deepa** needs fast rework splits; **Vikram** enforces conservation and the rework cap. | Split requests run in one serialized transaction, validate the conservation equation before commit, and reject over-splitting. A rework child gets `rework_cycle = parent + 1`; a value above 2 is rejected and the parts must go to `SCRAP`. |

## 3. Data Model

- **part_specs** — seeded from the brief: `part_no`, `description`, `nominal`, `tol_low`, `tol_high`, `rework_low`, `rework_high`, `rework_method`.
- **lots** — `lot_id` (PK), `root_id`, `parent_id`, `part_no`, `machine`, `original_qty`, `in_process_qty`, `good_qty`, `rework_qty`, `scrap_qty`, `rework_cycle`, `status`, `dispatch_blocked`, `version`, timestamps.
- **readings** — `insp_id` (PK), `lot_id`, `sample_no`, `measured_mm` (stored as exact decimal text/numeric), `inspector`, `ts`, `classification`, `voided`, `void_reason`, `voided_by`, `voided_at`.
- **events / audit** — append-only log of readings, voids, splits, final inspections, quarantine triggers, containment sign-offs, and dispatch-check denials/allows (bounded/sampled if noisy).
- **containment_actions** — quarantine lot, Quality Head, sort counts, note, timestamp.

**State machine:** `IN_PROCESS → REWORK → RELEASED`, with `QUARANTINED` reachable from open states and `SCRAPPED` terminal. `CLOSED` marks a fully split parent. Only `RELEASED`, unblocked lots are dispatchable.

**Classification bounds (inclusive, exact decimal):**

| Part | PASS | REWORK | SCRAP |
|---|---|---|---|
| PN-20417 | 24.985 – 25.015 | 24.960 – 24.984 | < 24.960 or > 25.015 |
| PN-20533 | 41.980 – 42.020 | 42.021 – 42.080 | < 41.980 or > 42.080 |
| PN-20901 (flatness) | 0.000 – 0.030 | 0.031 – 0.060 | > 0.060 |

**Conservation invariant (checked in every transaction):**

```
original_qty == in_process_qty + good_qty + rework_qty + scrap_qty
                + SUM(direct children.original_qty)
```

For a leaf lot the child sum is zero, giving the brief's exact equation. A split moves quantity out of a parent bucket into new child lot(s); nothing is created or lost. All mutations use SQLite `BEGIN IMMEDIATE` (single writer), non-negative `CHECK`s, and optimistic `version` checks; concurrent splits serialize and a stale/over-split request returns `409`.

## 4. Key Flows

1. **Record reading** (`inspector`/`quality_head`): look up lot and spec, classify exact decimal, append reading, count trailing active `SCRAP` readings. Two in a row on an open lot triggers quarantine. Final `FAIL` also triggers quarantine. Readings on `QUARANTINED`, `RELEASED`, or `SCRAPPED` lots are rejected.
2. **Void reading**: conditions above; audit both the original reading and the void; recompute streak. `PASS`/`REWORK` readings break the SCRAP streak.
3. **Split lot**: choose source bucket and child disposition quantities (e.g. take 3 rework parts from `LOT-901` in-process → `LOT-901-RW1`, parent keeps 97). Child IDs are deterministic (`-A` good, `-RW{n}` rework, `-S{n}` scrap). Scrap children are terminal; rework children increment the cycle.
4. **Final inspection**: `PASS` releases the lot's remaining good quantity when it is not quarantined; `FAIL` quarantines the root lineage's open lots.
5. **Quarantine trigger**: mark root and all open descendants `QUARANTINED` and `dispatch_blocked = true` in one transaction; record trigger lot and reason; update dispatch cache. Already `RELEASED` lots are untouched.
6. **Containment sign-off** (`quality_head` only): submit sort counts `(good_qty, rework_qty, scrap_qty)` that equal the lot's held quantity; conservation and rework cap are enforced; good quantity becomes a released lot/child, rework becomes a rework child, scrap becomes terminal scrap. Clears the block for released output.
7. **Dispatch check** (`GET /dispatch/check/{lot_id}`, API-key auth, read-only): served from an **in-memory map** (`lot_id → {allowed, status, reason}`) rebuilt at startup and updated after each committed mutation. Allowed only when status is `RELEASED` and not blocked. Unknown lot, missing cache, ambiguous state, or any internal error returns `allowed: false` (fail-closed) with HTTP 200 for a decision or 503 on service error; latency is O(1), well under 50 ms and independent of write load. Single-process assumption keeps the cache coherent.

## 5. API & Auth (concise)

- `POST /auth/login` (PIN) → session cookie; seeded users: Deepa `1111` inspector, Sanjay `2222` production_lead, Vikram `3333` quality_head. Dispatch scanner uses read-only `X-API-Key`.
- `POST /lots`, `GET /lots`, `GET /lots/{id}` (buckets, readings, lineage)
- `POST /lots/{id}/readings`, `POST /lots/{id}/readings/{insp_id}/void`, `POST /lots/{id}/final-inspection`
- `POST /lots/{id}/split`, `POST /lots/{id}/containment`
- `GET /dispatch/check/{lot_id}`
- Minimal UI: PIN login, lot list/detail, reading form with instant verdict, void-with-reason, split form, final inspection, containment sign-off.

Permissions: inspector records/voids readings, runs final inspection, splits; production_lead views and splits; quality_head does all of the above plus containment sign-off; scanner only reads dispatch checks.

## 6. Reliability, Safety, and Tests

- Measurements use decimal arithmetic, never binary floats.
- Every state change and dispatch-cache update happen in a fixed order: validate → DB transaction/commit → cache update; if cache update fails, mark the lot blocked until restart/reload.
- Audit records are append-only; quarantines are never silently edited.
- Tests: spec boundaries, consecutive-scrap trigger, void rules, concurrent-split conservation, rework cap, lineage cascade, containment release, dispatch fail-closed and latency budget.

## 7. Out of Scope (for the 90-minute slice)

ERP/MES integration, label printing, multi-process scaling, cloud auth/SSO, historical analytics, offline scanner app, user administration, and Docker packaging (optional and only if time allows). Exact assumptions and edge-case interpretations are in `ASSUMPTIONS.md`.
