import json
import os
import subprocess
import time
import uuid

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
from flask import Flask, jsonify, request

from config import CLIENTS, KEY_DIR, NODE_ID, SERVER_PORT, THRESHOLD
from merkle import MerkleTree

app    = Flask(__name__)
merkle = MerkleTree()

DEPLOY_SCRIPT = os.path.expanduser("~/app/deploy.sh")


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
        return result.stdout.strip() or result.stderr.strip() or "deploy.sh ran with no output"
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

    merkle.add({"type": "proposal", "id": proposal_id, "proposer": proposer_id,
                "model": proposal.get("name"), "version": proposal.get("version")})

    server_sig   = sign(json.dumps(proposal, sort_keys=True).encode())
    votes        = {}
    vote_details = {}

    for client_id, info in CLIENTS.items():
        try:
            resp = requests.post(
                f"http://{info['ip']}:{info['port']}/validate",
                json={"proposal": proposal, "server_signature": server_sig},
                timeout=30,
            )
            data     = resp.json()
            vote     = data.get("vote")
            vote_sig = data.get("signature")
            reasons  = data.get("reasons", [])

            vote_data = json.dumps({"proposal_id": proposal_id, "vote": vote}, sort_keys=True).encode()
            if verify(client_id, vote_data, vote_sig):
                votes[client_id]        = vote
                vote_details[client_id] = {"vote": vote, "reasons": reasons}
            else:
                votes[client_id]        = "invalid_signature"
                vote_details[client_id] = {"vote": "invalid_signature", "reasons": []}
        except Exception as exc:
            votes[client_id]        = f"error"
            vote_details[client_id] = {"vote": "error", "reasons": [str(exc)]}

    approvals    = sum(1 for v in votes.values() if v == "approve")
    decision     = "deploy" if approvals >= THRESHOLD else "reject"
    deploy_output = ""

    if decision == "deploy":
        deploy_output = run_deploy(proposal)

    merkle.add({
        "type":        "decision",
        "proposal_id": proposal_id,
        "decision":    decision,
        "approvals":   approvals,
        "votes":       votes,
    })

    return jsonify({
        "proposal_id":   proposal_id,
        "decision":      decision,
        "approvals":     approvals,
        "total":         len(CLIENTS),
        "threshold":     THRESHOLD,
        "vote_details":  vote_details,
        "deploy_output": deploy_output,
        "merkle_root":   merkle.root(),
    })


@app.route("/merkle")
def get_merkle():
    return jsonify({"root": merkle.root(), "entries": merkle.get_all()})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=SERVER_PORT)
