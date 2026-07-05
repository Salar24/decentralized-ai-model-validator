import json
import os

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
from flask import Flask, jsonify, request

from config import CLIENT_PORT, KEY_DIR, NODE_ID, SERVER_IP, SERVER_PORT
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


@app.route("/health")
def health():
    return jsonify({"node": NODE_ID, "status": "ok"})


@app.route("/validate", methods=["POST"])
def validate():
    body       = request.get_json(force=True)
    proposal   = body.get("proposal")
    server_sig = body.get("server_signature")

    if not proposal or not server_sig:
        return jsonify({"error": "Missing proposal or server_signature"}), 400

    proposal_bytes = json.dumps(proposal, sort_keys=True).encode()
    if not verify("server", proposal_bytes, server_sig):
        return jsonify({"error": "Invalid server signature"}), 403

    vote, reasons = validate_proposal(proposal, _public_keys())

    proposal_id = proposal.get("_id", "")
    vote_data   = json.dumps({"proposal_id": proposal_id, "vote": vote}, sort_keys=True).encode()
    signature   = sign(vote_data)

    return jsonify({
        "node":      NODE_ID,
        "vote":      vote,
        "reasons":   reasons,
        "signature": signature,
    })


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


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=CLIENT_PORT)
