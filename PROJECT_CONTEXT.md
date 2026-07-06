# Consensus-Based AI Model Security System

## Research Goal
Replacing blockchain with a **consensus-based validation system for AI model security**.
Before an AI model is deployed, a quorum of validator nodes independently verifies its
integrity (dataset provenance, training environment, metrics) and a **human at each
validator node** casts the actual approve/reject vote — informed by, but not bound to,
the automatic checks' findings. This is lighter than blockchain but provides similar
tamper-proof auditability via a persisted, cross-signed Merkle tree.

---

## System Architecture

```
        [Any Client]
             |
        POST /propose (client signs proposal, forwards to server)
             |
          [Server]  <-- verifies proposer signature
             |            stores proposal as "pending" (ProposalStore)
             |            logs proposal in persisted Merkle tree
             |
    ,--------+--------.
    |        |         |          each validator POLLS GET /pending
  [C1]     [C2]  ...  [C4]         (no push/broadcast — see Async Voting below)
    |        |         |
    |  human reviews via dashboard (localhost:8000), sees validator.py's
    |  advisory findings (GET /precheck/<id>), then approves/rejects
    v        v         v
  POST /cast-vote (client re-derives findings itself, signs {proposal_id, vote})
             |
          [Server]  <-- verifies each vote's signature
                         early-exit resolution:
                           - approvals >= 3  -> "deployed" (+ certificate, runs deploy.sh)
                           - 3 approvals now impossible -> "rejected"
                         logs decision + certificate in Merkle tree
                         (no waiting on stragglers once the outcome is settled)

    Every 60s, independently of the above: server pushes the full Merkle
    log to all 4 validators (POST /merkle-sync); each validator recomputes
    the root itself and checks its previously-seen leaves are an unchanged
    prefix before signing — a distributed audit trail the server alone
    cannot rewrite undetected.
```

### Async, Human-in-the-Loop Voting

This replaced an earlier fully-synchronous design (server broadcasts, blocks on all 4
validators in one request cycle, auto-decides). The current model:

- A proposal is **pending** the instant it's submitted — no timeout, waits indefinitely
  for enough votes to resolve.
- `validator.py`'s automatic checks still run, but only as **advisory** input a human
  sees before deciding (via `GET /precheck/<id>` on the dashboard) — the human's vote is
  what counts, not the automated result.
- Validators never have proposals pushed to them; they poll `GET /pending` on the server,
  so there's one canonical source of truth rather than 5 independently-drifting copies.
- `POST /cast-vote` (on the client, port 5001) never trusts a caller-supplied `reasons` —
  it re-fetches the proposal and re-runs `validate_proposal()` itself before signing.

### Consensus Rule
- **3 out of 4** validator approvals required to deploy (early-exit: resolves the moment
  3 approvals are in, or the moment 3 is no longer mathematically possible)
- Any client can act as proposer at any time
- Proposer also votes as a validator

### Infrastructure
- 1 Server node (coordinator) + 4 Client nodes (validators/proposers), all Ubuntu 24.04
- Server API on port 5000 (open only to the 4 client IPs via `ufw`), client API on port
  5001 (open only to the server), both confirmed configured as documented
- **Dashboards** (one per node, port 8000, open to the public internet, gated behind a
  shared password login) — the human-facing UI for proposing, reviewing auto-check
  findings, voting, and viewing cluster/vote/integrity history
- **All processes (API + dashboard, every node) run as systemd units**
  (`validator-api.service`, `validator-dashboard.service`) — `Restart=always`,
  autostart on boot; no more bare backgrounded processes
- Deployed and redeployed via `deploy_cluster.py` (paramiko-based, reads real IPs from
  gitignored `cluster_nodes.json`) — not manual `pscp`
- See `SENSITIVE_NOTES.md` (gitignored) for IPs and credentials

---

## Cryptography

- **Algorithm:** RSA-2048, PKCS1v15 padding, SHA256
- **Key location on each node:** `~/app/keys/`
  - `private.pem` — node's private key (never leaves the node)
  - `public.pem`  — node's own public key
  - `public_keys.json` — all 5 nodes' public keys (distributed to every node)
- Keys generated with Python `cryptography` library
- `public_keys.json` keys: `"server"`, `"client1"`, `"client2"`, `"client3"`, `"client4"`

### Signature Flow (current — async)
1. **Proposer signs the entire proposal** → `client/app.py`'s `POST /propose` forwards it
   to the server, server verifies and stores it as `pending`.
2. A human at a validator node reviews `GET /precheck/<id>`'s advisory findings (computed
   by `validator.py`, run fresh — never trusted from the caller) and decides.
3. The validator's `client/app.py` signs **`{proposal_id, vote}`** (not the model
   content itself — see the certificate/model_hash binding limitation in
   `STATUS_BREAKDOWN.md`) and forwards to the server's `POST /cast-vote`.
4. The server verifies each vote's signature before counting it, and bundles a
   certificate of the approving signatures once quorum resolves.

*(Note: an earlier synchronous design had the server itself sign and broadcast to a
`/validate` endpoint on each client — that endpoint no longer exists.)*

---

## Proposal Schema (AI Model Update)

```json
{
  "name":              "resnet50-security-v2",
  "version":           "2.1.0",
  "description":       "Human readable description",
  "model_hash":        "sha256:<64 hex chars>",
  "dataset_name":      "ImageNet-2024-v3",
  "dataset_hash":      "sha256:<64 hex chars>",
  "dataset_signature": "<hex — proposer's RSA signature of dataset_hash bytes>",
  "training_env": {
    "python_version":    "3.11.5",
    "framework":         "pytorch",
    "framework_version": "2.1.0",
    "os":                "Ubuntu 24.04",
    "packages_hash":     "sha256:<64 hex chars>"
  },
  "metrics": {
    "accuracy": 0.943,
    "loss":     0.118,
    "epochs":   50
  }
}
```

Server automatically appends `_id`, `_proposer`, `_timestamp` before storing.

---

## Validation Logic (advisory — informs the human, doesn't decide alone)

| Check | Rule |
|-------|------|
| Schema | All required fields present (top-level + training_env + metrics) |
| `model_hash` format | Must be `sha256:` + 64 lowercase hex chars |
| `dataset_hash` format | Must be `sha256:` + 64 lowercase hex chars |
| Dataset signature | Proposer's RSA signature of `dataset_hash.encode()` must verify with proposer's public key |
| Training framework | Must be one of: `pytorch`, `tensorflow`, `jax`, `sklearn` |
| Python version | Must be Python 3.x |
| `packages_hash` format | Must be `sha256:` + 64 lowercase hex chars |
| Accuracy | `>= 0.70` |
| Loss | `<= 1.00` |
| Freshness | Proposal `_timestamp` must be within 600 seconds (10 min) |

Defined in `client/validator.py` — thresholds are constants at the top of the file.
Exposed to a human (not auto-applied) via `GET /precheck/<id>` and the dashboard.

---

## File Structure

```
server/
  app.py             — Flask API (port 5000): /propose, /pending, /resolved,
                        /cast-vote, /proposal/<id>, /merkle, /health
  dashboard.py        — Flask dashboard app (port 8000): coordinator UI, proxies
                        server-side to app.py, gated behind login
  merkle.py           — MerkleTree, now persisted to disk (merkle_log.jsonl) and
                        cross-signed with validators every 60s
  proposals.py        — ProposalStore: pending/resolved state, quorum resolution
  config.py           — client IPs, threshold, ports, DASHBOARD_PASSWORD/SECRET_KEY
                        (env-var-backed, fill in your own IPs)
  deploy.sh           — runs on approved proposals
  templates/, static/ — dashboard HTML/CSS/JS (dashboard.html, login.html)
  tests/              — pytest suite for merkle/proposals/app/dashboard

client/
  app.py              — Flask API (port 5001): /propose, /cast-vote, /precheck/<id>,
                        /merkle-sync, /integrity-status, /health
  dashboard.py        — Flask dashboard app (port 8000): validator UI (propose form,
                        pending queue with advisory findings, vote buttons, vote
                        history, integrity status), gated behind login
  config.py           — server IP, port, NODE_ID from env var, DASHBOARD_PASSWORD/
                        SECRET_KEY
  validator.py        — advisory validation logic (core research file)
  merkle_verify.py     — independent root recomputation + tamper-detection for the
                        periodic Merkle sync
  templates/, static/ — dashboard HTML/CSS/JS
  tests/              — pytest suite for app/dashboard/merkle_verify

deploy_cluster.py       — reusable paramiko deploy script: uploads code, renders and
                          installs systemd units, restarts via systemctl (reads
                          gitignored cluster_nodes.json for real IPs)
cluster_nodes.example.json — placeholder shape for cluster_nodes.json (gitignored)
tests/test_deploy_cluster.py — tests for deploy_cluster.py's pure rendering functions
gen_keys.py             — one-time RSA key generation script (run once per node)
test_proposal.py        — fires a test proposal through the system
```

---

## Setup Steps

1. Deploy 5 servers (1 server node + 4 client nodes)
2. Install Python 3, venv, flask/cryptography/requests on all nodes
3. Configure UFW firewall (server:5000 open to clients, client:5001 open to server,
   port 8000 open to the internet for the dashboards — see `STATUS_BREAKDOWN.md` item
   11 for the tradeoff of that being open-to-all vs. IP/VPN-scoped)
4. Run `gen_keys.py` on each node to generate RSA key pairs
5. Collect all public keys into `public_keys.json` and distribute to all nodes
6. Copy `cluster_nodes.example.json` to `cluster_nodes.json` (gitignored), fill in real
   IPs from `SENSITIVE_NOTES.md`
7. Run `CLUSTER_PASSWORD=... DASHBOARD_PASSWORD=... python deploy_cluster.py` — this
   uploads all code, installs/starts the systemd units, and both processes come up
   supervised and auto-restarting on every node
8. Visit `http://<node-ip>:8000/` on any node, log in with `DASHBOARD_PASSWORD`, submit
   and vote on proposals through the UI (or use `test_proposal.py` for a scripted
   end-to-end check)

---

## Progress

- [x] Phase 1 — Environment setup on all 5 nodes
- [x] Phase 2 — RSA key generation and distribution
- [x] Phase 3 — Server node: Flask API + Merkle tree + deploy script
- [x] Phase 4 — Client nodes: Flask API + full validation logic
- [x] Phase 5 — End-to-end test (fixed 2026-07-05, see Resolved Issue below; verified live)
- [x] Phase 6 — Rejection case testing (verified live: low-accuracy proposal correctly
      rejected with per-validator reasons)
- [x] Phase 7 — Merkle tree persistence + periodic cross-signing (was the "Known
      Limitation" below — resolved 2026-07-05, verified live including a real
      tamper-detection trigger and survival across an actual server restart)
- [x] Phase 8 — Async human-in-the-loop consensus backend (pending proposals,
      advisory auto-checks, `/cast-vote`, early-exit quorum, approval certificate)
- [x] Phase 9 — Dashboard UI (server + validator, both live-verified end-to-end
      against the real cluster)
- [x] Phase 10 — Dashboard password login + port 8000 opened to the public internet
- [x] Phase 11 — Systemd process supervision (replaces bare backgrounded processes;
      live-verified crash-recovery)
- [ ] Phase 12 — see `STATUS_BREAKDOWN.md`'s "What's left" for the current, actively
      maintained list of open items (test coverage gaps, certificate/model_hash
      binding limitation, open-port-8000 tradeoff, etc.)

For the detailed, continuously-updated done-vs-left breakdown (including live
verification methodology and any bugs found/fixed along the way), see
`STATUS_BREAKDOWN.md` — that file, not this one, is the authoritative current-state
tracker per this repo's `CLAUDE.md`.

## Resolved Issue — Signature Verification Bug (fixed 2026-07-05)

`POST /propose` always returned `{"error": "Invalid proposer signature"}`, even for a correctly-signed proposal.

**Actual root cause:** `public_keys.json` (as distributed to every node via `pscp` from Windows) has a UTF-8 BOM. `_public_keys()` in both `server/app.py` and `client/app.py` opened it with the default encoding, so `json.load()` raised `JSONDecodeError: Unexpected UTF-8 BOM`. That call happens *inside* `verify()`'s `try/except Exception: return False`, so the parse failure was silently swallowed and every signature check returned `False` — regardless of whether the signature was actually valid. It was never a JSON re-serialization mismatch (verified directly: client-signed bytes and server-reconstructed bytes are byte-identical after the HTTP round trip).

**Fix applied:** `_public_keys()` in both files now opens the file with `encoding="utf-8-sig"` (tolerates a BOM whether present or not). Also stripped the BOM from the repo's `public_keys.json` for cleanliness. Deployed to all 5 nodes and processes restarted; re-verified live with a full propose → vote → consensus → deploy round trip.
