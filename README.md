# Quality Inspection & Scrap Containment Desk — Unit-2

LAN-only inspection, containment, and dispatch-gate application for the Q5 candidate brief. The backend is Python + FastAPI + SQLite; the frontend is a dependency-free HTML/CSS/JS single-page app served by the same process.

## Run locally

Requires Python 3.11+ (developed and tested on Python 3.11).

```bash
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 0.0.0.0 --port 8080
```

Open <http://localhost:8080>.

Optional demo lots (`LOT-901`, `LOT-902`):

```bash
python -m app.seed
```

Environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `DESK_DB` | `data/desk.db` | SQLite database file (created automatically, WAL mode) |
| `DISPATCH_API_KEY` | `dispatch-scanner-key` | Read-only API key for `GET /dispatch/check/{lot_id}` |

## Demo users

| User | PIN | Role | UI abilities |
|---|---|---|---|
| Deepa | `1111` | `inspector` | Record/void readings, final inspection, split lots |
| Sanjay | `2222` | `production_lead` | View lots, split lots |
| Vikram | `3333` | `quality_head` | All inspector actions + containment sign-off |
| Dispatch scanner | `X-API-Key: dispatch-scanner-key` | read-only | `GET /dispatch/check/{lot_id}` only |

Part specifications (`PN-20417`, `PN-20533`, `PN-20901`) are seeded automatically with the database.

## What the app does

- **Dashboard** — lot summary, search/status filters, create-lot form, dispatch eligibility badges.
- **Lot detail** — quantity buckets and conservation check, reading entry with instant PASS/REWORK/SCRAP verdict and outlier confirmation, append-only voiding with reason, final inspection, split into good/rework/scrap child lots, child-lot cards, and lineage tree.
- **Auto-quarantine** — two consecutive SCRAP readings or a failed final inspection quarantine open lots in the root lineage; already-released lots stay dispatchable.
- **Containment** — Quality Head signs off a 100% sort with balanced good/rework/scrap counts (rework cap enforced).
- **Dispatch gate** — `GET /dispatch/check/{lot_id}` served from an in-memory cache, fail-closed with a `503` deny if unavailable; includes a UI check tool.
- **Tests** — backend unit/API/concurrency/frontend asset tests.

## Tests

```bash
python -m pytest -q
```

API documentation is available at `/docs` when the server is running. Design and edge-case decisions are recorded in `DESIGN.md` and `ASSUMPTIONS.md`.
