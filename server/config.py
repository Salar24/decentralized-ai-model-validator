import os

CLIENTS = {
    "client1": {"ip": "CLIENT1_IP", "port": 5001},
    "client2": {"ip": "CLIENT2_IP", "port": 5001},
    "client3": {"ip": "CLIENT3_IP", "port": 5001},
    "client4": {"ip": "CLIENT4_IP", "port": 5001},
}
THRESHOLD   = 3
SERVER_PORT = 5000
DASHBOARD_PORT = 8000
NODE_ID     = "server"
KEY_DIR     = "/home/server/app/keys"
MERKLE_LOG_PATH        = "/home/server/app/merkle_log.jsonl"
MERKLE_SYNC_INTERVAL_S = 60
APPROVED_DATASETS_PATH = "/home/server/app/approved_datasets.json"

# Shared password gate for the dashboard (port 8000), since it's open to the
# public internet. Set via environment variable at launch time — never
# committed. See deploy_cluster.py.
DASHBOARD_PASSWORD   = os.environ.get("DASHBOARD_PASSWORD", "changeme")
DASHBOARD_SECRET_KEY = os.environ.get("DASHBOARD_SECRET_KEY", "dev-secret-key-change-in-production")
