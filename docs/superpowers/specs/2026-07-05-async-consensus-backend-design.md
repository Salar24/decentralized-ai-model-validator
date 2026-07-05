# Async Human-in-the-Loop Consensus Backend — Design

## Context

The current system (`server/app.py`, `client/app.py`, `client/validator.py`) runs fully
automatic consensus: the server broadcasts a proposal to all 4 clients and blocks on an
HTTP call per client, each client's `validator.py` runs deterministic checks and signs
a vote immediately, and the server tallies results in one synchronous request cycle.

This phase changes that to **async, human-in-the-loop voting**: a human at each
validator node reviews the automatic checks' findings and casts the actual vote
themselves, on their own schedule. This is the first of several follow-on phases (see
`STATUS_BREAKDOWN.md` and prior discussion); the two dashboards (server + validator UI)
and operational hardening (process supervision, firewall) are separate specs that build
on top of what this phase delivers. This phase is backend-only — no UI is built here,
though every piece of state it introduces is designed to be consumed by the dashboard
phase next.

## Goals

- A proposal becomes **pending** the moment it's submitted, and stays pending until
  enough validators cast an explicit vote to resolve it — no timeout, no auto-decision.
- The automatic checks (`validator.py`) still run and their findings are recorded and
  attached to each proposal, but they are **advisory only** — a human's vote is what
  actually counts, regardless of what the checks found.
- Once quorum resolves, an **approval certificate** bundling the approving signatures is
  produced.
- The Merkle log **persists to disk** and survives process restarts.
- The Merkle root is **periodically pushed to every validator**, who independently
  recomputes and verifies it before cryptographically signing it — an audit trail that
  the server itself cannot retroactively rewrite without detection.
- All of this is deployed to the real 5-node cluster via a **reusable deploy script**
  checked into the repo.

## Non-goals (explicitly out of scope for this phase)

- Any UI — dashboards are the next phase.
- True threshold/aggregated cryptographic signatures (e.g. BLS) — the certificate
  bundles individual RSA signatures instead; see "Certificate" below.
- Hardware-backed attestation or real model/dataset file handling — proposals remain
  simulated (seed-string → SHA-256), as an acknowledged simplification for the research
  paper.
- Timeout/expiry of pending proposals — they wait indefinitely by design.
- Active divergence-checking UI (e.g. a dashboard alert) — this phase produces and
  persists the signed integrity evidence; surfacing it visibly is the dashboard phase's
  job. `GET /integrity-status` exposes the data needed for that.

## Architecture: single source of truth, poll-based

The server holds the one canonical, in-flight `proposals` store (not just the
after-the-fact Merkle log): proposal data, status (`pending` / `deployed` / `rejected`),
every vote received so far (with reasons + signature), and the certificate once
resolved.

Validators do not receive proposals pushed to independently-held local copies. Instead,
each validator polls the server for what's pending and runs `validator.py`'s checks
locally, against the shared data, at read time. This avoids duplicating proposal state
across 5 machines — a broadcast-and-store-locally design would create 5 independent
copies of the same fact, each of which can silently drift out of sync with the others
if a push is missed (e.g. a client mid-restart), with no single place to detect the
mismatch. Polling a single source of truth removes that failure mode structurally: a
missed poll just means slightly stale data until the next poll, self-correcting, rather
than a permanently lost delivery.

Casting a vote is a **write**, and writes that require this node's private key still go
through the one place that already owns key handling: `client/app.py`. The dashboard
(next phase) will call a new local endpoint there, which signs and forwards to the
server — never duplicating private-key-loading code into a separate process.

## Server (`server/app.py`) changes

- `POST /propose` — stores the proposal as `pending` in the new in-memory `proposals`
  store and returns `{proposal_id, status: "pending"}` immediately. No more blocking
  loop over clients.
- `GET /pending` — returns all currently-pending proposals. Polled directly by every
  validator (no signature needed to read).
- `POST /cast-vote` — body `{node_id, proposal_id, vote, reasons, signature}`.
  Verifies the signature over `{proposal_id, vote}` (same scheme already used today).
  Rejects (does not count) an invalid signature, or a second vote from a node that
  already voted for that proposal — the first vote stands.
  After recording a valid vote, checks for **early-exit resolution**:
  - Approvals reach the threshold (3) → resolve `deployed`, bundle the certificate,
    run `deploy.sh`.
  - Enough rejections that reaching 3 approvals is now impossible → resolve `rejected`
    immediately, without waiting on remaining validators.
  On resolution, the full record (proposal + every vote + reasons + certificate, if any)
  is appended to the Merkle log.
- `GET /proposal/<id>` — status lookup, since submission is no longer instant; this is
  how the original proposer finds out the eventual outcome.
- `POST /merkle-sync` is **sent by** the server (not received) — see "Periodic Merkle
  sync" below.
- `deploy.sh` failing after approval is still logged as `deployed`, but
  `deploy_output` explicitly flags the failure rather than implying success silently.

## Client (`client/app.py`) changes

- `POST /cast-vote` (local, port 5001) — the one new endpoint this phase adds here.
  Takes `{proposal_id, vote}` — deliberately *not* `reasons` from the caller. The
  dashboard is just a UI and shouldn't be a trust boundary for what gets recorded as
  the automatic check's findings; instead, this handler fetches the proposal itself
  (via the server's `GET /proposal/<id>`), re-runs `validate_proposal()` fresh right
  there to compute authoritative `reasons`, signs `{proposal_id, vote}` with this
  node's private key, and forwards `{node_id, proposal_id, vote, reasons, signature}`
  to the server's `POST /cast-vote`. This is the only piece of vote-casting that needs
  to live on the client, since it's the only piece touching the private key.
- `POST /merkle-sync` — receives `{leaves, root}` from the server on each periodic
  push (see below) and performs the verify-then-sign flow.
- `GET /integrity-status` — exposes the last signed root, its timestamp, and any active
  integrity alert, for the dashboard phase to surface.

Reading pending proposals needs no signature, so that call goes directly from wherever
consumes it (the dashboard, next phase) to the server's `GET /pending` — it does not
need to be proxied through `client/app.py`.

## Certificate

On approval, bundle:

```
{
  "proposal_id": "...",
  "model_hash": "sha256:...",
  "approving_votes": [{"node_id": "client1", "signature": "..."}, ...],
  "threshold": 3,
  "resolved_at": "2026-07-05T...Z"
}
```

plus a SHA-256 hash over that bundle. This is a single, exportable artifact anyone can
verify against the published public keys — a pragmatic stand-in for the PDF's
"signature aggregation," without switching the project off RSA onto a true
threshold-signature scheme (a much larger, riskier change to already-working crypto
code, and explicitly out of scope here).

## Merkle persistence

Every leaf appended via `MerkleTree.add()` is also appended to a local
`merkle_log.jsonl` file on the server's disk. On startup, `MerkleTree.__init__` replays
that file to rebuild `self.leaves` before anything else runs. Plain file I/O, no new
dependency — a restart no longer erases history, which was flagged as a real gap in
`STATUS_BREAKDOWN.md` since restarts happen routinely while iterating on this project.

## Periodic Merkle sync & cross-signing

Every 60 seconds, the server sends `POST /merkle-sync` to each of the 4 clients with
the full current `{leaves, root}` (server→client is already an open direction in the
firewall today, used for `/validate`). Sending the full state each time — not an
incremental delta — means a client that missed one tick (e.g. mid-restart) is fully
caught up by the next one; nothing is permanently lost the way a one-shot event push
could be.

On receipt, each client:

1. **Recomputes the root itself** from the received leaves, using the same
   `MerkleTree` logic — confirms the server isn't asserting a root that doesn't
   actually match the leaves it sent.
2. **Checks its own previously-stored leaf list is an unchanged prefix of the new
   one** — every entry it saw before must still be present, in the same order. This is
   the actual tamper check: it catches rewritten or deleted history, not just a
   miscomputed root.

If both checks pass, the client signs the new root with its private key and persists
`{root, signature, timestamp}` to a local file, replacing its stored leaf list with the
new one for next time's prefix-check. If either check fails, the client does **not**
sign, and instead records a local integrity alert (which check failed, when) that
persists until investigated — it does not overwrite its last-known-good state.

This is what makes the audit trail genuinely distributed: an attacker with access to
the server's log would also have to separately compromise a majority of validators'
independently-held signed history to cover their tracks, rather than just editing one
file in one place.

## Deployment

A reusable `deploy_cluster.py`, checked into the repo, using the same paramiko approach
used earlier today to fix the BOM bug live: uploads the current code to all 5 nodes and
restarts each process. Parameterized (which files go to which nodes) so it's reusable
for this phase and every phase after, not a one-off script thrown away after use.

## Error handling

- Invalid or duplicate-node vote signature on `/cast-vote` → rejected, doesn't count,
  proposal stays pending.
- `deploy.sh` failure after approval → logged as approved, `deploy_output` clearly
  shows the failure.
- Merkle-sync verification failure at a client → no signature, alert recorded, previous
  good state preserved untouched.
- A client unreachable during a periodic Merkle-sync tick → simply catches up on the
  next tick; no retry logic needed given full-state (not delta) sync.

## Verification plan

Deploy to all 5 live nodes with `deploy_cluster.py`, then, using a small script (the
dashboards don't exist yet):
1. Submit a real proposal, confirm it appears via `GET /pending` on the server.
2. Cast votes from multiple simulated validators, confirm early-exit resolution
   (both the deploy and reject paths), confirm the certificate bundle is correct, and
   confirm `deploy.sh` runs on approval.
3. Restart the server process mid-session, confirm the Merkle log survives via
   `merkle_log.jsonl` replay.
4. Let a Merkle-sync tick pass, confirm each client's `GET /integrity-status` shows a
   freshly signed root; then manually corrupt a leaf in the server's in-memory store
   and confirm clients detect it and raise an alert instead of signing.
