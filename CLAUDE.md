# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Telegram bot that bridges a tmux session to a Telegram chat. It polls the tmux pane for screen changes, forwards new output to Telegram, and sends Telegram messages back as tmux keystrokes. Primary use case: remotely interacting with Claude Code running in tmux.

## Running

```bash
./run.sh                    # creates .venv, installs deps, prompts for token, starts bot
# or manually:
TELEGRAM_BOT_TOKEN="..." python3 bot.py
```

## Environment variables

- `TELEGRAM_BOT_TOKEN` (required) — from @BotFather
- `TMUX_SESSION` — target session name (default: `"13"`)
- `POLL_INTERVAL` — seconds between pane captures (default: `2`)

## Architecture

Single-file bot (`bot.py`) using `python-telegram-bot` v20+ async API.

**Two data flows:**
1. **tmux → Telegram**: `monitor_tmux` background coroutine polls `tmux capture-pane`, diffs against last stable state, debounces (waits for content to stabilize), then sends changed lines via Telegram. Force-sends after `MAX_PENDING_TICKS` if output never stabilizes.
2. **Telegram → tmux**: `handle_text` handler calls `tmux send-keys -l` (literal mode) + `Enter`. Special key commands (`/c`, `/tab`, etc.) use `send_keys` without `-l`.

**Auth**: First user to send `/start` becomes the sole authorized chat. All other requests are rejected.

**ANSI stripping**: `capture-pane` output is cleaned via `strip_ansi()` regex before diffing or sending.
