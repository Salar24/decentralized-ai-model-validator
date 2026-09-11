# Attack-scenario reproduction — matched against the reference paper's own tests

The reference paper (Miller et al.) tested three specific attack scenarios against
their blockchain system: **data poisoning attempts, unauthorized model access, and
tampering with inference logs** — then reported qualitative results for each. These
three tests reproduce the same scenarios against the live DCI cluster, so the
comparison in the manuscript is methodologically matched, not just an architecture
table.

## Test 1 — Data poisoning attempt (`test1_*.json`)

A model proposal claimed the name of an already-approved dataset
(`DCI-Demo-MedicalImaging-v1`) but substituted a different, fabricated content
hash — simulating a proposer trying to sneak in different/poisoned data under an
approved dataset's identity. The proposal's own signature was valid (to isolate that
the *registry check*, not signature failure, is what catches this).

**Result:** `POST /propose` accepted it (the server never validates content — that's
advisory, by design), but `GET /precheck` immediately rejected it: `"dataset_hash
does not match the approved hash for 'DCI-Demo-MedicalImaging-v1'"`. Caught before
a single vote was cast.

**Reference paper's reported result for the same scenario:** "blockchain consensus
rejected malicious updates with inconsistent signatures" — their mechanism is
signature-consistency checking during federated-learning aggregation. DCI's
mechanism is different (a content registry populated only via independent
fetch-and-rehash at governance time) but the outcome is the same class of attack,
caught the same way: before it reaches deployment.

## Test 2 — Unauthorized access attempt (`test2_unauthorized_access.txt`)

Three direct attempts from a machine **not** in the cluster's IP allowlist:
1. `GET http://<server>:5000/pending` — the coordinator API, not the public dashboard.
2. `GET http://<client1>:5001/health` — a validator API, not the public dashboard.
3. `GET http://<server>:8000/api/pending` — the public dashboard's JSON API, unauthenticated.

**Result:** (1) and (2) timed out with no response at all (`curl` exit 28, HTTP
status `000`) — UFW silently drops packets from non-allowlisted IPs rather than
sending a TCP reset, so an attacker can't even confirm the port exists. (3) reached
the dashboard (it's intentionally public) but was correctly rejected with
`401 {"error":"unauthorized"}` since no session cookie was presented.

**Reference paper's reported result for the same scenario:** "Smart contracts
successfully enforced access control policies, blocking unauthorized attempts to
retrieve sensitive model artifacts." DCI enforces the equivalent guarantee at two
independent layers — network (UFW) and application (session auth) — rather than a
single smart-contract policy layer.

## Test 3 — Tampering with the audit log (`test3_tamper_attempt.txt`)

A fabricated `POST /merkle-sync` payload was sent directly to a validator
(client4), posing as the server's periodic sync push: a fake leaf and a wrong root,
attempting to make the validator sign off on log history it never actually saw.

**Result:** rejected outright — `{"accepted": false, "alert": "root mismatch: server
claimed ..., recomputed ..."}`. The validator's own `/integrity-status` immediately
reflected the alert. No signature was produced for the fabricated state.

**Reference paper's reported result for the same scenario:** "tampering with
inference logs" was one of the attack scenarios their smart contracts and immutable
ledger were tested against; their results state blockchain protocols "effectively
mitigated tampering." DCI's mechanism (each validator independently recomputes the
Merkle root and checks its own previously-seen leaves are an unchanged prefix)
produces the same outcome — tampering detected and flagged, not silently accepted.

## Summary for the manuscript

All three of the reference paper's own tested attack classes have a matched,
live-reproduced result on DCI, captured on the same day the cluster was
decommissioned. Mechanism differs in each case (registry lookup vs. signature
consistency; dual-layer network+app auth vs. smart contract; independent root
recomputation vs. ledger immutability) — outcome class is the same: all three
attacks are caught before they cause harm, not after.
