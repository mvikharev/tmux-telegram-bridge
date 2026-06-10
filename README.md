# tmux-telegram-bridge

A Telegram bot that bridges a tmux session to a Telegram chat. It polls the tmux pane for screen changes, forwards new output to Telegram, and sends Telegram messages back as tmux keystrokes.

Primary use case: remotely interacting with Claude Code (or any terminal program) running in tmux from your phone.

## Setup

1. Create a bot via [@BotFather](https://t.me/BotFather) on Telegram
2. Clone this repo and run:

```bash
./run.sh
```

This creates a virtualenv, installs dependencies, prompts for your bot token, and starts the bot. Alternatively:

```bash
export TELEGRAM_BOT_TOKEN="your-token"
python3 bot.py
```

3. Send `/start` to your bot in Telegram to connect

## Environment variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | — | Bot token from @BotFather |
| `tmux_session` | no | `13` | tmux session name to attach to |
| `POLL_INTERVAL` | no | `2` | Seconds between screen polls |

## Bot commands

| Command | Description |
|---|---|
| `/start` | Connect to the tmux session |
| `/screen` | Show current screen content (with scroll buttons) |
| `/c` | Send Ctrl-C |
| `/enter` | Send Enter |
| `/tab` | Send Tab |
| `/esc` | Send Escape |
| `/up`, `/down` | Arrow keys |
| `/y`, `/n` | Send `y`/`n` + Enter (approve/reject prompts) |
| `/pause` | Stop forwarding tmux output |
| `/resume` | Resume forwarding tmux output |
| `/autoconfirm` | Toggle auto-reply to "Do you want to proceed?" prompts |
| `/list` | Browse tmux sessions with preview and navigation |
| `/ls` | Compact session list |

Any plain text message is typed into tmux followed by Enter.

## How it works

**tmux to Telegram**: A background coroutine polls `tmux capture-pane`, diffs against the last stable state, debounces rapid changes, and sends new lines to Telegram. Consecutive updates are coalesced into a single message (edited in-place) to reduce notification noise. If output never stabilizes, it force-sends after ~30 seconds.

**Telegram to tmux**: Text messages are forwarded via `tmux send-keys -l` (literal mode) + Enter. Special key commands use non-literal send-keys.

**Auth**: Only the user matching the hardcoded `ALLOWED_USERNAME` can interact with the bot. The authorized chat ID is persisted to `.chat_id`.

**State persistence**: Message state is saved to `.state` so the bot can resume coalescing output after a restart.

**Autoconfirm**: When enabled, the bot watches for "Do you want to proceed?" patterns and auto-sends `1`. Disables after 33 consecutive auto-confirms as a safety measure.

## Requirements

- Python 3.10+
- `python-telegram-bot` v20+
- A running tmux server with the target session
