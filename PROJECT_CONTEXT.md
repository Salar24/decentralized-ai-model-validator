# Consensus-Based AI Model Security System

## Research Goal
Replacing blockchain with a **consensus-based validation system for AI model security**.
Before an AI model is deployed, a quorum of validator nodes independently verifies its
integrity (dataset provenance, training environment, metrics) and approves it via
cryptographic voting. This is lighter than blockchain but provides similar tamper-proof
auditability via a Merkle tree.

---

## System Architecture

```
         [Any Client]
              |
         POST /propose
              |
           [Server]  <-- verifies proposer signature
              |            logs proposal in Merkle tree
              |            broadcasts to all 4 clients
         _____|_____
        |    |    |  |
      [C1] [C2] [C3] [C4]   <-- each independently validates
        |    |    |  |           signs vote with private key
         -----+-----
              |
           [Server]  <-- verifies all 4 signatures
                          counts approvals
                          if >= 3: DEPLOY (run deploy.sh)
                          logs decision in Merkle tree
                          returns result to proposer
```

### Consensus Rule
- **3 out of 4** validator approvals required to deploy
- Any client can act as proposer at any time
- Proposer also votes as a validator

### Infrastructure
- 1 Server node (coordinator) + 4 Client nodes (validators/proposers)
- All nodes run Ubuntu 24.04
- Server on port 5000, clients on port 5001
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

### Signature Flow
1. **Proposer signs entire proposal** → sent to server in `/propose`
2. **Server verifies proposer signature**, then signs the proposal itself → sent to validators in `/validate`
3. **Each validator verifies server signature**, evaluates proposal, signs `{proposal_id, vote}` → returned to server
4. **Server verifies each validator's signature** before counting votes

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

Server automatically appends `_id`, `_proposer`, `_timestamp` before broadcasting.

---

## Validation Logic (each validator checks all of these)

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

---

## File Structure

```
server/
  app.py        — Flask API: /propose, /merkle, /health + consensus logic
  merkle.py     — MerkleTree implementation
  config.py     — client IPs, threshold, ports (fill in your own IPs)
  deploy.sh     — runs on approved proposals

client/
  app.py        — Flask API: /validate, /propose, /health
  config.py     — server IP, port, NODE_ID from env var
  validator.py  — full validation logic (core research file)

gen_keys.py     — one-time RSA key generation script (run once per node)
test_proposal.py — fires a test proposal through the system
```

---

## Setup Steps

1. Deploy 5 servers (1 server node + 4 client nodes)
2. Install Python 3, venv, flask/cryptography/requests on all nodes
3. Configure UFW firewall (server:5000 open to clients, clients:5001 open to server)
4. Run `gen_keys.py` on each node to generate RSA key pairs
5. Collect all public keys into `public_keys.json` and distribute to all nodes
6. Fill in real IPs in `server/config.py` and `client/config.py`
7. Start server node first, then all 4 clients
8. Run `test_proposal.py` on any client to test end-to-end

---

## Progress

- [x] Phase 1 — Environment setup on all 5 nodes
- [x] Phase 2 — RSA key generation and distribution
- [x] Phase 3 — Server node: Flask API + Merkle tree + deploy script
- [x] Phase 4 — Client nodes: Flask API + full validation logic
- [x] Phase 5 — End-to-end test (fixed 2026-07-05, see Resolved Issue below; verified live: 4/4 approvals, deploy.sh ran, `deployments.log` written)
- [x] Phase 6 — Rejection case testing (verified live 2026-07-05: low-accuracy proposal correctly rejected 0/4 with per-validator reasons)
- [ ] Phase 7 — Merkle tree integrity verification (root computation confirmed correct live, but see Known Limitation below — tree is not persisted)

## Resolved Issue — Signature Verification Bug (fixed 2026-07-05)

`POST /propose` always returned `{"error": "Invalid proposer signature"}`, even for a correctly-signed proposal.

**Actual root cause:** `public_keys.json` (as distributed to every node via `pscp` from Windows) has a UTF-8 BOM. `_public_keys()` in both `server/app.py` and `client/app.py` opened it with the default encoding, so `json.load()` raised `JSONDecodeError: Unexpected UTF-8 BOM`. That call happens *inside* `verify()`'s `try/except Exception: return False`, so the parse failure was silently swallowed and every signature check returned `False` — regardless of whether the signature was actually valid. It was never a JSON re-serialization mismatch (verified directly: client-signed bytes and server-reconstructed bytes are byte-identical after the HTTP round trip).

**Fix applied:** `_public_keys()` in both files now opens the file with `encoding="utf-8-sig"` (tolerates a BOM whether present or not). Also stripped the BOM from the repo's `public_keys.json` for cleanliness. Deployed to all 5 nodes and processes restarted; re-verified live with a full propose → validate → consensus → deploy round trip.

## Known Limitation — Merkle Tree Is Not Persisted

`MerkleTree` (`server/merkle.py`) keeps `self.leaves` only in the Flask process's memory (`server/app.py:17`). Restarting the server process — which happens on every deploy of a code fix, including the one above — silently wipes the entire audit history and resets the Merkle root. For a system whose stated research goal is "tamper-proof auditability," this is a gap: there is currently no on-disk log or external anchor of the tree, so a restart (accidental or malicious) erases the audit trail with no detection mechanism. Worth deciding whether Phase 7 should address this before calling Merkle integrity "verified."
