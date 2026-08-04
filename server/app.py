import json
import os
import subprocess
import threading
import time
import uuid

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
from flask import Flask, jsonify, request

from config import (
    APPROVED_DATASETS_PATH, CLIENTS, KEY_DIR, MERKLE_LOG_PATH, MERKLE_SYNC_INTERVAL_S,
    NODE_ID, SERVER_PORT, THRESHOLD,
)
from merkle import MerkleTree
from proposals import ProposalStore, binding_hash

app    = Flask(__name__)
merkle = MerkleTree(log_path=MERKLE_LOG_PATH)
store  = ProposalStore(total_validators=len(CLIENTS), threshold=THRESHOLD)

DEPLOY_SCRIPT = os.path.expanduser("~/app/deploy.sh")


def _load_approved_datasets() -> dict:
    if os.path.exists(APPROVED_DATASETS_PATH):
        with open(APPROVED_DATASETS_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save_approved_datasets() -> None:
    with open(APPROVED_DATASETS_PATH, "w", encoding="utf-8") as f:
        json.dump(approved_datasets, f, sort_keys=True)


approved_datasets = _load_approved_datasets()


def _private_key():
    with open(os.path.join(KEY_DIR, "private.pem"), "rb") as f:
        return load_pem_private_key(f.read(), password=None)


def _public_keys():
    with open(os.path.join(KEY_DIR, "public_keys.json"), encoding="utf-8-sig") as f:
        return json.load(f)


def sign(data: bytes) -> str:
    return _private_key().sign(data, padding.PKCS1v15(), hashes.SHA256()).hex()


def verify(node_id: str, data: bytes, sig_hex: str) -> bool:
    try:
        pub_pem = _public_keys()[node_id].encode()
        load_pem_public_key(pub_pem).verify(
            bytes.fromhex(sig_hex), data, padding.PKCS1v15(), hashes.SHA256()
        )
        return True
    except Exception:
        return False


def run_deploy(proposal: dict) -> str:
    """Execute deploy.sh with proposal JSON as stdin. Returns stdout output."""
    if not os.path.exists(DEPLOY_SCRIPT):
        return "deploy.sh not found — skipped"
    try:
        result = subprocess.run(
            ["bash", DEPLOY_SCRIPT],
            input=json.dumps(proposal),
            capture_output=True,
            text=True,
            timeout=30,
        )
        output = result.stdout.strip() or result.stderr.strip() or "deploy.sh ran with no output"
        if result.returncode != 0:
            return f"deploy.sh FAILED (exit {result.returncode}): {output}"
        return output
    except Exception as e:
        return f"deploy error: {e}"


@app.route("/health")
def health():
    return jsonify({"node": NODE_ID, "status": "ok", "merkle_root": merkle.root()})


@app.route("/propose", methods=["POST"])
def propose():
    body        = request.get_json(force=True)
    proposer_id = body.get("proposer_id")
    proposal    = body.get("proposal")
    signature   = body.get("signature")

    if not all([proposer_id, proposal, signature]):
        return jsonify({"error": "Missing fields: proposer_id, proposal, signature"}), 400

    proposal_bytes = json.dumps(proposal, sort_keys=True).encode()
    if not verify(proposer_id, proposal_bytes, signature):
        return jsonify({"error": "Invalid proposer signature"}), 403

    proposal_id            = str(uuid.uuid4())
    proposal["_id"]        = proposal_id
    proposal["_proposer"]  = proposer_id
    proposal["_timestamp"] = time.time()

    store.add(proposal_id, proposal)

    leaf = {"type": "proposal", "id": proposal_id, "proposer": proposer_id,
            "proposal_type": proposal.get("type", "model")}
    if proposal.get("type") == "dataset":
        leaf.update({"dataset_name": proposal.get("dataset_name"),
                     "dataset_hash": proposal.get("dataset_hash")})
    else:
        leaf.update({"model": proposal.get("name"), "version": proposal.get("version"),
                     "model_hash": proposal.get("model_hash")})
    merkle.add(leaf)

    return jsonify({"proposal_id": proposal_id, "status": "pending"})


@app.route("/pending")
def get_pending():
    return jsonify(store.pending())


@app.route("/resolved")
def get_resolved():
    return jsonify(store.resolved())


@app.route("/proposal/<proposal_id>")
def get_proposal(proposal_id):
    record = store.get(proposal_id)
    if record is None:
        return jsonify({"error": "not found"}), 404
    return jsonify(record)


@app.route("/approved-datasets")
def get_approved_datasets():
    """The quorum-approved dataset registry: name -> dataset_hash. A model
    proposal's dataset_hash must match an entry here (see validator.py's
    _check_dataset_approved) rather than being trusted on its own."""
    return jsonify(approved_datasets)


@app.route("/cast-vote", methods=["POST"])
def cast_vote():
    body        = request.get_json(force=True)
    node_id     = body.get("node_id")
    proposal_id = body.get("proposal_id")
    vote        = body.get("vote")
    reasons     = body.get("reasons", [])
    signature   = body.get("signature")

    if not all([node_id, proposal_id, vote, signature]):
        return jsonify({"error": "Missing node_id, proposal_id, vote, or signature"}), 400

    if vote not in ("approve", "reject"):
        return jsonify({"error": "vote must be 'approve' or 'reject'"}), 400

    record = store.get(proposal_id)
    if record is None:
        return jsonify({"error": "Unknown proposal_id"}), 404

    # Bind the vote to the server's own stored content hash for this
    # proposal (never a caller-supplied one) so a signature can't later be
    # replayed against a certificate claiming different content — model_hash
    # for a deployment proposal, dataset_hash for a dataset-approval one.
    content_hash = binding_hash(record["proposal"])
    vote_data = json.dumps(
        {"proposal_id": proposal_id, "vote": vote, "content_hash": content_hash},
        sort_keys=True,
    ).encode()
    if not verify(node_id, vote_data, signature):
        return jsonify({"error": "Invalid vote signature"}), 403

    result = store.record_vote(proposal_id, node_id, vote, reasons, signature)

    if result in ("not_pending", "already_voted"):
        return jsonify({"error": result}), 409

    record          = store.get(proposal_id)
    deploy_output   = None
    proposal_type   = record["proposal"].get("type", "model")

    if record["status"] == "deployed" and proposal_type == "dataset":
        name = record["proposal"].get("dataset_name")
        approved_datasets[name] = record["proposal"].get("dataset_hash")
        _save_approved_datasets()
        merkle.add({
            "type":         "dataset_approved",
            "proposal_id":  proposal_id,
            "dataset_name": name,
            "dataset_hash": approved_datasets[name],
            "votes":        record["votes"],
            "certificate":  record["certificate"],
        })
    elif record["status"] == "deployed":
        deploy_output = run_deploy(record["proposal"])
        merkle.add({
            "type":        "decision",
            "proposal_id": proposal_id,
            "decision":    "deployed",
            "votes":       record["votes"],
            "certificate": record["certificate"],
        })
    elif record["status"] == "rejected":
        merkle.add({
            "type":        "decision",
            "proposal_id": proposal_id,
            "decision":    "rejected",
            "votes":       record["votes"],
        })

    return jsonify({
        "proposal_id":   proposal_id,
        "status":        record["status"],
        "votes":         record["votes"],
        "certificate":   record["certificate"],
        "deploy_output": deploy_output,
    })


@app.route("/merkle")
def get_merkle():
    return jsonify({"root": merkle.root(), "entries": merkle.get_all()})


def send_merkle_sync_tick():
    """One round of pushing the full current leaf set + root to every
    validator. Sending full state (not a delta) means a validator that
    missed one tick is fully caught up by the next — no retry logic
    needed. Separated from the sleep loop so it's independently testable."""
    payload = {"leaves": merkle.get_all(), "root": merkle.root()}
    for client_id, info in CLIENTS.items():
        try:
            requests.post(
                f"http://{info['ip']}:{info['port']}/merkle-sync",
                json=payload,
                timeout=30,
            )
        except Exception:
            pass


def _merkle_sync_loop():
    while True:
        time.sleep(MERKLE_SYNC_INTERVAL_S)
        send_merkle_sync_tick()


if __name__ == "__main__":
    threading.Thread(target=_merkle_sync_loop, daemon=True).start()
    app.run(host="0.0.0.0", port=SERVER_PORT)
