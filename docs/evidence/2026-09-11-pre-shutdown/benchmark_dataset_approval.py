"""Same methodology as benchmark.py, for the dataset-governance proposal path.
Each trial approves a distinct dataset (unique name+hash) so it's a genuine,
non-cached fetch-and-rehash + registry write each time."""
import hashlib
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
DATASET_URL = "http://178.156.142.173:8000/static/demo_dataset.bin"
# fixed content at DATASET_URL -> fixed real hash; each trial uses a unique
# dataset_name so it's a genuinely new registry entry, not a cache hit
with_hash = "sha256:ea62dde0f32e9346a0cd838a1f68d71022c29a8e2e05e69747401f871b5fa271"


def run_one_trial(tag):
    name = f"bench-dataset-{tag}"
    proposal = {"type": "dataset", "dataset_name": name, "dataset_hash": with_hash, "dataset_url": DATASET_URL}
    t0 = time.perf_counter()

    r = requests.post(f"http://{CLIENT_IPS['client1']}:{CLIENT_PORT}/propose", json={"proposal": proposal}, timeout=30)
    r.raise_for_status()
    proposal_id = r.json()["proposal_id"]

    for node in ("client1", "client2", "client3"):
        vr = requests.post(f"http://{CLIENT_IPS[node]}:{CLIENT_PORT}/cast-vote",
                            json={"proposal_id": proposal_id, "vote": "approve"}, timeout=30)
        vr.raise_for_status()
    body = vr.json()
    t_resolved = time.perf_counter()

    if body.get("status") != "deployed":
        raise RuntimeError(f"trial {tag} did not resolve: {body}")
    return t_resolved - t0


def summarize(values):
    values = sorted(values)
    n = len(values)
    p95_idx = min(n - 1, int(round(0.95 * (n - 1))))
    return {
        "n": n, "mean_s": round(statistics.mean(values), 4),
        "median_s": round(statistics.median(values), 4),
        "p95_s": round(values[p95_idx], 4),
        "min_s": round(min(values), 4), "max_s": round(max(values), 4),
    }


if __name__ == "__main__":
    N = 10
    latencies = []
    wall_start = time.perf_counter()
    for i in range(N):
        latencies.append(run_one_trial(f"{int(time.time())}-{uuid.uuid4().hex[:8]}"))
    wall_total = time.perf_counter() - wall_start
    print(json.dumps({
        "trials": N,
        "wall_clock_total_s": round(wall_total, 3),
        "throughput_per_sec": round(N / wall_total, 4),
        "propose_to_quorum_resolution": summarize(latencies),
        "raw_latencies_s": [round(x, 4) for x in latencies],
    }, indent=2))
