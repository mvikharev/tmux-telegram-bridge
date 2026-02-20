#!/usr/bin/env bash
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
VENV="$DIR/.venv"
SERVICE="tmux-telegram-bridge"
ENV_FILE="$DIR/.env"

# ── venv + deps ──────────────────────────────────────────────
if [ ! -d "$VENV" ]; then
    echo "Creating virtual environment..."
    python3 -m venv "$VENV"
fi
echo "Installing dependencies..."
"$VENV/bin/pip" install -q -r "$DIR/requirements.txt"

# ── .env file ────────────────────────────────────────────────
if [ ! -f "$ENV_FILE" ]; then
    read -rp "Telegram bot token (from @BotFather): " TOKEN
    echo "TELEGRAM_BOT_TOKEN=$TOKEN" > "$ENV_FILE"

    read -rp "tmux session name [13]: " SESSION
    SESSION="${SESSION:-13}"
    echo "TMUX_SESSION=$SESSION" >> "$ENV_FILE"

    chmod 600 "$ENV_FILE"
    echo "Saved to $ENV_FILE"
fi

# ── install service ──────────────────────────────────────────
sudo cp "$DIR/$SERVICE.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE"
sudo systemctl restart "$SERVICE"

echo ""
echo "Service installed and started."
echo "  status:  sudo systemctl status $SERVICE"
echo "  logs:    sudo journalctl -u $SERVICE -f"
echo "  restart: sudo systemctl restart $SERVICE"
echo "  stop:    sudo systemctl stop $SERVICE"
