import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import requests
from flask import Flask, jsonify, redirect, render_template, request, session, url_for

from config import (
    CLIENTS, DASHBOARD_PASSWORD, DASHBOARD_PORT, DASHBOARD_SECRET_KEY, SERVER_PORT,
)

app = Flask(__name__)
app.secret_key = DASHBOARD_SECRET_KEY
app.permanent_session_lifetime = timedelta(days=30)

API_BASE = f"http://localhost:{SERVER_PORT}"


@app.before_request
def require_login():
    if request.endpoint in ("login", "static"):
        return None
    if session.get("authenticated"):
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "unauthorized"}), 401
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        if secrets.compare_digest(request.form.get("password", ""), DASHBOARD_PASSWORD):
            session.permanent = True
            session["authenticated"] = True
            return redirect(url_for("index"))
        error = "Incorrect password"
    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
def index():
    return render_template("dashboard.html")


@app.route("/api/pending")
def api_pending():
    try:
        resp = requests.get(f"{API_BASE}/pending", timeout=10)
        resp.raise_for_status()
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach server API: {exc}"}), 502


@app.route("/api/resolved")
def api_resolved():
    try:
        resp = requests.get(f"{API_BASE}/resolved", timeout=10)
        resp.raise_for_status()
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach server API: {exc}"}), 502


@app.route("/api/approved-datasets")
def api_approved_datasets():
    try:
        resp = requests.get(f"{API_BASE}/approved-datasets", timeout=10)
        resp.raise_for_status()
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

    def fetch_validator_status(node_id, info):
        try:
            resp = requests.get(
                f"http://{info['ip']}:{info['port']}/integrity-status", timeout=10
            )
            resp.raise_for_status()
            return node_id, resp.json()
        except Exception:
            return node_id, {"error": "unreachable"}

    validators = {}
    if CLIENTS:
        with ThreadPoolExecutor(max_workers=len(CLIENTS)) as executor:
            futures = [
                executor.submit(fetch_validator_status, node_id, info)
                for node_id, info in CLIENTS.items()
            ]
            for future in futures:
                node_id, result = future.result()
                validators[node_id] = result

    return jsonify(
        {
            "root": merkle_data.get("root"),
            "leaf_count": len(merkle_data.get("entries", [])),
            "validators": validators,
        }
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=DASHBOARD_PORT, threaded=True)
