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
