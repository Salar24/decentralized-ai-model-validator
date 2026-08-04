import secrets
from datetime import timedelta

import requests
from flask import Flask, jsonify, redirect, render_template, request, session, url_for

from config import (
    CLIENT_PORT, DASHBOARD_PASSWORD, DASHBOARD_PORT, DASHBOARD_SECRET_KEY,
    NODE_ID, SERVER_IP, SERVER_PORT,
)

app = Flask(__name__)
app.secret_key = DASHBOARD_SECRET_KEY
app.permanent_session_lifetime = timedelta(days=30)

LOCAL_BASE = f"http://localhost:{CLIENT_PORT}"
SERVER_BASE = f"http://{SERVER_IP}:{SERVER_PORT}"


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
    return render_template("login.html", error=error, node_id=NODE_ID)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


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


@app.route("/api/approved-datasets")
def api_approved_datasets():
    try:
        resp = requests.get(f"{SERVER_BASE}/approved-datasets", timeout=10)
        return jsonify(resp.json()), resp.status_code
    except Exception as exc:
        return jsonify({"error": f"Could not reach server: {exc}"}), 502


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=DASHBOARD_PORT, threaded=True)
