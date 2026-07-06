import os

SERVER_IP   = "SERVER_IP"
SERVER_PORT = 5000
CLIENT_PORT = 5001
DASHBOARD_PORT = 8000
KEY_DIR     = os.path.expanduser("~/app/keys")

# Set NODE_ID via environment variable on each machine
NODE_ID = os.environ.get("NODE_ID", "client1")

MERKLE_STATE_PATH = os.path.expanduser("~/app/merkle_verify_state.json")

# Shared password gate for the dashboard (port 8000), since it's open to the
# public internet. Set via environment variable at launch time — never
# committed. See deploy_cluster.py.
DASHBOARD_PASSWORD   = os.environ.get("DASHBOARD_PASSWORD", "changeme")
DASHBOARD_SECRET_KEY = os.environ.get("DASHBOARD_SECRET_KEY", "dev-secret-key-change-in-production")
