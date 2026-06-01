#!/bin/bash
# ═══════════════════════════════════════════════════════════════════════
#  deploy_chatbot.sh
#  Run this from your LOCAL machine (where the files were downloaded).
#  Usage: bash deploy_chatbot.sh <VM_IP>
#  Example: bash deploy_chatbot.sh 20.198.45.123
# ═══════════════════════════════════════════════════════════════════════

set -euo pipefail

VM_IP="${1:-}"
VM_USER="it5admin"
REMOTE_DIR="/opt/rnd_pipeline"
KEY_PATH="${SSH_KEY:-~/.ssh/id_rsa}"   # set SSH_KEY env var to override

if [ -z "$VM_IP" ]; then
    echo "Usage: bash deploy_chatbot.sh <VM_IP>"
    exit 1
fi

SSH="ssh -i $KEY_PATH -o StrictHostKeyChecking=no $VM_USER@$VM_IP"
SCP="scp -i $KEY_PATH -o StrictHostKeyChecking=no"

CHATBOT_FILES=(
    chatbot_settings.py
    chatbot_classifier.py
    chatbot_context.py
    chatbot_query_engine.py
    chatbot_models.py
    chatbot_main.py
    chatbot_materials.py
    modal_services.py
    chatbot_evals.json
    chatbot_run_evals.py
    chatbot_setup.sh
)

echo ""
echo "══════════════════════════════════════════════════"
echo "  Deploying RND Chatbot → $VM_USER@$VM_IP"
echo "══════════════════════════════════════════════════"
echo ""

# Verify all files exist locally
echo "[1/4] Checking local files..."
MISSING=0
for f in "${CHATBOT_FILES[@]}"; do
    if [ ! -f "$f" ]; then
        echo "  ❌ Missing: $f"
        MISSING=1
    fi
done
if [ $MISSING -eq 1 ]; then
    echo "  Please ensure all chatbot files are in the current directory."
    exit 1
fi
echo "      All files present ✓"

# Ensure remote dir exists
echo "[2/4] Preparing remote directory..."
$SSH "sudo mkdir -p $REMOTE_DIR && sudo chown $VM_USER:$VM_USER $REMOTE_DIR"

# SCP all files
echo "[3/4] Uploading files..."
$SCP "${CHATBOT_FILES[@]}" "$VM_USER@$VM_IP:$REMOTE_DIR/"
echo "      Upload complete ✓"

# Run setup script on VM
echo "[4/4] Running setup on VM..."
$SSH "sudo bash $REMOTE_DIR/chatbot_setup.sh"

echo ""
echo "══════════════════════════════════════════════════"
echo "  Deployment Done!"
echo "══════════════════════════════════════════════════"
echo ""
echo "  Health check:"
sleep 3
curl -s "http://$VM_IP:8000/health" | python3 -m json.tool 2>/dev/null || \
    echo "  (Allow 10s for service to start, then: curl http://$VM_IP:8000/health)"
echo ""
echo "  Test chat:"
echo "  curl -X POST http://$VM_IP:8000/chat \\"
echo "    -H 'Content-Type: application/json' \\"
echo "    -d '{\"question\":\"How many experiments in project MP-2001?\",\"session_id\":\"test\"}'"
echo ""