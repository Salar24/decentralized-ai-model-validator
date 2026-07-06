# Systemd Process Supervision Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace `deploy_cluster.py`'s bash-backgrounding + `pkill` restart mechanism with root-managed systemd units, so every process (API + dashboard, all 5 nodes) restarts automatically on crash and starts automatically on boot.

**Architecture:** Two systemd units per node (`validator-api.service`, `validator-dashboard.service`), rendered from a shared Python template function and uploaded via a new root SSH connection in `deploy_cluster.py`. `systemctl enable` + `systemctl restart` replace the old `pkill`/backgrounding entirely; a one-time `pkill -9` migration step (safe to run every time — a no-op once systemd owns the ports) clears out the currently-running bare processes on first contact.

**Tech Stack:** Python 3, `paramiko` (already a dependency), `pytest`/`unittest` (matches the existing test suites), systemd (already present on the Ubuntu 24.04 nodes — confirmed via the `ufw`/root-access work done in the prior phase).

## Global Constraints

- Units are system-wide (`/etc/systemd/system/`), managed as root — not `systemctl --user`.
- `deploy_cluster.py` manages the unit files on every run (uploads/updates them, `daemon-reload`s, `enable`s, `restart`s) — not a separate one-time setup script.
- Logging stays file-based via `StandardOutput=append:<path>`/`StandardError=append:<path>` to the exact same log file paths already in use (`server.log`, `client.log`, `server_dashboard.log`, `client_dashboard.log`) — no journald.
- Unit names are `validator-api.service` and `validator-dashboard.service` on every node (identical names are fine — each node is a separate machine).
- `Restart=always`, `RestartSec=2`, `WantedBy=multi-user.target` on both units.
- `DASHBOARD_PASSWORD`/`DASHBOARD_SECRET_KEY` go in `<app_dir>/dashboard.env`, mode `0o600`, referenced by the dashboard unit via `EnvironmentFile=` — never written directly into the unit file (which is mode 644 under `/etc/systemd/system/` by default).
- No "first run vs. subsequent run" branching anywhere: `systemctl enable` is idempotent (harmless no-op if already enabled) and `systemctl restart` works identically whether the unit was already running or not — always run both, unconditionally.
- If `systemctl daemon-reload`, `systemctl enable`, or `systemctl restart` exits non-zero, the script must capture and print the exit code and output, not silently continue to the health check.
- This is infrastructure/ops code, not application business logic — the SSH/systemd orchestration itself is verified live against the real cluster (no pytest), matching the existing, un-tested parts of `deploy_cluster.py`. Only the new pure rendering functions get unit tests.

---

### Task 1: Testable unit-file rendering + module refactor for importability

**Files:**
- Modify: `deploy_cluster.py` (full file — see steps for exact before/after)
- Create: `tests/test_deploy_cluster.py`

**Interfaces:**
- Produces: `render_unit_file(*, description: str, user: str, app_dir: str, entrypoint: str, log_file: str, node_id_env: str | None, needs_dashboard_env: bool) -> str` — renders one systemd unit file's full text content.
- Produces: `render_dashboard_env(password: str, secret_key: str) -> str` — renders the contents of `dashboard.env`.
- Produces: the module becomes importable (`import deploy_cluster`) without requiring `CLUSTER_PASSWORD`/`DASHBOARD_PASSWORD` env vars or `cluster_nodes.json` to exist — all of that loading/validation moves inside `if __name__ == "__main__":`. Task 2 relies on this: it will call `render_unit_file`/`render_dashboard_env` from inside `deploy_node()`, and both functions must already exist and be correct by the time Task 2 starts.

Currently, `deploy_cluster.py` has module-level code (`PW = os.environ.get(...)` with a `sys.exit(1)` guard, similarly for `DASHBOARD_PASSWORD`, and a `cluster_nodes.json` existence check) that runs the moment the file is imported — this would make `tests/test_deploy_cluster.py` fail immediately on `import deploy_cluster` unless those environment variables happen to be set. This task moves all of that into the `if __name__ == "__main__":` block at the bottom, without changing behavior when the script is actually run.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_deploy_cluster.py`:

```python
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from deploy_cluster import render_dashboard_env, render_unit_file


def test_api_unit_for_server_has_no_node_id_env():
    unit = render_unit_file(
        description="Validator API process for server",
        user="server",
        app_dir="/home/server/app",
        entrypoint="app.py",
        log_file="server.log",
        node_id_env=None,
        needs_dashboard_env=False,
    )
    assert "Environment=NODE_ID" not in unit
    assert "ExecStart=/home/server/app/venv/bin/python3 app.py" in unit
    assert "User=server" in unit
    assert "WorkingDirectory=/home/server/app" in unit
    assert "StandardOutput=append:/home/server/app/server.log" in unit
    assert "StandardError=append:/home/server/app/server.log" in unit
    assert "Restart=always" in unit
    assert "RestartSec=2" in unit
    assert "WantedBy=multi-user.target" in unit
    assert "EnvironmentFile" not in unit


def test_api_unit_for_client_has_node_id_env():
    unit = render_unit_file(
        description="Validator API process for client2",
        user="client2",
        app_dir="/home/client2/app",
        entrypoint="app.py",
        log_file="client.log",
        node_id_env="client2",
        needs_dashboard_env=False,
    )
    assert "Environment=NODE_ID=client2" in unit
    assert "EnvironmentFile" not in unit


def test_dashboard_unit_includes_environment_file_line():
    unit = render_unit_file(
        description="Validator dashboard process for client3",
        user="client3",
        app_dir="/home/client3/app",
        entrypoint="dashboard.py",
        log_file="client_dashboard.log",
        node_id_env="client3",
        needs_dashboard_env=True,
    )
    assert "EnvironmentFile=/home/client3/app/dashboard.env" in unit
    assert "Environment=NODE_ID=client3" in unit
    assert "ExecStart=/home/client3/app/venv/bin/python3 dashboard.py" in unit


def test_server_dashboard_unit_has_no_node_id_but_has_environment_file():
    unit = render_unit_file(
        description="Validator dashboard process for server",
        user="server",
        app_dir="/home/server/app",
        entrypoint="dashboard.py",
        log_file="server_dashboard.log",
        node_id_env=None,
        needs_dashboard_env=True,
    )
    assert "Environment=NODE_ID" not in unit
    assert "EnvironmentFile=/home/server/app/dashboard.env" in unit


def test_render_dashboard_env_contains_both_values():
    content = render_dashboard_env("hunter2", "abc123secret")
    assert "DASHBOARD_PASSWORD=hunter2" in content
    assert "DASHBOARD_SECRET_KEY=abc123secret" in content
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd "$(git rev-parse --show-toplevel)" && python -m pytest tests/test_deploy_cluster.py -v`
Expected: FAIL — either `ImportError`/`SystemExit` (if the module-level env var checks haven't been moved yet) or `ImportError: cannot import name 'render_unit_file'` (function doesn't exist yet).

- [ ] **Step 3: Refactor `deploy_cluster.py` for importability and add the two render functions**

Replace the entire top portion of `deploy_cluster.py` — from the docstring's end through the `NODES = [...]` loop (i.e. everything before `def _patched_config_content`) — with:

```python
import json
import os
import secrets
import shlex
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
    EnvironmentFile=."""
    return f"DASHBOARD_PASSWORD={password}\nDASHBOARD_SECRET_KEY={secret_key}\n"

```

This removes the module-level `PW`, `DASHBOARD_PASSWORD`, `DASHBOARD_SECRET_KEY`, `REPO_ROOT`, `NODES_CONFIG_PATH`, `NODE_ADDRESSES`, and `NODES` — they move to the `if __name__ == "__main__":` block in Step 5. `SERVER_FILES`/`CLIENT_FILES` stay as plain module-level constants (no side effects, safe to keep at import time).

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd "$(git rev-parse --show-toplevel)" && python -m pytest tests/test_deploy_cluster.py -v`
Expected: PASS (5 tests)

- [ ] **Step 5: Move the environment/config loading into `if __name__ == "__main__":`**

The file currently ends with `def deploy_node(node: dict) -> None: ...` followed by:

```python
if __name__ == "__main__":
    for node in NODES:
        deploy_node(node)
    print("done")
```

Replace that final block with:

```python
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

    for node in NODES:
        deploy_node(node)
    print("done")
```

`PW`, `DASHBOARD_PASSWORD`, `DASHBOARD_SECRET_KEY`, `REPO_ROOT`, and `NODE_ADDRESSES` are still ordinary module-level globals once this block executes (Python's `if` doesn't create a new scope) — `deploy_node()` and `_patched_config_content()` still resolve them correctly as globals, exactly as before, since they're only ever called after this block has run. Nothing about runtime behavior changes; only what happens on a plain `import deploy_cluster` changes (nothing, now).

- [ ] **Step 6: Verify the script still parses and the tests still pass**

Run: `cd "$(git rev-parse --show-toplevel)" && python -c "import ast; ast.parse(open('deploy_cluster.py').read())" && echo OK`
Expected: `OK`

Run: `cd "$(git rev-parse --show-toplevel)" && python -m pytest tests/test_deploy_cluster.py -v`
Expected: PASS (5 tests)

- [ ] **Step 7: Commit**

```bash
git add deploy_cluster.py tests/test_deploy_cluster.py
git commit -m "refactor: extract testable systemd unit rendering from deploy_cluster.py"
```

---

### Task 2: Wire systemd into `deploy_node()`

**Files:**
- Modify: `deploy_cluster.py`'s `deploy_node()` function

**Interfaces:**
- Consumes: `render_unit_file(...)` and `render_dashboard_env(...)` from Task 1 (exact signatures above).
- Produces: `deploy_node()` now uploads two systemd unit files and a `dashboard.env` file via a root SSH connection, then runs `daemon-reload`/`enable`/`restart` for both units, replacing the old `pkill`/`bash -c '... &'` block entirely. Task 3 (live deployment) depends on this being correct — there is no automated test for this task (see Global Constraints); Task 3's live run against the real cluster is the verification.

- [ ] **Step 1: Replace the process-restart section of `deploy_node()`**

Find this block in `deploy_cluster.py` (the middle of `deploy_node()`, between the `sftp.close()` for code upload and the final health-check curls):

```python
    def run(cmd, timeout=20):
        _, stdout, stderr = client.exec_command(cmd, timeout=timeout)
        return (stdout.read().decode(errors="replace") + stderr.read().decode(errors="replace")).strip()

    run(
        "pkill -f 'python3 app.py'; pkill -f 'python3 dashboard.py'; "
        "fuser -k %d/tcp 2>/dev/null; fuser -k %d/tcp 2>/dev/null; true"
        % (node["port"], node["dashboard_port"])
    )
    time.sleep(1)

    dashboard_env = (
        f"DASHBOARD_PASSWORD={shlex.quote(DASHBOARD_PASSWORD)} "
        f"DASHBOARD_SECRET_KEY={shlex.quote(DASHBOARD_SECRET_KEY)}"
    )

    if node["name"] == "server":
        launch = (
            f"cd {node['app_dir']} && "
            "bash -c './venv/bin/python3 app.py </dev/null >>server.log 2>&1 &' && "
            f"bash -c '{dashboard_env} ./venv/bin/python3 dashboard.py "
            "</dev/null >>server_dashboard.log 2>&1 &'; "
            "sleep 1; echo LAUNCHED"
        )
    else:
        launch = (
            f"cd {node['app_dir']} && export NODE_ID={node['name']} && "
            f"bash -c 'NODE_ID={node['name']} ./venv/bin/python3 app.py "
            "</dev/null >>client.log 2>&1 &' && "
            f"bash -c 'NODE_ID={node['name']} {dashboard_env} ./venv/bin/python3 dashboard.py "
            "</dev/null >>client_dashboard.log 2>&1 &'; sleep 1; echo LAUNCHED"
        )
    print("  ", run(launch))

    time.sleep(1)
    health = run(f"curl -s -m 5 http://127.0.0.1:{node['port']}/health")
    print("  health:", health)
    # /login doesn't require auth, so this proves the dashboard process is
    # up without needing the dashboard password here.
    dashboard_health = run(f"curl -s -m 5 -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{node['dashboard_port']}/login")
    print("  dashboard:", dashboard_health)
    client.close()
```

Replace it with:

```python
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

    # One-time migration safety net: force-kill any bare (non-systemd)
    # process still holding these ports from before this phase existed.
    # Safe to run every time — a no-op once systemd is the only thing
    # managing these processes, since it won't match its own units' PIDs
    # (systemd doesn't invoke them via a literal "python3 app.py" argv
    # after the first exec).
    run_root("pkill -9 -f 'python3 app.py'; pkill -9 -f 'python3 dashboard.py'; true")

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

    for unit in ("validator-api.service", "validator-dashboard.service"):
        exit_status, output = run_root(f"systemctl enable {unit} && systemctl restart {unit}")
        if exit_status != 0:
            print(f"  SYSTEMD FAILED for {unit} (exit {exit_status}): {output}")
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
```

Note `shlex` is no longer used anywhere in the file after this change (the old `dashboard_env` shell-quoting is gone, replaced by `EnvironmentFile=`) — remove the now-unused `import shlex` line from the top of the file (added in Task 1's Step 3 block; delete that one line).

- [ ] **Step 2: Verify the script still parses**

Run: `cd "$(git rev-parse --show-toplevel)" && python -c "import ast; ast.parse(open('deploy_cluster.py').read())" && echo OK`
Expected: `OK`

- [ ] **Step 3: Verify Task 1's tests still pass (this task didn't touch the rendering functions)**

Run: `cd "$(git rev-parse --show-toplevel)" && python -m pytest tests/test_deploy_cluster.py -v`
Expected: PASS (5 tests)

- [ ] **Step 4: Commit**

```bash
git add deploy_cluster.py
git commit -m "feat: manage processes via systemd instead of pkill+backgrounding"
```

---

### Task 3: Deploy to the live cluster and verify

**This task must be run by the orchestrating session directly, not dispatched to a subagent** — it requires root SSH access to the real cluster (`cluster_nodes.json` and `CLUSTER_PASSWORD`/root password), which must never be exposed to a subagent, per this project's established rule for every prior live-deployment task.

**Files:** `STATUS_BREAKDOWN.md` (update only)

- [ ] **Step 1: Deploy to all 5 nodes**

Run: `CLUSTER_PASSWORD=<from SENSITIVE_NOTES.md> DASHBOARD_PASSWORD=<current dashboard password> python deploy_cluster.py`

Expected: every node prints `LAUNCHED`-equivalent systemd output (`systemd: validator-api.service enabled+restarted`, `systemd: validator-dashboard.service enabled+restarted`), a `health: {"node": ..., "status": "ok", ...}` line, and `dashboard: 200`. No `SYSTEMD FAILED` lines on any node.

- [ ] **Step 2: Confirm both units are active and enabled on every node**

For the server node and each of the 4 client nodes, SSH as root and run:

```bash
systemctl is-active validator-api.service validator-dashboard.service
systemctl is-enabled validator-api.service validator-dashboard.service
```

Expected: `active` and `enabled` for both units, on all 5 nodes.

- [ ] **Step 3: Confirm the existing log files still receive output**

`tail` the existing log files on at least one server node and one client node (`server.log`, `server_dashboard.log`, `client.log`, `client_dashboard.log`) and confirm they contain fresh Flask startup lines from the restart in Step 1.

- [ ] **Step 4: Confirm the health-check behavior matches what `deploy_cluster.py` already reported**

From outside the cluster: `curl http://<node-ip>:8000/login` for all 5 nodes → expect `200`. `curl http://<server-ip>:5000/health` → expect the JSON health body (this one is still restricted to the 4 client IPs by `ufw`, so run this check from one of the client nodes over SSH instead of externally, matching the existing firewall model).

- [ ] **Step 5: Crash-recovery test**

Pick one node (e.g. client2) and, as root: `systemctl kill -s SIGKILL validator-dashboard.service`. Wait 3-4 seconds, then `systemctl status validator-dashboard.service` — expected: `active (running)` again, with a `Main PID` different from the one just killed, proving systemd actually restarted it rather than it still being the same (now-dead) process.

- [ ] **Step 6: Update `STATUS_BREAKDOWN.md`**

Add a new dated section documenting: systemd supervision deployed and live-verified on all 5 nodes (both units active+enabled), the crash-recovery test result, and mark items 2 and 10 in "What's left" as done. Commit:

```bash
git add STATUS_BREAKDOWN.md
git commit -m "docs: record systemd process supervision phase completion in STATUS_BREAKDOWN.md"
```
