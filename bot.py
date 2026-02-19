#!/usr/bin/env python3
"""
Telegram <-> tmux bridge.

Monitors a tmux session and forwards new output to Telegram.
Forwards Telegram messages back to tmux as keystrokes.

Usage:
  ./run.sh
  # or:
  export TELEGRAM_BOT_TOKEN="your-bot-token-from-botfather"
  python3 bot.py

Environment variables:
  TELEGRAM_BOT_TOKEN (required) - get one from @BotFather on Telegram
  TMUX_SESSION  - tmux session to connect to (default: "13")
  POLL_INTERVAL - seconds between screen checks (default: 2)
"""

import asyncio
import logging
import os
import re
import subprocess

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

TMUX_SESSION = os.environ.get("TMUX_SESSION", "13")
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "2"))
CHAT_ID_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".chat_id")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

authorized_chat_id: int | None = None


def _load_chat_id() -> int | None:
    try:
        with open(CHAT_ID_FILE) as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return None


def _save_chat_id(chat_id: int):
    with open(CHAT_ID_FILE, "w") as f:
        f.write(str(chat_id))


# ── tmux helpers ──────────────────────────────────────────────

ANSI_RE = re.compile(
    r"\x1b\[[0-9;]*[a-zA-Z]"
    r"|\x1b\].*?\x07"
    r"|\x1b[()][AB012]"
    r"|\x1b\[\?[0-9;]*[hl]"
)


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def capture_pane() -> str | None:
    """Return visible pane content as plain text."""
    try:
        r = subprocess.run(
            ["tmux", "capture-pane", "-t", TMUX_SESSION, "-p"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode != 0:
            return None
        return strip_ansi(r.stdout)
    except Exception as e:
        logger.error("capture-pane: %s", e)
        return None


def send_keys(text: str):
    subprocess.run(
        ["tmux", "send-keys", "-t", TMUX_SESSION, "-l", "--", text],
        timeout=5,
        check=True,
    )
    subprocess.run(
        ["tmux", "send-keys", "-t", TMUX_SESSION, "Enter"],
        timeout=5,
        check=True,
    )


def send_special(key: str):
    subprocess.run(
        ["tmux", "send-keys", "-t", TMUX_SESSION, key],
        timeout=5,
        check=True,
    )


# ── helpers ───────────────────────────────────────────────────

def clean_text(text: str) -> str:
    """Remove noise from terminal output before sending to Telegram."""
    # Collapse runs of 2+ identical chars like -----, ═════, ─────, etc.
    text = re.sub(r"(.)\1{2,}", r"\1", text)
    # Remove duplicate consecutive lines
    lines = text.splitlines()
    deduped: list[str] = []
    for line in lines:
        if not deduped or line != deduped[-1]:
            deduped.append(line)
    # Collapse 3+ blank lines into one
    result: list[str] = []
    blank_count = 0
    for line in deduped:
        if line.strip() == "":
            blank_count += 1
            if blank_count <= 1:
                result.append(line)
        else:
            blank_count = 0
            result.append(line)
    return "\n".join(result)


def chunks(text: str, size: int = 4080):
    return [text[i : i + size] for i in range(0, len(text), size)]


def compute_new_lines(old: str, new: str) -> str:
    """Return lines in `new` that differ from `old`."""
    old_l = old.rstrip().splitlines()
    new_l = new.rstrip().splitlines()

    # find first divergent line
    start = 0
    for i in range(min(len(old_l), len(new_l))):
        if old_l[i] != new_l[i]:
            start = i
            break
    else:
        start = min(len(old_l), len(new_l))

    return "\n".join(new_l[start:])


# ── auth ──────────────────────────────────────────────────────

def check_auth(chat_id: int) -> bool:
    return authorized_chat_id is None or chat_id == authorized_chat_id


# ── handlers ──────────────────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global authorized_chat_id
    cid = update.effective_chat.id

    if authorized_chat_id is None:
        authorized_chat_id = cid
        _save_chat_id(cid)
        logger.info("Authorized chat ID: %s", cid)

    if not check_auth(cid):
        await update.message.reply_text("Unauthorized.")
        return

    ok = capture_pane() is not None
    await update.message.reply_text(
        f"{'Connected' if ok else 'FAILED to connect'} to tmux session `{TMUX_SESSION}`\n"
        f"Chat ID: `{cid}`\n\n"
        "**Commands:**\n"
        "/screen — current screen content\n"
        "/c — send Ctrl-C\n"
        "/enter — send Enter\n"
        "/tab — send Tab\n"
        "/esc — send Escape\n"
        "/up /down — arrow keys\n"
        "/y — send `y` + Enter  (approve)\n"
        "/n — send `n` + Enter  (reject)\n"
        "/pause — stop forwarding output\n"
        "/resume — resume forwarding output\n\n"
        "Any text message → typed into tmux + Enter",
        parse_mode="Markdown",
    )


async def cmd_screen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not check_auth(update.effective_chat.id):
        return
    content = capture_pane()
    if not content or not content.strip():
        await update.message.reply_text("(empty screen)")
        return
    for c in chunks(clean_text(content).strip()):
        await update.message.reply_text(f"```\n{c}\n```", parse_mode="Markdown")


async def cmd_special(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not check_auth(update.effective_chat.id):
        return
    cmd = update.message.text.lstrip("/").split()[0].lower()
    key_map = {
        "c": "C-c",
        "enter": "Enter",
        "tab": "Tab",
        "esc": "Escape",
        "up": "Up",
        "down": "Down",
    }
    key = key_map.get(cmd)
    if key:
        try:
            _reset_last_msg()
            send_special(key)
        except Exception:
            await update.message.reply_text(f"Failed to send {key}")


async def cmd_yn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not check_auth(update.effective_chat.id):
        return
    letter = update.message.text.lstrip("/")[0]  # 'y' or 'n'
    try:
        _reset_last_msg()
        send_keys(letter)
    except Exception:
        await update.message.reply_text(f"Failed to send '{letter}'")


paused = False

# Track the last bot message so we can edit/extend it
_last_msg_id: int | None = None
_last_msg_text: str = ""


def _reset_last_msg():
    """Call when user sends input — next output starts a new message."""
    global _last_msg_id, _last_msg_text
    _last_msg_id = None
    _last_msg_text = ""


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global paused
    if not check_auth(update.effective_chat.id):
        return
    paused = True
    await update.message.reply_text("Output forwarding paused. /resume to continue.")


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global paused
    if not check_auth(update.effective_chat.id):
        return
    paused = False
    await update.message.reply_text("Output forwarding resumed.")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not check_auth(update.effective_chat.id):
        return
    text = update.message.text
    if not text:
        return
    try:
        _reset_last_msg()
        send_keys(text)
        logger.info("→ tmux: %s", text[:80])
    except Exception:
        await update.message.reply_text("Failed to send to tmux")


# ── background monitor ───────────────────────────────────────

async def monitor_tmux(app: Application):
    """Poll tmux pane; send changes to Telegram after debounce."""
    global authorized_chat_id

    last_stable = capture_pane() or ""
    last_seen = last_stable
    pending_base: str | None = None  # content before current burst of changes
    stable_ticks = 0
    MAX_PENDING_TICKS = 15  # force-send after this many ticks even if still changing

    while True:
        await asyncio.sleep(POLL_INTERVAL)

        if authorized_chat_id is None or paused:
            continue

        current = capture_pane()
        if current is None:
            continue

        if current == last_seen:
            # no change since last poll
            if pending_base is not None:
                stable_ticks += 1
                if stable_ticks >= 1:
                    # content stabilized — send diff
                    diff = compute_new_lines(pending_base, current)
                    await _send_diff(app, diff)
                    pending_base = None
                    stable_ticks = 0
                    last_stable = current
        else:
            # content changed
            if pending_base is None:
                pending_base = last_stable
                stable_ticks = 0
            else:
                stable_ticks = 0
                # force-send if changes keep coming for too long
                pending_ticks = getattr(monitor_tmux, "_pending_ticks", 0) + 1
                monitor_tmux._pending_ticks = pending_ticks
                if pending_ticks >= MAX_PENDING_TICKS:
                    diff = compute_new_lines(pending_base, current)
                    await _send_diff(app, diff)
                    pending_base = None
                    last_stable = current
                    monitor_tmux._pending_ticks = 0

            last_seen = current


MSG_LIMIT = 4096


async def _send_diff(app: Application, diff: str):
    global _last_msg_id, _last_msg_text

    text = clean_text(diff).strip()
    if not text:
        return

    if _last_msg_id is not None:
        # Try to extend the existing message
        combined = _last_msg_text + "\n" + text
        if len(combined) + 8 <= MSG_LIMIT:  # 8 = len("```\n" + "\n```")
            try:
                await app.bot.edit_message_text(
                    chat_id=authorized_chat_id,
                    message_id=_last_msg_id,
                    text=f"```\n{combined}\n```",
                    parse_mode="Markdown",
                )
                _last_msg_text = combined
                return
            except Exception as e:
                logger.warning("edit failed, sending new: %s", e)
                _reset_last_msg()

    # Send as new message(s)
    for c in chunks(text):
        try:
            msg = await app.bot.send_message(
                chat_id=authorized_chat_id,
                text=f"```\n{c}\n```",
                parse_mode="Markdown",
            )
            _last_msg_id = msg.message_id
            _last_msg_text = c
        except Exception as e:
            logger.error("Telegram send: %s", e)


_monitor_task: asyncio.Task | None = None


async def post_init(app: Application):
    global _monitor_task
    _monitor_task = asyncio.create_task(monitor_tmux(app))


async def post_shutdown(app: Application):
    if _monitor_task and not _monitor_task.done():
        _monitor_task.cancel()
        try:
            await _monitor_task
        except asyncio.CancelledError:
            pass


# ── main ──────────────────────────────────────────────────────

def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        print("Set TELEGRAM_BOT_TOKEN env var (get one from @BotFather on Telegram)")
        raise SystemExit(1)

    print(f"tmux-telegram bridge")
    print(f"  session : {TMUX_SESSION}")
    print(f"  poll    : {POLL_INTERVAL}s")

    global authorized_chat_id
    authorized_chat_id = _load_chat_id()
    if authorized_chat_id:
        print(f"  chat ID : {authorized_chat_id} (restored)")
    else:
        print(f"  Send /start to your bot in Telegram to connect.")

    app = Application.builder().token(token).post_init(post_init).post_shutdown(post_shutdown).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("screen", cmd_screen))
    app.add_handler(CommandHandler(["c", "enter", "tab", "esc", "up", "down"], cmd_special))
    app.add_handler(CommandHandler(["y", "n"], cmd_yn))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
