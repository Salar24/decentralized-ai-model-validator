# Systemd Process Supervision — Design

## Context

Every process in the cluster (5 nodes, 2 processes each: an API on port 5000/5001
and a dashboard on port 8000) currently runs as a bare `python3 app.py` /
`python3 dashboard.py`, backgrounded via `bash -c '... &'` over an SSH session that
`deploy_cluster.py` opens and closes per deploy. This has two tracked problems in
`STATUS_BREAKDOWN.md`:

- **Item 2:** no process supervision — a crash or reboot doesn't self-recover.
- **Item 10:** the restart mechanism itself is unreliable — during the dashboard
  auth rollout, `pkill -f 'python3 dashboard.py'` silently failed to kill the
  running process across several redeploys. The original process from the very
  first deployment kept serving stale code on all 5 nodes for hours, while every
  subsequent deploy attempt logged "Address already in use" without the script
  treating it as a failure.

This phase replaces the bash-backgrounding + `pkill` pattern with systemd unit
files, closing both items at once: systemd tracks the exact PID it started (no
more string-matching to find and kill), and `Restart=always` +
`WantedBy=multi-user.target` gives real crash/reboot recovery for free.

## Goals

- Every process (API + dashboard, all 5 nodes) is managed by a systemd unit that
  restarts automatically on crash and starts automatically on boot.
- `deploy_cluster.py` remains the single entry point for pushing changes — it now
  also manages the systemd units (uploads/updates unit files, reloads, restarts)
  rather than backgrounding processes itself.
- The existing log files (`server.log`, `client.log`, `server_dashboard.log`,
  `client_dashboard.log`) keep receiving output — no change to the debugging
  workflow used throughout this project.
- `DASHBOARD_PASSWORD`/`DASHBOARD_SECRET_KEY` are never placed in a
  world-readable location (unit files under `/etc/systemd/system/` are mode 644
  by default).

## Non-goals

- Migrating logging to journald — explicitly deferred; file-based logging stays.
- User-level (`systemctl --user`) units — explicitly rejected in favor of
  system-wide, root-managed units, to avoid the extra one-time `loginctl
  enable-linger` setup and keep restart semantics identical across all 5 nodes.
- Any change to the application code itself (server/client Flask apps, dashboards,
  consensus logic) — this phase is purely process-management infrastructure.
- Automated testing via pytest — like the rest of `deploy_cluster.py`, this is
  infrastructure code exercised against the real cluster, not unit-testable
  business logic.

## Architecture

Two systemd units per node, both root-managed under `/etc/systemd/system/`:

- **`validator-api.service`** — runs `server/app.py` (port 5000, on the
  coordinator) or `client/app.py` (port 5001, on each validator).
- **`validator-dashboard.service`** — runs `server/dashboard.py` or
  `client/dashboard.py` (port 8000, all 5 nodes).

Both units:

```ini
[Unit]
Description=<api|dashboard> process for <node-name>
After=network.target

[Service]
Type=simple
User=<node-name>
WorkingDirectory=<app_dir>
ExecStart=<app_dir>/venv/bin/python3 <app.py|dashboard.py>
Restart=always
RestartSec=2
StandardOutput=append:<app_dir>/<log-file>
StandardError=append:<app_dir>/<log-file>
<Environment=NODE_ID=<node-name>>            # clients only, api unit
<EnvironmentFile=<app_dir>/dashboard.env>    # dashboard unit only

[Install]
WantedBy=multi-user.target
```

`dashboard.env` (dashboard unit only) is a separate file at
`<app_dir>/dashboard.env`, written with `chmod 600` and owned by the node's app
user, containing:

```
DASHBOARD_PASSWORD=<value>
DASHBOARD_SECRET_KEY=<value>
```

This keeps the password/secret key out of the unit file itself (which is
world-readable under `/etc/systemd/system/` by default), while the unit only
references the file path via `EnvironmentFile=`.

## `deploy_cluster.py` changes

Two SSH connections per node instead of one:

1. **Existing app-user connection** (unchanged) — uploads code, templates, and
   static assets to `app_dir`, exactly as today.
2. **New root connection** — writes the two rendered unit files to
   `/etc/systemd/system/`, writes `dashboard.env` (mode 600) to `app_dir`, then
   unconditionally runs, for both units: `systemctl daemon-reload`,
   `systemctl enable <unit>` (idempotent — a harmless no-op if already
   enabled), and `systemctl restart <unit>` (works identically whether the
   unit was already running or not, unlike `enable --now`'s `start`, which
   would silently no-op on an already-running unit and skip picking up new
   code). No "is this the first run?" branch is needed anywhere in the script.

**One-time migration, per node, before the first `systemctl enable --now`:**
force-kill any bare (non-systemd) process still holding the ports —
`pkill -9 -f 'python3 app.py'` and `pkill -9 -f 'python3 dashboard.py'` — since
the currently-running processes predate systemd management and would otherwise
block the new unit from binding its port. This uses `-9` (unlike the old,
unreliable plain `pkill`) specifically because this is a one-time cleanup of
known-orphaned processes, not the ongoing restart mechanism — after this
migration, `deploy_cluster.py` never calls `pkill` again; every future restart
goes through `systemctl restart`.

Unit file paths and `NODE_ID` are parameterized per node exactly like
`config.py` already is (`_patched_config_content`'s pattern) — one rendering
function produces the two unit files' content per node from a shared template
string, substituting `app_dir`, node name, and (for clients) `NODE_ID`.

## Error handling

- If `systemctl daemon-reload` or `systemctl restart` exits non-zero,
  `deploy_cluster.py` prints the captured stderr and exit code for that node and
  reports it as a failure — it does not silently continue to the health check
  (which would otherwise mask the failure the way the old pkill bug did).
- Health checks (the existing `curl` calls) run after the systemd restart
  completes, unchanged in shape.

## Verification plan

Live against the real cluster (no pytest, per Non-goals):

1. Deploy to all 5 nodes; confirm `systemctl status validator-api.service` and
   `validator-dashboard.service` both show `active (running)` on every node.
2. Confirm `systemctl is-enabled` shows `enabled` for both units on every node
   (proves autostart-on-boot is configured without needing an actual reboot).
3. Confirm the existing log files still receive fresh output after the restart.
4. Confirm the existing health-check curls (API `/health`, dashboard `/login`)
   still return the expected results.
5. Crash-recovery test: `systemctl kill -s SIGKILL validator-dashboard.service`
   on one node, confirm systemd restarts it automatically within a couple of
   seconds (`systemctl status` shows a fresh `Main PID` and `active (running)`
   again) — a direct test of the guarantee this phase exists to provide.
