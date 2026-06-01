#!/bin/bash

# RND Pharma Chatbot - VM Setup Script
# Location: /opt/rnd_pipeline/chatbot_setup.sh
# Usage: sudo bash /opt/rnd_pipeline/chatbot_setup.sh

set -euo pipefail

PIPELINE_DIR="/opt/rnd_pipeline"
VENV="$PIPELINE_DIR/venv"
LOG_DIR="$PIPELINE_DIR/logs"
SERVICE_FILE="/etc/systemd/system/rnd-chatbot.service"
VM_USER="${SUDO_USER:-it5-admin}"

echo ""
echo "=================================================="
echo "  RND Pharma Chatbot - Setup"
echo "  DIR : $PIPELINE_DIR"
echo "  USER: $VM_USER"
echo "=================================================="

# 1. Go to pipeline dir
cd "$PIPELINE_DIR"
echo "[1/7] Working directory: $(pwd)"

# 2. Log directory
mkdir -p "$LOG_DIR"
chown -R "$VM_USER":"$VM_USER" "$LOG_DIR" 2>/dev/null || true
echo "[2/7] Log directory ready: $LOG_DIR"

# 3. Venv
echo "[3/7] Setting up Python virtual environment..."
if [ ! -d "$VENV" ]; then
    python3 -m venv "$VENV"
    echo "      Created new venv at $VENV"
else
    echo "      Existing venv found at $VENV"
fi
source "$VENV/bin/activate"
echo "      Python: $(python3 --version)"

# 4. Install deps - two separate steps to avoid version conflicts
echo "[4/7] Installing Python packages..."
pip install --upgrade pip --quiet

# Step A: FastAPI stack (letting pip resolve compatible versions)
pip install \
    "fastapi[standard]" \
    "uvicorn[standard]" \
    psycopg2-binary \
    python-dotenv \
    pydantic \
    requests \
    huggingface_hub \
    --quiet

# Step B: Modal separately
pip install modal --quiet

echo "      All packages installed OK"
echo "      Modal: $(python3 -c 'import modal; print(modal.__version__)')"
echo "      FastAPI: $(python3 -c 'import fastapi; print(fastapi.__version__)')"

# 5. Check .env
echo "[5/7] Checking .env file..."
if [ ! -f "$PIPELINE_DIR/.env" ]; then
    echo "  ERROR: $PIPELINE_DIR/.env not found!"
    echo "  Please ensure .env exists with PG_HOST, PG_PASSWORD, HF_TOKEN."
    exit 1
fi

if ! grep -q "HF_TOKEN" "$PIPELINE_DIR/.env"; then
    echo "  WARNING: HF_TOKEN not in .env"
    echo "  Get token: https://huggingface.co/settings/tokens"
    echo "  Then run: echo 'HF_TOKEN=hf_xxx' >> $PIPELINE_DIR/.env"
    echo "  Continuing - Modal deploy will fail without it."
else
    echo "      HF_TOKEN found OK"
fi
echo "      .env OK"

# 6. Modal deploy
echo "[6/7] Deploying Modal GPU services..."

# Load .env so HF_TOKEN is visible to modal deploy
set -a
[ -f "$PIPELINE_DIR/.env" ] && source "$PIPELINE_DIR/.env"
set +a

if ! modal token list &>/dev/null 2>&1; then
    echo ""
    echo "  WARNING: Modal not authenticated."
    echo "  Run this first, then re-run setup:"
    echo "    source $VENV/bin/activate && modal setup"
    echo "  Skipping Modal deploy for now."
else
    echo "      Modal authenticated OK"
    echo "      Deploying - first run takes 4-6 min (model download)..."
    modal deploy "$PIPELINE_DIR/modal_services.py" && \
    echo "      Modal deploy complete OK" || {
        echo "  WARNING: Modal deploy failed."
        echo "  Re-run after fixing: modal deploy $PIPELINE_DIR/modal_services.py"
    }
fi

# 7. Systemd service
echo "[7/7] Installing systemd service..."
cat > "$SERVICE_FILE" <<SVCEOF
[Unit]
Description=RND Pharma Chatbot API
After=network.target
Wants=network-online.target

[Service]
Type=simple
User=$VM_USER
WorkingDirectory=$PIPELINE_DIR
EnvironmentFile=$PIPELINE_DIR/.env
ExecStart=$VENV/bin/uvicorn chatbot_main:app --host 0.0.0.0 --port 8000 --app-dir $PIPELINE_DIR
Restart=always
RestartSec=5
StandardOutput=append:$LOG_DIR/chatbot.log
StandardError=append:$LOG_DIR/chatbot.log

[Install]
WantedBy=multi-user.target
SVCEOF

systemctl daemon-reload
systemctl enable rnd-chatbot
systemctl restart rnd-chatbot

sleep 3

echo ""
echo "=================================================="
echo "  Setup Complete!"
echo "=================================================="
echo ""
echo "  Service status:"
systemctl status rnd-chatbot --no-pager -l | tail -8
echo ""
echo "  Health check:"
sleep 2
curl -s http://localhost:8000/health | python3 -m json.tool || \
echo "  (Not ready yet - check: tail -f $LOG_DIR/chatbot.log)"
echo ""
echo "  Commands:"
echo "    Logs    : tail -f $LOG_DIR/chatbot.log"
echo "    Stop    : sudo systemctl stop rnd-chatbot"
echo "    Restart : sudo systemctl restart rnd-chatbot"
echo "    Status  : sudo systemctl status rnd-chatbot"
echo ""
echo "  Quick test:"
echo "  curl -X POST http://localhost:8000/chat \\"
echo "    -H 'Content-Type: application/json' \\"
echo "    -d '{\"question\":\"How many experiments in MP-2001?\",\"session_id\":\"test1\"}'"
echo ""