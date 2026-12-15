# Assumptions & Interpretations

These assumptions fill gaps in the brief and stakeholder notes. Anything here is easy to change before implementation.

## 1. Runtime & Deployment

- Single-process Python 3.12 + FastAPI + SQLite (WAL) service bound to `0.0.0.0:8080`; Docker is optional and not planned.
- SQLite is the system of record. Single-writer `BEGIN IMMEDIATE` transactions serialize splits/mutations; the in-memory dispatch map is valid only because there is one server process.
- LAN-only HTTP; TLS, SSO, and internet hardening are out of scope.
- Default PINs and dispatch API key come from seed/config (PINs from the brief; the API key can be overridden by env var).

## 2. Measurements & Classification

- Readings are **sample** measurements. Recording a reading classifies that sample and updates the scrap streak; it does **not** automatically change part-count buckets. Operators change counts through splits, final inspection, or containment sort.
- Bound checks are inclusive with exact decimal math. Per the brief's table:
  - PN-20417: PASS 24.985–25.015; REWORK 24.960–24.984; otherwise SCRAP.
  - PN-20533: PASS 41.980–42.020; REWORK 42.021–42.080; SCRAP below 41.980 or above 42.080. The brief only states `< 41.980`; values above the rework band are assumed unrecoverable SCRAP.
  - PN-20901 flatness: PASS 0.000–0.030; REWORK 0.031–0.060; SCRAP above 0.060. Negative flatness is rejected as invalid input rather than classified.
- Non-numeric, negative (except invalid flatness), or empty values are rejected.
- **Obvious-typo guard:** a numeric value is flagged as an outlier needing explicit confirmation when it is non-positive (where not allowed) or more than 10× the allowed tolerance band away from nominal (e.g. `250.04` for a 25 mm bore). The warning is advisory; if confirmed, the reading is stored and classified normally — the system never silently drops or changes a reading.

## 3. Scrap Streak, Voiding, and Quarantine

- "2 consecutive SCRAP readings" means the last two **active (non-voided)** readings on a lot, ordered by recording sequence/time, are both SCRAP. A PASS or REWORK reading resets the streak. Readings on a lot are not deleted.
- **Void rules:** the inspector who recorded the reading (or quality_head) may void the latest active reading only if (a) the lot is not `QUARANTINED`, (b) it was recorded within the last 10 minutes, and (c) a non-empty reason is supplied. Voiding is an append-only audit event; the original reading stays visible as voided. If the void would change a state after quarantine, it is rejected — containment sign-off is required. This prevents silent erasure of genuine scrap while allowing genuine fat-finger correction.
- Readings and final inspections are rejected on `QUARANTINED`, `RELEASED`, `SCRAPPED`, or closed lots.
- **Quarantine scope:** triggering on any lot quarantines its entire root lineage (root + all descendants) that is currently open (`IN_PROCESS` or `IN_REWORK`). Descendants already `RELEASED` before the trigger remain shippable (Sanjay's packed good sub-lot) and are listed in the audit event. Already shipped parts are not recalled by this system.
- **Final inspection:** `PASS` releases the lot's remaining quantity only if it is not quarantined; `FAIL` triggers the same quarantine as two consecutive scrap readings. Inspectors and quality_head may record final inspection results.
- Quality Head containment sign-off is the only way to release quarantined inventory. The sign-off must allocate the full held quantity into good/rework/scrap counts; the rework cap still applies, and any excess must be scrapped.

## 4. Quantities, Splits, and Rework

- Quantities are positive integers. A parent lot keeps its immutable `original_qty`; its current buckets plus direct children's `original_qty` must always equal that original quantity.
- Initially a new lot has all quantity in `in_process`; split creates child lots for the requested good/rework/scrap quantities out of the parent's source bucket. Parent remainder stays in the parent.
- **Rework cycle:** original lots start at cycle 0. A rework child gets `parent.rework_cycle + 1`. Creating a rework child beyond cycle 2 is rejected; the available parts must be disposed as `SCRAP`. A failed cycle-2 rework therefore becomes terminal scrap.
- A fully split parent has zero buckets and becomes `CLOSED`; all of its parts live in children.
- IDs are deterministic per parent (`-A`, `-RW1`, `-RW2`, `-S1`, …); the exact suffix scheme may be adjusted for uniqueness, with the example `LOT-901-RW1` preserved.

## 5. Status & Dispatch Gate

- Statuses used: `IN_PROCESS`, `IN_REWORK`, `QUARANTINED`, `RELEASED`, `SCRAPPED`, `CLOSED`.
- Only a lot whose own status is `RELEASED` and whose `dispatch_blocked` flag is false is allowed. `IN_PROCESS`/`IN_REWORK` means not yet verified → deny; `QUARANTINED` → deny; `SCRAPPED`/`CLOSED` → deny; unknown lot → deny.
- `GET /dispatch/check/{lot_id}` requires the scanner API key and is read-only. Responses are JSON with an explicit `allowed` boolean; any missing cache, exception, timeout fallback, or ambiguous state denies. HTTP 200 carries a decision; service unavailability returns 503 with `allowed: false` so the scanner fails closed.
- The dispatch map is O(1) in memory and refreshed after each commit; latency target is <50 ms even under write load. Multi-worker deployment is out of scope because it would require cache invalidation.
- A dispatched lot is not automatically marked `SHIPPED` in the 90-minute slice; recording shipment is out of scope. If added, it would be a terminal status.

## 6. Roles & Data

- Roles: `inspector` (Deepa) — record/void readings, final inspection, splits; `production_lead` (Sanjay) — view lots/lineage and splits; `quality_head` (Vikram) — all inspector actions plus containment sign-off; `dispatch_scanner` — dispatch check only, via API key.
- Server timestamps are ISO-8601 with timezone; sample numbers are auto-incremented per lot if omitted.
- Part specifications are seeded from the brief. Sample lots `LOT-901` and `LOT-902` can be created by a seed script for demos; sample readings in the brief are treated as illustrations, not automatically imported with contradictory statuses.
- No payments, customers, machines telemetry, label printing, or ERP integration exist in this slice. The UI is intentionally minimal (one page/dashboard plus lot detail) to fit the 90-minute budget.
