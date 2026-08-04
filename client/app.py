import json
import os

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
from flask import Flask, jsonify, request

from config import CLIENT_PORT, KEY_DIR, MERKLE_STATE_PATH, NODE_ID, SERVER_IP, SERVER_PORT
from merkle_verify import MerkleVerifier
from validator import validate_proposal

app = Flask(__name__)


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


def _approved_datasets() -> dict:
    try:
        resp = requests.get(f"http://{SERVER_IP}:{SERVER_PORT}/approved-datasets", timeout=10)
        resp.raise_for_status()
        return resp.json()
    except Exception:
        return {}


def _binding_hash(proposal: dict) -> str | None:
    if proposal.get("type") == "dataset":
        return proposal.get("dataset_hash")
    return proposal.get("model_hash")


verifier = MerkleVerifier(MERKLE_STATE_PATH, sign_fn=sign)


@app.route("/health")
def health():
    return jsonify({"node": NODE_ID, "status": "ok"})


@app.route("/propose", methods=["POST"])
def propose():
    """Submit a proposal to the server on behalf of this client."""
    body     = request.get_json(force=True)
    proposal = body.get("proposal")

    if not proposal:
        return jsonify({"error": "Missing proposal"}), 400

    proposal_bytes = json.dumps(proposal, sort_keys=True).encode()
    signature      = sign(proposal_bytes)

    try:
        resp = requests.post(
            f"http://{SERVER_IP}:{SERVER_PORT}/propose",
            json={"proposer_id": NODE_ID, "proposal": proposal, "signature": signature},
            timeout=60,
        )
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502


@app.route("/cast-vote", methods=["POST"])
def cast_vote():
    """Human clicks Approve/Reject in the dashboard, which calls this.
    Deliberately ignores any `reasons` the caller supplies — the dashboard
    is just a UI, not a trust boundary for what gets recorded as the
    automatic check's findings, so this re-derives them fresh."""
    body        = request.get_json(force=True)
    proposal_id = body.get("proposal_id")
    vote        = body.get("vote")

    if not proposal_id or vote not in ("approve", "reject"):
        return jsonify({"error": "Missing proposal_id or invalid vote"}), 400

    try:
        proposal_resp = requests.get(
            f"http://{SERVER_IP}:{SERVER_PORT}/proposal/{proposal_id}", timeout=30
        )
    except Exception as exc:
        return jsonify({"error": f"Could not reach server: {exc}"}), 502

    if proposal_resp.status_code != 200:
        return jsonify({"error": "Proposal not found on server"}), 404

    proposal = proposal_resp.json()["proposal"]
    _, reasons = validate_proposal(proposal, _public_keys(), _approved_datasets())

    vote_data = json.dumps(
        {"proposal_id": proposal_id, "vote": vote, "content_hash": _binding_hash(proposal)},
        sort_keys=True,
    ).encode()
    signature = sign(vote_data)

    try:
        server_resp = requests.post(
            f"http://{SERVER_IP}:{SERVER_PORT}/cast-vote",
            json={
                "node_id":     NODE_ID,
                "proposal_id": proposal_id,
                "vote":        vote,
                "reasons":     reasons,
                "signature":   signature,
            },
            timeout=30,
        )
        return jsonify(server_resp.json()), server_resp.status_code
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502


@app.route("/precheck/<proposal_id>")
def precheck(proposal_id):
    """Read-only: run the automatic checks against a pending proposal and
    return the findings, without signing or casting a vote. Lets a human
    see what the auto-checks found before deciding."""
    try:
        proposal_resp = requests.get(
            f"http://{SERVER_IP}:{SERVER_PORT}/proposal/{proposal_id}", timeout=30
        )
    except Exception as exc:
        return jsonify({"error": f"Could not reach server: {exc}"}), 502

    if proposal_resp.status_code != 200:
        return jsonify({"error": "Proposal not found on server"}), 404

    proposal = proposal_resp.json()["proposal"]
    decision, reasons = validate_proposal(proposal, _public_keys(), _approved_datasets())
    return jsonify({"decision": decision, "reasons": reasons})


@app.route("/merkle-sync", methods=["POST"])
def merkle_sync():
    body   = request.get_json(force=True)
    leaves = body.get("leaves")
    root   = body.get("root")

    if leaves == [] and root is None:
        # Legitimate "nothing to sync yet" state (server's Merkle log is
        # empty, so compute_root([]) is None) — not a malformed request.
        return jsonify({"accepted": True, "signature": None, "alert": None})

    if leaves is None or root is None:
        return jsonify({"error": "Missing leaves or root"}), 400

    result = verifier.process_sync(leaves, root)
    return jsonify(result)


@app.route("/integrity-status")
def integrity_status():
    return jsonify(verifier.status())


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=CLIENT_PORT)
