"""
Validation logic for AI model proposals.
Each validator independently checks these before casting a vote.
"""
import hashlib
import json
import re
import time

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_public_key

# Thresholds — tweak per validator to simulate independent criteria
MIN_ACCURACY        = 0.70
MAX_LOSS            = 1.00
MAX_PROPOSAL_AGE_S  = 600        # 10 minutes
ALLOWED_FRAMEWORKS  = {"pytorch", "tensorflow", "jax", "sklearn"}
ALLOWED_PY_MAJOR    = {3}        # only Python 3.x
ARTIFACT_FETCH_TIMEOUT_S = 30

REQUIRED_TOP_FIELDS = {
    "name", "version", "model_hash", "model_url",
    "dataset_name", "dataset_hash", "dataset_signature",
    "training_env", "metrics",
}
REQUIRED_ENV_FIELDS = {"python_version", "framework", "framework_version", "packages_hash"}
REQUIRED_METRIC_FIELDS = {"accuracy", "loss"}

REQUIRED_DATASET_FIELDS = {"dataset_name", "dataset_hash", "dataset_url"}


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
    env = proposal.get("training_env", {})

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
    metrics = proposal.get("metrics", {})
    try:
        accuracy = float(metrics["accuracy"])
        loss     = float(metrics["loss"])
    except (ValueError, TypeError, KeyError) as e:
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


def _fetch_and_hash(url: str) -> str:
    resp = requests.get(url, timeout=ARTIFACT_FETCH_TIMEOUT_S)
    resp.raise_for_status()
    return "sha256:" + hashlib.sha256(resp.content).hexdigest()


def _check_model_artifact_hash(proposal: dict) -> str | None:
    """Independently fetches model_url and re-hashes it — proves model_hash
    is the hash of a real, retrievable artifact, not just a claimed string."""
    url = proposal.get("model_url")
    if not url:
        return "Missing model_url"
    try:
        actual = _fetch_and_hash(url)
    except Exception as e:
        return f"Could not fetch/hash model_url: {e}"
    claimed = proposal.get("model_hash")
    if actual != claimed:
        return f"model_url content hash ({actual}) does not match claimed model_hash ({claimed})"
    return None


def _check_dataset_approved(proposal: dict, approved_datasets: dict) -> str | None:
    """The expensive proof-of-content check happens once, at dataset-approval
    time (see validate_dataset_proposal). Model proposals just need to match
    a name/hash pair already in that quorum-approved registry — this is what
    stops a proposer from claiming an approved dataset name while quietly
    substituting different (unapproved/altered) content."""
    name = proposal.get("dataset_name")
    claimed_hash = proposal.get("dataset_hash")
    approved_hash = (approved_datasets or {}).get(name)
    if approved_hash is None:
        return f"Dataset '{name}' is not in the approved dataset registry"
    if approved_hash != claimed_hash:
        return f"dataset_hash does not match the approved hash for '{name}'"
    return None


def _check_dataset_schema(proposal: dict) -> str | None:
    missing = REQUIRED_DATASET_FIELDS - set(proposal.keys())
    if missing:
        return f"Missing fields: {missing}"
    return None


def _check_dataset_artifact_hash(proposal: dict) -> str | None:
    url = proposal.get("dataset_url")
    if not url:
        return "Missing dataset_url"
    try:
        actual = _fetch_and_hash(url)
    except Exception as e:
        return f"Could not fetch/hash dataset_url: {e}"
    claimed = proposal.get("dataset_hash")
    if actual != claimed:
        return f"dataset_url content hash ({actual}) does not match claimed dataset_hash ({claimed})"
    return None


def validate_dataset_proposal(proposal: dict) -> tuple[str, list[str]]:
    """Governance check for adding a dataset to the approved registry.
    Independently fetches dataset_url and re-hashes it — this is the one
    place the system actually proves a claimed dataset_hash matches real
    content, rather than just trusting a signature over the hash string."""
    reasons = []
    checks = [_check_dataset_schema, _check_dataset_hash, _check_freshness, _check_dataset_artifact_hash]
    for check in checks:
        reason = check(proposal)
        if reason:
            reasons.append(reason)

    if reasons:
        return "reject", reasons
    return "approve", ["All checks passed"]


def validate_model_proposal(proposal: dict, public_keys: dict, approved_datasets: dict) -> tuple[str, list[str]]:
    reasons = []

    checks = [
        _check_schema,
        _check_model_hash,
        _check_dataset_hash,
        lambda p: _check_dataset_signature(p, public_keys),
        lambda p: _check_dataset_approved(p, approved_datasets),
        _check_training_env,
        _check_metrics,
        _check_freshness,
        _check_model_artifact_hash,
    ]

    for check in checks:
        reason = check(proposal)
        if reason:
            reasons.append(reason)

    if reasons:
        return "reject", reasons
    return "approve", ["All checks passed"]


def validate_proposal(
    proposal: dict, public_keys: dict, approved_datasets: dict | None = None
) -> tuple[str, list[str]]:
    """
    Run all checks. Returns ("approve"|"reject", [list of reasons]).
    Rejects on the first hard failure; collects all reasons if rejecting.
    Dispatches by proposal["type"]: "dataset" (governance — adds to the
    approved registry) or "model" (default — a deployment proposal).
    """
    if proposal.get("type") == "dataset":
        return validate_dataset_proposal(proposal)
    return validate_model_proposal(proposal, public_keys, approved_datasets or {})
