# Pre-shutdown evidence bundle — captured 2026-09-11

Everything in this folder was pulled directly from the live 5-node cluster before
it was decommissioned. It exists so the research manuscript's quantitative
section can cite **measured** numbers instead of a proposed methodology, and so
the cluster's final state is preserved after the servers themselves are gone.

## Files

| File | What it is | Use in the paper |
|---|---|---|
| `benchmark_model_deployment.json` | 50-trial run: propose → 3 automated votes → quorum resolution, for a **model deployment proposal**. Timed with `time.perf_counter()` from a script running *on the server node itself* — every HTTP call is a real cluster-internal network call, no SSH-per-step overhead in the timing. | Section 6.5 (replaces "proposed, not run") |
| `benchmark_dataset_approval.json` | Same methodology, 10-trial run, for a **dataset-governance proposal**. | Section 6.5 |
| `benchmark_model_deployment.py` / `benchmark_dataset_approval.py` | The exact scripts that produced the two files above — kept for reproducibility. | Methods / appendix |
| `merkle_snapshot.json` | Full Merkle log (all leaves + current root) at capture time — the complete, real audit trail this project's live testing produced. | Appendix / evidence of tamper-evident logging |
| `approved_datasets_snapshot.json` | Final state of the quorum-approved dataset registry. | Appendix |
| `public_keys_snapshot.json` | The 5 nodes' public keys (safe to keep — public material only, no private keys; renamed from `public_keys.json` since that filename is gitignored repo-wide). | Appendix, cryptography section |
| `resource_usage.txt` | Per-node uptime, memory, Merkle-log disk size, and systemd restart counts (`NRestarts=0` on every node, every service). | Section 6.1 (structural parameters) / reliability claim |
| `ufw_status.txt` | Firewall rules on all 5 nodes at capture time, confirming the documented network topology was actually enforced, not just intended. | Threat model / security section |

## Headline numbers (measured, N=50 and N=10 respectively)

**Model deployment** (propose → 3-of-4 automated approval → deployed), two independent 50-trial runs for a reproducibility check:

| Run | Mean | Median | p95 | Min | Max |
|---|---|---|---|---|---|
| Run 1 | 0.320 s | 0.320 s | 0.346 s | 0.298 s | 0.352 s |
| Run 2 | 0.317 s | 0.317 s | 0.338 s | 0.287 s | 0.348 s |

Sustained single-proposer throughput: **~3.1–3.2 proposals/sec** (wall-clock over 50 sequential trials, no concurrency).

**Dataset approval** (10 trials): mean 0.256 s, median 0.257 s, p95 0.280 s, throughput ~3.9/sec.

**Caveat to carry into the paper, unchanged from the manuscript's honesty framing:** this measures DCI's own protocol floor with zero simulated human review delay — it is not yet compared against an equivalent blockchain baseline running the same operation on the same topology. That comparison (Section 6.4's proposed methodology) still requires standing up a reference chain; these numbers are DCI's side of that comparison, measured for real, not DCI's side estimated.

## What this does *not* give you

No blockchain baseline was run — there was no equivalent permissioned-chain deployment on this infrastructure to benchmark against. These numbers support statements like *"DCI resolves a proposal in ~0.3s under these conditions"*; they do not yet support *"DCI is Nx faster than blockchain"* with a number for N. That comparison needs the reference-chain half of Section 6.4's methodology run separately.
