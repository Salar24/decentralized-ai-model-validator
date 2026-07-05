# Dashboard UI — Design

## Context

The async human-in-the-loop consensus backend (see
`2026-07-05-async-consensus-backend-design.md`) is implemented and live on the 5-node
cluster: proposals go pending, humans cast the actual vote via `POST /cast-vote`, quorum
resolves early with a bundled certificate, and the Merkle log persists and cross-signs.
That phase was explicitly backend-only — "no UI is built here, though every piece of
state it introduces is designed to be consumed by the dashboard phase next." This spec
is that next phase.

Earlier this session, rough visual mockups for both dashboards (pending-review queue,
approve/reject controls, quorum-seal visuals) were shown and approved at a high level.
This spec nails down the concrete pages, data flow, and API surface against the now-
finalized async voting protocol; the exact visual execution (typography, color, layout
polish) happens during implementation via the frontend-design skill, carrying forward
the direction already approved.

## Goals

- Build two dashboards, one per role, each served on port 8000:
  - **Server (coordinator) dashboard** — read-only view of pending tally, resolved
    history, and cluster-wide integrity status.
  - **Validator dashboard** — the human-in-the-loop surface: view pending proposals with
    advisory auto-check findings, approve/reject, view this node's vote history and
    integrity status, and submit new proposals.
- Deploy both to the real 5-node cluster (not just local code), extending
  `deploy_cluster.py`.
- Auto-check findings (`validator.py`) must be visible to the human **before** they vote,
  not just recorded after — this requires a new read-only precheck endpoint (see below).

## Non-goals

- Any change to the voting/consensus logic itself — this phase is UI plus the minimal
  backend additions needed to expose data the UI needs.
- Login/authentication — network reachability to a node's port 8000 is the trust
  boundary, same model as SSH access to the node today.
- CLI tooling for manual proposal inspection — the dashboard exposes raw proposal JSON
  for a human to review themselves; no new manual-check tooling is built.
- Process supervision for the new dashboard processes — tracked separately as an
  existing, deferred hardening item (`STATUS_BREAKDOWN.md` item 1).
- Real-time push (WebSockets/SSE) — polling is sufficient and consistent with the
  existing poll-based architecture.

## Architecture

Two new lightweight Flask apps, one per role:

- **`server/dashboard.py`** — runs alongside `server/app.py` on the coordinator node,
  port 8000.
- **`client/dashboard.py`** — runs alongside `client/app.py` on each of the 4 validator
  nodes, port 8000.

Each dashboard app serves its HTML/JS page plus a small set of its own JSON routes.
Those routes proxy server-side to the existing API (`localhost:5000` for the server
dashboard, `localhost:5001` for a validator dashboard, or to other nodes' addresses via
the existing `CLIENTS`/`SERVER_IP` config where cluster-wide data is needed). The browser
never talks to ports 5000/5001 directly — this preserves the existing firewall model
(5000 open only to the 4 client IPs, 5001 open only to the server) since only port 8000
needs to be reachable from wherever a human views the dashboard.

Browser-side JS polls the dashboard app's own routes every 5 seconds and re-renders the
affected section in place. No login: reaching a node's port 8000 is the trust boundary.

## Backend additions (minimal, needed by the UI)

Two small additions to the existing API, both read-only and additive — no changes to
existing routes or the voting/resolution logic:

1. **`ProposalStore.resolved()`** (`server/proposals.py`) — mirrors the existing
   `pending()`:
   ```python
   def resolved(self) -> dict:
       return {
           pid: record
           for pid, record in self._proposals.items()
           if record["status"] != "pending"
       }
   ```
2. **`GET /resolved`** (`server/app.py`) — returns `store.resolved()`, same shape as the
   existing `GET /pending`. Used by the server dashboard's history view and the
   validator dashboard's "my vote history" view (filtered client-side by whether this
   node's `NODE_ID` appears in a record's `votes`).
3. **`GET /precheck/<proposal_id>`** (`client/app.py`) — fetches the proposal from the
   server (`GET {SERVER}/proposal/<id>`, same call `cast_vote()` already makes) and runs
   `validate_proposal()` **without** signing or voting. Returns `{"ok": bool, "reasons":
   [...]}`. This is what lets a human see the automatic checks' findings before deciding,
   which the backend-only phase deferred.

## Server dashboard (`server/dashboard.py`, port 8000)

Single page, three sections, all read-only:

- **Pending** — from `GET localhost:5000/pending`. Each proposal shows `model`/
  `version`, submission time, and a live per-validator tally (approved / rejected /
  awaiting, by `node_id`) read directly from the record's `votes` dict.
- **Resolved history** — from the new `GET localhost:5000/resolved`. Each entry shows
  the final vote breakdown; deployed proposals additionally show the certificate
  (including `certificate_hash`) and `deploy_output`.
- **Cluster integrity** — cluster-wide Merkle root and leaf count from
  `GET localhost:5000/merkle`, plus each validator's last-signed-root status. The
  dashboard app fetches `GET /integrity-status` from all 4 clients server-side (using
  the addresses already in `server/config.py`'s `CLIENTS`) and aggregates the results —
  no new client-side endpoint needed for this.

## Validator dashboard (`client/dashboard.py`, port 8000)

Single page, four sections:

- **Pending review queue** — from `GET {SERVER}/pending` (called directly, no signature
  needed to read). Each proposal shows this node's own advisory findings from the new
  `GET localhost:5001/precheck/<id>`, an expandable view of the raw proposal JSON (manual
  inspection, no additional tooling), and Approve/Reject buttons that call the existing
  `POST localhost:5001/cast-vote`.
- **My vote history** — from `GET {SERVER}/resolved`, filtered to records where this
  node's `NODE_ID` appears in `votes`.
- **Integrity status** — this node's own `GET localhost:5001/integrity-status` (last
  signed root, timestamp, active alert if any).
- **Submit a proposal** — a form (name, version, model_hash, dataset_name, dataset_hash,
  dataset_signature, training_env, metrics) posting to the existing
  `POST localhost:5001/propose`.

## Deployment

`deploy_cluster.py` is extended to also push `server/dashboard.py` (+ templates/static
assets) to the server node and `client/dashboard.py` (+ templates/static assets) to each
client node, and to launch/restart a second background process per node on port 8000,
following the exact same `pkill` + backgrounded-`bash -c` pattern already used for the
existing API processes. No new supervision mechanism is introduced (tracked separately,
see `STATUS_BREAKDOWN.md`).

## Error handling

- Any proxy call from a dashboard route to the underlying API (localhost or a remote
  node) that fails or times out → the dashboard route returns a clear error the frontend
  JS displays inline (e.g. "Could not reach server") rather than a blank/broken page.
- `GET /precheck/<id>` behaves like `cast_vote()`'s existing proposal-fetch step: if the
  server is unreachable or the proposal isn't found, returns an error the dashboard
  surfaces next to that proposal, not a page-wide failure.
- Aggregating `GET /integrity-status` from all 4 clients (server dashboard) treats each
  client independently — an unreachable client shows as "unknown" for that one node
  without failing the whole integrity panel.

## Testing plan

- Unit tests for `ProposalStore.resolved()`, `GET /resolved`, and
  `GET /precheck/<id>` (mocking the server call), following the existing test patterns
  in `server/tests/` and `client/tests/`.
- Unit tests for both dashboard apps' proxy routes, mocking the underlying API calls.
- Live end-to-end verification against the real cluster after deployment: submit a
  proposal via the validator dashboard's form, confirm it appears in another validator's
  pending queue with precheck findings populated, cast votes through the UI until it
  resolves both ways (deploy and reject), confirm the server dashboard's resolved
  history and certificate render correctly, and confirm the integrity panel reflects
  real signed roots from `GET /integrity-status`.
