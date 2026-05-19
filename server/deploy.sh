#!/bin/bash
# Receives approved proposal JSON on stdin.
# Extend this script to pull model files, restart services, etc.

PROPOSAL=$(cat)
NAME=$(echo "$PROPOSAL"    | python3 -c "import sys,json; p=json.load(sys.stdin); print(p.get('name','unknown'))")
VERSION=$(echo "$PROPOSAL" | python3 -c "import sys,json; p=json.load(sys.stdin); print(p.get('version','unknown'))")
TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%SZ")

LOG_FILE="$HOME/app/deployments.log"
echo "[$TIMESTAMP] DEPLOYED: $NAME v$VERSION" >> "$LOG_FILE"
echo "Proposal: $PROPOSAL" >> "$LOG_FILE"
echo "---" >> "$LOG_FILE"

echo "Deployed $NAME v$VERSION at $TIMESTAMP"
