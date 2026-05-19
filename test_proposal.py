"""
Test script — run on any client node.
Sends proposal to the local client app (port 5001) which signs and forwards to server.
"""
import hashlib
import json
import os
import sys

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key

KEY_DIR      = os.path.expanduser("~/app/keys")
NODE_ID      = os.environ.get("NODE_ID", "client1")
CLIENT_URL   = "http://127.0.0.1:5001/propose"   # local client app handles signing

def load_private_key():
    with open(os.path.join(KEY_DIR, "private.pem"), "rb") as f:
        return load_pem_private_key(f.read(), password=None)

def sign(data: bytes) -> str:
    return load_private_key().sign(data, padding.PKCS1v15(), hashes.SHA256()).hex()

def fake_sha256(seed: str) -> str:
    return "sha256:" + hashlib.sha256(seed.encode()).hexdigest()

# --- Build the dataset_hash and sign it (proves dataset integrity) ---
dataset_hash = fake_sha256("imagenet-2024-v3-clean")
dataset_sig  = sign(dataset_hash.encode())

proposal = {
    "name":              "resnet50-security-v2",
    "version":           "2.1.0",
    "description":       "ResNet50 fine-tuned on secure ImageNet subset",
    "model_hash":        fake_sha256("resnet50-weights-epoch50"),
    "dataset_name":      "ImageNet-2024-v3",
    "dataset_hash":      dataset_hash,
    "dataset_signature": dataset_sig,
    "training_env": {
        "python_version":    "3.11.5",
        "framework":         "pytorch",
        "framework_version": "2.1.0",
        "os":                "Ubuntu 24.04",
        "packages_hash":     fake_sha256("requirements-pytorch211-frozen"),
    },
    "metrics": {
        "accuracy": 0.943,
        "loss":     0.118,
        "epochs":   50,
    },
}

print(f"Submitting proposal as {NODE_ID}...")
print(f"  Model   : {proposal['name']} v{proposal['version']}")
print(f"  Accuracy: {proposal['metrics']['accuracy']}   Loss: {proposal['metrics']['loss']}")
print(f"  Dataset : {proposal['dataset_name']}  ({dataset_hash[:20]}...)")
print()

# The client app signs it with its private key before forwarding to the server
resp = requests.post(CLIENT_URL, json={"proposal": proposal}, timeout=120)
result = resp.json()
print(json.dumps(result, indent=2))

decision = result.get("decision", "unknown")
print()
if decision == "deploy":
    print(f"CONSENSUS REACHED — deployed  ({result['approvals']}/{result['total']} votes)")
    if result.get("deploy_output"):
        print(f"  Deploy: {result['deploy_output']}")
else:
    print(f"REJECTED — {result.get('approvals',0)}/{result.get('total',0)} approvals (need {result.get('threshold',3)})")
    for node, detail in result.get("vote_details", {}).items():
        if detail.get("vote") != "approve":
            print(f"  {node}: {detail.get('reasons')}")
