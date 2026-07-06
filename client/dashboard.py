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
        all_resolved = resp.json()
        mine = {
            pid: record
            for pid, record in all_resolved.items()
            if NODE_ID in record.get("votes", {})
        }
        return jsonify(mine)
    except Exception as exc:
        return jsonify({"error": f"Could not reach server: {exc}"}), 502


@app.route("/api/integrity")
def api_integrity():
    try:
        resp = requests.get(f"{LOCAL_BASE}/integrity-status", timeout=10)
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach local API: {exc}"}), 502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=DASHBOARD_PORT, threaded=True)
