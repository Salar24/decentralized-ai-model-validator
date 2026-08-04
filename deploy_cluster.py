"""Reusable deploy script for the 5-node validator cluster.

Usage:
    CLUSTER_PASSWORD=... DASHBOARD_PASSWORD=... python deploy_cluster.py

Uploads the current server/ and client/ code plus public_keys.json to all
5 nodes and restarts each Flask process. Reads the password from the
CLUSTER_PASSWORD environment variable, and node addresses from a gitignored
cluster_nodes.json (see cluster_nodes.example.json for the shape) — neither
is ever hardcoded here, so this script is safe to commit even though the
cluster itself is credentialed via SENSITIVE_NOTES.md (also gitignored).

The dashboard (port 8000) is gated behind a shared password, since that
port is open to the public internet. DASHBOARD_PASSWORD is required (this
is what a human types into the login page) and is passed to each dashboard
process as an environment variable at launch — never written to disk or
committed. DASHBOARD_SECRET_KEY (used only to sign Flask's session cookie)
is generated fresh each run if not supplied, since it's an internal detail
nobody needs to remember; a redeploy simply invalidates existing sessions.
"""
import json
import os
import secrets
import sys
import time

import paramiko

SERVER_FILES = {
    "server/app.py": "app.py",
    "server/config.py": "config.py",
    "server/merkle.py": "merkle.py",
    "server/proposals.py": "proposals.py",
    "server/deploy.sh": "deploy.sh",
    "server/dashboard.py": "dashboard.py",
    "server/templates/dashboard.html": "templates/dashboard.html",
    "server/templates/login.html": "templates/login.html",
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
    "client/templates/login.html": "templates/login.html",
    "client/static/dashboard.css": "static/dashboard.css",
    "client/static/dashboard.js": "static/dashboard.js",
}


def render_unit_file(
    *,
    description: str,
    user: str,
    app_dir: str,
    entrypoint: str,
    log_file: str,
    node_id_env: str | None,
    needs_dashboard_env: bool,
) -> str:
    """Render one systemd unit file's full text content for one process on
    one node. Shared by both the API unit and the dashboard unit — the two
    differ only in entrypoint, log file, and whether they need
    EnvironmentFile= for the dashboard password/secret key."""
    lines = [
        "[Unit]",
        f"Description={description}",
        "After=network.target",
        "",
        "[Service]",
        "Type=simple",
        f"User={user}",
        f"WorkingDirectory={app_dir}",
        f"ExecStart={app_dir}/venv/bin/python3 {entrypoint}",
        "Restart=always",
        "RestartSec=2",
        f"StandardOutput=append:{app_dir}/{log_file}",
        f"StandardError=append:{app_dir}/{log_file}",
    ]
    if node_id_env:
        lines.append(f"Environment=NODE_ID={node_id_env}")
    if needs_dashboard_env:
        lines.append(f"EnvironmentFile={app_dir}/dashboard.env")
    lines += ["", "[Install]", "WantedBy=multi-user.target", ""]
    return "\n".join(lines)


def render_dashboard_env(password: str, secret_key: str) -> str:
    """Render the contents of dashboard.env (written with mode 0o600 on the
    remote host), which the dashboard systemd unit loads via
    EnvironmentFile= (KEY=VALUE per line — not shell syntax, so an embedded
    newline in either value would corrupt the file's line structure)."""
    if "\n" in password or "\n" in secret_key:
        raise ValueError(
            "DASHBOARD_PASSWORD and DASHBOARD_SECRET_KEY must not contain "
            "newlines — systemd's EnvironmentFile= format is one KEY=VALUE "
            "per line, and a newline in a value would corrupt it."
        )
    return f"DASHBOARD_PASSWORD={password}\nDASHBOARD_SECRET_KEY={secret_key}\n"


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


def deploy_node(node: dict) -> bool:
    """Deploy one node. Returns True if all systemd operations succeeded for
    this node, False if daemon-reload/enable/restart failed for any unit —
    the caller uses this to decide the process's overall exit code."""
    success = True
    print(f"--- {node['name']} ---")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(node["ip"], username=node["user"], password=PW, timeout=15)

    sftp = client.open_sftp()
    def mkdir_p(remote_path):
        try:
            sftp.stat(remote_path)
            return  # already exists — skip the mutating mkdir call entirely
        except IOError:
            pass
        try:
            sftp.mkdir(remote_path)
        except IOError:
            pass  # created concurrently, or already exists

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

    is_server = node["name"] == "server"
    node_id_env = None if is_server else node["name"]

    api_unit = render_unit_file(
        description=f"Validator API process for {node['name']}",
        user=node["user"],
        app_dir=node["app_dir"],
        entrypoint="app.py",
        log_file="server.log" if is_server else "client.log",
        node_id_env=node_id_env,
        needs_dashboard_env=False,
    )
    dashboard_unit = render_unit_file(
        description=f"Validator dashboard process for {node['name']}",
        user=node["user"],
        app_dir=node["app_dir"],
        entrypoint="dashboard.py",
        log_file="server_dashboard.log" if is_server else "client_dashboard.log",
        node_id_env=node_id_env,
        needs_dashboard_env=True,
    )
    dashboard_env_content = render_dashboard_env(DASHBOARD_PASSWORD, DASHBOARD_SECRET_KEY)

    root_client = paramiko.SSHClient()
    root_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    root_client.connect(node["ip"], username="root", password=PW, timeout=15)

    def run_root(cmd, timeout=20):
        _, stdout, stderr = root_client.exec_command(cmd, timeout=timeout)
        out = stdout.read().decode(errors="replace")
        err = stderr.read().decode(errors="replace")
        exit_status = stdout.channel.recv_exit_status()
        return exit_status, (out + err).strip()

    # One-time migration safety net: force-kill any bare (pre-systemd)
    # process still holding these ports from before this phase existed. The
    # old bare processes were launched with a relative interpreter path
    # (`./venv/bin/python3 app.py`, from a shell wrapper like
    # `bash -c './venv/bin/python3 app.py </dev/null >>server.log 2>&1 &'`),
    # while the systemd unit's ExecStart= (see render_unit_file above) uses
    # the *absolute* path `{app_dir}/venv/bin/python3 app.py`. The pattern
    # below matches only the relative-path form, so it does not match the
    # running systemd-managed process's own command line — it's a genuine
    # no-op after the first systemd-managed deploy on a node, rather than
    # killing-and-immediately-restarting the live process on every deploy.
    #
    # Uses pgrep + kill -9 by exact PID rather than `pkill -9 -f`: live
    # testing during this phase's rollout found `pkill -9 -f 'python3
    # dashboard.py'` repeatedly failed to kill long-lived orphaned
    # processes on this cluster (same PID survived 5+ retries), while
    # `kill -9 <exact pid>` on the same PID succeeded instantly. Root
    # cause not identified — pgrep+kill sidesteps whatever pkill's
    # matching quirk is.
    run_root(
        "pgrep -f '\\./venv/bin/python3 app\\.py' | xargs -r kill -9; "
        "pgrep -f '\\./venv/bin/python3 dashboard\\.py' | xargs -r kill -9; true"
    )

    root_sftp = root_client.open_sftp()
    with root_sftp.open("/etc/systemd/system/validator-api.service", "w") as f:
        f.write(api_unit)
    with root_sftp.open("/etc/systemd/system/validator-dashboard.service", "w") as f:
        f.write(dashboard_unit)
    with root_sftp.open(f"{node['app_dir']}/dashboard.env", "w") as f:
        f.write(dashboard_env_content)
    root_sftp.chmod(f"{node['app_dir']}/dashboard.env", 0o600)
    root_sftp.close()

    exit_status, output = run_root("systemctl daemon-reload")
    if exit_status != 0:
        print(f"  SYSTEMD FAILED (daemon-reload, exit {exit_status}): {output}")
        success = False
    else:
        for unit in ("validator-api.service", "validator-dashboard.service"):
            exit_status, output = run_root(f"systemctl enable {unit} && systemctl restart {unit}")
            if exit_status != 0:
                print(f"  SYSTEMD FAILED for {unit} (exit {exit_status}): {output}")
                success = False
            else:
                print(f"  systemd: {unit} enabled+restarted")

    root_client.close()

    time.sleep(1)
    health = run(f"curl -s -m 5 http://127.0.0.1:{node['port']}/health")
    print("  health:", health)
    # /login doesn't require auth, so this proves the dashboard process is
    # up without needing the dashboard password here.
    dashboard_health = run(f"curl -s -m 5 -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{node['dashboard_port']}/login")
    print("  dashboard:", dashboard_health)
    client.close()
    return success


if __name__ == "__main__":
    PW = os.environ.get("CLUSTER_PASSWORD")
    if not PW:
        print("Set CLUSTER_PASSWORD in the environment before running this script.")
        sys.exit(1)

    DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD")
    if not DASHBOARD_PASSWORD:
        print("Set DASHBOARD_PASSWORD in the environment before running this script.")
        sys.exit(1)

    DASHBOARD_SECRET_KEY = os.environ.get("DASHBOARD_SECRET_KEY") or secrets.token_hex(32)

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

    all_ok = True
    for node in NODES:
        for attempt in range(1, 4):
            try:
                if not deploy_node(node):
                    all_ok = False
                break
            except (paramiko.ssh_exception.SSHException, EOFError, OSError) as exc:
                if attempt == 3:
                    print(f"  {node['name']}: giving up after 3 attempts ({exc})")
                    all_ok = False
                    break
                print(f"  {node['name']}: connection dropped ({exc}), retrying ({attempt}/3)...")
                time.sleep(3)

    if all_ok:
        print("done")
    else:
        print("done (with systemd failures on at least one node — see SYSTEMD FAILED lines above)")
        sys.exit(1)
