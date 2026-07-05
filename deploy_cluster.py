"""Reusable deploy script for the 5-node validator cluster.

Usage:
    CLUSTER_PASSWORD=... python deploy_cluster.py

Uploads the current server/ and client/ code plus public_keys.json to all
5 nodes and restarts each Flask process. Reads the password from the
CLUSTER_PASSWORD environment variable, and node addresses from a gitignored
cluster_nodes.json (see cluster_nodes.example.json for the shape) — neither
is ever hardcoded here, so this script is safe to commit even though the
cluster itself is credentialed via SENSITIVE_NOTES.md (also gitignored).
"""
import json
import os
import sys
import time

import paramiko

PW = os.environ.get("CLUSTER_PASSWORD")
if not PW:
    print("Set CLUSTER_PASSWORD in the environment before running this script.")
    sys.exit(1)

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
NODES_CONFIG_PATH = os.path.join(REPO_ROOT, "cluster_nodes.json")

if not os.path.exists(NODES_CONFIG_PATH):
    print(
        f"Missing {NODES_CONFIG_PATH}. Copy cluster_nodes.example.json to "
        "cluster_nodes.json and fill in real IPs (see SENSITIVE_NOTES.md)."
    )
    sys.exit(1)

with open(NODES_CONFIG_PATH) as f:
    NODE_ADDRESSES = json.load(f)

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

NODES = []
for name, address in NODE_ADDRESSES.items():
    is_server = name == "server"
    NODES.append({
        "name": name,
        "ip": address["ip"],
        "user": address["user"],
        "app_dir": address["app_dir"],
        "files": SERVER_FILES if is_server else CLIENT_FILES,
        "port": 5000 if is_server else 5001,
        "dashboard_port": 8000,
    })


def _patched_config_content(local_path: str, node_name: str) -> str:
    """server/config.py and client/config.py are committed with placeholder
    IPs (CLIENT1_IP, SERVER_IP, ...) — the real IPs are never in git, only
    filled in per-node. Substitute the real values from cluster_nodes.json
    before uploading, so config.py isn't silently reset to placeholders."""
    with open(local_path, encoding="utf-8") as f:
        content = f.read()
    if node_name == "server":
        for client_name in ("client1", "client2", "client3", "client4"):
            placeholder = f'"{client_name.upper()}_IP"'
            content = content.replace(placeholder, f'"{NODE_ADDRESSES[client_name]["ip"]}"')
    else:
        content = content.replace('"SERVER_IP"', f'"{NODE_ADDRESSES["server"]["ip"]}"')
    return content


def deploy_node(node: dict) -> None:
    print(f"--- {node['name']} ---")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(node["ip"], username=node["user"], password=PW, timeout=15)

    sftp = client.open_sftp()
    def mkdir_p(remote_path):
        try:
            sftp.mkdir(remote_path)
        except IOError:
            pass  # already exists

    mkdir_p(f"{node['app_dir']}/templates")
    mkdir_p(f"{node['app_dir']}/static")

    for local_rel, remote_name in node["files"].items():
        local_path = os.path.join(REPO_ROOT, local_rel.replace("/", os.sep))
        if remote_name == "config.py":
            content = _patched_config_content(local_path, node["name"])
            with sftp.open(f"{node['app_dir']}/{remote_name}", "w") as remote_f:
                remote_f.write(content)
        else:
            sftp.put(local_path, f"{node['app_dir']}/{remote_name}")
        print(f"  uploaded {remote_name}")
    sftp.put(os.path.join(REPO_ROOT, "public_keys.json"), f"{node['app_dir']}/keys/public_keys.json")
    sftp.close()

    def run(cmd, timeout=20):
        _, stdout, stderr = client.exec_command(cmd, timeout=timeout)
        return (stdout.read().decode(errors="replace") + stderr.read().decode(errors="replace")).strip()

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


if __name__ == "__main__":
    for node in NODES:
        deploy_node(node)
    print("done")
