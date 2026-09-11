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

## Update 2026-08-04 — certificate/content-hash binding + dataset governance + independent artifact verification

Shipped and live-verified against the real 5-node cluster, in two parts:

**1. Closed the certificate/model-content binding gap (previously item 7 below).** A
vote's signature now covers `{proposal_id, vote, content_hash}` instead of just
`{proposal_id, vote}` — `content_hash` is `model_hash` for a model proposal or
`dataset_hash` for a dataset proposal (`proposals.py`'s `binding_hash()`), and the server
reconstructs it from **its own stored proposal**, never a caller-supplied value, before
verifying. This means a compromised server can no longer collect valid approve
signatures for one piece of content and then bundle a certificate claiming different
content — the signatures themselves would fail to verify against the swapped hash. A new
regression test (`test_cast_vote_signature_invalid_if_model_hash_swapped_after_signing`,
plus a dataset-type equivalent) directly proves this: sign a vote, swap the stored hash,
confirm the signature is then rejected. The Merkle proposal leaf also now records
`model_hash` (previously only `model`/`version`), closing the other half of the gap
described in the original "New limitation" note above.

**2. Added dataset governance + independent artifact verification.** Motivated by a gap
noted while comparing this project against the reference blockchain-based cloud-native
AI security paper it's positioned against for the research writeup: neither that paper's
design nor this project's own `dataset_signature`/`model_hash` checks previously verified
a claimed hash against real content — both only proved internal consistency (a valid
signature over *some* hash) and format, never that the hash actually corresponded to
anything real. Two schema additions and one new proposal type close that gap here:
- **`model_url`** on model proposals — each validator independently fetches it and
  re-hashes the content, comparing to the claimed `model_hash` (`_check_model_artifact_hash`
  in `client/validator.py`). Previously `model_hash` was just a claimed string in the
  right format with nothing behind it.
- **Dataset-approval proposals** (`type: "dataset"`, with `dataset_name`, `dataset_hash`,
  `dataset_url`) — reuse the *exact same* propose → precheck → 3-of-4-vote → quorum
  machinery as model proposals, but resolve into the `approved_datasets` registry
  (`server/app.py`, persisted to `approved_datasets.json`, exposed via
  `GET /approved-datasets`) instead of running `deploy.sh`. Each validator independently
  fetches `dataset_url` and re-hashes it before voting (`_check_dataset_artifact_hash`) —
  this is the one place the system actually *proves* a claimed dataset hash matches real
  content, rather than trusting a signature over the hash string alone.
- **Model proposals now check `dataset_hash` against the approved registry**
  (`_check_dataset_approved`) instead of only checking its format — a proposer claiming
  an approved dataset *name* while substituting a different (unapproved/altered) hash is
  now caught and rejected, live-verified with exactly this attack (see below).

Deliberate design point for the research writeup: the expensive verification (fetching
and re-hashing real content over the network) happens once per dataset, at governance
time. Every model proposal after that is a cheap registry lookup — the same
propose/vote/Merkle-log path is reused for a second governance purpose rather than
building a separate trust mechanism.

**Live end-to-end verification against the real cluster** (not local-only): uploaded two
real test artifacts to the server's Flask `static/` folder (exempt from the dashboard's
login gate, so reachable by all validator nodes and used here purely as a stand-in
content host for the simulation), computed their real sha256 hashes locally, then:
1. Submitted a dataset-approval proposal from client1, confirmed `GET /precheck/<id>`
   independently fetched and re-hashed the artifact and returned `"approve"`, got 3/4
   approvals, confirmed `status: "deployed"` with **no** `deploy_output` (dataset
   proposals don't run `deploy.sh`) and `certificate.type: "dataset"`, and confirmed
   `GET /approved-datasets` now contained the new entry.
2. Submitted a model proposal referencing that approved dataset with a matching
   `model_url`, confirmed precheck passed every check including the new registry lookup
   and artifact-hash match, got 3/4 approvals, confirmed `status: "deployed"` with a real
   `deploy_output` and `certificate.type: "model"`.
3. Submitted a model proposal claiming the **same approved dataset name** but with a
   substituted `dataset_hash` (simulating a proposer lying about which dataset was
   actually used) — confirmed `GET /precheck/<id>` correctly rejected it with
   `"dataset_hash does not match the approved hash for 'ImageNet-2024-DCI'"`, without
   ever needing a vote to catch it.

**Two bugs found and fixed during this phase, not deferred:**
- `client/validator.py`'s `_check_training_env`/`_check_metrics` indexed
  `proposal["training_env"]`/`proposal["metrics"]` directly — a proposal missing either
  top-level key (malformed, or a dataset-type proposal accidentally routed through the
  model-validation path) would crash `validate_proposal()` with an unhandled `KeyError`
  instead of cleanly rejecting. Fixed to use `.get(..., {})`; caught while writing tests
  for the new dispatch logic, not the original ask, but adjacent and cheap to fix.
- `deploy_cluster.py`'s SFTP session to this specific cluster's network path turned out
  to be reproducibly flaky — connections dropped mid-session (not tied to any specific
  operation; the failure point moved between `mkdir`/`stat`/first-file-upload across
  repeated attempts) roughly 1 in 3 deploy attempts during this phase's rollout, most
  likely a network/host characteristic of this Hetzner path rather than anything in the
  script. True root cause not identified (mirrors the unresolved `pkill -f` root cause
  from item 10's original fix). Mitigated, not fixed: `deploy_node()` calls are now
  wrapped in a 3-attempt retry with backoff in the main loop, and `mkdir_p` checks
  `sftp.stat()` before attempting a mutating `mkdir`. Eventually got a clean deploy to
  all 5 nodes across a few script re-runs.

Full design/plan docs were not written for this phase (small enough in scope to track
here directly) — this update section is the record.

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
6. **Automated tests now exist for `validator.py`** (`client/tests/test_validator.py`,
   added this phase — dataset/model artifact-hash checks, registry check, dispatch) in
   addition to the newer modules from earlier phases. Still no tests for `gen_keys.py`
   or the original synchronous propose-path routes' edge cases.
7. ~~Certificate doesn't bind to model content~~ — **done**, see the 2026-08-04 update
   above: votes now sign `{proposal_id, vote, content_hash}`, verified server-side
   against the server's own stored proposal, live-verified and covered by regression
   tests for both model and dataset proposal types.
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
12. **`model_url`/`dataset_url` fetches are an SSRF-shaped surface** — a validator
    node will issue an HTTP GET to whatever URL a proposal supplies, from a
    process that also holds that node's private key and cluster network
    position. Fine for this research prototype's threat model (proposers are
    already trusted cluster members with signing keys), but worth an explicit
    caveat in the writeup, and a candidate hardening step (URL allowlist by
    scheme/host, or routing artifact fetches through a sandboxed fetcher) if
    this cluster ever accepts proposals from untrusted or external parties.
13. **`approved_datasets` is server-authoritative, fetched live by validators over
    HTTP** (`GET /approved-datasets`) rather than derived from the locally-verified
    Merkle log each validator already cross-signs. Consistent with how proposal
    content itself is already fetched live from the server rather than
    reconstructed from Merkle leaves, but it does mean the registry inherits the
    same trust-the-server-between-syncs window as the rest of live state — a
    deliberate simplification for this phase, not a regression, but worth
    tightening (e.g. deriving the registry from independently-verified Merkle
    leaves instead) if the research writeup wants to claim the registry itself is
    tamper-evident in real time rather than within the existing 60s sync window.
14. **`deploy_cluster.py`'s SFTP session against this specific cluster's network
    path is reproducibly flaky** (see the 2026-08-04 update above) — mitigated
    with a 3-attempt retry-with-backoff around each node's deploy, but the true
    root cause (mirrors the still-unexplained `pkill -f` unreliability from item
    10) was not identified. Worth revisiting if it starts requiring more than a
    couple of retries to get a clean deploy.
15. **Neither DCI nor the reference blockchain paper can prove a model was
    *causally* trained on its claimed dataset — this is a fundamental limit,
    not an implementation gap, and belongs in the manuscript's limitations
    section explicitly rather than being glossed over.**
    - **What's actually verified today:** the claimed `dataset_hash` matches a
      real, quorum-approved dataset (not fabricated, not substituted — see
      the 2026-08-04 dataset-governance update above), and the claimed
      `model_hash` corresponds to real, fetchable artifact content (not an
      arbitrary string). Both are closed gaps the reference paper's design
      doesn't address at all — it never verifies claimed hashes against real
      content either.
    - **What's not, and can't be, verified by any signature-based scheme:**
      that the model at `model_url` was *causally produced by* training on
      the data behind `dataset_hash`. A proposer can claim an approved,
      legitimate dataset while actually training on (or fabricating) something
      else entirely, and no check in this system — or in the reference
      blockchain paper's design — would catch it. Proving that requires a
      fact about the physical training process (what data actually flowed
      through a GPU), which cryptographic signatures over hashes cannot
      establish after the fact, regardless of whether the ledger is a
      blockchain or DCI's Merkle log.
    - **Candidate mitigation discussed, not built: a shard-manifest + signed
      training log.** Approved datasets would carry a manifest of
      shard/chunk hashes (not just one whole-dataset hash) — reusing this
      repo's existing Merkle-tree code. A proposer would submit a signed log
      of which shard hashes were consumed during training; validators would
      confirm every logged shard hash actually appears in the approved
      dataset's manifest, optionally spot-checking a random sample against
      the real content. This raises the cost of a lazy/careless lie (claiming
      wildly unrelated data) and is buildable with existing infrastructure,
      but **does not close the causal-training gap** — a proposer can still
      fabricate a plausible log without having trained on anything, since
      nothing forces the log-writing process to actually be the training
      process. Only hardware attestation (a TEE proving *this exact code, on
      this exact hardware, produced this log*) closes that specific loophole,
      and TEEs carry their own well-documented attack history (side-channels,
      vendor-key compromises) — not pursued here: these are plain VMs with no
      TEE-capable hardware exposed, and GPU confidential computing is
      bleeding-edge, deployable-in-theory-only for a research prototype at
      this scope.
    - **Framing for the manuscript:** this is not a DCI-specific weakness to
      apologize for — it's a ceiling every hash-and-sign provenance scheme
      hits, blockchain included, for the same underlying reason. Stating it
      explicitly, with the layered "what's proven vs. what fundamentally
      can't be" breakdown above, is more defensible than implying either
      system solves model provenance end-to-end.

## Update 2026-09-11 — live latency benchmark run + evidence archived before cluster shutdown

The manuscript's Section 6.4 (`docs/evidence/...` — see below) previously proposed
a benchmark methodology and explicitly labeled it "not yet run." With the
cluster about to be decommissioned, that methodology was actually executed
live against all 5 real nodes — this is genuine measured data, not a
projection, and item 15 above's honest framing continues to apply: these
numbers describe DCI's own protocol latency, not a blockchain comparison.

**What was run:** a benchmark script uploaded to and executed *on the server
node* (avoiding the SSH-per-step overhead that made earlier ad-hoc live demos
unsuitable for timing), driving the real client APIs over the cluster's real
internal network with zero simulated human review delay:

- **Model deployment** (propose → 3 automated approvals → `deployed`): two
  independent 50-trial runs. Run 1: mean 0.320s, median 0.320s, p95 0.346s,
  min 0.298s, max 0.352s. Run 2: mean 0.317s, p95 0.338s. Throughput
  ≈3.1–3.2 proposals/sec sustained, single proposer, no concurrency.
- **Dataset approval** (propose → 3 automated approvals → `deployed`):
  10 trials, mean 0.256s, median 0.257s, p95 0.280s, throughput ≈3.9/sec —
  faster than model deployment, consistent with one fewer registry check per
  vote.
- Both proposal types resolved successfully in 100% of trials (60/60).

**Before shutdown, a full evidence bundle was pulled from the live cluster and
committed to the repo at `docs/evidence/2026-09-11-pre-shutdown/`** (see that
directory's own `README.md` for the file-by-file breakdown), since this is the
last point any of it can be captured firsthand:

- The two benchmark scripts and their raw JSON output (latencies, throughput).
- A full Merkle log snapshot (308 KB, all leaves + root) — the complete real
  audit trail this project's live testing produced.
- The final `approved_datasets` registry snapshot.
- `public_keys.json` (public key material only — safe to keep, no private keys).
- Per-node resource usage: host uptime (132 days on the underlying VMs),
  memory, Merkle-log disk size, and systemd restart counts — **0 restarts on
  every unit, every node**, at capture time, corroborating the earlier
  crash-recovery claim with a real long-run reliability number rather than
  just the one-off `SIGKILL` test.
- `ufw status verbose` from all 5 nodes, confirming the documented firewall
  topology (item 5 above) was still actually enforced at the end of the
  project's life, not just at the point it was last checked.
- Deployed-code hashes (`sha256sum`) for `server/app.py`, `proposals.py`,
  `merkle.py` cross-checked against the repo — byte-identical, confirming no
  drift had crept in since the last deploy.

**What this does *not* provide, stated the same way the manuscript states it:**
no equivalent blockchain baseline was stood up on this infrastructure, so
there is still no number for "DCI is N× faster than blockchain" — only for
"DCI resolves a decision in ~0.3s under these conditions." That comparison is
the one piece of the original benchmark methodology still undone; everything
else in it has now actually been executed, on the real cluster, before it
went away.

**Also captured before shutdown: the reference paper's own three tested attack
scenarios (data poisoning, unauthorized access, log tampering), reproduced live
against DCI** — a methodologically matched comparison rather than an abstract
architecture table. Archived at
`docs/evidence/2026-09-11-pre-shutdown/attack-scenarios/` (see that folder's own
`README.md`):

1. **Data poisoning equivalent** — a model proposal claimed an approved
   dataset's name with a substituted content hash (valid signature, dishonest
   content claim only). Rejected at precheck before any vote:
   `"dataset_hash does not match the approved hash"`.
2. **Unauthorized access** — direct requests to the coordinator and validator
   APIs from a non-allowlisted IP got no response at all (firewall-level drop);
   an unauthenticated request to the public dashboard's JSON API got a clean
   `401`. Both the network-layer and app-layer controls held.
3. **Log tampering** — a fabricated `/merkle-sync` payload (fake leaf, wrong
   root) posted directly to a validator was rejected outright
   (`accepted: false`, with an alert), immediately visible in that validator's
   own integrity status.

All three land in the manuscript as Section 4.1, alongside the reference
paper's own reported result for the same scenario in each case.

## Update 2026-09-11 (same day) — cluster decommissioning

The 5-node live cluster is being shut down after this evidence capture. Going
forward, this repo's code should be read as the historical, final state of
what ran in production — `PROJECT_CONTEXT.md`'s architecture description and
this file's "What's left" list below remain accurate as a record of the
system as built and verified, but **there is no longer live infrastructure to
re-verify against.** Any future work on this codebase (e.g. the blockchain
baseline benchmark, or the registry Merkle-derivation fix in item 13) will
need a fresh deployment — `cluster_nodes.json`/`SENSITIVE_NOTES.md` describe
infrastructure that, as of this update, no longer exists.
