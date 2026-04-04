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
  tmux_session  - tmux session to connect to (default: "13")
  POLL_INTERVAL - seconds between screen checks (default: 2)
"""

import asyncio
import json
import logging
import os
import re
import subprocess
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

tmux_session = os.environ.get("tmux_session", "13")
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "2"))
_DIR = os.path.dirname(os.path.abspath(__file__))
CHAT_ID_FILE = os.path.join(_DIR, ".chat_id")
STATE_FILE = os.path.join(_DIR, ".state")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

authorized_chat_id: int | None = None
ALLOWED_USERNAME = "mvikharev"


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
            ["tmux", "capture-pane", "-t", tmux_session, "-p"],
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


def capture_pane_range(start: int, end: int) -> str | None:
    """Capture a specific line range. Negative numbers = scrollback history."""
    try:
        r = subprocess.run(
            ["tmux", "capture-pane", "-t", tmux_session, "-p",
             "-S", str(start), "-E", str(end)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode != 0:
            return None
        return strip_ansi(r.stdout)
    except Exception as e:
        logger.error("capture-pane range: %s", e)
        return None


def send_keys(text: str):
    subprocess.run(
        ["tmux", "send-keys", "-t", tmux_session, "-l", "--", text],
        timeout=5,
        check=True,
    )
    subprocess.run(
        ["tmux", "send-keys", "-t", tmux_session, "Enter"],
        timeout=5,
        check=True,
    )


def send_special(key: str):
    subprocess.run(
        ["tmux", "send-keys", "-t", tmux_session, key],
        timeout=5,
        check=True,
    )


def list_sessions() -> list[str]:
    """Return list of tmux session names."""
    try:
        r = subprocess.run(
            ["tmux", "list-sessions", "-F", "#{session_name}"],
            capture_output=True, text=True, timeout=5,
        )
        if r.returncode != 0:
            return []
        return [s.strip() for s in r.stdout.strip().splitlines() if s.strip()]
    except Exception:
        return []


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

def _is_allowed_user(update: Update) -> bool:
    """Check username is allowed and sender is not a bot."""
    user = update.effective_user
    if user is None or user.is_bot:
        return False
    if user.username != ALLOWED_USERNAME:
        return False
    return True


def check_auth(chat_id: int) -> bool:
    return authorized_chat_id is None or chat_id == authorized_chat_id


# ── handlers ──────────────────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global authorized_chat_id
    if not _is_allowed_user(update):
        return
    cid = update.effective_chat.id

    if authorized_chat_id is None or authorized_chat_id != cid:
        authorized_chat_id = cid
        _save_chat_id(cid)
        logger.info("Authorized chat ID: %s (user: @%s)", cid, update.effective_user.username)

    ok = capture_pane() is not None
    await update.message.reply_text(
        f"{'Connected' if ok else 'FAILED to connect'} to tmux session `{tmux_session}`\n"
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
        "/resume — resume forwarding output\n"
        "/autoconfirm — toggle auto-reply to 'Do you want to proceed?'\n"
        "/list — browse & switch tmux sessions\n"
        "/ls — list sessions (compact)\n\n"
        "Any text message → typed into tmux + Enter",
        parse_mode="Markdown",
    )


SCROLL_LINES = 10


def _screen_content(page: int) -> str:
    """Get screen content for a given page. page=0 is live, page>=1 is scrollback."""
    if page <= 0:
        content = capture_pane()
        if not content or not content.strip():
            return "(empty screen)"
        lines = clean_text(content).strip().splitlines()[-SCROLL_LINES:]
        return "\n".join(lines)
    else:
        start = -(page * SCROLL_LINES)
        end = -((page - 1) * SCROLL_LINES + 1)
        content = capture_pane_range(start, end)
        if not content or not content.strip():
            return "(no scrollback at this position)"
        return clean_text(content).strip()


def _screen_keyboard(page: int) -> InlineKeyboardMarkup:
    """Build scroll ⬆/⬇ keyboard for /screen."""
    buttons = []
    buttons.append(InlineKeyboardButton("⬆ Up", callback_data=f"scroll:{page + 1}"))
    if page > 0:
        buttons.append(InlineKeyboardButton("⬇ Down", callback_data=f"scroll:{page - 1}"))
        if page > 1:
            buttons.append(InlineKeyboardButton("↓ Live", callback_data="scroll:0"))
    return InlineKeyboardMarkup([buttons])


async def cmd_screen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_allowed_user(update):
        return
    content = _screen_content(0)
    await update.message.reply_text(
        f"```\n{content}\n```",
        parse_mode="Markdown",
        reply_markup=_screen_keyboard(0),
    )


async def cmd_special(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_allowed_user(update):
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
    if not _is_allowed_user(update):
        return
    letter = update.message.text.lstrip("/")[0]  # 'y' or 'n'
    try:
        _reset_last_msg()
        send_keys(letter)
    except Exception:
        await update.message.reply_text(f"Failed to send '{letter}'")


paused = False
# Per-session autoconfirm state: session_name -> {enabled, answered, count}
_autoconfirm: dict[str, dict] = {}
AUTOCONFIRM_LIMIT = 33


def _ac_state(session: str) -> dict:
    """Get or create autoconfirm state for a session."""
    if session not in _autoconfirm:
        _autoconfirm[session] = {"enabled": False, "answered": False, "count": 0}
    return _autoconfirm[session]

# Track the last bot message so we can edit/extend it
_last_msg_id: int | None = None
_last_msg_text: str = ""


def _load_state():
    global _last_msg_id, _last_msg_text
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
        _last_msg_id = s.get("msg_id")
        _last_msg_text = s.get("msg_text", "")
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        pass


def _save_state():
    try:
        with open(STATE_FILE, "w") as f:
            json.dump({"msg_id": _last_msg_id, "msg_text": _last_msg_text}, f)
    except Exception:
        pass


def _reset_last_msg():
    """Call when user sends input — next output starts a new message."""
    global _last_msg_id, _last_msg_text
    _last_msg_id = None
    _last_msg_text = ""
    _save_state()


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global paused
    if not _is_allowed_user(update):
        return
    paused = True
    await update.message.reply_text("Output forwarding paused. /resume to continue.")


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global paused
    if not _is_allowed_user(update):
        return
    paused = False
    await update.message.reply_text("Output forwarding resumed.")


async def cmd_autoconfirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_allowed_user(update):
        return
    ac = _ac_state(tmux_session)
    ac["enabled"] = not ac["enabled"]
    ac["answered"] = False
    ac["count"] = 0
    state = "ON" if ac["enabled"] else "OFF"
    await update.message.reply_text(f"Autoconfirm ({tmux_session}): {state}")


def _session_keyboard(sessions: list[str], current_idx: int) -> InlineKeyboardMarkup:
    """Build ◀ prev | attach | ▶ next keyboard."""
    buttons = []
    if len(sessions) > 1:
        prev_idx = (current_idx - 1) % len(sessions)
        next_idx = (current_idx + 1) % len(sessions)
        buttons.append(InlineKeyboardButton("◀", callback_data=f"ses:{sessions[prev_idx]}"))
    buttons.append(InlineKeyboardButton(
        f"▶ attach {sessions[current_idx]}" if sessions[current_idx] != tmux_session
        else f"● {sessions[current_idx]} (current)",
        callback_data=f"attach:{sessions[current_idx]}",
    ))
    if len(sessions) > 1:
        buttons.append(InlineKeyboardButton("▶", callback_data=f"ses:{sessions[next_idx]}"))
    return InlineKeyboardMarkup([buttons])


def _session_text(session_name: str) -> str:
    """Build message text: header + screen preview."""
    # Temporarily capture from the target session
    try:
        r = subprocess.run(
            ["tmux", "capture-pane", "-t", session_name, "-p"],
            capture_output=True, text=True, timeout=5,
        )
        screen = strip_ansi(r.stdout).rstrip() if r.returncode == 0 else "(cannot read)"
    except Exception:
        screen = "(cannot read)"

    screen = clean_text(screen).strip()
    header = f"Session: `{session_name}`"
    if not screen:
        return header + "\n(empty screen)"
    # Truncate to fit in one message with markdown overhead
    max_screen = 4096 - len(header) - 20  # room for header + ```\n wrappers
    if len(screen) > max_screen:
        screen = screen[-max_screen:]
    return f"{header}\n```\n{screen}\n```"


async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_allowed_user(update):
        return
    sessions = list_sessions()
    if not sessions:
        await update.message.reply_text("No tmux sessions found.")
        return
    idx = sessions.index(tmux_session) if tmux_session in sessions else 0
    await update.message.reply_text(
        _session_text(sessions[idx]),
        parse_mode="Markdown",
        reply_markup=_session_keyboard(sessions, idx),
    )


async def cmd_list_short(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_allowed_user(update):
        return
    sessions = list_sessions()
    if not sessions:
        await update.message.reply_text("No tmux sessions found.")
        return
    buttons = []
    for s in sessions:
        label = f"● {s} (current)" if s == tmux_session else s
        buttons.append([InlineKeyboardButton(label, callback_data=f"attach:{s}")])
    await update.message.reply_text(
        "**tmux sessions:**",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def cb_session_nav(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle ◀/▶ navigation buttons."""
    query = update.callback_query
    if not _is_allowed_user(update):
        await query.answer("Unauthorized")
        return

    data = query.data
    if data.startswith("ses:"):
        target = data[4:]
        sessions = list_sessions()
        if target not in sessions:
            await query.answer("Session gone")
            return
        idx = sessions.index(target)
        await query.edit_message_text(
            _session_text(target),
            parse_mode="Markdown",
            reply_markup=_session_keyboard(sessions, idx),
        )
        await query.answer()

    elif data.startswith("attach:"):
        global tmux_session
        target = data[7:]
        sessions = list_sessions()
        if target not in sessions:
            await query.answer("Session gone")
            return
        tmux_session = target
        _reset_last_msg()
        idx = sessions.index(target)
        await query.edit_message_text(
            _session_text(target),
            parse_mode="Markdown",
            reply_markup=_session_keyboard(sessions, idx),
        )
        await query.answer(f"Attached to {target}")
        logger.info("Switched to tmux session: %s", tmux_session)


async def cb_scroll(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle ⬆/⬇ scroll buttons on /screen output."""
    query = update.callback_query
    if not _is_allowed_user(update):
        await query.answer("Unauthorized")
        return

    page = int(query.data.split(":")[1])
    content = _screen_content(page)
    label = "Live" if page == 0 else f"↑{page * SCROLL_LINES} lines"
    text = f"`[{label}]`\n```\n{content}\n```"
    try:
        await query.edit_message_text(
            text,
            parse_mode="Markdown",
            reply_markup=_screen_keyboard(page),
        )
    except Exception as e:
        logger.warning("scroll edit failed: %s", e)
    await query.answer()


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_allowed_user(update):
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

AUTOCONFIRM_RE = re.compile(r"Do you want to .*\?")


async def _check_autoconfirm(app: Application, content: str):
    """If autoconfirm is on for current session and screen matches trigger, send '1' once."""
    ac = _ac_state(tmux_session)
    if not ac["enabled"]:
        return
    if AUTOCONFIRM_RE.search(content):
        if not ac["answered"]:
            ac["count"] += 1
            if ac["count"] > AUTOCONFIRM_LIMIT:
                ac["enabled"] = False
                ac["count"] = 0
                logger.warning("Autoconfirm [%s]: limit of %d reached, disabled", tmux_session, AUTOCONFIRM_LIMIT)
                try:
                    await app.bot.send_message(
                        chat_id=authorized_chat_id,
                        text=f"⚠️ Autoconfirm ({tmux_session}) paused after {AUTOCONFIRM_LIMIT} consecutive confirmations.\n"
                             "Use /autoconfirm to re-enable.",
                    )
                except Exception as e:
                    logger.error("Autoconfirm warning send failed: %s", e)
                return
            ac["answered"] = True
            try:
                send_keys("1")
                logger.info("Autoconfirm [%s] [%d/%d]: sent '1' for '%s'",
                            tmux_session, ac["count"], AUTOCONFIRM_LIMIT,
                            AUTOCONFIRM_RE.search(content).group())
            except Exception as e:
                logger.error("Autoconfirm send failed: %s", e)
    else:
        # Prompt gone — reset so we can answer next occurrence
        ac["answered"] = False


async def monitor_tmux(app: Application):
    """Poll tmux pane; send changes to Telegram after debounce."""
    global authorized_chat_id

    last_stable = capture_pane() or ""
    last_seen = last_stable
    pending_base: str | None = None  # content before current burst of changes
    stable_ticks = 0
    MAX_PENDING_TICKS = 15  # force-send after this many ticks even if still changing
    IDLE_TIMEOUT = 30  # seconds of no change before sending a screen snapshot
    last_activity = time.monotonic()
    idle_sent = False  # whether we already sent the idle snapshot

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
                    last_activity = time.monotonic()
                    idle_sent = False
                    # autoconfirm check after stabilization
                    await _check_autoconfirm(app, current)
            elif not idle_sent and time.monotonic() - last_activity >= IDLE_TIMEOUT:
                # No changes for IDLE_TIMEOUT — send screen snapshot
                lines = clean_text(current).strip().splitlines()[-10:]
                screen = "\n".join(lines)
                if screen:
                    _reset_last_msg()
                    await _send_diff(app, screen)
                idle_sent = True
        else:
            # content changed
            idle_sent = False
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
                    last_activity = time.monotonic()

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
                _save_state()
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
            _save_state()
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
    print(f"  session : {tmux_session}")
    print(f"  poll    : {POLL_INTERVAL}s")

    global authorized_chat_id
    authorized_chat_id = _load_chat_id()
    _load_state()
    if authorized_chat_id:
        print(f"  chat ID : {authorized_chat_id} (restored)")
    else:
        print(f"  Send /start to your bot in Telegram to connect.")
    if _last_msg_id:
        print(f"  last msg: {_last_msg_id} (restored)")

    app = Application.builder().token(token).post_init(post_init).post_shutdown(post_shutdown).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("screen", cmd_screen))
    app.add_handler(CommandHandler(["c", "enter", "tab", "esc", "up", "down"], cmd_special))
    app.add_handler(CommandHandler(["y", "n"], cmd_yn))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("autoconfirm", cmd_autoconfirm))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("ls", cmd_list_short))
    app.add_handler(CallbackQueryHandler(cb_session_nav, pattern=r"^(ses|attach):"))
    app.add_handler(CallbackQueryHandler(cb_scroll, pattern=r"^scroll:"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
