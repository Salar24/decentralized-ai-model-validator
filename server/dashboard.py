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
