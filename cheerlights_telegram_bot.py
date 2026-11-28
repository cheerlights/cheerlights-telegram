#!/usr/bin/env python

#################################################################################

# CheerLights Telegram Bot
# Developed by: Jeff Lehman, N8ACL
# https://github.com/cheerlights/cheerlights-telegram
#
# Current Version: 3.0
#
# Changes in 3.0 (rewrite of 2.0):
#   - Config is validated at startup (src/settings.py); secrets can come from environment variables
#   - Database is only used when logging_enabled is true; blocking work runs in worker threads
#   - Webhook/ThingSpeak calls have a timeout, failures are reported to the user and a failed send
#     doesn't start the rate-limit window; ThingSpeak is called over HTTPS
#   - Rate limiter is atomic and keyed by Telegram user ID; log rows now carry the user ID

#############################
# Import Libraries
import asyncio
import json
import logging
import sys
import threading
import time

import requests
import sqlalchemy
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

# Our own modules (src/ sits next to this script, which Python puts on sys.path)
from src import db_conn as dbc
from src import db_functions as dbf
from src import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs every request URL at INFO, and Telegram's URLs contain the bot token
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("cheerlights_telegram_bot")

#############################
# Load and validate config (see src/settings.py; secrets may come from environment variables)

try:
    config = settings.load_config()
    settings.validate(config)
except settings.ConfigError as e:
    sys.exit(f"Invalid configuration:{e}")
except (OSError, ValueError) as e:
    sys.exit(f"Could not read the configuration file: {e}")

#############################
# set database connection (only needed when logging is enabled)

db_engine = None
cheerlights_log = None

if config['logging_enabled']:
    try:
        db_engine = dbc.db_connection(config)
        metadata = sqlalchemy.MetaData()
        metadata.reflect(bind=db_engine)
        cheerlights_log = metadata.tables['cheerlights_logs']
    except Exception as e:
        # Logging is required, so refuse to start rather than silently lose audit rows
        logger.error("Database Connection could not be established: %s", e)
        sys.exit("logging_enabled is true but the database is unavailable. Exiting.")

    logger.info("Database Connection established")
else:
    logger.info("logging_enabled is false, not connecting to a database.")

#############################
# Define Constants and State

CHEERLIGHTS_API_URL = 'https://api.thingspeak.com/channels/1417/field/1/last.json'   # field1 = color name
HTTP_TIMEOUT = 10  # seconds, for ThingSpeak and webhook calls
BUTTONS_PER_ROW = 3

COLOR_PICK = {
    "red" : "#FF0000",
    "green" : "#008000",
    "blue" : "#0000FF",
    "cyan" :"#00FFFF",
    "white" : "#FFFFFF",
    "oldlace" : "#FDF5E6",
    "purple" : "#800080",
    "magenta" : "#FF00FF",
    "yellow" : "#FFFF00",
    "orange" : "#FFA500",
    "pink" : "#FFC0CB"
}

# user_id -> time.time() of their last send. Shared between worker threads, so use the lock.
rate_limiter: dict[str, float] = {}
rate_limiter_lock = threading.Lock()

#############################
# Define Functions

def user_info(user) -> tuple[str, str]:
    """Return (display name with underscores instead of spaces, user id as a string) for a Telegram user."""

    full_name = f"{user.first_name or ''} {user.last_name or ''}".strip().replace(' ', '_') or "Anonymous"
    return full_name, str(user.id)

def use_api() -> str:
    """Pull the latest color name from the CheerLights API."""

    r = requests.get(CHEERLIGHTS_API_URL, timeout=HTTP_TIMEOUT)
    r.raise_for_status()
    return r.json()['field1']

def send_to_webhook(color: str, username: str) -> bool:
    """Post a color to the CheerLights webhook. Returns True on success, False on any failure."""

    cl_msg = {'source': 'telegram', 'colours': [color], 'username': username}

    try:
        response = requests.post(
            config['cl_wh'], data=json.dumps(cl_msg),
            headers={'Content-Type': 'application/json'},
            auth=(config['wh_user'], config['wh_password']),
            timeout=HTTP_TIMEOUT
        )
        response.raise_for_status()
        return True
    except requests.RequestException as e:
        logger.warning("Webhook request failed: %s", e)
        return False

def log_event(log_message: str, full_name: str, user_id: str, color: str) -> None:
    """Insert an audit row into cheerlights_logs. Does nothing if logging is disabled or there is no DB."""

    if not config['logging_enabled'] or cheerlights_log is None:
        return

    sql = cheerlights_log.insert()
    values_list = [{
        'application': 'telegram',
        'username': full_name,
        'userid': user_id,
        'message': log_message,
        'color': color}]

    try:
        dbf.insert_sql(db_engine, sql, values_list)
    except Exception as e:
        # A logging failure must not break the user's command
        logger.error("Failed to write log row: %s", e)

def reserve_send_slot(user_id: str) -> bool:
    """Atomically claim this user's send slot. Returns False if they are still rate limited.

    set_color runs in worker threads, so check-and-claim happens under a lock:
    two quick taps from one user can't both pass. Entries older than the wait
    time are dropped first, so rate_limiter only holds users who are waiting.
    """

    now = time.time()
    wait = config['msg_wait_time']

    with rate_limiter_lock:
        for uid in [uid for uid, sent_at in rate_limiter.items() if now - sent_at >= wait]:
            del rate_limiter[uid]

        if user_id in rate_limiter:
            return False

        rate_limiter[user_id] = now
        return True

def release_send_slot(user_id: str) -> None:
    """Give the slot back (used when the color could not be sent, so a retry isn't penalized)."""

    with rate_limiter_lock:
        rate_limiter.pop(user_id, None)

def set_color(color: str, full_name: str, user_id: str) -> str:
    """Send a color to CheerLights on behalf of a user. Returns the message to show them."""

    if not reserve_send_slot(user_id):
        return (f"Slow down there sport! You are trying to send colors way too fast. "
                f"Please wait {config['msg_wait_time']} seconds before trying again.")

    if not send_to_webhook(color, full_name):
        # A failed send must not start the rate-limit window
        release_send_slot(user_id)
        log_event(f"Command: Set Color to {color} | webhook failed", full_name, user_id, color)
        return "Sorry, the color could not be sent to CheerLights right now. Please try again in a moment."

    log_event(f"Command: Set Color to {color}", full_name, user_id, color)
    return f"Setting CheerLights to color: {color}"

def get_color(full_name: str, user_id: str) -> str:
    """Look up the current CheerLights color name. Returns the message to show the user."""

    try:
        current_color = use_api()
    except (requests.RequestException, KeyError, ValueError, TypeError) as e:
        logger.warning("Get Color failed: %s", e)
        return "Sorry, the current color could not be retrieved right now. Please try again in a moment."

    log_event("Command: Get Current Color", full_name, user_id, current_color)
    return f"The current CheerLights color is: {current_color}"

def color_keyboard() -> InlineKeyboardMarkup:
    """Palette built from COLOR_PICK, so buttons and valid colors can't drift apart."""

    buttons = [InlineKeyboardButton(color.capitalize(), callback_data=color) for color in COLOR_PICK]
    rows = [buttons[i:i + BUTTONS_PER_ROW] for i in range(0, len(buttons), BUTTONS_PER_ROW)]
    return InlineKeyboardMarkup(rows)

################################
### Define bot

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/start and /cheerlights: show the main menu."""

    keyboard = [
        [InlineKeyboardButton("Get Current Color", callback_data='get_color')],
        [InlineKeyboardButton("Set Color", callback_data='set_color')]
    ]
    await update.message.reply_text("Welcome to the CheerLights Bot! Choose an option:",
                                    reply_markup=InlineKeyboardMarkup(keyboard))

async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Serve every button: get_color, set_color, or a color name."""

    query = update.callback_query
    await query.answer()  # Acknowledge the callback query

    full_name, user_id = user_info(query.from_user)

    if query.data == 'get_color':
        # blocking HTTP/DB work runs in a worker thread, off the event loop
        message = await asyncio.to_thread(get_color, full_name, user_id)
        await query.edit_message_text(message)
    elif query.data == 'set_color':
        await query.edit_message_text("Choose a color to set:", reply_markup=color_keyboard())
    elif query.data in COLOR_PICK:
        message = await asyncio.to_thread(set_color, query.data, full_name, user_id)
        await query.edit_message_text(message)

def main() -> None:
    """Create the application and start polling."""

    application = Application.builder().token(config['telegram']['token']).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("cheerlights", start))
    application.add_handler(CallbackQueryHandler(handle_callback_query))

    logger.info("Bot Running...")
    application.run_polling()

#############################
# Main Program

if __name__ == "__main__":
    main()
