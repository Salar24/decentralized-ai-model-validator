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

## Update 2026-07-06 (later) — systemd process supervision

Shipped and live-verified against the real 5-node cluster: every process
(the API on port 5000/5001 and the dashboard on port 8000, on all 5 nodes)
is now managed by a systemd unit (`validator-api.service`,
`validator-dashboard.service`) instead of a bare `python3 app.py` /
`python3 dashboard.py` backgrounded over an SSH session. Both units run
`Restart=always` and are `WantedBy=multi-user.target` (autostart on boot).
`deploy_cluster.py` now opens a second, root SSH connection per node to
write/update the two unit files and a restricted (`chmod 600`)
`dashboard.env` (holding `DASHBOARD_PASSWORD`/`DASHBOARD_SECRET_KEY`, loaded
via `EnvironmentFile=` — never inlined into the unit file itself, which is
world-readable by default), then runs `systemctl daemon-reload`,
`systemctl enable`, and `systemctl restart` unconditionally on every deploy
— no "first run vs. later run" branching anywhere.

Live-verified on all 5 nodes: `systemctl is-active`/`is-enabled` both show
`active`/`enabled` for both units; the existing log files (`server.log`,
`client.log`, `server_dashboard.log`, `client_dashboard.log`) still receive
output unchanged; external `curl .../login` still returns 200 on all 5
nodes. **Crash-recovery test performed live**: `systemctl kill -s SIGKILL`
on client2's dashboard unit, confirmed systemd restarted it automatically
within ~2 seconds with a new `MainPID` (`1138397` → `1142305`) — a direct,
live-executed test of the exact guarantee this phase exists to provide.

This resolves item 2 below (no process supervision).

**Item 10's `pkill` reliability bug is now root-caused as far as this
project needs, and fixed — differently than originally expected.** Rolling
out this phase's systemd migration hit the *exact same symptom* one more
time: the one-time migration step (`pkill -9 -f 'python3 dashboard.py'`,
meant to clear the old bare process before systemd takes over) silently
failed to kill the long-lived orphaned process on all 5 nodes — the same
PID survived 5+ retries. Direct experimentation live on the cluster found
the actual fix: `kill -9 <exact pid>` on the identical PID succeeded
instantly every time, while `pkill -9 -f '<pattern>'` against the same
process consistently did not. The true root cause of *why* `pkill -f`
specifically fails against these processes on this cluster was not
determined (a `pgrep`-then-`kill` combination sidesteps it rather than
explaining it), but the fix is real and verified: `deploy_cluster.py`'s
migration step now uses `pgrep -f '<pattern>' | xargs -r kill -9` instead
of `pkill -9 -f '<pattern>'`, and a subsequent clean redeploy using the
fixed line completed with zero stuck processes on any of the 5 nodes.

**Post-merge whole-branch review caught a second bug in this same step,
now also fixed:** the original `pgrep -f` patterns (`'python3 app.py'`,
`'python3 dashboard.py'`) were too broad — the systemd unit's own
`ExecStart=` line (`{app_dir}/venv/bin/python3 app.py`) also contains the
substring `python3 app.py`, so the migration step was matching and
`kill -9`-ing the *current, systemd-managed, just-deployed* process on
every single deploy, not just the first one. `systemctl restart` a few
lines later masked this (it always brought the service back up with
current code), so it never surfaced as a visible failure, but the
"no-op once systemd is the only thing managing these processes" claim
this doc previously made was factually wrong — it was killing and
immediately restarting the live process on *every* deploy. Fixed by
narrowing the patterns to match only the old bare process's *relative*
interpreter path (`./venv/bin/python3 app.py`), which the absolute-path
systemd `ExecStart=` does not contain. The migration step is now
genuinely a no-op after the first systemd-managed deploy on a node, as
originally intended.

Since this migration step only ever matters once per node (clearing the
pre-systemd bare process) — every deploy after that first one is a plain
`systemctl restart` against a process systemd already owns, a fundamentally
different and more reliable code path — this bug cannot recur going
forward now that all 5 nodes have completed the migration.

Full design: `docs/superpowers/specs/2026-07-06-systemd-supervision-design.md`.
Full plan + task-by-task implementation record:
`docs/superpowers/plans/2026-07-06-systemd-supervision.md`.

## What's left

1. ~~Merkle tree has no persistence~~ — **done**, see above.
2. ~~No process supervision — all 5 Flask API processes and both dashboard
   processes run as bare `python3 app.py` / `python3 dashboard.py` backgrounded
   over an SSH session. A node reboot or crash won't self-recover~~ — **done**,
   see the systemd process supervision update above: both processes on every
   node are now systemd units with `Restart=always` and autostart on boot,
   live-verified including an actual crash-recovery test.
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
10. ~~`deploy_cluster.py`'s process-kill step is not reliable~~ — **fixed**, see
    the systemd process supervision update above: the one-time migration step
    now uses `pgrep -f '<pattern>' | xargs -r kill -9` instead of
    `pkill -9 -f '<pattern>'`, which was empirically confirmed unreliable
    against these specific long-lived processes on this cluster (true root
    cause of *why* `pkill -f` failed here was not determined, but the fix is
    verified live and, since this migration step only matters once per node,
    cannot recur going forward — every later deploy is a plain
    `systemctl restart` against a process systemd already owns). A second,
    related bug found in post-merge review — the `pgrep -f` pattern also
    matched the systemd unit's own (absolute-path) `ExecStart=` process,
    making the "migration" step kill-and-restart the live process on *every*
    deploy rather than being an actual no-op after the first one — is also
    fixed, by narrowing the pattern to match only the old bare process's
    relative interpreter path (`./venv/bin/python3 app.py`), which the
    systemd-managed absolute path does not contain.
11. **Dashboards are reachable from the open internet with only a shared
    password protecting them** — appropriate for a research prototype per this
    phase's explicit decision, but worth scoping port 8000 to specific IPs/a
    VPN instead of "all" if this cluster is used beyond the current research
    context, since a shared password alone is weaker than the network-layer
    restriction the rest of the cluster (5000/5001) relies on.
