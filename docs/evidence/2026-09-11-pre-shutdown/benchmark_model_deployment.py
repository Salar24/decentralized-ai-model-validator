"""
DCI protocol-latency benchmark. Runs FROM the server node so all HTTP calls
are genuine cluster-internal network calls (not relayed through an operator's
SSH session) — measuring the real protocol floor: propose -> 3 automated
votes -> quorum resolution, with zero simulated human review delay.

Reuses an already-approved dataset and a static demo model artifact (already
uploaded to server/static/) so every trial exercises the full real check path
(registry lookup + independent model_url fetch-and-rehash by all 3 voters)
without needing new artifacts per trial.
"""
import json
import statistics
import time
import uuid

import requests

CLIENT_IPS = {
    "client1": "178.156.199.222",
    "client2": "178.156.192.128",
    "client3": "178.156.194.188",
}
CLIENT_PORT = 5001

DATASET_NAME = "DCI-Demo-MedicalImaging-v1"
DATASET_HASH = "sha256:ea62dde0f32e9346a0cd838a1f68d71022c29a8e2e05e69747401f871b5fa271"
DATASET_SIG = "510a02a51baab2e3f7d125991859b4f6d97bba742ae41abda9acf8bbec7d1d7fa8cbdbe6f01d578ba59e836b71480a744691bf23a36446ba01f28bf532f99ee676b230466610ac8628b5d364b58cfc521b432ad7e20400dfa57b53607d6b197e275c0e480f9cbbfa3a73c8357e25a02f77a4cfb4fd648c158672bb8303aeea4a45fb06745600798d882d7e9cd6a89014c73ce230c034c6d0876fca17b472053eec700b04e9950d14b0e57078f92772368828e9f825479a78f44758947c1457de6f98e7a76ec59208fe6e4132207db545bace64b1cb9127ae34c37035e18db51d11fe75ed24bcffaf983e1708c61c5a1dc1e6df2d57f16d844c187a92d0465beb"
MODEL_HASH = "sha256:7edaaae2c6d227d0f845f8d07bc8a08e38b00f0f1b87c0b4f1234c6cc6559cfa"
MODEL_URL = "http://178.156.142.173:8000/static/demo_model.bin"
PACKAGES_HASH = "sha256:8987c01b6bcd361910729c76da3d73b231c21906228ee6d693d3db89d295b47a"


def build_model_proposal(tag):
    return {
        "type": "model",
        "name": f"bench-model-{tag}",
        "version": "1.0.0",
        "model_hash": MODEL_HASH,
        "model_url": MODEL_URL,
        "dataset_name": DATASET_NAME,
        "dataset_hash": DATASET_HASH,
        "dataset_signature": DATASET_SIG,
        "training_env": {
            "python_version": "3.11.5",
            "framework": "pytorch",
            "framework_version": "2.1.0",
            "packages_hash": PACKAGES_HASH,
        },
        "metrics": {"accuracy": 0.95, "loss": 0.08},
    }


def run_one_trial(tag):
    proposal = build_model_proposal(tag)
    t0 = time.perf_counter()

    r = requests.post(
        f"http://{CLIENT_IPS['client1']}:{CLIENT_PORT}/propose",
        json={"proposal": proposal}, timeout=30,
    )
    r.raise_for_status()
    proposal_id = r.json()["proposal_id"]
    t_proposed = time.perf_counter()

    for node in ("client1", "client2", "client3"):
        vr = requests.post(
            f"http://{CLIENT_IPS[node]}:{CLIENT_PORT}/cast-vote",
            json={"proposal_id": proposal_id, "vote": "approve"}, timeout=30,
        )
        vr.raise_for_status()
    body = vr.json()
    t_resolved = time.perf_counter()

    if body.get("status") != "deployed":
        raise RuntimeError(f"trial {tag} did not resolve to deployed: {body}")

    return {
        "proposal_id": proposal_id,
        "propose_latency_s": t_proposed - t0,
        "total_latency_s": t_resolved - t0,
    }


def summarize(values, label):
    values = sorted(values)
    n = len(values)
    p95_idx = min(n - 1, int(round(0.95 * (n - 1))))
    return {
        "label": label,
        "n": n,
        "mean_s": round(statistics.mean(values), 4),
        "median_s": round(statistics.median(values), 4),
        "p95_s": round(values[p95_idx], 4),
        "min_s": round(min(values), 4),
        "max_s": round(max(values), 4),
        "stdev_s": round(statistics.pstdev(values), 4) if n > 1 else 0.0,
    }


if __name__ == "__main__":
    N = 50
    results = []
    wall_start = time.perf_counter()
    for i in range(N):
        tag = f"{int(time.time())}-{uuid.uuid4().hex[:8]}"
        results.append(run_one_trial(tag))
    wall_total = time.perf_counter() - wall_start

    total_latencies = [r["total_latency_s"] for r in results]
    propose_latencies = [r["propose_latency_s"] for r in results]

    report = {
        "trials": N,
        "wall_clock_total_s": round(wall_total, 3),
        "throughput_proposals_per_sec": round(N / wall_total, 4),
        "propose_only": summarize(propose_latencies, "propose round trip"),
        "propose_to_quorum_resolution": summarize(total_latencies, "propose -> 3 votes -> deployed"),
        "raw_total_latencies_s": [round(x, 4) for x in total_latencies],
    }
    print(json.dumps(report, indent=2))
