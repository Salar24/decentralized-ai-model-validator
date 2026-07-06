# Status Breakdown — Consensus-Based AI Model Validator

Generated 2026-07-05 by a live audit against the actual deployed cluster (not just the
repo). Method: read every file in the repo, then SSH'd into all 5 nodes (credentials
from `SENSITIVE_NOTES.md`, gitignored) to check running processes, logs, and the
byte-for-byte deployed code, then ran real proposals through the live system to
confirm behavior rather than infer it from source alone.

---

## Infrastructure — all 5 nodes reachable and healthy

| Node    | IP              | Process | Deployed code vs repo | Notes |
|---------|-----------------|---------|------------------------|-------|
| server  | 178.156.142.173 | running | was in sync (pre-fix)  | Flask dev server, uptime 64 days |
| client1 | 178.156.199.222 | running | was in sync (pre-fix)  | has `test_proposal.py` on disk |
| client2 | 178.156.192.128 | running | was in sync (pre-fix)  | |
| client3 | 178.156.194.188 | running | was in sync (pre-fix)  | |
| client4 | 5.161.214.117   | running | was in sync (pre-fix)  | |

All 5 processes were redeployed and restarted today with the bug fix below and are
confirmed healthy post-restart (`/health` returns 200 on all).

**Caveat:** they run via `bash -c '... &'` under an interactive SSH session, not a
supervisor (systemd/tmux/screen). Nothing currently guarantees they come back up after
a server reboot — see "What's left."

---

## What's done

- **Consensus protocol works end-to-end, verified live just now:**
  - Submitted a valid `resnet50-security-v2` proposal from client1 → server →
    broadcast to all 4 validators → **4/4 approved → decision "deploy" → `deploy.sh`
    executed → `deployments.log` written on the server.**
  - Submitted a deliberately bad proposal (accuracy 0.10) → **4/4 correctly rejected**,
    each validator returning the accurate reason (`"Accuracy 0.1000 below minimum
    0.7"`).
  - Confirmed the Merkle root updates correctly and `/merkle` returns both the
    proposal and decision entries for each run.
- **RSA signing/verification chain is sound:** every node's `private.pem` matches its
  entry in `public_keys.json`, and that file is identical (content) across all 5 nodes
  and the repo.
- **Signature verification bug (blocking Phase 5) is fixed** — see next section.
- Local repo has zero code drift from what's running in production (single initial
  commit, and the probe confirmed deployed files were byte-identical to the repo
  before today's fix).

## Bug found and fixed today

The known issue in `PROJECT_CONTEXT.md` ("Suspected cause: JSON serialization
difference...") was **misdiagnosed** in the original notes. Actual cause, confirmed by
direct reproduction:

- `public_keys.json`, as distributed to every node via `pscp` from a Windows machine,
  carries a **UTF-8 BOM**.
- `_public_keys()` in `server/app.py` and `client/app.py` opened the file with the
  default encoding → `json.load()` raised `JSONDecodeError: Unexpected UTF-8 BOM`.
- That call lives inside `verify()`'s blanket `try/except Exception: return False`, so
  the parse error was swallowed silently and **every** signature check returned
  `False` — a correctly signed proposal looked identical to a forged one.

**Fix:** both files now open `public_keys.json` with `encoding="utf-8-sig"`; the
BOM was also stripped from the repo copy. Deployed to all 5 nodes, processes
restarted, re-verified with a real proposal (see above).

## Update 2026-07-05 (later same day) — async human-in-the-loop consensus phase

Shipped and live-verified against the real 5-node cluster: consensus is no longer
fully automatic. A proposal now goes **pending**, each validator's dashboard-facing
`/cast-vote` re-derives `validator.py`'s findings itself (never trusting a caller's
claimed reasons) and a human's vote is what counts. Quorum resolves early (3
approvals → deploy, or enough rejections that 3 is impossible → reject without
waiting on stragglers), bundling a certificate of the approving signatures. The
Merkle log now persists to disk (`server/merkle.py`'s `log_path`) and survives a
restart — confirmed live: identical root and all entries intact after an actual
server restart. Every 60s the server pushes the full log to all 4 validators, who
independently recompute the root and check history is an unchanged prefix before
signing — confirmed live, including a real tamper-detection trigger (a fabricated
sync was correctly rejected and flagged, not silently accepted). A reusable
`deploy_cluster.py` now exists for pushing future changes (reads node addresses
from gitignored `cluster_nodes.json`, never commits real IPs).

Full design: `docs/superpowers/specs/2026-07-05-async-consensus-backend-design.md`.
Full plan + task-by-task implementation record:
`docs/superpowers/plans/2026-07-05-async-consensus-backend.md`.

This resolves item 1 below (Merkle persistence) and substantially addresses item 6
(automated tests) for the modules this phase touched — `server/merkle.py`,
`server/proposals.py`, `client/merkle_verify.py`, and both apps' new routes now
have real unit tests (40 total across server/client), though `validator.py`,
`gen_keys.py`, and the original propose/health routes still have none.

**New limitation surfaced by this phase's final review:** votes are signed over
`{proposal_id, vote}` only — not the model content itself. A compromised server
could collect valid approve signatures for one proposal, then emit a certificate
claiming a different `model_hash`, and every signature would still verify; the
Merkle proposal leaf records `model`/`version` but not `model_hash` either, so the
audit log doesn't close this gap. This is a spec-level limitation (the
implementation matches the design doc exactly), not a bug — worth an explicit
caveat in the research writeup, and a candidate for a follow-on phase (sign over a
content hash too, and/or add `model_hash` to the Merkle proposal leaf).

## Update 2026-07-05 (later still) — dashboard UI phase

Shipped and live-verified against the real 5-node cluster: both dashboards from the
mockup phase are now real, working apps, not mockups. `server/dashboard.py` (port
8000, coordinator node) and `client/dashboard.py` (port 8000, each of the 4
validator nodes) are new, separate Flask apps that proxy server-side to the
existing APIs (port 5000/5001) — the browser never talks to those ports directly.
Two small read-only backend additions landed first: `GET /resolved` on the server
(resolved-proposal history, mirrors the existing `GET /pending`) and
`GET /precheck/<id>` on each client (runs `validator.py`'s checks and returns
findings without casting a vote, so a human can see the auto-check's opinion
before deciding).

Live end-to-end verification (via SSH, since port 8000 isn't currently open to the
public internet — see item 9 below): submitted a real proposal through client1's
dashboard, confirmed it appeared in client2's pending queue with correct precheck
findings (`"decision":"approve"`), cast approve votes from client1/client2/client3
through their dashboards, confirmed resolution to `"deployed"` with a valid
certificate bundle on the 3rd vote, confirmed the server dashboard's resolved
history renders the same certificate, and confirmed the integrity panel — after
waiting for one 60s Merkle-sync tick — showed all 4 validators' `last_signed_root`
matching the cluster root with no alerts.

One design gap found and fixed during this phase's review (not deferred): the
initial `server/dashboard.py` implementation fetched all 4 validators'
`/integrity-status` sequentially with a 10s timeout each and ran the Flask dev
server unthreaded — under a partial outage this could block the whole dashboard
for up to ~40-50s. Fixed to fetch validators concurrently (`ThreadPoolExecutor`)
and run with `threaded=True`, verified with a timing-based regression test.

Full design: `docs/superpowers/specs/2026-07-05-dashboard-ui-design.md`.
Full plan + task-by-task implementation record:
`docs/superpowers/plans/2026-07-05-dashboard-ui.md`.

This resolves item 8 below (UI dashboards). No login/auth was added to either
dashboard by design — reaching a node's port 8000 is the trust boundary, same
model as SSH access today (see the design spec's non-goals). **Superseded
by the update directly below**, once port 8000 was actually opened to the
public internet and that trust boundary stopped applying.

## Update 2026-07-06 — port 8000 opened + shared-password login

Port 8000 is now open to the public internet (`ufw allow 8000/tcp`) on all 5
nodes — confirmed via `ufw status verbose` before and after, and via a direct
external `curl` from an outside machine to each node's `/login`, which timed
out before this change and returns 200 after. This also gave a definitive
answer to item 5 below: UFW **is** actually configured as documented for
5000/5001 (verified directly via `ufw status verbose` as root on all 5
nodes), not just "intended" — that part of item 5 is resolved, only the
8000 gap (now closed) was missing.

Since port 8000 is no longer restricted to the cluster's internal trust
boundary, both dashboards now sit behind a shared-password login gate
(`/login`, session-cookie based, `secrets.compare_digest` for the password
check). `server/dashboard.py` and `client/dashboard.py` both gained a
`before_request` hook that redirects unauthenticated page requests to
`/login` and returns a 401 JSON error for unauthenticated `/api/*` calls
(so the JSON API can't be curled directly, bypassing the UI). Session
cookies last 30 days (`permanent_session_lifetime`) since this is a shared
password for a research prototype, not per-user accounts — convenience over
frequent re-login. The password is the same across all 5 dashboards, set via
a `DASHBOARD_PASSWORD` environment variable at launch (never committed); the
Flask session-signing key (`DASHBOARD_SECRET_KEY`) is auto-generated fresh
by `deploy_cluster.py` on each run if not supplied, since nobody needs to
remember it — a redeploy just invalidates existing sessions, which is fine.

Live-verified end-to-end from an external machine against all 5 nodes:
unauthenticated `GET /` redirects to `/login` (302); wrong password
re-renders the login form with an error and does not grant access; correct
password redirects and grants a working session (`GET /api/pending`
returns real data afterward). This was live-verified against the real
cluster, not just locally.

**One real deployment bug found and fixed during this phase, not deferred:**
`deploy_cluster.py`'s process-kill step (`pkill -f 'python3 dashboard.py'`)
had apparently never actually killed the running dashboard process across
*any* of this project's several redeploys so far — the original process
from the very first live deployment was still serving on all 5 nodes,
silently absorbing "Address already in use" from every subsequent
`dashboard.py` launch attempt without visibly failing (the old process just
kept answering requests with stale code). This was only caught now because
the new code added a `/login` route the old process didn't have, making the
mismatch visible as a 404. Fixed by manually force-killing the stale
processes on all 5 nodes (`kill -9`) before this redeploy; the underlying
`pkill` reliability issue in `deploy_cluster.py` itself has **not** been
root-caused or hardened yet — see the new item 10 below.

Also fixed in this phase: the two new `login.html` templates were initially
missing from `deploy_cluster.py`'s `SERVER_FILES`/`CLIENT_FILES` maps,
causing a `TemplateNotFound` 500 on `/login` on first redeploy attempt.
Caught immediately via the live logs and fixed before considering this
phase done.

## What's left

1. ~~Merkle tree has no persistence~~ — **done**, see above.
2. **No process supervision** — all 5 Flask API processes *and* both dashboard
   processes now run as bare `python3 app.py` / `python3 dashboard.py` backgrounded
   over an SSH session (via `deploy_cluster.py`). A node reboot or crash won't
   self-recover. Consider systemd units per `SENSITIVE_NOTES.md`'s existing restart
   commands.
3. **Flask dev server in production** — every log shows the standard "WARNING: This
   is a development server" banner, for both the API and dashboard processes. Fine
   for research, but flag before any longer-running or higher-load use. The
   background Merkle-sync thread means request handlers and the sync thread share
   `MerkleTree`/`ProposalStore` state without locking — harmless under the
   single-threaded dev server today, but worth a note if this ever moves to a
   threaded/production WSGI server. (Both dashboard apps — `server/dashboard.py`
   and `client/dashboard.py` — run with `threaded=True`; see the dashboard UI
   phase note above; but the underlying API processes on port 5000/5001 are not.)
4. **`debug_sig.py`**, referenced in the original notes as the next diagnostic step,
   was never created and isn't needed anymore — root cause is confirmed directly
   (documented above). Safe to drop from the plan.
5. ~~UFW firewall rules are documented as intended (`server:5000` open only to the 4
   client IPs, `client:5001` open only to the server) but were not verified as
   actually configured during this audit~~ — **verified**, see the 2026-07-06 update
   above: `ufw status verbose` confirms 5000/5001 are configured exactly as
   documented on all 5 nodes. The cluster relies on RSA signing rather than
   network-layer restriction for authenticity for 5000/5001, which is fine — the
   two are different guarantees, and this item only tracked whether the
   network-layer guarantee was *also* actually in place, which it is.
6. **Automated tests now exist for the newer modules** (see above) but not for
   `validator.py`, `gen_keys.py`, or the original propose-path routes — still no
   regression protection there if thresholds or the signing scheme change.
7. **Certificate doesn't bind to model content** — see "New limitation" above.
8. ~~UI dashboards (server + validator, port 8000) — still at mockup stage, not
   built~~ — **done**, see the dashboard UI phase update above.
9. ~~Port 8000 is not currently reachable from outside the cluster~~ — **done**, see
   the 2026-07-06 update above: port 8000 is now open to the public internet on
   all 5 nodes, gated behind a shared-password login page.
10. **`deploy_cluster.py`'s process-kill step is not reliable** — discovered during
    the 2026-07-06 update (see above): `pkill -f 'python3 dashboard.py'` silently
    failed to kill the running process across multiple prior redeploys on every
    node, leaving stale code serving requests while every subsequent deploy
    attempt logged "Address already in use" without the script surfacing this as
    an error. Root cause not yet identified (works fine when run manually via a
    plain SSH command — the failure is specific to running inside
    `deploy_cluster.py`'s automated flow). Needs investigation before this script
    can be trusted to actually restart processes on every run; in the meantime,
    a manual `ps aux | grep dashboard` + `kill -9 <pid>` check after any redeploy
    is a reasonable safety net.
   rules in item 5. Until this is opened (ideally scoped to whatever IPs/VPN a real
   human operator would view the dashboards from, not the open internet), the
   dashboards only work via an SSH tunnel or from a shell already on the node —
   worth resolving before treating this phase as usable end-to-end by a human
   outside the cluster.
