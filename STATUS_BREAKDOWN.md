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

## What's left

1. **Merkle tree has no persistence** (`server/merkle.py` + `server/app.py:17`) — it's
   an in-memory Python list. Every restart of the server process (including the one
   just done to ship this fix) silently wipes the entire audit trail and resets the
   root to `null`. This undercuts the project's core "tamper-proof auditability"
   claim: there's no on-disk log, no external anchor, and no way to detect that a
   restart erased history. This is the main blocker for calling Phase 7 (Merkle
   integrity) actually done — worth a decision on scope (append-only file? periodic
   root checkpoint signed and stored off-node?) before treating it as finished.
2. **No process supervision** — all 5 Flask apps run as bare `python3 app.py`
   backgrounded over an SSH session. A node reboot or crash won't self-recover.
   Consider systemd units per `SENSITIVE_NOTES.md`'s existing restart commands.
3. **Flask dev server in production** — every log shows the standard "WARNING: This
   is a development server" banner. Fine for research, but flag before any
   longer-running or higher-load use.
4. **`debug_sig.py`**, referenced in the original notes as the next diagnostic step,
   was never created and isn't needed anymore — root cause is confirmed directly
   (documented above). Safe to drop from the plan.
5. **UFW firewall rules** are documented as intended (`server:5000` open only to the 4
   client IPs, `client:5001` open only to the server) but were not verified as
   actually configured during this audit — worth an explicit check if that's a
   requirement for the research (currently the cluster relies on RSA signing rather
   than network-layer restriction for authenticity, which is fine, but the two are
   different guarantees).
6. **No automated test suite.** All verification so far (including today's) is manual,
   ad-hoc scripts run against the live cluster. Given this is a research project this
   may be intentional, but there's no regression protection if `validator.py`
   thresholds or the signing scheme change again.
