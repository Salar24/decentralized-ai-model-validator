# Dashboard UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and deploy the server (coordinator) and validator dashboards, both served on port 8000, giving humans a UI for the async human-in-the-loop consensus backend that's already live on the 5-node cluster.

**Architecture:** Two new lightweight Flask apps — `server/dashboard.py` and `client/dashboard.py` — each serving a single HTML page plus a handful of its own JSON routes. Every dashboard route proxies server-side to the existing API (`localhost:5000` for the server, `localhost:5001` for a validator), so the browser only ever talks to port 8000. Browser JS polls those routes every 5 seconds and re-renders in place. Two small read-only additions land on the existing API first (`GET /resolved` on the server, `GET /precheck/<id>` on the client) since the dashboards need data those APIs don't expose yet.

**Tech Stack:** Flask 3.1.3, `requests` 2.34.2 (already installed), plain HTML/CSS/vanilla JS (no new frontend dependency), `unittest` (matches existing test suite).

## Global Constraints

- Dashboards run on port 8000 on every node (server and all 4 validators).
- No login/authentication on the dashboards — reaching a node's port 8000 is the trust boundary, same model as SSH access today.
- Browser JS must never call ports 5000/5001 directly — every dashboard route proxies server-side.
- Live-update polling interval is 5 seconds (`POLL_INTERVAL_MS = 5000` in the frontend JS).
- No CLI tooling for manual proposal inspection — the validator dashboard exposes raw proposal JSON for a human to read; nothing more.
- No new process supervision for the dashboard processes — deploy them the same way the existing API processes are deployed (backgrounded via `deploy_cluster.py`).
- `validate_proposal()` (in `client/validator.py`) returns `("approve" | "reject", [reasons])` — a 2-tuple, not a bool. Any code consuming it must match this exact shape.

---

### Task 1: Server — expose resolved proposals

**Files:**
- Modify: `server/proposals.py:29-34` (after `pending()`)
- Modify: `server/app.py:105-107` (after `get_pending()`)
- Test: `server/tests/test_proposals.py`
- Test: `server/tests/test_app.py`

**Interfaces:**
- Produces: `ProposalStore.resolved() -> dict` — same shape as the existing `pending()`, but returns every record whose `status != "pending"`.
- Produces: `GET /resolved` on `server/app.py` — returns `store.resolved()` as JSON, same shape as the existing `GET /pending` response.

- [ ] **Step 1: Write the failing test for `ProposalStore.resolved()`**

Add to `server/tests/test_proposals.py`, inside `TestProposalStore`, after `test_stays_pending_when_outcome_still_possible`:

```python
    def test_resolved_excludes_pending_proposals(self):
        self.assertEqual(self.store.resolved(), {})

    def test_resolved_includes_deployed_and_rejected_only(self):
        self.store.add("p2", {"name": "other-model"})
        self.store.record_vote("p1", "client1", "approve", ["ok"], "sig1")
        self.store.record_vote("p1", "client2", "approve", ["ok"], "sig2")
        self.store.record_vote("p1", "client3", "approve", ["ok"], "sig3")
        self.store.record_vote("p2", "client1", "reject", ["bad hash"], "sig1")
        self.store.record_vote("p2", "client2", "reject", ["bad hash"], "sig2")

        resolved = self.store.resolved()
        self.assertIn("p1", resolved)
        self.assertIn("p2", resolved)
        self.assertEqual(resolved["p1"]["status"], "deployed")
        self.assertEqual(resolved["p2"]["status"], "rejected")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd server && python -m pytest tests/test_proposals.py -v -k resolved`
Expected: FAIL with `AttributeError: 'ProposalStore' object has no attribute 'resolved'`

- [ ] **Step 3: Implement `resolved()`**

In `server/proposals.py`, add immediately after the existing `pending()` method:

```python
    def resolved(self) -> dict:
        return {
            pid: record
            for pid, record in self._proposals.items()
            if record["status"] != "pending"
        }
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd server && python -m pytest tests/test_proposals.py -v -k resolved`
Expected: PASS (2 tests)

- [ ] **Step 5: Write the failing test for `GET /resolved`**

Add to `server/tests/test_app.py`, inside `TestServerApp`, after `test_proposal_lookup_returns_404_for_unknown`:

```python
    def test_resolved_route_lists_only_resolved_proposals(self):
        pending_id = self._propose().get_json()["proposal_id"]
        resolved_id = self._propose().get_json()["proposal_id"]
        self._cast_vote(resolved_id, "client1", "reject", ["bad"])
        self._cast_vote(resolved_id, "client2", "reject", ["bad"])

        resp = self.client.get("/resolved")
        body = resp.get_json()
        self.assertIn(resolved_id, body)
        self.assertNotIn(pending_id, body)
        self.assertEqual(body[resolved_id]["status"], "rejected")
```

- [ ] **Step 6: Run test to verify it fails**

Run: `cd server && python -m pytest tests/test_app.py -v -k resolved_route`
Expected: FAIL with 404 (no such route)

- [ ] **Step 7: Implement `GET /resolved`**

In `server/app.py`, add immediately after the existing `get_pending()` route:

```python
@app.route("/resolved")
def get_resolved():
    return jsonify(store.resolved())
```

- [ ] **Step 8: Run test to verify it passes**

Run: `cd server && python -m pytest tests/test_app.py -v -k resolved_route`
Expected: PASS

- [ ] **Step 9: Run the full server test suite and commit**

Run: `cd server && python -m pytest tests -q`
Expected: all tests pass (30 tests)

```bash
git add server/proposals.py server/app.py server/tests/test_proposals.py server/tests/test_app.py
git commit -m "feat: add ProposalStore.resolved() and GET /resolved route"
```

---

### Task 2: Client — expose auto-check findings before voting

**Files:**
- Modify: `client/app.py:73` (add a new route near the existing `cast_vote()`)
- Test: `client/tests/test_app.py`

**Interfaces:**
- Consumes: `validate_proposal(proposal: dict, public_keys: dict) -> tuple[str, list[str]]` from `client/validator.py` (already used by `cast_vote()`).
- Produces: `GET /precheck/<proposal_id>` on `client/app.py` — returns `{"decision": "approve"|"reject", "reasons": [...]}` without signing or voting. Later tasks (the validator dashboard) call this to show findings before a human decides.

- [ ] **Step 1: Write the failing test**

Add to `client/tests/test_app.py`, inside `TestClientApp`, after `test_cast_vote_recomputes_reasons_and_ignores_caller_supplied_ones`:

```python
    def test_precheck_returns_findings_without_casting_a_vote(self):
        proposal = {
            "name": "resnet50",
            "version": "1.0.0",
            "model_hash": "sha256:" + "a" * 64,
            "dataset_name": "ImageNet",
            "dataset_hash": "sha256:" + "b" * 64,
            "dataset_signature": "00",
            "training_env": {
                "python_version": "3.11.5",
                "framework": "pytorch",
                "framework_version": "2.1.0",
                "packages_hash": "sha256:" + "c" * 64,
            },
            "metrics": {"accuracy": 0.05, "loss": 9.0},
            "_proposer": "client1",
        }

        post_called = {"value": False}

        def fake_get(url, timeout=None):
            return FakeResponse({"proposal": proposal})

        def fake_post(url, json=None, timeout=None):
            post_called["value"] = True
            return FakeResponse({"status": "pending"})

        original_get = self.app_module.requests.get
        original_post = self.app_module.requests.post
        self.app_module.requests.get = fake_get
        self.app_module.requests.post = fake_post
        try:
            resp = self.client.get("/precheck/p1")
        finally:
            self.app_module.requests.get = original_get
            self.app_module.requests.post = original_post

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["decision"], "reject")
        self.assertTrue(any("Accuracy" in r for r in body["reasons"]))
        self.assertFalse(post_called["value"])

    def test_precheck_returns_404_when_proposal_not_found(self):
        def fake_get(url, timeout=None):
            return FakeResponse({"error": "not found"}, status_code=404)

        original_get = self.app_module.requests.get
        self.app_module.requests.get = fake_get
        try:
            resp = self.client.get("/precheck/does-not-exist")
        finally:
            self.app_module.requests.get = original_get

        self.assertEqual(resp.status_code, 404)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd client && python -m pytest tests/test_app.py -v -k precheck`
Expected: FAIL with 404 (no such route)

- [ ] **Step 3: Implement `GET /precheck/<proposal_id>`**

In `client/app.py`, add immediately after the existing `cast_vote()` route:

```python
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
    decision, reasons = validate_proposal(proposal, _public_keys())
    return jsonify({"decision": decision, "reasons": reasons})
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd client && python -m pytest tests/test_app.py -v -k precheck`
Expected: PASS (2 tests)

- [ ] **Step 5: Run the full client test suite and commit**

Run: `cd client && python -m pytest tests -q`
Expected: all tests pass (15 tests)

```bash
git add client/app.py client/tests/test_app.py
git commit -m "feat: add read-only GET /precheck/<id> for advisory auto-check findings"
```

---

### Task 3: Server dashboard app

**Files:**
- Modify: `server/config.py` (add `DASHBOARD_PORT`)
- Create: `server/dashboard.py`
- Create: `server/templates/dashboard.html`
- Create: `server/static/dashboard.css`
- Create: `server/static/dashboard.js`
- Test: `server/tests/test_dashboard.py`

**Interfaces:**
- Consumes: `GET /pending`, `GET /resolved` (Task 1), `GET /merkle` on `server/app.py` (localhost:5000); `GET /integrity-status` on each `client/app.py` (via `CLIENTS` in `server/config.py`).
- Produces: `server/dashboard.py`'s Flask `app`, routes `GET /`, `GET /api/pending`, `GET /api/resolved`, `GET /api/integrity`. No other task consumes these directly (this is the leaf-most task for the server side), but Task 5 (deploy script) needs to know this file is named `server/dashboard.py` and binds `DASHBOARD_PORT`.

- [ ] **Step 1: Add `DASHBOARD_PORT` to server config**

In `server/config.py`, add after `SERVER_PORT = 5000`:

```python
DASHBOARD_PORT = 8000
```

- [ ] **Step 2: Write the failing tests**

Create `server/tests/test_dashboard.py`:

```python
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeResponse:
    def __init__(self, json_body, status_code=200):
        self._json_body = json_body
        self.status_code = status_code

    def json(self):
        return self._json_body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception(f"status {self.status_code}")


class TestServerDashboard(unittest.TestCase):
    def setUp(self):
        import dashboard as dashboard_module
        self.dashboard_module = dashboard_module
        self.client = dashboard_module.app.test_client()

    def test_index_page_renders(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Pending proposals", resp.data)

    def test_api_pending_proxies_server(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/pending"))
            return FakeResponse({"p1": {"status": "pending"}})

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/pending")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {"p1": {"status": "pending"}})

    def test_api_pending_handles_unreachable_server(self):
        def fake_get(url, timeout=None):
            raise Exception("connection refused")

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/pending")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 502)
        self.assertIn("error", resp.get_json())

    def test_api_resolved_proxies_server(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/resolved"))
            return FakeResponse({"p2": {"status": "deployed"}})

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/resolved")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {"p2": {"status": "deployed"}})

    def test_api_integrity_aggregates_merkle_and_validators(self):
        def fake_get(url, timeout=None):
            if url.endswith("/merkle"):
                return FakeResponse({"root": "abc123", "entries": [1, 2, 3]})
            return FakeResponse(
                {"last_signed_root": "abc123", "last_signed_at": 111, "alert": None}
            )

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/integrity")
        finally:
            self.dashboard_module.requests.get = original_get

        body = resp.get_json()
        self.assertEqual(body["root"], "abc123")
        self.assertEqual(body["leaf_count"], 3)
        self.assertEqual(len(body["validators"]), 4)
        for node_id in ["client1", "client2", "client3", "client4"]:
            self.assertEqual(body["validators"][node_id]["last_signed_root"], "abc123")

    def test_api_integrity_marks_unreachable_validator(self):
        def fake_get(url, timeout=None):
            if url.endswith("/merkle"):
                return FakeResponse({"root": "abc123", "entries": []})
            raise Exception("timeout")

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/integrity")
        finally:
            self.dashboard_module.requests.get = original_get

        body = resp.get_json()
        for node_id in ["client1", "client2", "client3", "client4"]:
            self.assertEqual(body["validators"][node_id]["error"], "unreachable")


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `cd server && python -m pytest tests/test_dashboard.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dashboard'`

- [ ] **Step 4: Implement `server/dashboard.py`**

```python
import requests
from flask import Flask, jsonify, render_template

from config import CLIENTS, DASHBOARD_PORT, SERVER_PORT

app = Flask(__name__)

API_BASE = f"http://localhost:{SERVER_PORT}"


@app.route("/")
def index():
    return render_template("dashboard.html")


@app.route("/api/pending")
def api_pending():
    try:
        resp = requests.get(f"{API_BASE}/pending", timeout=10)
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach server API: {exc}"}), 502


@app.route("/api/resolved")
def api_resolved():
    try:
        resp = requests.get(f"{API_BASE}/resolved", timeout=10)
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach server API: {exc}"}), 502


@app.route("/api/integrity")
def api_integrity():
    try:
        merkle_resp = requests.get(f"{API_BASE}/merkle", timeout=10)
        merkle_resp.raise_for_status()
        merkle_data = merkle_resp.json()
    except Exception as exc:
        return jsonify({"error": f"Could not reach server API: {exc}"}), 502

    validators = {}
    for node_id, info in CLIENTS.items():
        try:
            resp = requests.get(
                f"http://{info['ip']}:{info['port']}/integrity-status", timeout=10
            )
            resp.raise_for_status()
            validators[node_id] = resp.json()
        except Exception:
            validators[node_id] = {"error": "unreachable"}

    return jsonify(
        {
            "root": merkle_data.get("root"),
            "leaf_count": len(merkle_data.get("entries", [])),
            "validators": validators,
        }
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=DASHBOARD_PORT)
```

- [ ] **Step 5: Create the template**

Create `server/templates/dashboard.html`:

```html
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Validator Cluster — Coordinator</title>
  <link rel="stylesheet" href="{{ url_for('static', filename='dashboard.css') }}">
</head>
<body>
  <header class="topbar">
    <h1>Coordinator</h1>
    <div class="root-chip" id="root-chip">root: <span id="root-value">—</span></div>
  </header>

  <main>
    <section class="panel" id="pending-panel">
      <h2>Pending proposals</h2>
      <div id="pending-list" class="card-list"></div>
    </section>

    <section class="panel" id="history-panel">
      <h2>Resolved history</h2>
      <div id="history-list" class="card-list"></div>
    </section>

    <section class="panel" id="integrity-panel">
      <h2>Cluster integrity</h2>
      <div id="integrity-grid" class="integrity-grid"></div>
    </section>
  </main>

  <script src="{{ url_for('static', filename='dashboard.js') }}"></script>
</body>
</html>
```

- [ ] **Step 6: Create the stylesheet**

Create `server/static/dashboard.css`:

```css
:root {
  --bg: #0b0e11;
  --panel: #151a21;
  --border: #262d37;
  --text: #e6edf3;
  --text-dim: #8b96a5;
  --approve: #3fb950;
  --reject: #f85149;
  --pending: #d29922;
  --mono: "IBM Plex Mono", "SFMono-Regular", Consolas, monospace;
  --sans: "Inter", -apple-system, BlinkMacSystemFont, sans-serif;
}

* { box-sizing: border-box; }

body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: var(--sans);
}

.topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 1.25rem 2rem;
  border-bottom: 1px solid var(--border);
}

.topbar h1 {
  font-size: 1.1rem;
  font-weight: 600;
  letter-spacing: 0.02em;
  margin: 0;
  text-transform: uppercase;
}

.root-chip {
  font-family: var(--mono);
  font-size: 0.8rem;
  color: var(--text-dim);
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 0.35rem 0.9rem;
}

#root-value { color: var(--text); }

main {
  padding: 1.5rem 2rem 3rem;
  display: grid;
  gap: 1.5rem;
}

.panel {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 1.25rem 1.5rem;
}

.panel h2 {
  font-size: 0.85rem;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--text-dim);
  margin: 0 0 1rem;
}

.card-list {
  display: grid;
  gap: 0.75rem;
}

.proposal-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.9rem 1.1rem;
  display: grid;
  gap: 0.5rem;
}

.proposal-card .title { font-weight: 600; }

.proposal-card .meta {
  font-family: var(--mono);
  font-size: 0.75rem;
  color: var(--text-dim);
}

.vote-tally { display: flex; gap: 0.4rem; flex-wrap: wrap; }

.vote-chip {
  font-family: var(--mono);
  font-size: 0.7rem;
  padding: 0.2rem 0.55rem;
  border-radius: 999px;
  border: 1px solid var(--border);
}

.vote-chip.approve { color: var(--approve); border-color: var(--approve); }
.vote-chip.reject { color: var(--reject); border-color: var(--reject); }
.vote-chip.awaiting { color: var(--text-dim); }

.status-badge {
  font-family: var(--mono);
  font-size: 0.7rem;
  text-transform: uppercase;
  padding: 0.2rem 0.6rem;
  border-radius: 4px;
  width: fit-content;
}

.status-badge.deployed { color: var(--approve); background: rgba(63, 185, 80, 0.12); }
.status-badge.rejected { color: var(--reject); background: rgba(248, 81, 73, 0.12); }
.status-badge.pending { color: var(--pending); background: rgba(210, 153, 34, 0.12); }

.integrity-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 0.75rem;
}

.integrity-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.8rem 1rem;
  font-family: var(--mono);
  font-size: 0.75rem;
}

.integrity-card .node { font-weight: 600; font-family: var(--sans); margin-bottom: 0.35rem; }
.integrity-card.alert { border-color: var(--reject); }
.integrity-card.unreachable { border-color: var(--text-dim); opacity: 0.6; }

.empty { color: var(--text-dim); font-size: 0.85rem; }
```

- [ ] **Step 7: Create the frontend JS**

Create `server/static/dashboard.js`:

```js
const POLL_INTERVAL_MS = 5000;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function renderPending(proposals) {
  const container = document.getElementById("pending-list");
  container.innerHTML = "";
  const entries = Object.entries(proposals);
  if (entries.length === 0) {
    container.appendChild(el("div", "empty", "No pending proposals."));
    return;
  }
  for (const [id, record] of entries) {
    const card = el("div", "proposal-card");
    card.appendChild(el("div", "title", `${record.proposal.name} v${record.proposal.version}`));
    card.appendChild(el("div", "meta", id));

    const tally = el("div", "vote-tally");
    const votes = record.votes || {};
    for (const nodeId of ["client1", "client2", "client3", "client4"]) {
      const vote = votes[nodeId];
      if (!vote) {
        tally.appendChild(el("span", "vote-chip awaiting", `${nodeId}: awaiting`));
      } else {
        tally.appendChild(el("span", `vote-chip ${vote.vote}`, `${nodeId}: ${vote.vote}`));
      }
    }
    card.appendChild(tally);
    container.appendChild(card);
  }
}

function renderHistory(proposals) {
  const container = document.getElementById("history-list");
  container.innerHTML = "";
  const entries = Object.entries(proposals);
  if (entries.length === 0) {
    container.appendChild(el("div", "empty", "No resolved proposals yet."));
    return;
  }
  for (const [id, record] of entries) {
    const card = el("div", "proposal-card");
    card.appendChild(el("div", "title", `${record.proposal.name} v${record.proposal.version}`));
    card.appendChild(el("div", "meta", id));
    card.appendChild(el("div", `status-badge ${record.status}`, record.status));

    const tally = el("div", "vote-tally");
    for (const [nodeId, vote] of Object.entries(record.votes || {})) {
      tally.appendChild(el("span", `vote-chip ${vote.vote}`, `${nodeId}: ${vote.vote}`));
    }
    card.appendChild(tally);

    if (record.certificate) {
      card.appendChild(el("div", "meta", `certificate: ${record.certificate.certificate_hash}`));
    }
    container.appendChild(card);
  }
}

function renderIntegrity(data) {
  document.getElementById("root-value").textContent = data.root || "empty";

  const grid = document.getElementById("integrity-grid");
  grid.innerHTML = "";
  for (const [nodeId, status] of Object.entries(data.validators || {})) {
    const card = el("div", "integrity-card");
    if (status.error) {
      card.classList.add("unreachable");
      card.appendChild(el("div", "node", nodeId));
      card.appendChild(el("div", "", "unreachable"));
    } else {
      if (status.alert) card.classList.add("alert");
      card.appendChild(el("div", "node", nodeId));
      card.appendChild(el("div", "", `root: ${status.last_signed_root || "none"}`));
      card.appendChild(el("div", "", status.alert ? `alert: ${status.alert}` : "ok"));
    }
    grid.appendChild(card);
  }
}

async function refresh() {
  try {
    const [pendingResp, historyResp, integrityResp] = await Promise.all([
      fetch("/api/pending"),
      fetch("/api/resolved"),
      fetch("/api/integrity"),
    ]);
    renderPending(await pendingResp.json());
    renderHistory(await historyResp.json());
    renderIntegrity(await integrityResp.json());
  } catch (err) {
    console.error("refresh failed", err);
  }
}

refresh();
setInterval(refresh, POLL_INTERVAL_MS);
```

- [ ] **Step 8: Run tests to verify they pass**

Run: `cd server && python -m pytest tests/test_dashboard.py -v`
Expected: PASS (6 tests)

- [ ] **Step 9: Run the full server test suite and commit**

Run: `cd server && python -m pytest tests -q`
Expected: all tests pass (36 tests)

```bash
git add server/config.py server/dashboard.py server/templates/dashboard.html server/static/dashboard.css server/static/dashboard.js server/tests/test_dashboard.py
git commit -m "feat: add server (coordinator) dashboard app"
```

---

### Task 4: Validator dashboard app

**Files:**
- Modify: `client/config.py` (add `DASHBOARD_PORT`)
- Create: `client/dashboard.py`
- Create: `client/templates/dashboard.html`
- Create: `client/static/dashboard.css`
- Create: `client/static/dashboard.js`
- Test: `client/tests/test_dashboard.py`

**Interfaces:**
- Consumes: `GET /pending`, `GET /resolved` (Task 1) on the server; `GET /precheck/<id>` (Task 2), `POST /cast-vote`, `POST /propose`, `GET /integrity-status` on this node's own `client/app.py` (localhost:5001).
- Produces: `client/dashboard.py`'s Flask `app`, routes `GET /`, `GET /api/pending`, `GET /api/precheck/<id>`, `POST /api/cast-vote`, `POST /api/propose`, `GET /api/my-history`, `GET /api/integrity`. Task 5 (deploy script) needs to know this file is named `client/dashboard.py` and binds `DASHBOARD_PORT`.

- [ ] **Step 1: Add `DASHBOARD_PORT` to client config**

In `client/config.py`, add after `CLIENT_PORT = 5001`:

```python
DASHBOARD_PORT = 8000
```

- [ ] **Step 2: Write the failing tests**

Create `client/tests/test_dashboard.py`:

```python
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeResponse:
    def __init__(self, json_body, status_code=200):
        self._json_body = json_body
        self.status_code = status_code

    def json(self):
        return self._json_body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception(f"status {self.status_code}")


class TestClientDashboard(unittest.TestCase):
    def setUp(self):
        import config
        config.NODE_ID = "client1"

        import dashboard as dashboard_module
        dashboard_module.NODE_ID = "client1"
        self.dashboard_module = dashboard_module
        self.client = dashboard_module.app.test_client()

    def test_index_page_renders(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Pending review queue", resp.data)

    def test_api_pending_proxies_server(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/pending"))
            return FakeResponse({"p1": {"status": "pending"}})

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/pending")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.get_json(), {"p1": {"status": "pending"}})

    def test_api_precheck_proxies_local(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/precheck/p1"))
            return FakeResponse({"decision": "approve", "reasons": ["All checks passed"]})

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/precheck/p1")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.get_json()["decision"], "approve")

    def test_api_cast_vote_forwards_to_local(self):
        forwarded = {}

        def fake_post(url, json=None, timeout=None):
            forwarded["url"] = url
            forwarded["json"] = json
            return FakeResponse({"status": "pending"})

        original_post = self.dashboard_module.requests.post
        self.dashboard_module.requests.post = fake_post
        try:
            resp = self.client.post(
                "/api/cast-vote", json={"proposal_id": "p1", "vote": "approve"}
            )
        finally:
            self.dashboard_module.requests.post = original_post

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(forwarded["url"].endswith("/cast-vote"))
        self.assertEqual(forwarded["json"], {"proposal_id": "p1", "vote": "approve"})

    def test_api_propose_forwards_to_local(self):
        forwarded = {}

        def fake_post(url, json=None, timeout=None):
            forwarded["url"] = url
            forwarded["json"] = json
            return FakeResponse({"proposal_id": "new-id", "status": "pending"})

        original_post = self.dashboard_module.requests.post
        self.dashboard_module.requests.post = fake_post
        try:
            resp = self.client.post("/api/propose", json={"proposal": {"name": "x"}})
        finally:
            self.dashboard_module.requests.post = original_post

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(forwarded["url"].endswith("/propose"))
        self.assertEqual(resp.get_json()["proposal_id"], "new-id")

    def test_api_my_history_filters_to_this_node(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/resolved"))
            return FakeResponse(
                {
                    "p1": {"status": "deployed", "votes": {"client1": {"vote": "approve"}}},
                    "p2": {"status": "rejected", "votes": {"client2": {"vote": "reject"}}},
                }
            )

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/my-history")
        finally:
            self.dashboard_module.requests.get = original_get

        body = resp.get_json()
        self.assertIn("p1", body)
        self.assertNotIn("p2", body)

    def test_api_integrity_proxies_local(self):
        def fake_get(url, timeout=None):
            self.assertTrue(url.endswith("/integrity-status"))
            return FakeResponse({"last_signed_root": "abc", "last_signed_at": 1, "alert": None})

        original_get = self.dashboard_module.requests.get
        self.dashboard_module.requests.get = fake_get
        try:
            resp = self.client.get("/api/integrity")
        finally:
            self.dashboard_module.requests.get = original_get

        self.assertEqual(resp.get_json()["last_signed_root"], "abc")


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `cd client && python -m pytest tests/test_dashboard.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'dashboard'`

- [ ] **Step 4: Implement `client/dashboard.py`**

```python
import requests
from flask import Flask, jsonify, render_template, request

from config import CLIENT_PORT, DASHBOARD_PORT, NODE_ID, SERVER_IP, SERVER_PORT

app = Flask(__name__)

LOCAL_BASE = f"http://localhost:{CLIENT_PORT}"
SERVER_BASE = f"http://{SERVER_IP}:{SERVER_PORT}"


@app.route("/")
def index():
    return render_template("dashboard.html", node_id=NODE_ID)


@app.route("/api/pending")
def api_pending():
    try:
        resp = requests.get(f"{SERVER_BASE}/pending", timeout=10)
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach server: {exc}"}), 502


@app.route("/api/precheck/<proposal_id>")
def api_precheck(proposal_id):
    try:
        resp = requests.get(f"{LOCAL_BASE}/precheck/{proposal_id}", timeout=30)
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach local API: {exc}"}), 502


@app.route("/api/cast-vote", methods=["POST"])
def api_cast_vote():
    body = request.get_json(force=True)
    try:
        resp = requests.post(f"{LOCAL_BASE}/cast-vote", json=body, timeout=30)
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach local API: {exc}"}), 502


@app.route("/api/propose", methods=["POST"])
def api_propose():
    body = request.get_json(force=True)
    try:
        resp = requests.post(f"{LOCAL_BASE}/propose", json=body, timeout=60)
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach local API: {exc}"}), 502


@app.route("/api/my-history")
def api_my_history():
    try:
        resp = requests.get(f"{SERVER_BASE}/resolved", timeout=10)
        resp.raise_for_status()
    except Exception as exc:
        return jsonify({"error": f"Could not reach server: {exc}"}), 502

    all_resolved = resp.json()
    mine = {
        pid: record
        for pid, record in all_resolved.items()
        if NODE_ID in record.get("votes", {})
    }
    return jsonify(mine)


@app.route("/api/integrity")
def api_integrity():
    try:
        resp = requests.get(f"{LOCAL_BASE}/integrity-status", timeout=10)
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach local API: {exc}"}), 502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=DASHBOARD_PORT)
```

- [ ] **Step 5: Create the template**

Create `client/templates/dashboard.html`:

```html
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Validator — {{ node_id }}</title>
  <link rel="stylesheet" href="{{ url_for('static', filename='dashboard.css') }}">
</head>
<body>
  <header class="topbar">
    <h1>Validator: {{ node_id }}</h1>
    <div class="root-chip" id="alert-chip">status: <span id="alert-value">ok</span></div>
  </header>

  <main>
    <section class="panel" id="pending-panel">
      <h2>Pending review queue</h2>
      <div id="pending-list" class="card-list"></div>
    </section>

    <section class="panel" id="history-panel">
      <h2>My vote history</h2>
      <div id="history-list" class="card-list"></div>
    </section>

    <section class="panel" id="integrity-panel">
      <h2>Integrity status</h2>
      <div id="integrity-detail" class="integrity-card"></div>
    </section>

    <section class="panel" id="propose-panel">
      <h2>Submit a proposal</h2>
      <form id="propose-form" class="propose-form">
        <label>Name <input name="name" required></label>
        <label>Version <input name="version" required></label>
        <label>Model hash <input name="model_hash" placeholder="sha256:..." required></label>
        <label>Dataset name <input name="dataset_name" required></label>
        <label>Dataset hash <input name="dataset_hash" placeholder="sha256:..." required></label>
        <label>Dataset signature (hex) <input name="dataset_signature" required></label>
        <label>Python version <input name="python_version" value="3.11.5" required></label>
        <label>Framework <input name="framework" value="pytorch" required></label>
        <label>Framework version <input name="framework_version" required></label>
        <label>Packages hash <input name="packages_hash" placeholder="sha256:..." required></label>
        <label>Accuracy <input name="accuracy" type="number" step="0.0001" required></label>
        <label>Loss <input name="loss" type="number" step="0.0001" required></label>
        <button type="submit">Submit proposal</button>
      </form>
      <div id="propose-result" class="meta"></div>
    </section>
  </main>

  <script>window.NODE_ID = "{{ node_id }}";</script>
  <script src="{{ url_for('static', filename='dashboard.js') }}"></script>
</body>
</html>
```

- [ ] **Step 6: Create the stylesheet**

Create `client/static/dashboard.css`. This duplicates the base tokens and rules from `server/static/dashboard.css` — deliberately, matching the existing project convention of duplicating client/server-side code that's deployed to different machines (see `client/merkle_verify.py`'s header comment) — plus the form/vote-action rules this dashboard needs that the server one doesn't:

```css
:root {
  --bg: #0b0e11;
  --panel: #151a21;
  --border: #262d37;
  --text: #e6edf3;
  --text-dim: #8b96a5;
  --approve: #3fb950;
  --reject: #f85149;
  --pending: #d29922;
  --mono: "IBM Plex Mono", "SFMono-Regular", Consolas, monospace;
  --sans: "Inter", -apple-system, BlinkMacSystemFont, sans-serif;
}

* { box-sizing: border-box; }

body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: var(--sans);
}

.topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 1.25rem 2rem;
  border-bottom: 1px solid var(--border);
}

.topbar h1 {
  font-size: 1.1rem;
  font-weight: 600;
  letter-spacing: 0.02em;
  margin: 0;
  text-transform: uppercase;
}

.root-chip {
  font-family: var(--mono);
  font-size: 0.8rem;
  color: var(--text-dim);
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 0.35rem 0.9rem;
}

#root-value { color: var(--text); }

main {
  padding: 1.5rem 2rem 3rem;
  display: grid;
  gap: 1.5rem;
}

.panel {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 1.25rem 1.5rem;
}

.panel h2 {
  font-size: 0.85rem;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--text-dim);
  margin: 0 0 1rem;
}

.card-list {
  display: grid;
  gap: 0.75rem;
}

.proposal-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.9rem 1.1rem;
  display: grid;
  gap: 0.5rem;
}

.proposal-card .title { font-weight: 600; }

.proposal-card .meta {
  font-family: var(--mono);
  font-size: 0.75rem;
  color: var(--text-dim);
}

.vote-tally { display: flex; gap: 0.4rem; flex-wrap: wrap; }

.vote-chip {
  font-family: var(--mono);
  font-size: 0.7rem;
  padding: 0.2rem 0.55rem;
  border-radius: 999px;
  border: 1px solid var(--border);
}

.vote-chip.approve { color: var(--approve); border-color: var(--approve); }
.vote-chip.reject { color: var(--reject); border-color: var(--reject); }
.vote-chip.awaiting { color: var(--text-dim); }

.status-badge {
  font-family: var(--mono);
  font-size: 0.7rem;
  text-transform: uppercase;
  padding: 0.2rem 0.6rem;
  border-radius: 4px;
  width: fit-content;
}

.status-badge.deployed { color: var(--approve); background: rgba(63, 185, 80, 0.12); }
.status-badge.rejected { color: var(--reject); background: rgba(248, 81, 73, 0.12); }
.status-badge.pending { color: var(--pending); background: rgba(210, 153, 34, 0.12); }

.integrity-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 0.75rem;
}

.integrity-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.8rem 1rem;
  font-family: var(--mono);
  font-size: 0.75rem;
}

.integrity-card .node { font-weight: 600; font-family: var(--sans); margin-bottom: 0.35rem; }
.integrity-card.alert { border-color: var(--reject); }
.integrity-card.unreachable { border-color: var(--text-dim); opacity: 0.6; }

.empty { color: var(--text-dim); font-size: 0.85rem; }

.propose-form {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 0.75rem;
}

.propose-form label {
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
  font-size: 0.75rem;
  color: var(--text-dim);
}

.propose-form input {
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 0.45rem 0.6rem;
  color: var(--text);
  font-family: var(--mono);
}

.propose-form button {
  grid-column: 1 / -1;
  background: var(--approve);
  color: #04150a;
  border: none;
  border-radius: 6px;
  padding: 0.6rem 1rem;
  font-weight: 600;
  cursor: pointer;
  width: fit-content;
}

.vote-actions { display: flex; gap: 0.5rem; }

.vote-actions button {
  border-radius: 6px;
  border: 1px solid var(--border);
  padding: 0.4rem 0.9rem;
  font-family: var(--mono);
  font-size: 0.75rem;
  cursor: pointer;
  background: transparent;
  color: var(--text);
}

.vote-actions button.approve { border-color: var(--approve); color: var(--approve); }
.vote-actions button.reject { border-color: var(--reject); color: var(--reject); }

.findings-list {
  font-family: var(--mono);
  font-size: 0.75rem;
  color: var(--text-dim);
  margin: 0.4rem 0;
  padding-left: 1.1rem;
}

.raw-toggle {
  font-size: 0.75rem;
  color: var(--text-dim);
  cursor: pointer;
  text-decoration: underline;
  background: none;
  border: none;
  padding: 0;
}

.raw-json {
  font-family: var(--mono);
  font-size: 0.7rem;
  white-space: pre-wrap;
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 0.6rem;
  margin-top: 0.4rem;
  display: none;
}

.raw-json.open { display: block; }
```

- [ ] **Step 7: Create the frontend JS**

Create `client/static/dashboard.js`:

```js
const POLL_INTERVAL_MS = 5000;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function castVote(proposalId, vote, button) {
  button.disabled = true;
  try {
    const resp = await fetch("/api/cast-vote", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ proposal_id: proposalId, vote }),
    });
    await resp.json();
  } catch (err) {
    console.error("cast-vote failed", err);
  }
  refresh();
}

function renderPending(proposals) {
  const container = document.getElementById("pending-list");
  container.innerHTML = "";
  const entries = Object.entries(proposals);
  if (entries.length === 0) {
    container.appendChild(el("div", "empty", "No pending proposals."));
    return;
  }

  for (const [id, record] of entries) {
    const card = el("div", "proposal-card");
    card.appendChild(el("div", "title", `${record.proposal.name} v${record.proposal.version}`));
    card.appendChild(el("div", "meta", id));

    const findingsBox = el("div", "meta", "Loading auto-check findings…");
    card.appendChild(findingsBox);

    fetch(`/api/precheck/${id}`)
      .then((r) => r.json())
      .then((data) => {
        findingsBox.innerHTML = "";
        findingsBox.appendChild(el("div", "meta", `Auto-check: ${data.decision || "unknown"}`));
        const list = el("ul", "findings-list");
        for (const reason of data.reasons || []) {
          list.appendChild(el("li", "", reason));
        }
        findingsBox.appendChild(list);
      })
      .catch(() => {
        findingsBox.textContent = "Could not load auto-check findings.";
      });

    const toggle = el("button", "raw-toggle", "view raw proposal JSON");
    const rawBox = el("pre", "raw-json", JSON.stringify(record.proposal, null, 2));
    toggle.addEventListener("click", () => rawBox.classList.toggle("open"));
    card.appendChild(toggle);
    card.appendChild(rawBox);

    const actions = el("div", "vote-actions");
    const approveBtn = el("button", "approve", "Approve");
    const rejectBtn = el("button", "reject", "Reject");
    approveBtn.addEventListener("click", () => castVote(id, "approve", approveBtn));
    rejectBtn.addEventListener("click", () => castVote(id, "reject", rejectBtn));
    actions.appendChild(approveBtn);
    actions.appendChild(rejectBtn);
    card.appendChild(actions);

    container.appendChild(card);
  }
}

function renderHistory(proposals) {
  const container = document.getElementById("history-list");
  container.innerHTML = "";
  const entries = Object.entries(proposals);
  if (entries.length === 0) {
    container.appendChild(el("div", "empty", "No votes cast yet."));
    return;
  }
  for (const [id, record] of entries) {
    const card = el("div", "proposal-card");
    card.appendChild(el("div", "title", `${record.proposal.name} v${record.proposal.version}`));
    card.appendChild(el("div", `status-badge ${record.status}`, record.status));
    const myVote = record.votes[window.NODE_ID];
    if (myVote) {
      card.appendChild(el("div", `vote-chip ${myVote.vote}`, `my vote: ${myVote.vote}`));
    }
    container.appendChild(card);
  }
}

function renderIntegrity(status) {
  const detail = document.getElementById("integrity-detail");
  detail.innerHTML = "";
  detail.appendChild(el("div", "", `last signed root: ${status.last_signed_root || "none"}`));
  detail.appendChild(el("div", "", `last signed at: ${status.last_signed_at || "never"}`));
  const alertValue = document.getElementById("alert-value");
  if (status.alert) {
    alertValue.textContent = `ALERT: ${status.alert}`;
    detail.classList.add("alert");
  } else {
    alertValue.textContent = "ok";
    detail.classList.remove("alert");
  }
}

async function refresh() {
  try {
    const [pendingResp, historyResp, integrityResp] = await Promise.all([
      fetch("/api/pending"),
      fetch("/api/my-history"),
      fetch("/api/integrity"),
    ]);
    renderPending(await pendingResp.json());
    renderHistory(await historyResp.json());
    renderIntegrity(await integrityResp.json());
  } catch (err) {
    console.error("refresh failed", err);
  }
}

document.getElementById("propose-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const data = new FormData(form);
  const proposal = {
    name: data.get("name"),
    version: data.get("version"),
    model_hash: data.get("model_hash"),
    dataset_name: data.get("dataset_name"),
    dataset_hash: data.get("dataset_hash"),
    dataset_signature: data.get("dataset_signature"),
    training_env: {
      python_version: data.get("python_version"),
      framework: data.get("framework"),
      framework_version: data.get("framework_version"),
      packages_hash: data.get("packages_hash"),
    },
    metrics: {
      accuracy: parseFloat(data.get("accuracy")),
      loss: parseFloat(data.get("loss")),
    },
  };

  const resultBox = document.getElementById("propose-result");
  resultBox.textContent = "Submitting…";
  try {
    const resp = await fetch("/api/propose", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ proposal }),
    });
    const body = await resp.json();
    resultBox.textContent = resp.ok
      ? `Submitted. proposal_id: ${body.proposal_id}`
      : `Error: ${body.error || "submission failed"}`;
    if (resp.ok) {
      form.reset();
      refresh();
    }
  } catch (err) {
    resultBox.textContent = `Error: ${err}`;
  }
});

refresh();
setInterval(refresh, POLL_INTERVAL_MS);
```

- [ ] **Step 8: Run tests to verify they pass**

Run: `cd client && python -m pytest tests/test_dashboard.py -v`
Expected: PASS (7 tests)

- [ ] **Step 9: Run the full client test suite and commit**

Run: `cd client && python -m pytest tests -q`
Expected: all tests pass (22 tests)

```bash
git add client/config.py client/dashboard.py client/templates/dashboard.html client/static/dashboard.css client/static/dashboard.js client/tests/test_dashboard.py
git commit -m "feat: add validator dashboard app"
```

---

### Task 5: Extend `deploy_cluster.py` for the dashboard processes

**Files:**
- Modify: `deploy_cluster.py`

**Interfaces:**
- Consumes: `server/dashboard.py`, `server/templates/dashboard.html`, `server/static/dashboard.css`, `server/static/dashboard.js` (Task 3); `client/dashboard.py`, `client/templates/dashboard.html`, `client/static/dashboard.css`, `client/static/dashboard.js` (Task 4); `DASHBOARD_PORT = 8000` from both configs.
- Produces: `deploy_cluster.py` uploads and (re)launches both the existing API process and the new dashboard process on every node, and health-checks both.

This script has no automated test suite today (it is an ops script that talks to real SSH targets) — the existing plan for it was verified via `ast.parse()` plus a live dry run, not `pytest`. Follow the same approach here.

- [ ] **Step 1: Add dashboard files to the per-node file maps**

In `deploy_cluster.py`, change:

```python
SERVER_FILES = {
    "server/app.py": "app.py",
    "server/config.py": "config.py",
    "server/merkle.py": "merkle.py",
    "server/proposals.py": "proposals.py",
    "server/deploy.sh": "deploy.sh",
}
CLIENT_FILES = {
    "client/app.py": "app.py",
    "client/config.py": "config.py",
    "client/merkle_verify.py": "merkle_verify.py",
    "client/validator.py": "validator.py",
}
```

to:

```python
SERVER_FILES = {
    "server/app.py": "app.py",
    "server/config.py": "config.py",
    "server/merkle.py": "merkle.py",
    "server/proposals.py": "proposals.py",
    "server/deploy.sh": "deploy.sh",
    "server/dashboard.py": "dashboard.py",
    "server/templates/dashboard.html": "templates/dashboard.html",
    "server/static/dashboard.css": "static/dashboard.css",
    "server/static/dashboard.js": "static/dashboard.js",
}
CLIENT_FILES = {
    "client/app.py": "app.py",
    "client/config.py": "config.py",
    "client/merkle_verify.py": "merkle_verify.py",
    "client/validator.py": "validator.py",
    "client/dashboard.py": "dashboard.py",
    "client/templates/dashboard.html": "templates/dashboard.html",
    "client/static/dashboard.css": "static/dashboard.css",
    "client/static/dashboard.js": "static/dashboard.js",
}
```

- [ ] **Step 2: Create the remote `templates/` and `static/` directories before upload**

In `deploy_node()`, immediately after the `sftp = client.open_sftp()` line, add:

```python
    def mkdir_p(remote_path):
        try:
            sftp.mkdir(remote_path)
        except IOError:
            pass  # already exists

    mkdir_p(f"{node['app_dir']}/templates")
    mkdir_p(f"{node['app_dir']}/static")
```

- [ ] **Step 3: Add the dashboard port and launch/health-check the dashboard process**

In `deploy_cluster.py`, change the `NODES.append(...)` block from:

```python
    NODES.append({
        "name": name,
        "ip": address["ip"],
        "user": address["user"],
        "app_dir": address["app_dir"],
        "files": SERVER_FILES if is_server else CLIENT_FILES,
        "port": 5000 if is_server else 5001,
    })
```

to:

```python
    NODES.append({
        "name": name,
        "ip": address["ip"],
        "user": address["user"],
        "app_dir": address["app_dir"],
        "files": SERVER_FILES if is_server else CLIENT_FILES,
        "port": 5000 if is_server else 5001,
        "dashboard_port": 8000,
    })
```

Then, in `deploy_node()`, change:

```python
    run("pkill -f 'python3 app.py'; fuser -k %d/tcp 2>/dev/null; true" % node["port"])
    time.sleep(1)

    if node["name"] == "server":
        launch = (
            f"cd {node['app_dir']} && "
            "bash -c './venv/bin/python3 app.py </dev/null >>server.log 2>&1 &'; "
            "sleep 1; echo LAUNCHED"
        )
    else:
        launch = (
            f"cd {node['app_dir']} && export NODE_ID={node['name']} && "
            f"bash -c 'NODE_ID={node['name']} ./venv/bin/python3 app.py "
            "</dev/null >>client.log 2>&1 &'; sleep 1; echo LAUNCHED"
        )
    print("  ", run(launch))

    time.sleep(1)
    health = run(f"curl -s -m 5 http://127.0.0.1:{node['port']}/health")
    print("  health:", health)
    client.close()
```

to:

```python
    run(
        "pkill -f 'python3 app.py'; pkill -f 'python3 dashboard.py'; "
        "fuser -k %d/tcp 2>/dev/null; fuser -k %d/tcp 2>/dev/null; true"
        % (node["port"], node["dashboard_port"])
    )
    time.sleep(1)

    if node["name"] == "server":
        launch = (
            f"cd {node['app_dir']} && "
            "bash -c './venv/bin/python3 app.py </dev/null >>server.log 2>&1 &' && "
            "bash -c './venv/bin/python3 dashboard.py </dev/null >>server_dashboard.log 2>&1 &'; "
            "sleep 1; echo LAUNCHED"
        )
    else:
        launch = (
            f"cd {node['app_dir']} && export NODE_ID={node['name']} && "
            f"bash -c 'NODE_ID={node['name']} ./venv/bin/python3 app.py "
            "</dev/null >>client.log 2>&1 &' && "
            f"bash -c 'NODE_ID={node['name']} ./venv/bin/python3 dashboard.py "
            "</dev/null >>client_dashboard.log 2>&1 &'; sleep 1; echo LAUNCHED"
        )
    print("  ", run(launch))

    time.sleep(1)
    health = run(f"curl -s -m 5 http://127.0.0.1:{node['port']}/health")
    print("  health:", health)
    dashboard_health = run(f"curl -s -m 5 -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{node['dashboard_port']}/")
    print("  dashboard:", dashboard_health)
    client.close()
```

- [ ] **Step 4: Verify the script parses and imports cleanly**

Run: `cd "$(git rev-parse --show-toplevel)" && python -c "import ast; ast.parse(open('deploy_cluster.py').read())" && echo OK`
Expected: `OK`

- [ ] **Step 5: Commit**

```bash
git add deploy_cluster.py
git commit -m "feat: extend deploy_cluster.py to deploy and launch the dashboard processes"
```

---

### Task 6: Deploy to the live cluster and verify end-to-end

**This task must be run by the orchestrating session directly, not dispatched to a subagent** — it requires `cluster_nodes.json` and the `CLUSTER_PASSWORD` environment variable, which must never be exposed to a subagent (same rule already applied to the async-consensus-backend phase's live verification).

**Files:** none (deployment + live verification only)

- [ ] **Step 1: Deploy to all 5 nodes**

Run: `CLUSTER_PASSWORD=<from SENSITIVE_NOTES.md> python deploy_cluster.py`
Expected: every node prints `LAUNCHED`, a `health: {"node": ..., "status": "ok", ...}` line, and `dashboard: 200`.

- [ ] **Step 2: Confirm every dashboard is reachable**

For the server node and each of the 4 client nodes, `curl -s -m 5 http://<node-ip>:8000/` and confirm a 200 response containing the expected page title (`Coordinator` for the server, `Validator` for each client).

- [ ] **Step 3: Submit a real proposal through a validator dashboard**

`curl -X POST http://<client1-ip>:8000/api/propose -H 'Content-Type: application/json' -d '{"proposal": {"name": "dashboard-e2e-test", "version": "1.0.0", "model_hash": "sha256:<64 hex chars>", "dataset_name": "TestSet", "dataset_hash": "sha256:<64 hex chars>", "dataset_signature": "<valid signature>", "training_env": {"python_version": "3.11.5", "framework": "pytorch", "framework_version": "2.1.0", "packages_hash": "sha256:<64 hex chars>"}, "metrics": {"accuracy": 0.9, "loss": 0.1}}}'`

Expected: `{"proposal_id": "...", "status": "pending"}`. Record `<proposal_id>`.

- [ ] **Step 4: Confirm it appears in another validator's pending queue with precheck findings**

`curl -s http://<client2-ip>:8000/api/pending` — confirm `<proposal_id>` is present.
`curl -s http://<client2-ip>:8000/api/precheck/<proposal_id>` — confirm it returns `{"decision": "approve", "reasons": [...]}`.

- [ ] **Step 5: Cast votes through the dashboards until it resolves**

`curl -X POST http://<client1-ip>:8000/api/cast-vote -d '{"proposal_id": "<proposal_id>", "vote": "approve"}' -H 'Content-Type: application/json'`
Repeat for client2 and client3. After the 3rd approval, the response should show `"status": "deployed"` with a non-null `certificate`.

- [ ] **Step 6: Confirm the server dashboard's resolved history and certificate render correctly**

`curl -s http://<server-ip>:8000/api/resolved` — confirm `<proposal_id>` is present with `"status": "deployed"` and a `certificate` containing `certificate_hash`.

- [ ] **Step 7: Confirm the integrity panel reflects real signed roots**

`curl -s http://<server-ip>:8000/api/integrity` — confirm `root` is non-null and each of the 4 validator entries shows a `last_signed_root` with no `error` key (a validator may show a slightly stale root if the 60s sync tick hasn't hit yet — re-check after 60s if so).

- [ ] **Step 8: Update `STATUS_BREAKDOWN.md`**

Add a new dated section documenting: both dashboards deployed and live-verified on all 5 nodes, the two backend additions (`GET /resolved`, `GET /precheck/<id>`), and mark item 8 ("UI dashboards — not built") in "What's left" as done. Commit:

```bash
git add STATUS_BREAKDOWN.md
git commit -m "docs: record dashboard UI phase completion in STATUS_BREAKDOWN.md"
```
