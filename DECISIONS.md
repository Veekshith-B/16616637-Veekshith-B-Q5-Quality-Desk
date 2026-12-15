# Decisions

This log reflects what is actually implemented in this repository as of commit `620189d` (frontend added) on top of `971649c` (backend) and `8df33fc` (git ignore). No unaffected capabilities are claimed here.

## Summary

### What works

- **Database** — SQLite in WAL mode with `part_specs`, `lots`, `readings`, `events`, `containment_actions`, and `counters` tables, check constraints, indexes, and seeded part specifications (`PN-20417`, `PN-20533`, `PN-20901`).
- **Authentication and roles** — PIN login for Deepa (`1111`, inspector), Sanjay (`2222`, production_lead), and Vikram (`3333`, quality_head); HttpOnly session cookie plus optional Bearer token; `GET /dispatch/check/{lot_id}` requires `X-API-Key` (default `dispatch-scanner-key`, override with `DISPATCH_API_KEY`). Role permissions are enforced on every protected endpoint and rechecked for void ownership and containment sign-off.
- **Lot management** — create/list/get lots with immutable `original_qty`, quantity buckets (`in_process_qty`, `good_qty`, `rework_qty`, `scrap_qty`), statuses, `root_id`/`parent_id` genealogy, version, and dispatch block flag.
- **Readings** — exact decimal parsing, inclusive spec-bound classification into PASS/REWORK/SCRAP, outlier confirmation (`confirm_outlier=true`) when a value is more than 10× the pass band away from nominal, append-only reading history, auto-increment sample numbers, and 2-consecutive-scrap detection using active non-voided readings.
- **Voiding** — only the latest active reading, within 10 minutes, with a non-empty reason, only while the lot is open/not quarantined, and only by its inspector (or any quality_head). The reading remains in history as voided; the streak is recomputed.
- **Quarantine and containment** — 2 consecutive SCRAP readings or a failed final inspection quarantines open lots (`IN_PROCESS`/`IN_REWORK`) across the root lineage; already `RELEASED` lots in the lineage are exempt and reported in the response/audit event. Quality Head containment sign-off requires sort counts equal to held quantity, enforces the rework cap, releases good quantity in the parent lot, creates rework/scrap child lots, records a `containment_actions` row and audit event.
- **Splits and conservation** — split from a selected source bucket into good/rework/scrap child lots with deterministic IDs (`-A1`, `-RW1`, `-S1`, …), rework cycle increment (`parent + 1`), rework cap at 2, full-split parent becomes `CLOSED`, and the equation `original_qty = in_process + good + rework + scrap + SUM(direct children.original_qty)` is verified inside the write transaction.
- **Final inspection** — PASS converts in-process/rework buckets to good and sets `RELEASED` when the lot is not quarantined; FAIL quarantines open root-lineage lots; FAIL on cycle-2 rework forces terminal `SCRAPPED` instead of quarantine.
- **Concurrency** — write transactions use `BEGIN IMMEDIATE`, optimistic `expected_version` checks return `409 STALE_VERSION`, and an in-process mutation lock serializes commit + dispatch-cache refresh. Concurrent split tests confirm conservation and that stale/over-splitting requests are rejected.
- **Dispatch gate** — `GET /dispatch/check/{lot_id}` reads an in-memory decision map, rebuilt at startup and refreshed after committed mutations. Allowed only for own status `RELEASED` with `dispatch_blocked = 0`; unknown lot, quarantined/open/scrapped/closed lot, missing/invalid key, or unavailable cache denies. Cache failure returns HTTP `503` with `allowed: false`; invalid key returns `401` with `allowed: false`. Observed server-side check was about 2 ms on a local smoke run and 14–15 ms browser round trip in the UI tool.
- **Audit data** — events are appended for lot creation, readings, voids, splits, final inspection, quarantine triggers, forced scrap, and containment sign-off; containment actions are stored separately.
- **Frontend** — dependency-free HTML/CSS/JS SPA served by FastAPI at `/` with assets at `/static/*`: PIN login, dashboard (stats, search, status filter, dispatch badges, create-lot modal), lot detail (quantity summary, conservation note, reading entry with outlier confirmation, final inspection, split form with live preview, containment form with live allocation validation, void modal, readings table, child-lot cards, lineage tree), and a Dispatch Gate page that calls the real endpoint and shows allow/deny + latency. Responsive layout for narrower viewports.
- **Tests and verification** — `py -3.11 -m pytest -q` passes **62 tests** (domain, API, concurrency, frontend asset serving). `node --check static/app.js` passes. Manual Chromium browser run covered login, create lot, PASS/SCRAP readings, outlier warning/confirmation, split, quarantine, containment sign-off, void, final PASS release, route refresh, and dispatch allow/deny; final browser console was free of errors apart from the expected initial unauthenticated `/auth/me` 401 resource log.

### What partly works / known limitations

- **Frontend automated coverage** — frontend interaction was tested manually through the browser tool, not by an automated SPA test suite. The committed frontend tests only check that `/`, CSS, JS, and referenced static assets are served and that API auth remains enforced.
- **Audit visibility** — events and containment actions are written to SQLite and checked in tests, but there is no API endpoint or UI screen to view them.
- **Dispatch gate granularity** — the gate is lot-level and does not return shippable quantity or validate partial shipment quantities; a released parent lot with rework/scrap child lots reports `allowed: true`.
- **Single-process assumption** — the dispatch cache is in-process memory. Multiple Uvicorn workers or processes would have inconsistent caches; no shared cache/invalidation exists.
- **Session storage** — sessions live in server memory (8-hour TTL) and are lost on restart; there is no persistent session store.
- **Test warning** — pytest emits one `StarletteDeprecationWarning` about `httpx`/TestClient; all tests still pass.
- **Browser login console noise** — the unauthenticated startup probe `GET /auth/me` returns 401 by design, which Chromium logs as a failed resource request on the login screen.
- **Outlier threshold** — implemented as more than 10× the pass-band width away from nominal; this is a heuristic assumption, not a plant-approved rule.
- **Runtime version** — implementation and tests ran on Python 3.11 because Python 3.12 was not available in this environment; `DESIGN.md` originally said Python 3.12. README now states 3.11+.

### What I did not do

- No shipping/dispatch confirmation action or terminal `SHIPPED` status; the gate only answers the check request.
- No partial-shipment quantity handling, label printing, ERP/MES integration, machine telemetry, analytics dashboard, or offline scanner app.
- No dispatch-check logging in the audit events table (the gate is read-only and cache-backed for speed).
- No user administration, PIN changing, password hashing, SSO/TLS, or multi-tenant support.
- No Docker/Compose packaging; the app runs directly with Uvicorn.
- No frontend build tooling or external CDN dependencies.
- No automated end-to-end browser test files or JS unit tests in the repository.
- No separate `PROMPTS.md` or hand-written final submission write-up has been created in this repo as part of these steps.

## Architecture Decision Records

### ADR-01 — Python + FastAPI + SQLite + vanilla JS, single process

- **Decision:** One FastAPI process serves the JSON API and static frontend; SQLite is the only datastore; frontend is plain HTML/CSS/JS.
- **Alternatives:** Node/React frontend with separate server; Postgres; Dockerised multi-service stack.
- **Why:** LAN-only, single-plant desk, 90-minute vertical-slice brief, offline operation, minimal moving parts. Static files avoid a build pipeline and node_modules.
- **Revisit if:** multiple app instances, heavier write volume, or a richer frontend requiring component tooling is needed.

### ADR-02 — Immutable original quantity plus bucket columns and child-lot sum

- **Decision:** Each lot stores `original_qty` and its current own buckets; direct children hold their own `original_qty`. Conservation is enforced as `original_qty = in_process + good + rework + scrap + SUM(children.original_qty)`, verified inside each write transaction.
- **Alternatives:** Event-sourced quantity ledger; serialized individual part records; single global inventory table.
- **Why:** Directly matches the brief's conservation law, makes split arithmetic explicit, and is easy to test without an event-replay engine.
- **Revisit if:** part-level traceability or historical quantity snapshots per event are required.

### ADR-03 — Serialized writers, optimistic versions, checked conservation

- **Decision:** All mutations use SQLite `BEGIN IMMEDIATE` in a per-request connection, a service-level `RLock` serializes mutation + post-commit cache refresh, and split/void accept optional `expected_version` (mismatch returns `409 STALE_VERSION`). Quantity checks reject over-splits with `409 INSUFFICIENT_QUANTITY`.
- **Alternatives:** Rely only on SQLite locking without an app lock; optimistic locking only; Postgres row locks.
- **Why:** SQLite allows one writer; serializing mutation and cache update avoids a stale-cache interleaving between concurrent commits. Tests cover two concurrent splits and concurrent readings triggering quarantine.
- **Revisit if:** moving to multi-process or concurrent write-heavy deployment.

### ADR-04 — Quarantine scope: root lineage open lots, released lots exempt

- **Decision:** Triggering quarantine marks all `IN_PROCESS`/`IN_REWORK` lots sharing the root as `QUARANTINED` and `dispatch_blocked = 1`; lots already `RELEASED` before the trigger keep their status/dispatchability and are recorded as `released_exempt`.
- **Alternatives:** Quarantine only the triggering lot; quarantine all descendants including released ones; cascade only downward.
- **Why:** Resolves Vikram's containment demand against Sanjay's already-verified packed sub-lot scenario while keeping traceability in the response and audit event.
- **Revisit if:** quality policy requires recalling/re-quarantining released lots or quarantining only one branch.

### ADR-05 — Append-only readings, outlier confirmation, restricted voiding

- **Decision:** Readings are never deleted or edited in place. Suspicious values beyond 10× the pass-band from nominal require `confirm_outlier=true`; if confirmed they save and classify normally. Voiding is limited to the latest active reading, within 10 minutes, with a mandatory reason, only while the lot is open and not quarantined; inspector can void only their own reading, quality_head can void any.
- **Alternatives:** Allow inspectors to delete/edit any reading; let the UI silently ignore implausible values; require Quality Head approval for every void.
- **Why:** Handles the `250.04` typo case without letting an inspector erase a genuine scrap reading after quarantine; full history and audit trail remain.
- **Revisit if:** plant policy changes the outlier rule, void window, or approval workflow.

### ADR-06 — Exact decimal classification and assumed upper scrap bound for PN-20533

- **Decision:** Measurements are parsed and compared as `Decimal`, stored as formatted decimal text, returned as strings, and classified with inclusive bounds. `PN-20533` values above `42.080` are treated as SCRAP even though the brief only explicitly states `< 41.980` as auto-scrap; negative values are rejected as invalid input.
- **Alternatives:** JavaScript/Python binary floats; rounding to fixed decimals; leaving values above the rework band unclassified.
- **Why:** Avoids floating-point errors around tolerance boundaries and guarantees every accepted value gets a disposition.
- **Revisit if:** the quality lab publishes a different rule for oversize values or additional parts.

### ADR-07 — Rework cycle counting and cycle-2 failure handling

- **Decision:** A rework child gets `parent.rework_cycle + 1`; child creation/containment requesting rework above cycle 2 is rejected (`REWORK_CAP_REACHED`). A failed final inspection on a cycle-2 rework lot forces that lot to terminal `SCRAPPED` rather than quarantine; quarantine from two scrap readings can still be resolved by containment only without assigning further rework.
- **Alternatives:** Count rework passes per inspection attempt; quarantine cycle-2 failures like other lots; silently convert requested third rework into scrap.
- **Why:** Implements “after 2 failed reworks, force SCRAP” deterministically with simple integer state.
- **Revisit if:** the business defines a rework cycle differently (e.g. per part serial or original lot).

### ADR-08 — Containment release keeps good quantity in the parent lot

- **Decision:** Quality Head sign-off allocates the quarantined lot's full held quantity; `good_qty` stays in the parent, which becomes `RELEASED` (or `CLOSED` if zero good), while `rework_qty` and `scrap_qty` create child lots. Existing quarantined children are handled separately. Quarantine metadata on the resolved parent is cleared; history is in `events`/`containment_actions`.
- **Alternatives:** Always create a separate good child and close the parent; adjust original quantities in place.
- **Why:** Keeps the fix local, preserves conservation, and avoids an extra release step/lot ID.
- **Revisit if:** shipping must track quantities per child rather than lot-level status.

### ADR-09 — In-memory dispatch cache with fail-closed responses

- **Decision:** Keep `lot_id -> {allowed, status, reason}` in a dict rebuilt on startup and updated after every committed mutation. Dispatch check never writes to SQLite; unavailable cache raises and endpoint returns HTTP `503` with `allowed: false`; bad/missing key returns `401` with `allowed: false`; unknown lots return `200` with `allowed: false`.
- **Alternatives:** Query SQLite per check; cache in Redis; write dispatch checks to audit DB table.
- **Why:** Meets the <50 ms latency goal independent of write load with minimal infrastructure. Fail-closed behavior is explicit and tested.
- **Revisit if:** multiple server processes/workers are required, or dispatch checks must be persisted to the audit table.

### ADR-10 — Role model and auth implementation

- **Decision:** Roles are fixed in service configuration (`inspector`, `production_lead`, `quality_head`), all three staff roles can create lots; inspector/quality_head can record/void readings and final inspection; all three staff roles can split; only quality_head can sign containment. Scanner is API-key-only and cannot access staff endpoints. PINs are seeded constants from the brief; sessions use random tokens in server memory, sent as HttpOnly SameSite=Lax cookie and accepted as Bearer.
- **Alternatives:** Database users with hashed passwords, JWT, API keys for all actions, production_lead blocked from lot creation.
- **Why:** Fits the brief's fixed named users and demo PINs; minimal code and easy manual testing.
- **Revisit if:** real user management, audit-grade auth, or production security is required.

### ADR-11 — Hash routing, single-file vanilla SPA, no frontend build

- **Decision:** `static/index.html` + `static/styles.css` + `static/app.js`; views managed by `location.hash` (`#/`, `#/lots/<id>`, `#/dispatch`); FastAPI serves `/` via `FileResponse` and `/static` via `StaticFiles`; no inline event handlers, no external fonts/CDNs, all rendered data escaped.
- **Alternatives:** React/Vite app, server-rendered Jinja templates, separate dev server.
- **Why:** Simple, offline-friendly, no install/build step for plant LAN, and supports deep-link refresh through hash routing. Backend change limited to static serving.
- **Revisit if:** frontend grows substantially or needs automated component testing.

### ADR-12 — Demo seeding and empty-state behavior

- **Decision:** `python -m app.seed` creates `LOT-901` (`PN-20417`, `M05`, qty 100) and `LOT-902` (`PN-20533`, `M09`, qty 50) without sample readings; seed is idempotent for existing lot IDs (`LOT_EXISTS` ignored). The UI shows an empty state and a create-lot modal if no lots exist.
- **Alternatives:** Preload brief sample readings automatically; seed on app startup.
- **Why:** Avoids contradictory sample state from the brief and keeps production startup empty/clean; one command gives demo data when wanted.
- **Revisit if:** an evaluator expects sample lots automatically on first launch.

## Where the AI was wrong and how I caught it

1. **Broken HTML `pattern` regex under Chromium's `v` flag** — The create-lot input used `pattern="[A-Za-z0-9][A-Za-z0-9_-]{1,63}"`. Browser testing showed a console `SyntaxError: Invalid regular expression ... Invalid character in character class` because the hyphen was unescaped. Fixed by escaping it as `\\-` in the rendered HTML pattern; browser console then stayed clean.
2. **Stale page title after login** — The tab title remained `Sign in — Quality Desk` on dashboard/lot views. Caught with browser `evaluate`/screenshot and fixed by setting titles in `showMain`, `loadDashboard`, `loadLot`, and `renderDispatch`.
3. **Child lot card cramped wrapping** — A screenshot after quarantine showed `LOT-901-RW1` wrapping character-by-character next to the status badge. Fixed by widening the child grid (`minmax(230px, 1fr)`), allowing top-row wrap, and preventing the ID from shrinking.
4. **Wrong test expectation for void ownership** — First `pytest` run failed one test because the test expected Deepa to void Vikram's reading. The backend correctly returned `403 FORBIDDEN`; the test was fixed to verify quality_head can void their own reading and inspector gets 403 for someone else's reading. The pattern issue above was found later during live browser testing, not by pytest.
5. **Wrong test expectation for containment** — An early auth/role test expected a non-quarantined lot to accept containment sign-off; the backend correctly returned `409 NOT_QUARANTINED`. The test was corrected to assert that result alongside `403` for an inspector.
6. **Generated `__pycache__` files committed** — After the backend commit, tracked `.pyc` files were noticed in the commit output. Removed them from git and disk, added `.gitignore` for Python caches/databases, and committed the cleanup separately.
7. **Commit/cache refresh race caught during concurrency review** — After the first backend draft, the transaction commit and dispatch-cache refresh happened outside any shared application lock, so two concurrent writers could in theory refresh the cache out of order. Added the `_serialized` mutation lock around every mutating service method and re-ran the concurrency tests, which pass.
