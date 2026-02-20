#!/usr/bin/env bash
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
VENV="$DIR/.venv"
ENV_FILE="$DIR/.env"

# Create venv if missing
if [ ! -d "$VENV" ]; then
    echo "Creating virtual environment..."
    python3 -m venv "$VENV"
fi

# Install deps
echo "Installing dependencies..."
"$VENV/bin/pip" install -q -r "$DIR/requirements.txt"

# Load .env if exists
if [ -f "$ENV_FILE" ]; then
    set -a; source "$ENV_FILE"; set +a
fi

# Ask for bot token if not set
if [ -z "$TELEGRAM_BOT_TOKEN" ]; then
    read -rp "Telegram bot token (from @BotFather): " TELEGRAM_BOT_TOKEN
    export TELEGRAM_BOT_TOKEN
fi

echo ""
exec "$VENV/bin/python" "$DIR/bot.py"
