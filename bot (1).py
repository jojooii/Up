"""
Daily Anchor Bot - v3.

New in this version:
  - Tap-able menu (/menu) plus native Telegram command menu
  - X self-report tracking (/xlog), with weekly targets and nudges
  - Content ideas backlog (/ideas)
  - Weekly per-track targets (/tracks target)
  - AI feedback on demand (/feedback) and baked into the weekly recap,
    powered by the Anthropic API (set ANTHROPIC_API_KEY)

Anyone who messages /start gets their own independent setup.

Default flow per user (all configurable via /settings):
  08:00  morning ping     - shows what was planned for today, asks for more
  14:00  midday nudge     - tracks with nothing logged + X log reminder
  20:30  evening check-in - Done/Missed buttons on today's pending items
  21:00  night-before ping - plan tomorrow
  Sun 20:00  weekly recap + AI feedback (if ANTHROPIC_API_KEY is set)

Commands: see /help
"""
import logging
import os
import re
from datetime import time as dtime
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, BotCommand
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import db

try:
    from anthropic import AsyncAnthropic
except ImportError:
    AsyncAnthropic = None

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
TRACK_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,20}$")

AI_MODEL = "claude-sonnet-4-6"


def _anthropic_client():
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key or AsyncAnthropic is None:
        return None
    return AsyncAnthropic(api_key=key)


def parse_hhmm(s: str):
    m = TIME_RE.match(s.strip())
    if not m:
        return None
    return dtime(hour=int(m.group(1)), minute=int(m.group(2)))


def build_track_pattern(tracks):
    if not tracks:
        return None
    escaped = sorted((re.escape(t) for t in tracks), key=len, reverse=True)
    return re.compile(
        r"^\s*(" + "|".join(escaped) + r")\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE
    )


# ---------------- scheduling ----------------

def schedule_all_for_user(application: Application, chat_id: int):
    user = db.get_user(chat_id)
    if not user:
        return
    try:
        tz = ZoneInfo(user["timezone"])
    except Exception:
        tz = ZoneInfo(db.DEFAULT_TZ)

    jq = application.job_queue

    def resched(name, func, time_str, days=None):
        for j in jq.get_jobs_by_name(name):
            j.schedule_removal()
        t = parse_hhmm(time_str)
        if t is None:
            return
        kwargs = {"name": name, "data": chat_id}
        if days is not None:
            kwargs["days"] = days
        jq.run_daily(func, dtime(hour=t.hour, minute=t.minute, tzinfo=tz), **kwargs)

    resched(f"morning_{chat_id}", job_morning, user["morning_time"])
    resched(f"midday_{chat_id}", job_midday_nudge, user["midday_time"])
    resched(f"checkin_{chat_id}", job_checkin, user["checkin_time"])
    resched(f"night_{chat_id}", job_night, user["night_time"])
    resched(f"recap_{chat_id}", job_recap, user["recap_time"], days=(6,))  # Sunday


# ---------------- text builders (shared by commands + menu callbacks) ----------------

def build_status_text(chat_id: int) -> str:
    today = db.local_today(chat_id)
    items = db.get_items_for_day(chat_id, today)
    if not items:
        body = "Nothing logged yet today."
    else:
        marks = {"pending": "⏳", "done": "✅", "missed": "❌"}
        body = "\n".join(f"{marks[it['status']]} [{it['track']}] {it['text']}" for it in items)

    tracks = db.get_tracks(chat_id)
    streaks = "\n".join(f"{t}: {db.current_streak(chat_id, t)} day streak" for t in tracks)

    x_today = db.get_x_stats_for_day(chat_id, today)
    x_line = f"X today: {x_today['posts']} posts, {x_today['replies']} replies"

    return f"Today:\n{body}\n\n{x_line}\n\nStreaks:\n{streaks}"


def build_tracks_text(chat_id: int) -> str:
    tracks = db.get_tracks(chat_id)
    lines = []
    for t in tracks:
        target = db.get_track_target(chat_id, t)
        target_str = f" (target: {target}/week)" if target else ""
        lines.append(f"{t}{target_str}")
    return "Your tracks:\n" + "\n".join(lines)


def build_settings_text(chat_id: int) -> str:
    user = db.get_user(chat_id)
    return (
        "Your settings:\n"
        f"Timezone: {user['timezone']}\n"
        f"Morning: {user['morning_time']}\n"
        f"Midday nudge: {user['midday_time']}\n"
        f"Check-in: {user['checkin_time']}\n"
        f"Plan-tomorrow: {user['night_time']}\n"
        f"Weekly recap: Sunday {user['recap_time']}\n"
        f"X weekly targets: {user['x_posts_target']} posts, {user['x_replies_target']} replies"
    )


def build_ideas_text(chat_id: int) -> str:
    ideas = db.get_ideas(chat_id, "open")
    if not ideas:
        return "Your content ideas backlog is empty. Add one with /ideas add <text>"
    lines = [f"#{r['id']} - {r['text']}" for r in ideas]
    return "Content ideas on your radar:\n" + "\n".join(lines)


# ---------------- AI feedback ----------------

async def generate_ai_feedback(chat_id: int) -> str:
    client = _anthropic_client()
    if client is None:
        return (
            "AI feedback isn't set up yet — add ANTHROPIC_API_KEY in Railway's "
            "Variables tab to enable this."
        )

    content_items = db.get_recent_content_items(chat_id, 7)
    learning_items = db.get_recent_learning_items(chat_id, 7)
    ideas = db.get_ideas(chat_id, "open")
    x_weekly = db.get_x_stats_weekly(chat_id)
    x_breakdown = db.get_x_log_daily_breakdown(chat_id, 7)
    user = db.get_user(chat_id)

    content_summary = "\n".join(
        f"- ({it['status']}) {it['text']}" for it in content_items
    ) or "(none logged this week)"
    learning_summary = "\n".join(
        f"- ({it['status']}) {it['text']}" for it in learning_items
    ) or "(none logged this week)"
    ideas_summary = "\n".join(f"- {r['text']}" for r in ideas) or "(backlog empty)"
    x_daily = "\n".join(f"- {d['day']}: {d['posts']} posts, {d['replies']} replies" for d in x_breakdown) or "(no X activity logged)"

    prompt = (
        "You're a concise personal productivity coach. Based on this person's week, "
        "give short, practical feedback in 4 parts, each 1-3 sentences max:\n"
        "1) Content consistency - are they posting regularly, any gaps?\n"
        "2) General best-practice suggestions for posting cadence/timing/engagement "
        "(general knowledge only - you don't have their actual engagement metrics, say so briefly if relevant)\n"
        "3) One concrete suggestion pulling from their open content ideas backlog\n"
        "4) One learning suggestion based on what they've been studying\n\n"
        f"Content items logged this week:\n{content_summary}\n\n"
        f"Learning items logged this week:\n{learning_summary}\n\n"
        f"Open content ideas backlog:\n{ideas_summary}\n\n"
        f"X activity this week (self-reported): {x_weekly['posts']} posts, {x_weekly['replies']} replies total\n"
        f"Daily breakdown:\n{x_daily}\n"
        f"Their weekly X targets: {user['x_posts_target']} posts, {user['x_replies_target']} replies\n\n"
        "Keep the whole reply under 180 words. Be direct and specific, not generic."
    )

    try:
        resp = await client.messages.create(
            model=AI_MODEL,
            max_tokens=500,
            messages=[{"role": "user", "content": prompt}],
        )
        return resp.content[0].text
    except Exception as e:
        logger.exception("AI feedback call failed")
        return f"Couldn't get AI feedback right now ({type(e).__name__}). Try /feedback again later."


# ---------------- commands ----------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    is_new = not db.user_exists(chat_id)
    db.register_user(chat_id)
    schedule_all_for_user(context.application, chat_id)

    if is_new:
        tracks = ", ".join(db.get_tracks(chat_id))
        await update.message.reply_text(
            "You're set up.\n\n"
            f"Default tracks: {tracks}\n"
            "Default times (Africa/Lagos): morning 08:00, midday nudge 14:00, "
            "check-in 20:30, plan-tomorrow 21:00, weekly recap Sunday 20:00.\n\n"
            "Tap /menu anytime for a button-based overview, or use commands directly - "
            "/help lists everything."
        )
    else:
        await update.message.reply_text(
            "Already set up - your schedule's been re-synced. /menu for an overview."
        )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Log anytime:\nTask: ...\nContent: ...\nLearning: ...\n\n"
        "/menu - tap-able overview\n"
        "/add <track> <text> - manual log\n"
        "/status - today's items + streaks\n"
        "/xlog <posts> <replies> - log today's X activity (adds to existing count)\n"
        "/ideas - list your content ideas backlog\n"
        "/ideas add <text> - add an idea\n"
        "/ideas use <id> - mark an idea used\n"
        "/ideas remove <id> - delete an idea\n"
        "/tracks - list tracks\n"
        "/tracks add|remove|rename <name> [<new>]\n"
        "/tracks target <name> <n> - set a weekly target for a track\n"
        "/settings - show your times + timezone + X targets\n"
        "/settings morning|midday|checkin|night HH:MM\n"
        "/settings timezone <IANA tz>\n"
        "/settings target posts|replies <n> - weekly X targets\n"
        "/feedback - on-demand AI feedback on your content/learning week\n"
        "/start - register or re-sync your schedule"
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not db.user_exists(chat_id):
        await update.message.reply_text("Run /start first.")
        return
    await update.message.reply_text(build_status_text(chat_id))


async def menu_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not db.user_exists(chat_id):
        await update.message.reply_text("Run /start first.")
        return
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Status", callback_data="menu:status"),
         InlineKeyboardButton("🗂 Tracks", callback_data="menu:tracks")],
        [InlineKeyboardButton("💡 Ideas", callback_data="menu:ideas"),
         InlineKeyboardButton("⚙️ Settings", callback_data="menu:settings")],
        [InlineKeyboardButton("🧠 AI Feedback", callback_data="menu:feedback")],
    ])
    await update.message.reply_text("What do you want to check?", reply_markup=keyboard)


async def tracks_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not db.user_exists(chat_id):
        await update.message.reply_text("Run /start first.")
        return

    args = context.args
    if not args or args[0].lower() == "list":
        await update.message.reply_text(build_tracks_text(chat_id))
        return

    sub = args[0].lower()

    if sub == "add":
        if len(args) < 2:
            await update.message.reply_text("Usage: /tracks add <name>")
            return
        name = args[1]
        if not TRACK_NAME_RE.match(name):
            await update.message.reply_text("Track names: letters, numbers, underscore only, no spaces.")
            return
        ok = db.add_track(chat_id, name)
        await update.message.reply_text(f"Added '{name}'." if ok else f"'{name}' already exists.")

    elif sub == "remove":
        if len(args) < 2:
            await update.message.reply_text("Usage: /tracks remove <name>")
            return
        name = args[1]
        ok = db.remove_track(chat_id, name)
        await update.message.reply_text(f"Removed '{name}'." if ok else f"No track called '{name}'.")

    elif sub == "rename":
        if len(args) < 3:
            await update.message.reply_text("Usage: /tracks rename <old> <new>")
            return
        old, new = args[1], args[2]
        if not TRACK_NAME_RE.match(new):
            await update.message.reply_text("New name: letters, numbers, underscore only, no spaces.")
            return
        ok = db.rename_track(chat_id, old, new)
        await update.message.reply_text(
            f"Renamed '{old}' to '{new}'." if ok else f"Couldn't rename — check '{old}' exists and '{new}' isn't taken."
        )

    elif sub == "target":
        if len(args) < 3 or not args[2].isdigit():
            await update.message.reply_text("Usage: /tracks target <name> <number per week>")
            return
        name, n = args[1], int(args[2])
        ok = db.set_track_target(chat_id, name, n)
        await update.message.reply_text(
            f"'{name}' target set to {n}/week." if ok else f"No track called '{name}'."
        )
    else:
        await update.message.reply_text("Usage: /tracks [list|add|remove|rename|target] ...")


async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not db.user_exists(chat_id):
        await update.message.reply_text("Run /start first.")
        return

    args = context.args
    if not args:
        await update.message.reply_text(build_settings_text(chat_id))
        return

    field = args[0].lower()

    if field == "timezone":
        if len(args) < 2:
            await update.message.reply_text("Usage: /settings timezone <IANA tz>  e.g. Africa/Lagos")
            return
        tz_name = args[1]
        try:
            ZoneInfo(tz_name)
        except Exception:
            await update.message.reply_text(f"'{tz_name}' isn't a valid IANA timezone name.")
            return
        db.set_user_field(chat_id, "timezone", tz_name)
        schedule_all_for_user(context.application, chat_id)
        await update.message.reply_text(f"Timezone set to {tz_name}.")
        return

    if field == "target":
        if len(args) < 3 or args[1].lower() not in ("posts", "replies") or not args[2].isdigit():
            await update.message.reply_text("Usage: /settings target posts|replies <number per week>")
            return
        metric, n = args[1].lower(), int(args[2])
        db.set_user_field(chat_id, f"x_{metric}_target", n)
        await update.message.reply_text(f"Weekly X {metric} target set to {n}.")
        return

    field_map = {
        "morning": "morning_time",
        "midday": "midday_time",
        "checkin": "checkin_time",
        "night": "night_time",
    }
    if field not in field_map:
        await update.message.reply_text(
            "Usage: /settings morning|midday|checkin|night HH:MM, "
            "/settings timezone <tz>, or /settings target posts|replies <n>"
        )
        return

    if len(args) < 2 or parse_hhmm(args[1]) is None:
        await update.message.reply_text("Give a time like 08:00 (24h format).")
        return

    db.set_user_field(chat_id, field_map[field], args[1])
    schedule_all_for_user(context.application, chat_id)
    await update.message.reply_text(f"{field.capitalize()} time set to {args[1]}.")


async def add_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not db.user_exists(chat_id):
        await update.message.reply_text("Run /start first.")
        return

    args = context.args
    if len(args) < 2:
        await update.message.reply_text("Usage: /add <track> <text>")
        return

    track_in, text = args[0], " ".join(args[1:])
    matched = db.find_track_case_insensitive(chat_id, track_in)
    if not matched:
        tracks = ", ".join(db.get_tracks(chat_id))
        await update.message.reply_text(f"No track called '{track_in}'. Your tracks: {tracks}")
        return

    day = db.target_day(chat_id)
    db.add_item(chat_id, matched, text, day)
    when = "tomorrow" if day == db.local_tomorrow(chat_id) else "today"
    await update.message.reply_text(f"Logged for {when}: [{matched}] {text}")


async def xlog_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not db.user_exists(chat_id):
        await update.message.reply_text("Run /start first.")
        return

    args = context.args
    if len(args) < 2 or not args[0].isdigit() or not args[1].isdigit():
        await update.message.reply_text("Usage: /xlog <posts> <replies>  e.g. /xlog 2 5")
        return

    posts, replies = int(args[0]), int(args[1])
    today = db.local_today(chat_id)
    db.log_x_stats(chat_id, today, posts, replies)
    totals = db.get_x_stats_for_day(chat_id, today)
    user = db.get_user(chat_id)
    weekly = db.get_x_stats_weekly(chat_id)

    msg = f"Logged. Today: {totals['posts']} posts, {totals['replies']} replies."
    if user["x_posts_target"] or user["x_replies_target"]:
        msg += (
            f"\nThis week: {weekly['posts']}/{user['x_posts_target']} posts, "
            f"{weekly['replies']}/{user['x_replies_target']} replies."
        )
    await update.message.reply_text(msg)


async def ideas_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not db.user_exists(chat_id):
        await update.message.reply_text("Run /start first.")
        return

    args = context.args
    if not args or args[0].lower() == "list":
        await update.message.reply_text(build_ideas_text(chat_id))
        return

    sub = args[0].lower()

    if sub == "add":
        if len(args) < 2:
            await update.message.reply_text("Usage: /ideas add <text>")
            return
        text = " ".join(args[1:])
        idea_id = db.add_idea(chat_id, text)
        await update.message.reply_text(f"Added idea #{idea_id}: {text}")

    elif sub == "use":
        if len(args) < 2 or not args[1].isdigit():
            await update.message.reply_text("Usage: /ideas use <id>")
            return
        idea = db.get_idea(int(args[1]))
        if not idea or idea["chat_id"] != chat_id:
            await update.message.reply_text("No idea with that id.")
            return
        db.mark_idea_used(idea["id"])
        await update.message.reply_text(f"Marked #{idea['id']} as used: {idea['text']}")

    elif sub == "remove":
        if len(args) < 2 or not args[1].isdigit():
            await update.message.reply_text("Usage: /ideas remove <id>")
            return
        idea = db.get_idea(int(args[1]))
        if not idea or idea["chat_id"] != chat_id:
            await update.message.reply_text("No idea with that id.")
            return
        db.remove_idea(idea["id"])
        await update.message.reply_text(f"Removed #{idea['id']}.")
    else:
        await update.message.reply_text("Usage: /ideas [list|add|use|remove] ...")


async def feedback_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not db.user_exists(chat_id):
        await update.message.reply_text("Run /start first.")
        return
    await update.message.reply_text("Pulling your week together...")
    text = await generate_ai_feedback(chat_id)
    await update.message.reply_text(text)


# ---------------- free-text logging ----------------

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if not db.user_exists(chat_id):
        await update.message.reply_text("Send /start first to get set up.")
        return

    tracks = db.get_tracks(chat_id)
    pattern = build_track_pattern(tracks)
    text = update.message.text or ""
    matches = pattern.findall(text) if pattern else []

    if not matches:
        track_list = ", ".join(tracks) if tracks else "(no tracks set up yet)"
        await update.message.reply_text(
            f"Didn't catch a track. Your tracks: {track_list}\nFormat: TrackName: your item"
        )
        return

    day = db.target_day(chat_id)
    when = "tomorrow" if day == db.local_tomorrow(chat_id) else "today"

    added = []
    for label, item_text in matches:
        canonical = db.find_track_case_insensitive(chat_id, label) or label
        db.add_item(chat_id, canonical, item_text, day)
        added.append(f"[{canonical}] {item_text.strip()}")

    await update.message.reply_text(f"Logged for {when}:\n" + "\n".join(added))


# ---------------- callbacks (check-in buttons + menu) ----------------

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    chat_id = update.effective_chat.id

    if data.startswith("menu:"):
        section = data.split(":", 1)[1]
        if section == "status":
            text = build_status_text(chat_id)
        elif section == "tracks":
            text = build_tracks_text(chat_id)
        elif section == "ideas":
            text = build_ideas_text(chat_id)
        elif section == "settings":
            text = build_settings_text(chat_id)
        elif section == "feedback":
            await query.answer("Generating...")
            text = await generate_ai_feedback(chat_id)
        else:
            text = "Unknown menu option."
        await query.answer()
        await context.bot.send_message(chat_id=chat_id, text=text)
        return

    # Otherwise: check-in button ("done:<id>" / "miss:<id>")
    action, item_id_str = data.split(":")
    item_id = int(item_id_str)
    item = db.get_item(item_id)

    if item is None or item["chat_id"] != chat_id:
        await query.answer("Not found.")
        return

    new_status = "done" if action == "done" else "missed"
    db.update_item_status(item_id, new_status)

    mark = "✅" if new_status == "done" else "❌"
    await query.edit_message_text(f"{mark} [{item['track']}] {item['text']}")
    await query.answer()


# ---------------- scheduled jobs (per-user via job.data = chat_id) ----------------

async def job_morning(context: ContextTypes.DEFAULT_TYPE):
    chat_id = context.job.data
    if not db.get_user(chat_id):
        return
    db.set_planning_mode(chat_id, "today")
    today = db.local_today(chat_id)
    items = db.get_items_for_day(chat_id, today)

    if items:
        lines = "\n".join(f"[{it['track']}] {it['text']}" for it in items)
        text = f"Morning. Last night you planned:\n{lines}\n\nAnything to add?"
    else:
        tracks = db.get_tracks(chat_id)
        text = "Morning. What are your things today?\n\n" + "\n".join(f"{t}: ..." for t in tracks)

    await context.bot.send_message(chat_id=chat_id, text=text)


async def job_midday_nudge(context: ContextTypes.DEFAULT_TYPE):
    chat_id = context.job.data
    if not db.get_user(chat_id):
        return
    today = db.local_today(chat_id)
    touched = db.tracks_touched_on(chat_id, today)
    tracks = db.get_tracks(chat_id)
    missing = [t for t in tracks if t not in touched]

    parts = []
    if missing:
        parts.append(f"Nothing logged yet for: {', '.join(missing)}. Quick one-liner for any of them?")

    user = db.get_user(chat_id)
    if (user["x_posts_target"] or user["x_replies_target"]) and not db.x_logged_today(chat_id, today):
        parts.append("Haven't logged any X activity today yet. /xlog <posts> <replies> when you have a sec.")

    if parts:
        await context.bot.send_message(chat_id=chat_id, text="\n\n".join(parts))


async def job_checkin(context: ContextTypes.DEFAULT_TYPE):
    chat_id = context.job.data
    if not db.get_user(chat_id):
        return
    today = db.local_today(chat_id)
    pending = db.get_pending_items_for_day(chat_id, today)

    if not pending:
        await context.bot.send_message(chat_id=chat_id, text="Nothing pending tonight. Clean slate.")
    else:
        await context.bot.send_message(chat_id=chat_id, text="Evening check-in:")
        for it in pending:
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ Done", callback_data=f"done:{it['id']}"),
                InlineKeyboardButton("❌ Missed", callback_data=f"miss:{it['id']}"),
            ]])
            await context.bot.send_message(
                chat_id=chat_id, text=f"[{it['track']}] {it['text']}", reply_markup=keyboard
            )

    user = db.get_user(chat_id)
    if (user["x_posts_target"] or user["x_replies_target"]) and not db.x_logged_today(chat_id, today):
        await context.bot.send_message(
            chat_id=chat_id, text="Also — haven't seen an X log today. /xlog <posts> <replies>?"
        )


async def job_night(context: ContextTypes.DEFAULT_TYPE):
    chat_id = context.job.data
    if not db.get_user(chat_id):
        return
    db.set_planning_mode(chat_id, "tomorrow")
    tracks = db.get_tracks(chat_id)
    text = "What are you planning for tomorrow?\n\n" + "\n".join(f"{t}: ..." for t in tracks)
    await context.bot.send_message(chat_id=chat_id, text=text)


async def job_recap(context: ContextTypes.DEFAULT_TYPE):
    chat_id = context.job.data
    if not db.get_user(chat_id):
        return
    summary = db.weekly_summary(chat_id)
    user = db.get_user(chat_id)
    x_weekly = db.get_x_stats_weekly(chat_id)

    lines = []
    for track, info in summary.items():
        target_str = f"/{info['target']}" if info["target"] else ""
        lines.append(f"{track}: {info['done']}{target_str} this week")
    streak_lines = [f"{t}: {db.current_streak(chat_id, t)} day streak" for t in db.get_tracks(chat_id)]

    x_line = f"X: {x_weekly['posts']} posts"
    if user["x_posts_target"]:
        x_line += f"/{user['x_posts_target']}"
    x_line += f", {x_weekly['replies']} replies"
    if user["x_replies_target"]:
        x_line += f"/{user['x_replies_target']}"

    text = (
        "Weekly recap:\n" + "\n".join(lines) + f"\n{x_line}\n\n"
        "Current streaks:\n" + "\n".join(streak_lines)
    )
    await context.bot.send_message(chat_id=chat_id, text=text)

    if _anthropic_client() is not None:
        ai_text = await generate_ai_feedback(chat_id)
        await context.bot.send_message(chat_id=chat_id, text="AI feedback:\n" + ai_text)


# ---------------- main ----------------

async def post_init(application: Application):
    await application.bot.set_my_commands([
        BotCommand("menu", "Tap-able overview"),
        BotCommand("status", "Today's items + streaks"),
        BotCommand("add", "Manually log an item"),
        BotCommand("xlog", "Log today's X posts/replies"),
        BotCommand("ideas", "Content ideas backlog"),
        BotCommand("tracks", "Manage your tracks"),
        BotCommand("settings", "Times, timezone, targets"),
        BotCommand("feedback", "AI feedback on your week"),
        BotCommand("help", "Full command list"),
    ])


def main():
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    db.init_db()

    app = Application.builder().token(token).post_init(post_init).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("menu", menu_cmd))
    app.add_handler(CommandHandler("tracks", tracks_cmd))
    app.add_handler(CommandHandler("settings", settings_cmd))
    app.add_handler(CommandHandler("add", add_cmd))
    app.add_handler(CommandHandler("xlog", xlog_cmd))
    app.add_handler(CommandHandler("ideas", ideas_cmd))
    app.add_handler(CommandHandler("feedback", feedback_cmd))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    for user in db.get_all_users():
        schedule_all_for_user(app, user["chat_id"])

    logger.info("Daily Anchor Bot v3 starting...")
    app.run_polling()


if __name__ == "__main__":
    main()
