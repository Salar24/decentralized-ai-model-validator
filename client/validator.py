"""
Validation logic for AI model proposals.
Each validator independently checks these before casting a vote.
"""
import hashlib
import json
import re
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_public_key

# Thresholds — tweak per validator to simulate independent criteria
MIN_ACCURACY        = 0.70
MAX_LOSS            = 1.00
MAX_PROPOSAL_AGE_S  = 600        # 10 minutes
ALLOWED_FRAMEWORKS  = {"pytorch", "tensorflow", "jax", "sklearn"}
ALLOWED_PY_MAJOR    = {3}        # only Python 3.x

REQUIRED_TOP_FIELDS = {
    "name", "version", "model_hash",
    "dataset_name", "dataset_hash", "dataset_signature",
    "training_env", "metrics",
}
REQUIRED_ENV_FIELDS = {"python_version", "framework", "framework_version", "packages_hash"}
REQUIRED_METRIC_FIELDS = {"accuracy", "loss"}


def _check_schema(proposal: dict) -> str | None:
    missing = REQUIRED_TOP_FIELDS - set(proposal.keys())
    if missing:
        return f"Missing fields: {missing}"
    missing_env = REQUIRED_ENV_FIELDS - set(proposal["training_env"].keys())
    if missing_env:
        return f"Missing training_env fields: {missing_env}"
    missing_metrics = REQUIRED_METRIC_FIELDS - set(proposal["metrics"].keys())
    if missing_metrics:
        return f"Missing metrics fields: {missing_metrics}"
    return None


def _check_dataset_signature(proposal: dict, public_keys: dict) -> str | None:
    """
    Proposer must have signed the dataset_hash with their private key.
    This proves they explicitly committed to that specific dataset.
    """
    proposer_id = proposal.get("_proposer")
    if not proposer_id or proposer_id not in public_keys:
        return f"Unknown proposer: {proposer_id}"

    try:
        pub_key = load_pem_public_key(public_keys[proposer_id].encode())
        pub_key.verify(
            bytes.fromhex(proposal["dataset_signature"]),
            proposal["dataset_hash"].encode(),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except Exception as e:
        return f"Dataset signature invalid: {e}"
    return None


def _check_model_hash(proposal: dict) -> str | None:
    h = proposal.get("model_hash", "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", h):
        return f"model_hash must be 'sha256:<64 hex chars>', got: {h!r}"
    return None


def _check_dataset_hash(proposal: dict) -> str | None:
    h = proposal.get("dataset_hash", "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", h):
        return f"dataset_hash must be 'sha256:<64 hex chars>', got: {h!r}"
    return None


def _check_training_env(proposal: dict) -> str | None:
    env = proposal["training_env"]

    framework = env.get("framework", "").lower()
    if framework not in ALLOWED_FRAMEWORKS:
        return f"Framework '{framework}' not in allowed list {ALLOWED_FRAMEWORKS}"

    py_ver = env.get("python_version", "")
    try:
        major = int(py_ver.split(".")[0])
        if major not in ALLOWED_PY_MAJOR:
            return f"Python major version {major} not allowed"
    except (ValueError, IndexError):
        return f"Invalid python_version: {py_ver!r}"

    if not re.fullmatch(r"sha256:[0-9a-f]{64}", env.get("packages_hash", "")):
        return "packages_hash must be 'sha256:<64 hex chars>'"

    return None


def _check_metrics(proposal: dict) -> str | None:
    metrics = proposal["metrics"]
    try:
        accuracy = float(metrics["accuracy"])
        loss     = float(metrics["loss"])
    except (ValueError, TypeError) as e:
        return f"Metrics must be numeric: {e}"

    if accuracy < MIN_ACCURACY:
        return f"Accuracy {accuracy:.4f} below minimum {MIN_ACCURACY}"
    if loss > MAX_LOSS:
        return f"Loss {loss:.4f} above maximum {MAX_LOSS}"
    return None


def _check_freshness(proposal: dict) -> str | None:
    ts = proposal.get("_timestamp")
    if ts is None:
        return "Missing _timestamp"
    age = time.time() - float(ts)
    if age > MAX_PROPOSAL_AGE_S:
        return f"Proposal too old: {age:.0f}s (max {MAX_PROPOSAL_AGE_S}s)"
    return None


def validate_proposal(proposal: dict, public_keys: dict) -> tuple[str, list[str]]:
    """
    Run all checks. Returns ("approve"|"reject", [list of reasons]).
    Rejects on the first hard failure; collects all reasons if rejecting.
    """
    reasons = []

    checks = [
        _check_schema,
        _check_model_hash,
        _check_dataset_hash,
        lambda p: _check_dataset_signature(p, public_keys),
        _check_training_env,
        _check_metrics,
        _check_freshness,
    ]

    for check in checks:
        reason = check(proposal)
        if reason:
            reasons.append(reason)

    if reasons:
        return "reject", reasons
    return "approve", ["All checks passed"]
