import os
import asyncio
import sqlite3
import shutil
import logging
import secrets
import json
import re
import urllib.request
import urllib.parse
from datetime import datetime, date, timezone, timedelta
from decimal import Decimal, InvalidOperation

from dotenv import load_dotenv
from telegram import (
    Update,
    InlineKeyboardButton,
    CopyTextButton,
    InlineKeyboardMarkup,
    LabeledPrice
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    PreCheckoutQueryHandler,
    ContextTypes,
    ChatMemberHandler,
    ChatJoinRequestHandler,
    filters
)

def grid_keyboard(rows, columns=2):
    """Render every inline keyboard in a consistent two-column grid."""
    buttons = []
    for row in rows or []:
        if isinstance(row, (list, tuple)):
            buttons.extend(row)
        else:
            buttons.append(row)
    grid = [buttons[index:index + columns] for index in range(0, len(buttons), columns)]
    return InlineKeyboardMarkup(grid)


load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
ADMIN_IDS = {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip().isdigit()
}
if ADMIN_ID:
    ADMIN_IDS.add(ADMIN_ID)
ADMIN_ID2 = int(os.getenv("ADMIN_ID2", "6450724266"))
if ADMIN_ID2:
    ADMIN_IDS.add(ADMIN_ID2)

# Apply the same join/welcome handling to all three configured Telegram chats.
ALL_TON_GRAM_CHAT_IDS = {-1003805174638, -1003205804449, -1004386241997}

JOIN_WELCOME_CHAT_IDS = {
    int(value.strip())
    for value in os.getenv(
        "JOIN_WELCOME_CHAT_IDS",
        "-1003805174638,-1003205804449,-1004386241997"
    ).split(",")
    if value.strip().lstrip("-").isdigit()
} | ALL_TON_GRAM_CHAT_IDS

DEFAULT_JOIN_WELCOME = (
    "🎉 Welcome to TON/GRAM Exchange!\n\n"
    "We're glad to have you with us. You can now explore our updates, "
    "community and available services."
)

JOIN_REQUEST_TARGET_CHAT_IDS = {
    int(value.strip())
    for value in os.getenv(
        "JOIN_REQUEST_TARGET_CHAT_IDS",
        "-1003805174638,-1003205804449,-1004386241997"
    ).split(",")
    if value.strip().lstrip("-").isdigit()
} | ALL_TON_GRAM_CHAT_IDS
VERIFICATION_CHANNELS = [
    (-1003805174638, "https://t.me/+Qt3rBcjY358zNzM0"),
]
DEFAULT_JOIN_VERIFICATION = (
    "🛡️ AUTOMATIC JOIN APPROVAL\n\n"
    "Welcome to TON/GRAM Exchange! 🎉\n\n"
    "Your join request is pending.\n\n"
    "🎧 Listen to music using the Spotify button below.\n\n"
    "📢 You can also join our TON/GRAM community using the Channel 2 button below.\n\n"
    "✅ Your join request will be approved automatically after Channel 1 membership is verified."
)

SUPPORT = os.getenv("SUPPORT_USERNAME", "@Cus_tomerservice")
VOUCH_CHANNEL = os.getenv("VOUCH_CHANNEL", "@TonGramVouches")

STARS_PER_USD = Decimal("55")

PAYMENT_INFO = os.getenv(
    "PAYMENT_INSTRUCTIONS",
    "Send the exact amount shown and submit your transaction reference."
)

TON_RECEIVING_WALLET = "UQCFfuCpfxLXPfGsUqsFtyA6y9jCm2y89b6T4E2o8EdiXgT5"

def fetch_ton_usd_price():
    """Fetch the current TON/USD price from CoinGecko's public API."""
    url = "https://api.coingecko.com/api/v3/simple/price?ids=the-open-network&vs_currencies=usd"
    request = urllib.request.Request(url, headers={"User-Agent": "TonGramExchangeBot/1.0"})
    with urllib.request.urlopen(request, timeout=12) as response:
        payload = json.loads(response.read().decode("utf-8"))
    price = Decimal(str(payload["the-open-network"]["usd"]))
    if price <= 0:
        raise ValueError("Invalid TON/USD price")
    return price

async def build_tonkeeper_payment(usd_amount, order_id):
    ton_usd = await asyncio.to_thread(fetch_ton_usd_price)
    ton_amount = Decimal(str(usd_amount)) / ton_usd
    nano_ton = int((ton_amount * Decimal("1000000000")).to_integral_value(rounding="ROUND_UP"))
    display_ton = Decimal(nano_ton) / Decimal("1000000000")
    memo = urllib.parse.quote("TON/GRAM Exchange order #" + str(order_id), safe="")
    link = (
        "https://app.tonkeeper.com/transfer/" + TON_RECEIVING_WALLET
        + "?amount=" + str(nano_ton) + "&text=" + memo
    )
    return ton_usd, display_ton, link

def usd_to_telegram_stars(usd):
    return int((Decimal(str(usd)) * STARS_PER_USD).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))

def payment_method_keyboard():
    return grid_keyboard([
        [InlineKeyboardButton("⭐ Pay with Telegram Stars", callback_data="paymethod:stars")],
        [InlineKeyboardButton("💎 Tonkeeper Wallet", callback_data="buy_ton_wallet")],
        [InlineKeyboardButton("🏦 Bank Transfer", callback_data="buy_bank_transfer")],
        [InlineKeyboardButton("❌ Cancel", callback_data="back")]
    ])

RATE = Decimal("0.0111")
BONUS = Decimal("0.03")
BONUS_MIN = 50

BUY_PACKAGES = {
    50: Decimal("0.86"),
    100: Decimal("1.73"),
    500: Decimal("8.64"),
    1000: Decimal("17.28"),
    2500: Decimal("43.20")
}

PREMIUM_PACKAGES = {
    "3 Months": Decimal("12.00"),
    "6 Months": Decimal("20.00"),
    "12 Months": Decimal("35.00")
}

# Store the database on Railway's persistent volume. The one-time migration
# copies the previous container-local database before the bot opens the new path.
DB_FILE = os.getenv("DB_PATH", "/data/exchange.sqlite3")
LEGACY_DB_FILE = os.getenv("LEGACY_DB_PATH", "exchange.sqlite3")


def prepare_database():
    os.makedirs(os.path.dirname(os.path.abspath(DB_FILE)), exist_ok=True)
    if not os.path.exists(DB_FILE) and os.path.isfile(LEGACY_DB_FILE):
        shutil.copy2(LEGACY_DB_FILE, DB_FILE)
        logging.info("Migrated existing SQLite database to persistent storage.")


logging.basicConfig(level=logging.INFO)

# Telegram Bot API URLs contain the bot token. Suppress HTTP request logs
# so tokens cannot be copied from Railway runtime logs.
logging.getLogger("httpx").setLevel(logging.WARNING)

# MGRAM sponsor-task integration. The API key is stored only in Railway variables.
MGRAM_API_KEY = os.getenv("MGRAM_API_KEY", "").strip()
MGRAM_API_BASE = "https://api.mgram.biz"


def _mgram_request(path, payload):
    """Synchronous HTTP worker; called through asyncio.to_thread."""
    if not MGRAM_API_KEY:
        logging.error("MGRAM request %s skipped: MGRAM_API_KEY is not configured", path)
        return {"skip": True, "_mgram_error": True}
    request = urllib.request.Request(
        MGRAM_API_BASE + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {MGRAM_API_KEY}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "TonGramExchangeBot/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            raw_body = response.read().decode("utf-8")
        body = json.loads(raw_body)
        if not isinstance(body, dict) or body.get("ok") is False:
            logging.warning("MGRAM request %s returned an unsuccessful or invalid response", path)
            return {"skip": True, "_mgram_error": True}
        data = body.get("data")
        if not isinstance(data, dict):
            logging.warning("MGRAM request %s response did not contain a data object", path)
            return {"skip": True, "_mgram_error": True}
        return data
    except Exception as exc:
        # Fail open: MGRAM outages must not make TON/GRAM Exchange unusable.
        status = getattr(exc, "code", None)
        error_body = ""
        try:
            error_body = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            pass
        logging.warning(
            "MGRAM request %s failed (HTTP %s): %s; response=%s",
            path, status or "unknown", str(exc)[:200], error_body
        )
        return {"skip": True, "_mgram_error": True}


async def mgram_api(path, payload):
    return await asyncio.to_thread(_mgram_request, path, payload)


def mgram_user_payload(user):
    return {
        "user_id": user.id,
        "language_code": user.language_code or "en",
        "first_name": user.first_name,
        "username": user.username,
        "is_premium": bool(getattr(user, "is_premium", False)),
    }


def mgram_task_keyboard(data):
    rows = []
    for task in data.get("tasks", []) or []:
        if task.get("status", "pending") != "pending":
            continue
        link = task.get("link")
        button_text = task.get("button_text") or "Open sponsor task"
        if isinstance(link, str) and link.startswith("https://"):
            rows.append([InlineKeyboardButton(button_text[:60], url=link)])
    rows.append([InlineKeyboardButton("✅ Check tasks", callback_data="mgram:check")])
    return grid_keyboard(rows)


def mgram_task_text(data):
    tasks = data.get("tasks", []) or []
    pending = sum(1 for task in tasks if task.get("status", "pending") == "pending")
    return (
        "📢 SPONSOR TASKS\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Please complete the sponsor task(s) below to continue using TON/GRAM Exchange.\n\n"
        f"Pending tasks: {pending}\n\n"
        "1. Open each task using its button.\n"
        "2. Complete the required action in Telegram.\n"
        "3. Return here and tap “Check tasks”."
    )


async def show_mgram_tasks(message, user, data=None, quiet_if_ready=False):
    """Show sponsor tasks and return True when normal bot handling must pause."""
    if data is None:
        data = await mgram_api("/tasks", mgram_user_payload(user))
    if data.get("_mgram_error"):
        return False
    if data.get("skip"):
        # MGRAM says skip=true when there are no offers or all tasks are complete.
        # Do not add another Continue step: let the user proceed immediately.
        return False
    tasks = data.get("tasks", []) or []
    if not any(
        isinstance(task, dict)
        and isinstance(task.get("link"), str)
        and task.get("link", "").startswith("https://")
        and task.get("status", "pending") == "pending"
        for task in tasks
    ):
        # On button clicks, let the selected action continue instead of repeating
        # the already-shown ready/approval confirmation.
        if quiet_if_ready:
            return False
        # Do not block a user when MGRAM returns no usable pending task.
        await message.reply_text(
            "✅ You can continue to TON/GRAM Exchange.",
            reply_markup=grid_keyboard([[
                InlineKeyboardButton("➡️ Continue", callback_data="mgram:continue")
            ]]),
        )
        return True
    await message.reply_text(
        mgram_task_text(data),
        reply_markup=mgram_task_keyboard(data),
        disable_web_page_preview=True,
    )
    return True


logging.getLogger("httpcore").setLevel(logging.WARNING)


# DATABASE

def connect():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with connect() as conn:

        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY,
            username TEXT DEFAULT '',
            balance TEXT DEFAULT '0',
            referrals INTEGER DEFAULT 0,
            ref_by INTEGER,
            daily TEXT
        );

        CREATE TABLE IF NOT EXISTS bot_chats(
            chat_id INTEGER PRIMARY KEY,
            chat_type TEXT NOT NULL,
            title TEXT DEFAULT '',
            username TEXT DEFAULT '',
            status TEXT NOT NULL,
            is_present INTEGER NOT NULL DEFAULT 0,
            first_seen_at TEXT NOT NULL,
            last_update_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_bot_chats_type_present
            ON bot_chats(chat_type, is_present);

        CREATE TABLE IF NOT EXISTS bot_analytics(
            metric TEXT PRIMARY KEY,
            value INTEGER NOT NULL DEFAULT 0
        );
        INSERT OR IGNORE INTO bot_analytics(metric, value) VALUES('total_visits', 0);

        CREATE TABLE IF NOT EXISTS button_clicks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            callback_data TEXT NOT NULL,
            clicked_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_button_clicks_clicked_at ON button_clicks(clicked_at);
        CREATE INDEX IF NOT EXISTS idx_button_clicks_callback ON button_clicks(callback_data);

        CREATE TABLE IF NOT EXISTS orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            kind TEXT,
            details TEXT,
            amount TEXT,
            status TEXT DEFAULT 'PENDING',
            reference TEXT DEFAULT '',
            created TEXT
        );

        CREATE TABLE IF NOT EXISTS premium_memberships(user_id INTEGER PRIMARY KEY, expires_at TEXT NOT NULL, source TEXT, order_id INTEGER, updated TEXT);

        CREATE TABLE IF NOT EXISTS vouches(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            body TEXT
        );

        CREATE TABLE IF NOT EXISTS tasks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            link TEXT NOT NULL,
            created TEXT,
            chat_id INTEGER,
            reward TEXT NOT NULL DEFAULT '0.50'
        );
        CREATE TABLE IF NOT EXISTS task_claims(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'COMPLETED',
            created TEXT,
            UNIQUE(task_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS task_rewards(
            user_id INTEGER PRIMARY KEY,
            balance TEXT NOT NULL DEFAULT '0.00',
            earned_total TEXT NOT NULL DEFAULT '0.00'
        );
        CREATE TABLE IF NOT EXISTS task_withdrawals(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount TEXT NOT NULL,
            wallet TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            created TEXT,
            paid_at TEXT
        );
        CREATE TABLE IF NOT EXISTS game_profiles(
            user_id INTEGER PRIMARY KEY,
            points INTEGER NOT NULL DEFAULT 0,
            games_played INTEGER NOT NULL DEFAULT 0,
            updated TEXT
        );
        CREATE TABLE IF NOT EXISTS game_daily(
            user_id INTEGER NOT NULL,
            play_date TEXT NOT NULL,
            game TEXT NOT NULL,
            PRIMARY KEY(user_id, play_date, game)
        );

        CREATE TABLE IF NOT EXISTS stars_tasks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            link TEXT NOT NULL,
            platform TEXT NOT NULL DEFAULT 'Social',
            reward INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS stars_task_submissions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            proof TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING',
            created TEXT NOT NULL,
            reviewed_at TEXT,
            UNIQUE(task_id,user_id)
        );
        CREATE TABLE IF NOT EXISTS stars_earnings(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            task_id INTEGER NOT NULL,
            stars INTEGER NOT NULL,
            earned_at TEXT NOT NULL,
            unlock_at TEXT NOT NULL,
            premium_at_earn INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'LOCKED'
        );
        CREATE INDEX IF NOT EXISTS idx_stars_earnings_user ON stars_earnings(user_id,status,unlock_at);

        CREATE TABLE IF NOT EXISTS buy_packages(
            quantity INTEGER PRIMARY KEY,
            price TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sell_settings(
            setting TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS welcome_tokens(
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            chat_id INTEGER NOT NULL,
            created TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS join_verifications(
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            target_chat_id INTEGER NOT NULL,
            created TEXT NOT NULL,
            started INTEGER NOT NULL DEFAULT 0,
            approved INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS join_verification_payments(
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            stars INTEGER NOT NULL,
            charge_id TEXT NOT NULL UNIQUE,
            paid_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS join_verification_reminders(
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            due_at TEXT NOT NULL,
            sent INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS admin_private_messages(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER NOT NULL,
            recipient_id INTEGER NOT NULL,
            body TEXT NOT NULL,
            stars INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'PENDING',
            charge_id TEXT UNIQUE,
            created_at TEXT NOT NULL,
            paid_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_join_verification_reminders_due
            ON join_verification_reminders(sent, due_at);
        """)
        # Seed the owner's five social tasks once. Existing task IDs and submissions are preserved.
        starter_star_tasks = [
            ("Join TON Community", "https://t.me/+Qt3rBcjY358zNzM0", "Telegram", 20),
            ("Join Updates Channel", "https://t.me/+f2hvfkO2bAYwYWRk", "Telegram", 20),
            ("Subscribe to itz OBYNO on YouTube", "https://www.youtube.com/@itzobyno7", "YouTube", 20),
            ("Follow itz OBYNO on TikTok", "https://www.tiktok.com/@itzobyno7", "TikTok", 20),
            ("Follow itz OBYNO on Spotify", "https://open.spotify.com/artist/6hklJ6osnJ7Ez7bDeKi0gl?si=qezr3L7ETDS3nlDfp6eRvw&utm_source=copy-link", "Spotify", 20),
        ]
        for task_title, task_link, task_platform, task_reward in starter_star_tasks:
            conn.execute(
                "INSERT INTO stars_tasks(title,link,platform,reward,created) "
                "SELECT ?,?,?,?,? WHERE NOT EXISTS "
                "(SELECT 1 FROM stars_tasks WHERE link=?)",
                (task_title, task_link, task_platform, task_reward,
                 datetime.now(timezone.utc).isoformat(), task_link)
            )

        game_columns = {row["name"] for row in conn.execute("PRAGMA table_info(game_profiles)").fetchall()}
        if "cash_earned" not in game_columns:
            conn.execute("ALTER TABLE game_profiles ADD COLUMN cash_earned TEXT NOT NULL DEFAULT '0.00'")

        conn.execute(
            "INSERT OR IGNORE INTO sell_settings(setting, value) VALUES('join_welcome_message', ?)",
            (DEFAULT_JOIN_WELCOME,)
        )
        conn.execute(
            "INSERT OR IGNORE INTO sell_settings(setting, value) VALUES('join_request_verification_message', ?)",
            (DEFAULT_JOIN_VERIFICATION,)
        )
        # Apply the owner's requested verification-message update once, then preserve future admin edits.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_handles_v1'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message'",
                (DEFAULT_JOIN_VERIFICATION,)
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_handles_v1', '1')"
            )
        # Replace the old plain-text bot handles with clickable START buttons once.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_start_buttons_v2'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message'",
                (DEFAULT_JOIN_VERIFICATION,)
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_start_buttons_v2', '1')"
            )
        # Apply the automatic-approval message once without overwriting later admin edits.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_auto_approve_v3'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message'",
                (DEFAULT_JOIN_VERIFICATION,)
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_auto_approve_v3', '1')"
            )
        # Remove the old promotion-bot line once, without overwriting later admin edits.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_remove_promo_v4'"
        ).fetchone():
            old_message = (
                "🛡️ AUTOMATIC JOIN REQUEST APPROVAL\\n\\n"
                "🎉 Welcome to TON/GRAM Exchange!\\n\\n"
                "🚀 Your join request is awaiting automatic approval.\\n\\n"
                "🤖 Start our official TON/GRAM Exchange Bot and complete the verification steps below.\\n\\n"
                "👇 Tap START to activate the bot, verify your membership and get your join request approved automatically.\\n\\n"
                "💎 TON/GRAM Exchange — Your trusted exchange companion!\\n\\n"
                "🚀 You can also start our promotion bot: @ViralboostPanelBot"
            )
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message' AND value=?",
                (DEFAULT_JOIN_VERIFICATION, old_message)
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_remove_promo_v4', '1')"
            )
        # Apply the shorter join verification message once, preserving any admin-customized text.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_compact_v5'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message' AND value=?",
                (DEFAULT_JOIN_VERIFICATION,
                 "🛡️ AUTOMATIC JOIN REQUEST APPROVAL\\n\\n"
                 "🎉 Welcome to TON/GRAM Exchange!\\n\\n"
                 "🚀 Your join request is awaiting automatic approval.\\n\\n"
                 "🤖 Start our official TON/GRAM Exchange Bot and complete the verification steps below.\\n\\n"
                 "👇 Tap START to activate the bot, verify your membership and get your join request approved automatically.\\n\\n"
                 "💎 TON/GRAM Exchange — Your trusted exchange companion!")
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_compact_v5', '1')"
            )
        # Fix the escaped-newline message once; preserve any admin-customized text.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_real_newlines_v6'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message' AND value=?",
                (DEFAULT_JOIN_VERIFICATION,
                 "🛡️ AUTOMATIC JOIN APPROVAL\\n\\n"
                 "Welcome to TON/GRAM Exchange! 🎉\\n\\n"
                 "Your join request is pending.\\n\\n"
                 "👇 Tap the three START buttons below, then join both channels and tap Verify Membership.")
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_real_newlines_v6', '1')"
            )
        # Update the join instructions after removing START buttons 1 and 3 and Channel 2.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_single_channel_v7'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message' AND value=?",
                (DEFAULT_JOIN_VERIFICATION,
                 "🛡️ AUTOMATIC JOIN APPROVAL\\n\\n"
                 "Welcome to TON/GRAM Exchange! 🎉\\n\\n"
                 "Your join request is pending.\\n\\n"
                 "👇 Tap the three START buttons below, then join both channels and tap Verify Membership.")
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_single_channel_v7', '1')"
            )
        # Update the current single-button instructions once; preserve admin-customized text.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_current_button_v8'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message' AND value=?",
                (DEFAULT_JOIN_VERIFICATION,
                 "🛡️ AUTOMATIC JOIN APPROVAL\\n\\n"
                 "Welcome to TON/GRAM Exchange! 🎉\\n\\n"
                 "Your join request is pending.\\n\\n"
                 "👇 Tap START below, join Channel 1, then tap Verify Membership.")
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_current_button_v8', '1')"
            )
        # Replace the START instruction with the user's Spotify album link once.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_spotify_link_v10'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message' AND value=?",
                (DEFAULT_JOIN_VERIFICATION,
                 "🛡️ AUTOMATIC JOIN APPROVAL\\n\\n"
                 "Welcome to TON/GRAM Exchange! 🎉\\n\\n"
                 "Your join request is pending.\\n\\n"
                 "👇 Tap the START TON/GRAM BOT button below, join Channel 1, then tap Verify Membership.\\n\\n"
                 "📢 You can also join our TON/GRAM community using the Channel 2 button below.\\n\\n"
                 "✅ Your join request will be approved automatically after Channel 1 membership is verified.")
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_spotify_link_v10', '1')"
            )
        # Force the owner's latest Spotify approval message over the stale three-START-button text.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_spotify_message_v11'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message'",
                (DEFAULT_JOIN_VERIFICATION,)
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_spotify_message_v11', '1')"
            )
        # Replace the saved Spotify URL text with the clean button-only message.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_spotify_button_only_v12'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message'",
                (DEFAULT_JOIN_VERIFICATION,)
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_spotify_button_only_v12', '1')"
            )
        # Add the second community invite to the built-in verification message once.
        # Only replace the known previous default; preserve admin-customized messages.
        if not conn.execute(
            "SELECT 1 FROM sell_settings WHERE setting='join_verification_second_invite_v9'"
        ).fetchone():
            conn.execute(
                "UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message' AND value=?",
                (DEFAULT_JOIN_VERIFICATION,
                 "🛡️ AUTOMATIC JOIN APPROVAL\n\n"
                 "Welcome to TON/GRAM Exchange! 🎉\n\n"
                 "Your join request is pending.\n\n"
                 "👇 Tap the START TON/GRAM BOT button below, join Channel 1, then tap Verify Membership.\n\n"
                 "✅ Your join request will be approved automatically after verification.")
            )
            conn.execute(
                "INSERT INTO sell_settings(setting, value) VALUES('join_verification_second_invite_v9', '1')"
            )
        # Update the previous built-in default to the latest approved message,
        # while preserving any message an admin has already customized.
        conn.execute(
            """UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message'
               AND value=?""",
            (DEFAULT_JOIN_VERIFICATION,
             "🎉 Welcome to TON/GRAM Exchange!\\n\\n"
             "🤖 Discover the features and services available through our official bot.\\n\\n"
             "🚀 Tap START below to open the bot and get started.\\n\\n"
             "📢 To complete verification, join both official Telegram channels:\\n\\n"
             "🔗 Channel 1: https://t.me/+Qt3rBcjY358zNzM0\\n"
             "🔗 Channel 2: https://t.me/+f2hvfkO2bAYwYWRk\\n\\n"
             "✅ After joining both channels, return and tap Verify Membership.\\n\\n"
             "Your join request will be approved automatically after your memberships are confirmed.")
        )
        conn.execute(
            """UPDATE sell_settings SET value=? WHERE setting='join_request_verification_message'
               AND value=?""",
            (DEFAULT_JOIN_VERIFICATION,
             "🎉 Welcome to TON/GRAM Exchange!\n\n"
             "To get approved, please follow these steps:\n"
             "1️⃣ Open this bot and press START.\n"
             "2️⃣ Join both official Telegram channels using the buttons below.\n"
             "3️⃣ Return here and tap “Verify Membership”.\n\n"
             "Your group request will be approved automatically after both channel memberships are confirmed.")
        )
        conn.execute(
            "INSERT OR IGNORE INTO sell_settings(setting, value) VALUES('rate', ?)",
            (str(RATE),)
        )
        task_columns = [row["name"] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()]
        if "chat_id" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN chat_id INTEGER")
        if "reward" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN reward TEXT NOT NULL DEFAULT '0.50'")
        withdrawal_columns = {row["name"] for row in conn.execute("PRAGMA table_info(task_withdrawals)").fetchall()}
        if "ton_amount" not in withdrawal_columns:
            conn.execute("ALTER TABLE task_withdrawals ADD COLUMN ton_amount TEXT NOT NULL DEFAULT '0'")
        if "ton_usd_price" not in withdrawal_columns:
            conn.execute("ALTER TABLE task_withdrawals ADD COLUMN ton_usd_price TEXT NOT NULL DEFAULT '0'")
        claim_columns = [row["name"] for row in conn.execute("PRAGMA table_info(task_claims)").fetchall()]
        if "proof" not in claim_columns:
            conn.execute("ALTER TABLE task_claims ADD COLUMN proof TEXT NOT NULL DEFAULT ''")
        conn.execute("INSERT OR IGNORE INTO tasks(id,title,link,created,chat_id) VALUES(1,?,?,?,?)", ("Join TON Community", "https://t.me/+Qt3rBcjY358zNzM0", datetime.utcnow().isoformat(), -1004386241997))
        conn.execute("INSERT OR IGNORE INTO tasks(id,title,link,created,chat_id) VALUES(2,?,?,?,?)", ("Join Updates Channel", "https://t.me/+f2hvfkO2bAYwYWRk", datetime.utcnow().isoformat(), -1003805174638))
        # Remove the retired OpenXtoys affiliate task from existing databases.
        conn.execute("DELETE FROM tasks WHERE link=?", ("https://openxtoys.com/affiliate/click?ref=OX8C73FDB344",))
        social_tasks = [
            ("Subscribe to itz OBYNO on YouTube", "https://www.youtube.com/@itzobyno7"),
            ("Follow itz OBYNO on TikTok", "https://www.tiktok.com/@itzobyno7"),
            ("Follow itz OBYNO on Spotify", "https://open.spotify.com/artist/6hklJ6osnJ7Ez7bDeKi0gl?si=qezr3L7ETDS3nlDfp6eRvw&utm_source=copy-link"),
        ]
        for task_title, task_link in social_tasks:
            conn.execute(
                "INSERT INTO tasks(title,link,created,chat_id) SELECT ?,?,?,NULL WHERE NOT EXISTS (SELECT 1 FROM tasks WHERE link=?)",
                (task_title, task_link, datetime.utcnow().isoformat(), task_link)
            )
        # Track first registration and latest activity for monthly user analytics.
        user_columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "created_at" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN created_at TEXT")
        if "last_active_at" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN last_active_at TEXT")

        # Seed the default customer packages when the database is first created.
        for quantity, price in BUY_PACKAGES.items():
            conn.execute(
                "INSERT OR IGNORE INTO buy_packages(quantity, price) VALUES(?, ?)",
                (quantity, str(price))
            )


def get_buy_packages():
    with connect() as conn:
        rows = conn.execute("SELECT quantity, price FROM buy_packages ORDER BY quantity").fetchall()
    return {int(row["quantity"]): Decimal(row["price"]) for row in rows}


def set_buy_package(quantity, price):
    with connect() as conn:
        conn.execute(
            "INSERT INTO buy_packages(quantity, price) VALUES(?, ?) "
            "ON CONFLICT(quantity) DO UPDATE SET price=excluded.price",
            (int(quantity), str(Decimal(str(price)).quantize(Decimal("0.01"))))
        )


def delete_buy_package(quantity):
    with connect() as conn:
        conn.execute("DELETE FROM buy_packages WHERE quantity=?", (int(quantity),))


def get_sell_rate():
    with connect() as conn:
        row = conn.execute(
            "SELECT value FROM sell_settings WHERE setting='rate'"
        ).fetchone()
    return Decimal(row["value"]) if row else RATE


def set_sell_rate(rate):
    with connect() as conn:
        conn.execute(
            "INSERT INTO sell_settings(setting, value) VALUES('rate', ?) "
            "ON CONFLICT(setting) DO UPDATE SET value=excluded.value",
            (str(Decimal(str(rate)).quantize(Decimal("0.0001"))),)
        )


def get_join_welcome_message():
    with connect() as conn:
        row = conn.execute(
            "SELECT value FROM sell_settings WHERE setting='join_welcome_message'"
        ).fetchone()
    return row["value"] if row else DEFAULT_JOIN_WELCOME


def set_join_welcome_message(message):
    with connect() as conn:
        conn.execute(
            "INSERT INTO sell_settings(setting, value) VALUES('join_welcome_message', ?) "
            "ON CONFLICT(setting) DO UPDATE SET value=excluded.value",
            (message,)
        )


def get_join_verification_message():
    with connect() as conn:
        row = conn.execute(
            "SELECT value FROM sell_settings WHERE setting='join_request_verification_message'"
        ).fetchone()
    return row["value"] if row else DEFAULT_JOIN_VERIFICATION


def set_join_verification_message(message):
    with connect() as conn:
        conn.execute(
            "INSERT INTO sell_settings(setting, value) VALUES('join_request_verification_message', ?) "
            "ON CONFLICT(setting) DO UPDATE SET value=excluded.value",
            (message,)
        )


def ensure_user(u):

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with connect() as conn:

        conn.execute(
            "INSERT OR IGNORE INTO users(id,username,created_at,last_active_at) VALUES(?,?,?,?)",
            (u.id, u.username or "", now, now)
        )

        conn.execute(
            "UPDATE users SET username=?, last_active_at=? WHERE id=?",
            (u.username or "", now, u.id)
        )


def get_user(uid):

    with connect() as conn:

        return conn.execute(
            "SELECT * FROM users WHERE id=?",
            (uid,)
        ).fetchone()


def get_country_currency(country):
    """Resolve country currency from a bundled ISO dataset; no country API call needed."""
    name = str(country).strip().upper()
    aliases = {
        "DR CONGO": "DR CONGO",
        "IVORY COAST": "IVORY COAST",
        "CAPE VERDE": "CABO VERDE",
        "SOUTH KOREA": "SOUTH KOREA",
        "NORTH KOREA": "NORTH KOREA",
    }
    name = aliases.get(name, name)
    country_currencies = {
    "AFGHANISTAN": "AFN",
    "ÅLAND ISLANDS": "EUR",
    "ALBANIA": "ALL",
    "ALGERIA": "DZD",
    "AMERICAN SAMOA": "USD",
    "ANDORRA": "EUR",
    "ANGOLA": "AOA",
    "ANGUILLA": "XCD",
    "ANTIGUA AND BARBUDA": "XCD",
    "ARGENTINA": "ARS",
    "ARMENIA": "AMD",
    "ARUBA": "AWG",
    "AUSTRALIA": "AUD",
    "AUSTRIA": "EUR",
    "AZERBAIJAN": "AZN",
    "BAHAMAS": "BSD",
    "BAHRAIN": "BHD",
    "BANGLADESH": "BDT",
    "BARBADOS": "BBD",
    "BELARUS": "BYN",
    "BELGIUM": "EUR",
    "BELIZE": "BZD",
    "BENIN": "XOF",
    "BERMUDA": "BMD",
    "BHUTAN": "INR",
    "BOLIVIA (PLURINATIONAL STATE OF)": "BOB",
    "BONAIRE, SINT EUSTATIUS AND SABA": "USD",
    "BOSNIA AND HERZEGOVINA": "BAM",
    "BOTSWANA": "BWP",
    "BOUVET ISLAND": "NOK",
    "BRAZIL": "BRL",
    "BRITISH INDIAN OCEAN TERRITORY": "USD",
    "BRITISH VIRGIN ISLANDS": "USD",
    "BRUNEI DARUSSALAM": "BND",
    "BULGARIA": "EUR",
    "BURKINA FASO": "XOF",
    "BURUNDI": "BIF",
    "CABO VERDE": "CVE",
    "CAMBODIA": "KHR",
    "CAMEROON": "XAF",
    "CANADA": "CAD",
    "CAYMAN ISLANDS": "KYD",
    "CENTRAL AFRICAN REPUBLIC": "XAF",
    "CHAD": "XAF",
    "CHILE": "CLP",
    "CHINA": "CNY",
    "CHINA, HONG KONG SPECIAL ADMINISTRATIVE REGION": "HKD",
    "CHINA, MACAO SPECIAL ADMINISTRATIVE REGION": "MOP",
    "CHRISTMAS ISLAND": "AUD",
    "COCOS (KEELING) ISLANDS": "AUD",
    "COLOMBIA": "COP",
    "COMOROS": "KMF",
    "CONGO": "XAF",
    "COOK ISLANDS": "NZD",
    "COSTA RICA": "CRC",
    "CROATIA": "EUR",
    "CUBA": "CUP",
    "CURAÇAO": "XCG",
    "CYPRUS": "EUR",
    "CZECHIA": "CZK",
    "DEMOCRATIC PEOPLE'S REPUBLIC OF KOREA": "KPW",
    "DEMOCRATIC REPUBLIC OF THE CONGO": "CDF",
    "DENMARK": "DKK",
    "DJIBOUTI": "DJF",
    "DOMINICA": "XCD",
    "DOMINICAN REPUBLIC": "DOP",
    "ECUADOR": "USD",
    "EGYPT": "EGP",
    "EL SALVADOR": "SVC",
    "EQUATORIAL GUINEA": "XAF",
    "ERITREA": "ERN",
    "ESTONIA": "EUR",
    "ESWATINI": "SZL",
    "ETHIOPIA": "ETB",
    "FALKLAND ISLANDS": "FKP",
    "FAROE ISLANDS": "DKK",
    "FIJI": "FJD",
    "FINLAND": "EUR",
    "FRANCE": "EUR",
    "FRENCH GUIANA": "EUR",
    "FRENCH POLYNESIA": "XPF",
    "FRENCH SOUTHERN TERRITORIES": "EUR",
    "GABON": "XAF",
    "GAMBIA": "GMD",
    "GEORGIA": "GEL",
    "GERMANY": "EUR",
    "GHANA": "GHS",
    "GIBRALTAR": "GIP",
    "GREECE": "EUR",
    "GREENLAND": "DKK",
    "GRENADA": "XCD",
    "GUADELOUPE": "EUR",
    "GUAM": "USD",
    "GUATEMALA": "GTQ",
    "GUERNSEY": "GBP",
    "GUINEA": "GNF",
    "GUINEA-BISSAU": "XOF",
    "GUYANA": "GYD",
    "HAITI": "HTG",
    "HEARD ISLAND AND MCDONALD ISLANDS": "AUD",
    "HOLY SEE": "EUR",
    "HONDURAS": "HNL",
    "HUNGARY": "HUF",
    "ICELAND": "ISK",
    "INDIA": "INR",
    "INDONESIA": "IDR",
    "IRAN (ISLAMIC REPUBLIC OF)": "IRR",
    "IRAQ": "IQD",
    "IRELAND": "EUR",
    "ISLE OF MAN": "GBP",
    "ISRAEL": "ILS",
    "ITALY": "EUR",
    "IVORY COAST": "XOF",
    "JAMAICA": "JMD",
    "JAPAN": "JPY",
    "JERSEY": "GBP",
    "JORDAN": "JOD",
    "KAZAKHSTAN": "KZT",
    "KENYA": "KES",
    "KIRIBATI": "AUD",
    "KUWAIT": "KWD",
    "KYRGYZSTAN": "KGS",
    "LAO PEOPLE'S DEMOCRATIC REPUBLIC": "LAK",
    "LATVIA": "EUR",
    "LEBANON": "LBP",
    "LESOTHO": "LSL",
    "LIBERIA": "LRD",
    "LIBYA": "LYD",
    "LIECHTENSTEIN": "CHF",
    "LITHUANIA": "EUR",
    "LUXEMBOURG": "EUR",
    "MADAGASCAR": "MGA",
    "MALAWI": "MWK",
    "MALAYSIA": "MYR",
    "MALDIVES": "MVR",
    "MALI": "XOF",
    "MALTA": "EUR",
    "MARSHALL ISLANDS": "USD",
    "MARTINIQUE": "EUR",
    "MAURITANIA": "MRU",
    "MAURITIUS": "MUR",
    "MAYOTTE": "EUR",
    "MEXICO": "MXN",
    "MICRONESIA (FEDERATED STATES OF)": "USD",
    "MONACO": "EUR",
    "MONGOLIA": "MNT",
    "MONTENEGRO": "EUR",
    "MONTSERRAT": "XCD",
    "MOROCCO": "MAD",
    "MOZAMBIQUE": "MZN",
    "MYANMAR": "MMK",
    "NAMIBIA": "NAD",
    "NAURU": "AUD",
    "NEPAL": "NPR",
    "NETHERLANDS": "EUR",
    "NEW CALEDONIA": "XPF",
    "NEW ZEALAND": "NZD",
    "NICARAGUA": "NIO",
    "NIGER": "XOF",
    "NIGERIA": "NGN",
    "NIUE": "NZD",
    "NORFOLK ISLAND": "AUD",
    "NORTHERN MARIANA ISLANDS": "USD",
    "NORTH MACEDONIA": "MKD",
    "NORWAY": "NOK",
    "OMAN": "OMR",
    "PAKISTAN": "PKR",
    "PALAU": "USD",
    "PANAMA": "PAB",
    "PAPUA NEW GUINEA": "PGK",
    "PARAGUAY": "PYG",
    "PERU": "PEN",
    "PHILIPPINES": "PHP",
    "PITCAIRN": "NZD",
    "POLAND": "PLN",
    "PORTUGAL": "EUR",
    "PUERTO RICO": "USD",
    "QATAR": "QAR",
    "REPUBLIC OF KOREA": "KRW",
    "REPUBLIC OF MOLDOVA": "MDL",
    "RÉUNION": "EUR",
    "ROMANIA": "RON",
    "RUSSIAN FEDERATION": "RUB",
    "RWANDA": "RWF",
    "SAINT BARTHÉLEMY": "EUR",
    "SAINT HELENA": "SHP",
    "SAINT KITTS AND NEVIS": "XCD",
    "SAINT LUCIA": "XCD",
    "SAINT MARTIN (FRENCH PART)": "EUR",
    "SAINT PIERRE AND MIQUELON": "EUR",
    "SAINT VINCENT AND THE GRENADINES": "XCD",
    "SAMOA": "WST",
    "SAN MARINO": "EUR",
    "SAO TOME AND PRINCIPE": "STN",
    "SAUDI ARABIA": "SAR",
    "SENEGAL": "XOF",
    "SERBIA": "RSD",
    "SEYCHELLES": "SCR",
    "SIERRA LEONE": "SLE",
    "SINGAPORE": "SGD",
    "SINT MAARTEN (DUTCH PART)": "XCG",
    "SLOVAKIA": "EUR",
    "SLOVENIA": "EUR",
    "SOLOMON ISLANDS": "SBD",
    "SOMALIA": "SOS",
    "SOUTH AFRICA": "ZAR",
    "SOUTH SUDAN": "SSP",
    "SPAIN": "EUR",
    "SRI LANKA": "LKR",
    "SUDAN": "SDG",
    "SURINAME": "SRD",
    "SVALBARD AND JAN MAYEN ISLANDS": "NOK",
    "SWEDEN": "SEK",
    "SWITZERLAND": "CHF",
    "SYRIAN ARAB REPUBLIC": "SYP",
    "TAIWAN": "TWD",
    "TAJIKISTAN": "TJS",
    "THAILAND": "THB",
    "TIMOR-LESTE": "USD",
    "TOGO": "XOF",
    "TOKELAU": "NZD",
    "TONGA": "TOP",
    "TRINIDAD AND TOBAGO": "TTD",
    "TUNISIA": "TND",
    "TÜRKIYE": "TRY",
    "TURKMENISTAN": "TMT",
    "TURKS AND CAICOS ISLANDS": "USD",
    "TUVALU": "AUD",
    "UGANDA": "UGX",
    "UKRAINE": "UAH",
    "UNITED ARAB EMIRATES": "AED",
    "UNITED KINGDOM OF GREAT BRITAIN AND NORTHERN IRELAND": "GBP",
    "UNITED REPUBLIC OF TANZANIA": "TZS",
    "UNITED STATES MINOR OUTLYING ISLANDS": "USD",
    "UNITED STATES OF AMERICA": "USD",
    "UNITED STATES VIRGIN ISLANDS": "USD",
    "URUGUAY": "UYU",
    "UZBEKISTAN": "UZS",
    "VANUATU": "VUV",
    "VENEZUELA (BOLIVARIAN REPUBLIC OF)": "VES",
    "VIET NAM": "VND",
    "WALLIS AND FUTUNA ISLANDS": "XPF",
    "WESTERN SAHARA": "MAD",
    "YEMEN": "YER",
    "ZAMBIA": "ZMW",
    "ZIMBABWE": "ZWG",
    "BOLIVIA": "BOB",
    "CAPE VERDE": "CVE",
    "DR CONGO": "CDF",
    "REPUBLIC OF THE CONGO": "XAF",
    "COTE D'IVOIRE": "XOF",
    "SOUTH KOREA": "KRW",
    "NORTH KOREA": "KPW",
    "RUSSIA": "RUB",
    "IRAN": "IRR",
    "VATICAN CITY": "EUR",
    "PALESTINE": "ILS",
    "TURKEY": "TRY",
    "UNITED STATES": "USD",
    "UNITED KINGDOM": "GBP",
    "BRUNEI": "BND",
    "KOSOVO": "EUR",
    "LAOS": "LAK",
    "MICRONESIA": "USD",
    "MOLDOVA": "MDL",
    "SYRIA": "SYP",
    "TANZANIA": "TZS",
    "VENEZUELA": "VES",
    "VIETNAM": "VND"
}
    currency = country_currencies.get(name)
    if not currency:
        raise ValueError("No currency mapping available for country: " + str(country))
    return currency

def get_usd_fx_rate(currency):
    """Fetch USD rates from two public providers before reporting unavailable."""
    currency = str(currency).upper().strip()
    if currency == "USD":
        return Decimal("1")

    headers = {"User-Agent": "TON-GRAM-Exchange/1.0"}
    # Primary provider
    try:
        request = urllib.request.Request(
            "https://open.er-api.com/v6/latest/USD", headers=headers
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        rate = (payload.get("rates") or {}).get(currency)
        if payload.get("result") == "success" and rate is not None:
            return Decimal(str(rate))
    except Exception:
        logging.exception("Primary FX provider failed for %s", currency)

    # Independent fallback provider
    try:
        request = urllib.request.Request(
            f"https://api.frankfurter.app/latest?from=USD&to={urllib.parse.quote(currency)}",
            headers=headers
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        rate = (payload.get("rates") or {}).get(currency)
        if rate is not None:
            return Decimal(str(rate))
    except Exception:
        logging.exception("Fallback FX provider failed for %s", currency)

    # Third fallback: community-maintained daily currency data, including NGN.
    try:
        request = urllib.request.Request(
            "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/usd.json",
            headers=headers
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        rate = ((payload.get("usd") or {}).get(currency.lower()))
        if rate is not None:
            return Decimal(str(rate))
    except Exception:
        logging.exception("Community FX provider failed for %s", currency)

    raise ValueError("Exchange rate unavailable for " + currency)



BANK_TRANSFER_COUNTRIES = ["AFGHANISTAN","ALBANIA","ALGERIA","ANDORRA","ANGOLA","ANTIGUA AND BARBUDA","ARGENTINA","ARMENIA","AUSTRALIA","AUSTRIA","AZERBAIJAN","BAHAMAS","BAHRAIN","BANGLADESH","BARBADOS","BELARUS","BELGIUM","BELIZE","BENIN","BHUTAN","BOLIVIA","BOSNIA AND HERZEGOVINA","BOTSWANA","BRAZIL","BRUNEI","BULGARIA","BURKINA FASO","BURUNDI","CABO VERDE","CAMBODIA","CAMEROON","CANADA","CENTRAL AFRICAN REPUBLIC","CHAD","CHILE","CHINA","COLOMBIA","COMOROS","COSTA RICA","CROATIA","CUBA","CYPRUS","CZECHIA","DENMARK","DJIBOUTI","DOMINICA","DOMINICAN REPUBLIC","DR CONGO","ECUADOR","EGYPT","EL SALVADOR","EQUATORIAL GUINEA","ERITREA","ESTONIA","ESWATINI","ETHIOPIA","FIJI","FINLAND","FRANCE","GABON","GAMBIA","GEORGIA","GERMANY","GHANA","GREECE","GRENADA","GUATEMALA","GUINEA","GUINEA-BISSAU","GUYANA","HAITI","HONDURAS","HUNGARY","ICELAND","INDIA","INDONESIA","IRAN","IRAQ","IRELAND","ISRAEL","ITALY","IVORY COAST","JAMAICA","JAPAN","JORDAN","KAZAKHSTAN","KENYA","KIRIBATI","KOSOVO","KUWAIT","KYRGYZSTAN","LAOS","LATVIA","LEBANON","LESOTHO","LIBERIA","LIBYA","LIECHTENSTEIN","LITHUANIA","LUXEMBOURG","MADAGASCAR","MALAWI","MALAYSIA","MALDIVES","MALI","MALTA","MARSHALL ISLANDS","MAURITANIA","MAURITIUS","MEXICO","MICRONESIA","MOLDOVA","MONACO","MONGOLIA","MONTENEGRO","MOROCCO","MOZAMBIQUE","MYANMAR","NAMIBIA","NAURU","NEPAL","NETHERLANDS","NEW ZEALAND","NICARAGUA","NIGER","NIGERIA","NORTH KOREA","NORTH MACEDONIA","NORWAY","OMAN","PAKISTAN","PALAU","PALESTINE","PANAMA","PAPUA NEW GUINEA","PARAGUAY","PERU","PHILIPPINES","POLAND","PORTUGAL","QATAR","REPUBLIC OF THE CONGO","ROMANIA","RUSSIA","RWANDA","SAINT KITTS AND NEVIS","SAINT LUCIA","SAINT VINCENT AND THE GRENADINES","SAMOA","SAN MARINO","SAO TOME AND PRINCIPE","SAUDI ARABIA","SENEGAL","SERBIA","SEYCHELLES","SIERRA LEONE","SINGAPORE","SLOVAKIA","SLOVENIA","SOLOMON ISLANDS","SOMALIA","SOUTH AFRICA","SOUTH KOREA","SOUTH SUDAN","SPAIN","SRI LANKA","SUDAN","SURINAME","SWEDEN","SWITZERLAND","SYRIA","TAIWAN","TAJIKISTAN","TANZANIA","THAILAND","TIMOR-LESTE","TOGO","TONGA","TRINIDAD AND TOBAGO","TUNISIA","TURKEY","TURKMENISTAN","TUVALU","UGANDA","UKRAINE","UNITED ARAB EMIRATES","UNITED KINGDOM","UNITED STATES","URUGUAY","UZBEKISTAN","VANUATU","VATICAN CITY","VENEZUELA","VIETNAM","YEMEN","ZAMBIA","ZIMBABWE"]

def bank_country_keyboard(page=0):
    page_size = 20
    start = page * page_size
    subset = BANK_TRANSFER_COUNTRIES[start:start + page_size]
    rows = []
    for i in range(0, len(subset), 2):
        row = [InlineKeyboardButton("🌍 " + name, callback_data=f"buycountry:{BANK_TRANSFER_COUNTRIES.index(name)}") for name in subset[i:i+2]]
        rows.append(row)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Previous", callback_data=f"buycountry_page:{page-1}"))
    if start + page_size < len(BANK_TRANSFER_COUNTRIES):
        nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"buycountry_page:{page+1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("🌍 Other countries — COMING SOON", callback_data="buycountry_comingsoon")])
    rows.append([InlineKeyboardButton("❌ Cancel", callback_data="back")])
    return grid_keyboard(rows)

def create_order(uid, kind, details, amount="0"):

    with connect() as conn:

        cur = conn.execute(
            """INSERT INTO orders
            (user_id,kind,details,amount,created)
            VALUES(?,?,?,?,?)""",
            (
                uid,
                kind,
                details,
                str(amount),
                datetime.utcnow().isoformat()
            )
        )

        return cur.lastrowid


def has_active_premium(uid):
    # Both configured administrators receive permanent Premium privileges.
    if uid in ADMIN_IDS:
        return True
    with connect() as db:
        row = db.execute('SELECT expires_at FROM premium_memberships WHERE user_id=?', (uid,)).fetchone()
    if not row: return False
    try:
        expiry = datetime.fromisoformat(row['expires_at'])
        if expiry.tzinfo is None: expiry = expiry.replace(tzinfo=timezone.utc)
        return expiry > datetime.now(timezone.utc)
    except (TypeError, ValueError): return False


def activate_premium(uid, oid, source, duration_days=365):
    now = datetime.now(timezone.utc)
    with connect() as db:
        row = db.execute('SELECT expires_at FROM premium_memberships WHERE user_id=?', (uid,)).fetchone()
        base = now
        if row:
            try:
                old = datetime.fromisoformat(row['expires_at'])
                if old.tzinfo is None: old = old.replace(tzinfo=timezone.utc)
                if old > base: base = old
            except (TypeError, ValueError): pass
        expiry = base + timedelta(days=int(duration_days))
        db.execute('INSERT INTO premium_memberships(user_id,expires_at,source,order_id,updated) VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET expires_at=excluded.expires_at,source=excluded.source,order_id=excluded.order_id,updated=excluded.updated', (uid, expiry.isoformat(), source, oid, now.isoformat()))
    return expiry


def get_order(oid):

    with connect() as conn:

        return conn.execute(
            "SELECT * FROM orders WHERE id=?",
            (oid,)
        ).fetchone()


def is_admin(uid):

    return uid in ADMIN_IDS


# MAIN MENU

def stars_dashboard_data(uid):
    now = datetime.now(timezone.utc)
    with connect() as db:
        rows = db.execute(
            "SELECT stars,unlock_at,status FROM stars_earnings WHERE user_id=?",
            (uid,)
        ).fetchall()
    earned = sum(int(x["stars"]) for x in rows)
    available = 0
    locked = 0
    countdowns = []
    for row in rows:
        if row["status"] != "LOCKED":
            continue
        try:
            unlock = datetime.fromisoformat(row["unlock_at"])
            if unlock.tzinfo is None:
                unlock = unlock.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            unlock = now
        if unlock <= now:
            available += int(row["stars"])
        else:
            locked += int(row["stars"])
            remaining = unlock - now
            days = max(1, (int(remaining.total_seconds()) + 86399) // 86400)
            countdowns.append((days, int(row["stars"])))
    return earned, locked, available, sorted(countdowns)


def stars_dashboard_text(uid):
    earned, locked, available, countdowns = stars_dashboard_data(uid)
    premium = has_active_premium(uid)
    lines = [
        "⭐ YOUR STARS REWARDS",
        "━━━━━━━━━━━━━━━━━━",
        f"💰 Total Stars earned: {earned:,}",
        f"🔒 Locked Stars: {locked:,}",
        f"✅ Available Stars: {available:,}",
        f"💎 Premium: {'ACTIVE' if premium else 'Not active'}",
        "",
        "⏳ Unlock rules:",
        "• Premium active when reward is approved: 7 days",
        "• Standard users: 21 days",
    ]
    if countdowns:
        lines.extend(["", "🕒 YOUR LOCKED REWARDS"])
        for days, amount in countdowns[:8]:
            lines.append(f"• {amount:,} Stars — about {days} day(s) remaining")
    lines.extend(["", "Complete sponsored tasks to earn 20–100 Stars."])
    return "\n".join(lines)


def main_menu(user_id=None):

    keyboard = [
        [InlineKeyboardButton("⭐ STARS REWARDS", callback_data="stars_dashboard")],
        [InlineKeyboardButton("🔵 💱 BUY & SELL", callback_data="buy_sell_menu")],
        [InlineKeyboardButton("🟣 ☰ MORE OPTIONS", callback_data="more_options")]
    ]

    if user_id is not None and is_admin(user_id):
        keyboard.append([
            InlineKeyboardButton("🟡 🔐 ADMIN PANEL", callback_data="admin_panel")
        ])

    return grid_keyboard(keyboard)


def back_menu():

    return grid_keyboard([
        [
            InlineKeyboardButton(
                "⬅️ Back to Menu",
                callback_data="menu"
            )
        ]
    ])


def reference_button(order_id):

    return grid_keyboard([

        [
            InlineKeyboardButton(
                "🧾 Submit Payment Reference",
                callback_data=f"ref:{order_id}"
            )
        ],

        [
            InlineKeyboardButton(
                "⬅️ Menu",
                callback_data="menu"
            )
        ]

    ])
  # ADMIN NOTIFICATION

async def notify_admin(ctx, oid):

    if not ADMIN_IDS:
        return

    o = get_order(oid)

    if not o:
        return

    u = get_user(o["user_id"])

    username = (
        "@" + u["username"]
        if u["username"]
        else "No username"
    )

    keyboard = grid_keyboard([
        [
            InlineKeyboardButton(
                "👀 Review escrow request" if o["kind"] == "ESCROW" else ("🏦 Review bank payout" if o["kind"] == "SELL_STARS" and "Payout method: Local bank transfer" in (o["details"] or "") else ("💵 Confirm Stars & Release USDT" if o["kind"] == "SELL_STARS" else "✅ Approve")),
                callback_data=f"view:{oid}" if o["kind"] == "ESCROW" else f"approve:{oid}"
            ),
            InlineKeyboardButton("❌ Reject", callback_data=f"reject:{oid}")
        ]
    ])

    reference = o["reference"] or ""
    if "TELEGRAM_STARS" in reference:
        payment_method = "Telegram Stars"
    elif "SELL_STARS" in reference:
        payment_method = "Telegram Stars transfer (sell order)"
    elif reference:
        payment_method = "Manual / external payment"
    else:
        payment_method = "Not specified yet"

    message = (
        f"🔔 INSTANT TRANSACTION ALERT — #{oid}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"Type: {o['kind']}\n"
        f"Customer: {username}\n"
        f"Details: {o['details']}\n"
        f"Amount: {o['amount']}\n"
        f"Payment method: {payment_method}\n"
        f"Status: {'⏳ Awaiting Stars from customer' if o['kind'] == 'SELL_STARS' and str(o['status']).upper() == 'PENDING' else o['status']}\n"
        f"Reference: {reference or 'Not submitted'}"
    )

    try:

        for admin_id in ADMIN_IDS:
            try:
                await ctx.bot.send_message(
                    admin_id,
                    message,
                    reply_markup=keyboard
                )
            except Exception:
                logging.exception("Admin notification failed for %s", admin_id)

    except Exception:

        logging.exception("Admin notification failed")


# CREATE ORDER

async def make_order(
    update,
    ctx,
    kind,
    details,
    amount="0"
):

    uid = update.effective_user.id

    oid = create_order(
        uid,
        kind,
        details,
        amount
    )

    await update.effective_message.reply_text(

        f"✅ ORDER CREATED\n\n"
        f"Order ID: #{oid}\n"
        f"Type: {kind}\n"
        f"Details: {details}\n"
        f"Amount: {amount}\n"
        f"Status: PENDING\n\n"
        f"{PAYMENT_INFO}\n\n"
        "Submit your transaction reference below.\n"
        "Admin verification is required.",

        reply_markup=reference_button(oid)

    )

    # Do not notify admins when an order is merely created.
    # Admin alerts are sent after a payment reference is submitted or Telegram confirms payment.


# START COMMAND

async def show_stars_menu_after_delay(bot, chat_id, message_id):
    """Show the Stars welcome message after 5 seconds, keeping the same buttons."""
    await asyncio.sleep(5)
    try:
        welcome_user = get_user(chat_id)
        welcome_balance = Decimal(welcome_user["balance"]) if welcome_user else Decimal("0.00")
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=(
                "👋 Welcome to Ton/Gram Exchange!\n\n"
                "⭐ Sell Stars\n"
                "⭐ Buy Stars\n"
                "💎 Premium\n"
                "🛡️ Escrow\n\n"
                f"Rate: ${get_sell_rate()} per Star\n"
                f"Your USDT Balance: ${welcome_balance:.2f}\n\n"
                "👇 Choose an option:"
            ),
            reply_markup=main_menu(chat_id)
        )
    except Exception:
        logging.exception("Could not show the Stars welcome message after 5 seconds")

async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):

    tg_user = update.effective_user

    ensure_user(tg_user)

    # Count every /start activation as a visit. This counter is cumulative:
    # leaving a Telegram group/channel never decreases it.
    with connect() as conn:
        conn.execute(
            "UPDATE bot_analytics SET value=value+1 WHERE metric='total_visits'"
        )

    # PRE-APPROVAL JOIN REQUEST: show the sponsor task, but leave approval to an admin.
    if ctx.args and ctx.args[0].startswith("verify_"):
        token = ctx.args[0][7:]
        with connect() as conn:
            row = conn.execute(
                "SELECT user_id, approved FROM join_verifications WHERE token=?",
                (token,)
            ).fetchone()

        if not row or int(row["user_id"]) != tg_user.id:
            await update.message.reply_text(
                "This task link is invalid. Please use the button sent with your join request."
            )
            return
        if row["approved"]:
            await update.message.reply_text("Your join request has already been approved. Welcome!")
            return

        with connect() as conn:
            conn.execute(
                "UPDATE join_verifications SET started=1 WHERE token=? AND user_id=? AND approved=0",
                (token, tg_user.id)
            )
            paid = conn.execute(
                "SELECT stars FROM join_verification_payments WHERE token=? AND user_id=?",
                (token, tg_user.id)
            ).fetchone()
        if paid:
            await update.message.reply_text(
                "✅ Your 50 Telegram Stars community security verification is complete.\n\n"
                "Thank you. Your access request will now be processed."
            )
            return
        await ctx.bot.send_invoice(
            chat_id=tg_user.id,
            title="Community Security Verification",
            description="🛡️ SECURITY VERIFICATION. Scam Reporting: Telegram News: @telegram — The only official news release channel set by the teams to help reduce spam, fake accounts and fraudulent activity.",
            payload=f"joinfee:{token}:50",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(label="Community Security Verification", amount=50)],
            need_name=False, need_phone_number=False, need_email=False,
            need_shipping_address=False, is_flexible=False
        )
        # Start the reminder clock only after the 50-Star invoice has been sent.
        due_at = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
        with connect() as conn:
            conn.execute(
                "INSERT INTO join_verification_reminders(token,user_id,due_at,sent) "
                "VALUES(?,?,?,0) ON CONFLICT(token) DO NOTHING",
                (token, tg_user.id, due_at)
            )
        return

    # PRIVATE WELCOME LINK FOR AN APPROVED CHANNEL/GROUP MEMBER
    if ctx.args and ctx.args[0].startswith("welcome_"):
        token = ctx.args[0][8:]
        with connect() as conn:
            row = conn.execute(
                "SELECT user_id, used FROM welcome_tokens WHERE token=?",
                (token,)
            ).fetchone()
            if row and int(row["user_id"]) == tg_user.id and not row["used"]:
                conn.execute(
                    "UPDATE welcome_tokens SET used=1 WHERE token=? AND used=0",
                    (token,)
                )
                await update.message.reply_text(get_join_welcome_message())
                logging.info(
                    "Sent private join welcome through personal link: user_id=%s",
                    tg_user.id
                )
            else:
                await update.message.reply_text(
                    "This welcome link is invalid, expired, or has already been used."
                )
            return

    # The public Start button uses the deep-link parameter "launch".
    # Treat it exactly like a normal /start and clear any stale input state.
    if ctx.args and ctx.args[0] == "launch":
        ctx.user_data.pop("mode", None)

    # REFERRAL SYSTEM

    if ctx.args and ctx.args[0].startswith("ref_"):

        try:

            referrer = int(ctx.args[0][4:])

            if referrer != tg_user.id:

                with connect() as conn:

                    current = conn.execute(
                        "SELECT ref_by FROM users WHERE id=?",
                        (tg_user.id,)
                    ).fetchone()

                    exists = conn.execute(
                        "SELECT id FROM users WHERE id=?",
                        (referrer,)
                    ).fetchone()

                    if current and not current["ref_by"] and exists:

                        conn.execute(
                            "UPDATE users SET ref_by=? WHERE id=?",
                            (referrer, tg_user.id)
                        )

                        conn.execute(
                            "UPDATE users SET referrals=referrals+1 WHERE id=?",
                            (referrer,)
                        )

        except ValueError:

            pass

    if not is_admin(tg_user.id) and await show_mgram_tasks(update.message, tg_user):
        return

    user = get_user(tg_user.id)

    balance = Decimal(user["balance"])

    earned, locked, available, _ = stars_dashboard_data(tg_user.id)
    await update.message.reply_text(
        "👋 Welcome to TON/GRAM Exchange!\n\n"
        f"⭐ Total Stars earned: {earned:,}\n"
        f"🔒 Locked Stars: {locked:,}\n"
        f"✅ Available Stars: {available:,}\n\n"
        "⭐ Earn more Telegram Stars from sponsored social-media tasks.\n"
        "💱 Buy & Sell Telegram Stars.\n"
        "👇 Choose an option below:",
        reply_markup=main_menu(tg_user.id)
    )


# ADMIN COMMAND

def admin_panel_keyboard():
    """Consistent, compact admin navigation used by /admin and all admin back buttons."""
    return grid_keyboard([
        [InlineKeyboardButton("📥 Pending Orders", callback_data="admin_pending"),
         InlineKeyboardButton("💰 Manage Prices", callback_data="admin_prices")],
        [InlineKeyboardButton("📊 Bot Statistics", callback_data="admin_stats"),
         InlineKeyboardButton("👥 Live User Stats", callback_data="admin_user_stats")],
        [InlineKeyboardButton("📡 Channels & Groups", callback_data="admin_chat_stats")],
        [InlineKeyboardButton("🔎 Check Configured Chats", callback_data="admin_chatcheck")],
        [InlineKeyboardButton("🧾 Transactions", callback_data="admin_transactions"),
         InlineKeyboardButton("📈 Button Analytics", callback_data="admin_button_analytics")],
        [InlineKeyboardButton("📢 Broadcast", callback_data="admin_broadcast"),
         InlineKeyboardButton("⭐ Add Vouch", callback_data="admin_vouch")],
        [InlineKeyboardButton("🛡️ Join Verification", callback_data="admin_join_verification"),
         InlineKeyboardButton("📋 Manage Tasks", callback_data="admin_tasks")],
        [InlineKeyboardButton("⭐ Stars Management", callback_data="admin_stars_home")],
        [InlineKeyboardButton("💬 Private Messaging", callback_data="admin_private_messages")],
        [InlineKeyboardButton("📋 Manage Star Tasks", callback_data="admin_star_tasks")],
        [InlineKeyboardButton("🏠 Main Menu", callback_data="menu")]
    ])


async def chatcheck_command(update, ctx):
    """Privately inspect configured Telegram chats using the bot's own API access."""
    user = update.effective_user
    if not user or not is_admin(user.id):
        await update.effective_message.reply_text("⛔ Admin access only.")
        return

    bot_user = await ctx.bot.get_me()
    lines = ["🔎 TELEGRAM CHAT ACCESS CHECK", ""]
    for chat_id in sorted(ALL_TON_GRAM_CHAT_IDS):
        try:
            chat = await ctx.bot.get_chat(chat_id)
            try:
                member = await ctx.bot.get_chat_member(chat_id, bot_user.id)
                status = member.status
            except Exception as exc:
                status = f"Could not verify ({type(exc).__name__})"
            title = getattr(chat, "title", None) or getattr(chat, "full_name", None) or "No title returned"
            username = getattr(chat, "username", None)
            lines.extend([
                f"✅ {title}",
                f"ID: {chat.id}",
                f"Type: {chat.type}",
                f"Username: @{username}" if username else "Username: private / not set",
                f"Bot status: {status}",
                ""
            ])
        except Exception as exc:
            lines.extend([
                f"❌ Chat ID: {chat_id}",
                f"Telegram lookup failed: {type(exc).__name__}: {str(exc)[:180]}",
                ""
            ])

    await update.effective_message.reply_text("\n".join(lines))


async def admin_command(update, ctx):

    if not is_admin(update.effective_user.id):

        await update.message.reply_text(
            "⛔ Admin access only."
        )

        return

    keyboard = admin_panel_keyboard()

    await update.message.reply_text(
        "🛠️ TON/GRAM EXCHANGE ADMIN PANEL",
        reply_markup=keyboard
    )


# MY ORDERS COMMAND

async def orders_command(update, ctx):

    uid = update.effective_user.id

    ensure_user(update.effective_user)

    with connect() as conn:

        rows = conn.execute(

            """
            SELECT * FROM orders
            WHERE user_id=?
            ORDER BY id DESC
            LIMIT 10
            """,

            (uid,)

        ).fetchall()

    if not rows:

        await update.message.reply_text(
            "You have no orders yet.",
            reply_markup=back_menu()
        )

        return

    message = "🕒 YOUR ORDERS\n\n"

    for o in rows:

        message += (
            f"#{o['id']} — {o['kind']}\n"
            f"Details: {o['details']}\n"
            f"Status: {o['status']}\n\n"
        )

    await update.message.reply_text(
        message,
        reply_markup=back_menu()
    )


# ADMIN TRANSACTION HISTORY COMMAND

async def transactions_command(update, ctx):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin access only.")
        return

    with connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE UPPER(COALESCE(status,'')) IN ('PENDING','PAID')"
        ).fetchone()[0]
        approved = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE UPPER(COALESCE(status,'')) IN ('APPROVED','COMPLETED','SUCCESS')"
        ).fetchone()[0]
        rejected = conn.execute(
            "SELECT COUNT(*) FROM orders WHERE UPPER(COALESCE(status,'')) IN ('REJECTED','FAILED','CANCELLED')"
        ).fetchone()[0]
        rows = conn.execute(
            """
            SELECT o.id, o.user_id, o.kind, o.details, o.amount, o.status,
                   o.reference, o.created, COALESCE(u.username, '') AS username
            FROM orders o
            LEFT JOIN users u ON u.id=o.user_id
            ORDER BY o.id DESC
            LIMIT 12
            """
        ).fetchall()

    lines = [
        "📊 TON/GRAM EXCHANGE TRANSACTIONS",
        "━━━━━━━━━━━━━━━━━━",
        f"📦 Total orders: {total}",
        f"⏳ Pending / paid: {pending}",
        f"✅ Approved / completed: {approved}",
        f"❌ Rejected / failed: {rejected}",
        "",
        "🧾 LATEST TRANSACTIONS"
    ]
    if not rows:
        lines.append("No transactions have been recorded yet.")
    else:
        for order in rows:
            username = "@" + order["username"] if order["username"] else "No username"
            reference = order["reference"] or "Not provided"
            created = order["created"] or "Date unavailable"
            lines.extend([
                "",
                f"#{order['id']} — {order['kind'] or 'ORDER'}",
                f"User: {username} (ID: {order['user_id']})",
                f"Details: {order['details'] or '—'}",
                f"Amount: {order['amount'] or '—'}",
                f"Status: {order['status'] or 'UNKNOWN'}",
                f"Reference: {reference}",
                f"Date: {created}"
            ])

    lines.extend(["", "🔄 Run /transactions again to refresh."])
    await update.effective_message.reply_text("\n".join(lines))




# CUSTOMER SUPPORT COMMAND

async def support_command(update, ctx):
    username = SUPPORT.lstrip("@")
    await update.effective_message.reply_text(
        "🆘 CUSTOMER SUPPORT\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Need help? Tap the button below to chat with our support team.",
        reply_markup=grid_keyboard([
            [InlineKeyboardButton(
                "💬 CONTACT CUSTOMER SUPPORT",
                url=f"https://t.me/{username}"
            )]
        ])
    )


# HELP COMMAND

async def help_command(update, ctx):

    await update.message.reply_text(

        "📖 HELP\n\n"
        "/start - Open shop\n"
        "/orders - View orders\n"
        "/help - Help information\n"
        "/support - Contact customer support"

  )
  # ==========================================
# PART 3: BUTTON HANDLER AND APP FEATURES
# ==========================================

from telegram.error import BadRequest


async def safe_answer(query, text=None, show_alert=False):
    """Answer a callback once; ignore the harmless already-answered response."""
    try:
        await query.answer(text=text, show_alert=show_alert)
    except BadRequest:
        pass


async def safe_edit(query, text, reply_markup=None):
    """Edit a screen and ensure it always has a route back to its parent menu."""
    await safe_answer(query)

    # Add a contextual Back button to every inline screen that does not
    # already provide one. Admin workflows return to the admin control
    # centre; customer workflows return to the customer main menu.
    callback = str(getattr(query, "data", "") or "")
    admin_screen = (
        callback.startswith(("admin_", "price_", "sell_rate", "task_add",
                             "task_delete:", "task_proof_", "task_withdraw_",
                             "admin_star_", "approve:", "reject:", "view:"))
        or callback in {"admin_home", "admin_panel"}
    )
    back_callback = "admin_home" if admin_screen else "menu"
    back_label = "⬅️ Admin Panel" if admin_screen else "⬅️ Main Menu"

    if reply_markup is None:
        reply_markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton(back_label, callback_data=back_callback)]]
        )
    elif isinstance(reply_markup, InlineKeyboardMarkup):
        rows = [list(row) for row in reply_markup.inline_keyboard]
        has_back = any(
            getattr(button, "callback_data", None) in
            {"back", "menu", "admin_home", "admin_panel"}
            for row in rows for button in row
        )
        if not has_back:
            rows.append([InlineKeyboardButton(back_label, callback_data=back_callback)])
            reply_markup = InlineKeyboardMarkup(rows)

    try:
        await query.edit_message_text(text=text, reply_markup=reply_markup)
    except BadRequest:
        pass


async def button_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    # Any button interaction means the user has moved on; don't let the
    # delayed welcome transition overwrite the screen they selected.
    pending_welcome_task = ctx.user_data.pop("welcome_transition_task", None)
    if pending_welcome_task and not pending_welcome_task.done():
        pending_welcome_task.cancel()

    query = update.callback_query

    uid = query.from_user.id
    data = query.data

    ensure_user(query.from_user)

    # MGRAM task verification callbacks are handled before the normal menu.
    if data == "mgram:check":
        result = await mgram_api("/tasks/check", mgram_user_payload(query.from_user))
        if result.get("_mgram_error"):
            await safe_answer(query, "Couldn't verify right now. Please try again.", show_alert=True)
            await query.message.reply_text("⚠️ Couldn't verify your sponsor tasks right now. Please try again.")
        elif result.get("skip"):
            await safe_answer(query, "All sponsor tasks are completed.")
            await query.edit_message_text(
                "✅ <b>All sponsor tasks completed!</b>\n\n"
                "Your access to TON/GRAM Exchange is now open. Welcome! 🎉",
                parse_mode="HTML",
                reply_markup=main_menu(uid),
            )
        else:
            tasks = result.get("tasks", []) or []
            has_pending_links = any(
                isinstance(task, dict)
                and isinstance(task.get("link"), str)
                and task.get("link", "").startswith("https://")
                and task.get("status", "pending") == "pending"
                for task in tasks
            )
            if not has_pending_links:
                await safe_answer(query, "Couldn't verify. Please try again.", show_alert=True)
                await query.edit_message_text("⚠️ Couldn't verify your sponsor tasks. Please try again.")
            else:
                await safe_answer(query, "Some sponsor tasks are still incomplete.", show_alert=True)
                await query.edit_message_text(
                    mgram_task_text(result),
                    reply_markup=mgram_task_keyboard(result),
                    disable_web_page_preview=True,
                )
        return

    if data == "mgram:continue":
        result = await mgram_api("/tasks", mgram_user_payload(query.from_user))
        if result.get("_mgram_error"):
            await safe_answer(query, "Couldn't verify right now. Please try again.", show_alert=True)
        elif not result.get("skip", True):
            await safe_answer(query)
            await query.edit_message_text(
                mgram_task_text(result),
                reply_markup=mgram_task_keyboard(result),
                disable_web_page_preview=True,
            )
        else:
            await safe_answer(query)
            await query.edit_message_text(
                "👋 Welcome to TON/GRAM Exchange!\n\n"
                "🎮 PLAY GAMES • 📋 COMPLETE TASKS • 💵 EARN REWARDS\n"
                "━━━━━━━━━━━━━━━━━━\n"
                "Choose an option below to continue.",
                reply_markup=main_menu(uid),
            )
        return

    # Keep admin controls and existing join-verification callbacks working.
    allowed_during_sponsor_gate = (
        data == "stars_dashboard"
        or data == "stars_leaderboard"
        or data == "stars_task_list"
        or data.startswith("stars_task_submit:")
        or data in ("stars_withdraw_info", "stars_withdraw_confirm")
    )
    if not is_admin(uid) and not data.startswith("join_verify:") and not allowed_during_sponsor_gate:
        await safe_answer(query)
        if await show_mgram_tasks(query.message, query.from_user, quiet_if_ready=True):
            return

    if data.startswith("buycountry_page:"):
        page = max(0, int(data.split(":", 1)[1]))
        await safe_edit(
            query,
            "🌍 SELECT YOUR COUNTRY\\n━━━━━━━━━━━━━━━━━━\\n"
            "Choose your country from the list below:",
            bank_country_keyboard(page)
        )
        return

    if data == "buycountry_comingsoon":
        username = SUPPORT.lstrip("@")
        await safe_edit(
            query,
            "🌍 OTHER COUNTRIES — COMING SOON\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "Bank transfer service is not available in some countries yet. "
            "We are working to add more countries.\n\n"
            "🆘 NEED HELP?\n"
            f"Message our customer service team: @{username}",
            grid_keyboard([
                [InlineKeyboardButton("💬 Message Customer Service", url=f"https://t.me/{username}")],
                [InlineKeyboardButton("⬅️ Back to Countries", callback_data="buycountry_page:0")]
            ])
        )
        return

    if data.startswith("buycountry:"):
        index = int(data.split(":", 1)[1])
        if index < 0 or index >= len(BANK_TRANSFER_COUNTRIES):
            await safe_answer(query, "Invalid country selection. Please try again.", show_alert=True)
            return
        country = BANK_TRANSFER_COUNTRIES[index]
        pending = ctx.user_data.get("pending_purchase")
        if not pending or pending.get("kind") != "BUY_STARS":
            await safe_answer(query, "Please select a Buy Stars package first.", show_alert=True)
            return

        # The only bank account currently available is a Nigerian NGN account.
        # Do not show foreign-currency quotes that cannot be paid directly.
        if country.strip().upper() != "NIGERIA":
            username = SUPPORT.lstrip("@")
            await safe_answer(query, f"{country} bank transfer is coming soon.")
            await query.message.reply_text(
                f"🌍 BANK TRANSFER FOR {country} — COMING SOON\n"
                "━━━━━━━━━━━━━━━━━━\n\n"
                "Bank transfer is currently available for Nigeria only. "
                "We are working to add your country.\n\n"
                "🆘 NEED HELP?\n"
                f"Message our customer service team: @{username}",
                reply_markup=grid_keyboard([
                    [InlineKeyboardButton("💬 Message Customer Service", url=f"https://t.me/{username}")],
                    [InlineKeyboardButton("🌍 Choose Another Country", callback_data="buycountry_page:0")]
                ])
            )
            return

        await safe_answer(query, f"Selected: {country}")
        try:
            currency = await asyncio.to_thread(get_country_currency, country)
            fx_rate = await asyncio.to_thread(get_usd_fx_rate, currency)
            usd_amount = Decimal(str(pending["amount"]))
            if fx_rate <= 0 or usd_amount <= 0:
                raise ValueError("Invalid amount or exchange rate")
            decimals = 0 if currency in {"JPY", "KRW", "VND", "CLP", "PYG", "UGX", "RWF", "XAF", "XOF"} else 2
            local_amount = (usd_amount * fx_rate).quantize(Decimal("1") if decimals == 0 else Decimal("0.01"))
        except Exception:
            logging.exception("Could not calculate bank transfer quote for selected country %s", country)
            username = SUPPORT.lstrip("@")
            await query.message.reply_text(
                f"🌍 BANK TRANSFER FOR {country} — COMING SOON\n"
                "━━━━━━━━━━━━━━━━━━\n\n"
                "We can't provide a reliable live exchange rate for this country right now. "
                "Bank transfer service for this country is coming soon.\n\n"
                "🆘 NEED HELP?\n"
                f"Message our customer service team: @{username}",
                reply_markup=grid_keyboard([
                    [InlineKeyboardButton("💬 Message Customer Service", url=f"https://t.me/{username}")],
                    [InlineKeyboardButton("🌍 Choose Another Country", callback_data="buycountry_page:0")]
                ])
            )
            return

        order_details = f"{pending['details']} | Bank transfer: {local_amount:,.{decimals}f} {currency} | Country: {country}"
        oid = create_order(uid, pending["kind"], order_details, pending["amount"])
        with connect() as db:
            db.execute(
                "UPDATE orders SET reference=? WHERE id=? AND user_id=?",
                (f"PAYMENT:BANK_TRANSFER_PENDING:{currency}:{local_amount}:{fx_rate}", oid, uid)
            )
        ctx.user_data.pop("pending_purchase", None)
        ctx.user_data.pop("mode", None)
        ctx.user_data["bank_payment_order_id"] = oid
        ctx.user_data["mode"] = "bank_payment_reference"

        await query.message.reply_text(
            "🏦 BANK TRANSFER PAYMENT\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "📦 ORDER INFORMATION\n"
            f"Order: #{oid}\n"
            f"Item: {pending['details']}\n\n"
            "💳 PAYMENT SUMMARY\n"
            f"Amount to pay: {local_amount:,.{decimals}f} {currency}\n"
            f"USD price: ${usd_amount:.2f}\n"
            f"Live indicative rate: 1 USD = {fx_rate} {currency}\n\n"
            "🏦 BANK DETAILS\n"
            "Account name: Openhub\n"
            "Bank: Kuda\n"
            "Account number: 3003661489\n\n"
            "⚠️ IMPORTANT\n"
            "Kuda is a Nigerian NGN account. If your selected currency is not NGN, "
            "use a service that converts your payment to NGN before it reaches this account.\n\n"
            "📩 NEXT STEP\n"
            "After transferring, send your transaction reference here. "
            "Admin verification is manual.",
            reply_markup=grid_keyboard([
                [InlineKeyboardButton("📋 Copy Account Number", copy_text=CopyTextButton(text="3003661489"))],
                [InlineKeyboardButton("❌ Cancel", callback_data="back")]
            ])
        )
        return

    # Record every inline-button click from customers (never count admins).
    if not is_admin(uid):
        try:
            clicked_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            with connect() as db:
                db.execute(
                    "INSERT INTO button_clicks(user_id, callback_data, clicked_at) VALUES(?,?,?)",
                    (uid, str(data or "unknown")[:128], clicked_at)
                )
            logging.info("Recorded customer button click: user_id=%s callback=%s", uid, str(data or "unknown")[:128])
        except Exception:
            logging.exception("Could not record button usage analytics")

    if data == "admin_transactions":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        await safe_answer(query)
        await transactions_command(update, ctx)
        return

    # GAME CENTRE
    if data == "games_home":
        await safe_edit(
            query,
            "⭐ STARS REWARDS\\n\\n"
            "The old USDT Game Centre has been retired. Open Stars Rewards for sponsored tasks and Telegram Stars earnings.",
            grid_keyboard([[InlineKeyboardButton("⭐ STARS REWARDS", callback_data="stars_dashboard")],
                           [InlineKeyboardButton("⬅️ Main Menu", callback_data="menu")]])
        )
        return

    if data == "game_number":
        import random
        ctx.user_data["game_number_target"] = random.randint(1,5)
        ctx.user_data["mode"] = "game_number_guess"
        await safe_edit(query,"🎯 LUCKY NUMBER\\n\\nGuess a number from 1 to 5. A correct guess earns $0.10 USDT, added to your Task Rewards balance.")
        return

    if data == "game_quiz":
        today = date.today().isoformat()
        with connect() as db:
            used = db.execute("SELECT 1 FROM game_daily WHERE user_id=? AND play_date=? AND game='quiz'",(uid,today)).fetchone()
        if used:
            await safe_answer(query, "Today's quiz attempt has already been used.",show_alert=True)
            return
        ctx.user_data.pop("mode", None)
        quiz_text = (
            "🧠 TON/GRAM DAILY QUIZ\\n"
            "━━━━━━━━━━━━━━━━━━\\n"
            "🏆  DAILY CHALLENGE\\n\\n"
            "Which network is the TON blockchain associated with?\\n\\n"
            "Choose your answer below.\\n"
            "━━━━━━━━━━━━━━━━━━\\n"
            "🎁 REWARDS\\n"
            "💵 $0.05 USDT\\n\\n"
            "⏳ One attempt per day.\\n"
            "⚠️ Your attempt is used as soon as you answer."
        )
        quiz_keyboard = grid_keyboard([
            [InlineKeyboardButton("A  ·  Ethereum", callback_data="game_quiz_answer:a")],
            [InlineKeyboardButton("B  ·  Telegram", callback_data="game_quiz_answer:b")],
            [InlineKeyboardButton("C  ·  Bitcoin", callback_data="game_quiz_answer:c")],
            [InlineKeyboardButton("⬅️ Game Centre", callback_data="games_home")]
        ])
        await safe_edit(query, quiz_text, quiz_keyboard)
        return

    if data.startswith("game_quiz_answer:"):
        answer = data.split(":", 1)[1].lower()
        if answer not in ("a", "b", "c"):
            await safe_answer(query, "Invalid answer.", show_alert=True)
            return
        today = date.today().isoformat()
        now = datetime.utcnow().isoformat()
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute(
                "INSERT OR IGNORE INTO game_daily(user_id,play_date,game) VALUES(?,?,?)",
                (uid, today, "quiz")
            )
            if cur.rowcount:
                db.execute(
                    "INSERT OR IGNORE INTO game_profiles(user_id,points,games_played,updated) VALUES(?,0,0,?)",
                    (uid, now)
                )
                if answer == "b":
                    db.execute(
                        "UPDATE game_profiles SET cash_earned=printf('%.2f',CAST(cash_earned AS REAL)+0.05),games_played=games_played+1,updated=? WHERE user_id=?",
                        (now, uid)
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO task_rewards(user_id,balance,earned_total) VALUES(?,?,?)",
                        (uid, "0.00", "0.00")
                    )
                    db.execute(
                        "UPDATE task_rewards SET balance=printf('%.2f',CAST(balance AS REAL)+0.05),earned_total=printf('%.2f',CAST(earned_total AS REAL)+0.05) WHERE user_id=?",
                        (uid,)
                    )
                else:
                    db.execute(
                        "UPDATE game_profiles SET games_played=games_played+1,updated=? WHERE user_id=?",
                        (now, uid)
                    )
        if not cur.rowcount:
            await safe_answer(query, "Today's quiz attempt has already been used.", show_alert=True)
            return
        if answer == "b":
            result_text = (
                "🎉 CORRECT ANSWER!\\n"
                "━━━━━━━━━━━━━━━━━━\\n"
                "You got it right — TON is associated with Telegram.\\n\\n"
                "🏆 REWARDS EARNED\\n"
                "💵 +$0.05 USDT\\n\\n"
                "Your USDT reward has been added to your rewards balance. "
                "Withdrawals start at $5 and are manually reviewed."
            )
        else:
            result_text = (
                "❌ NOT QUITE!\\n"
                "━━━━━━━━━━━━━━━━━━\\n"
                "The correct answer was B · Telegram.\\n\\n"
                "Your daily attempt has been used. Come back tomorrow for another challenge!"
            )
        await safe_edit(query, result_text, grid_keyboard([
            [InlineKeyboardButton("💵 View Rewards", callback_data="rewards_dashboard")],
            [InlineKeyboardButton("🎮 Game Centre", callback_data="games_home")],
            [InlineKeyboardButton("🏠 Main Menu", callback_data="back")]
        ]))
        return

    if data == "game_spin":
        import random
        today = date.today().isoformat()
        with connect() as db:
            used = db.execute("SELECT 1 FROM game_daily WHERE user_id=? AND play_date=? AND game='spin'",(uid,today)).fetchone()
            if used:
                await safe_answer(query, "Your daily spin has already been used.",show_alert=True)
                return
            reward = Decimal(random.choice(["0.00","0.05","0.10","0.15","0.20"]))
            now = datetime.utcnow().isoformat()
            db.execute("INSERT INTO game_daily(user_id,play_date,game) VALUES(?,?,?)",(uid,today,"spin"))
            db.execute("INSERT OR IGNORE INTO game_profiles(user_id,points,games_played,updated) VALUES(?,0,0,?)",(uid,now))
            db.execute("UPDATE game_profiles SET cash_earned=printf('%.2f',CAST(cash_earned AS REAL)+?),games_played=games_played+1,updated=? WHERE user_id=?",(str(reward),now,uid))
            if reward > 0:
                db.execute("INSERT OR IGNORE INTO task_rewards(user_id,balance,earned_total) VALUES(?,?,?)",(uid,"0.00","0.00"))
                db.execute("UPDATE task_rewards SET balance=printf('%.2f',CAST(balance AS REAL)+?),earned_total=printf('%.2f',CAST(earned_total AS REAL)+?) WHERE user_id=?",(str(reward),str(reward),uid))
        spin_message = f"🎡 SPIN COMPLETE!\\n\\nYou won ${reward:.2f} USDT."
        if reward > 0:
            spin_message += " Your reward has been added to your Task Rewards balance."
        else:
            spin_message += " No USDT was added this time. Try again tomorrow."
        await safe_edit(query,spin_message,grid_keyboard([[InlineKeyboardButton("🎮 Game Centre",callback_data="games_home")],[InlineKeyboardButton("💵 View Rewards",callback_data="rewards_dashboard")]]))
        return

    if data == "game_leaderboard":
        admin_view = is_admin(uid)
        with connect() as db:
            all_rows = db.execute(
                "SELECT g.user_id,COALESCE(tr.balance,'0.00') AS balance,u.username FROM game_profiles g LEFT JOIN users u ON u.id=g.user_id LEFT JOIN task_rewards tr ON tr.user_id=g.user_id ORDER BY CAST(COALESCE(tr.balance,'0.00') AS REAL) DESC,g.user_id ASC"
            ).fetchall()

        lines = ["🏆 GAME LEADERBOARD"]
        if admin_view:
            lines.append("👑 Admin view — all player usernames are visible.")
        else:
            lines.append("🔒 Other players' usernames are hidden. Only you can see your own username.")

        if all_rows:
            my_rank = next((i for i, row in enumerate(all_rows, 1) if int(row["user_id"]) == int(uid)), None)
            display_rows = all_rows if admin_view else all_rows[:10]

            for rank, row in enumerate(display_rows, 1):
                if admin_view:
                    name = "@" + row["username"] if row["username"] else f"User {row['user_id']}"
                elif int(row["user_id"]) == int(uid):
                    name = "@" + row["username"] if row["username"] else "You"
                else:
                    name = f"Player {rank}"
                lines.append(f"{rank}. {name} — ${Decimal(row['balance']):.2f} USDT available")

            if not admin_view and my_rank and my_rank > 10:
                my_row = all_rows[my_rank - 1]
                lines.append(f"Your position: #{my_rank} — ${Decimal(my_row['balance']):.2f} USDT available")
        else:
            lines.append("No players yet. Be the first!")

        await safe_edit(query, "\n\n".join(lines), grid_keyboard([[InlineKeyboardButton("🎮 Game Centre", callback_data="games_home")]]))
        return

    if data == "admin_games":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.",show_alert=True)
            return
        with connect() as db:
            players=db.execute("SELECT COUNT(*) FROM game_profiles").fetchone()[0]
            game_paid=db.execute("SELECT COALESCE(SUM(CAST(cash_earned AS REAL)),0) FROM game_profiles").fetchone()[0]
            plays=db.execute("SELECT COALESCE(SUM(games_played),0) FROM game_profiles").fetchone()[0]
            cash=db.execute("SELECT COALESCE(SUM(CAST(balance AS REAL)),0) FROM task_rewards").fetchone()[0]
            pending=db.execute("SELECT COUNT(*) FROM task_withdrawals WHERE status='PENDING'").fetchone()[0]
        message = (
            "🎮 GAME CENTRE ADMIN\\n"
            "━━━━━━━━━━━━━━━━━━\\n\\n"
            "👥 PLAYER ACTIVITY\\n"
            f"Players: {players}\\n"
            f"Games played: {plays}\\n\\n"
            "💰 REWARD SUMMARY\\n"
            f"Game rewards earned: ${game_paid:.2f} USDT\\n"
            f"Combined Task Rewards balance: ${cash:.2f} USDT\\n"
            f"Pending withdrawals: {pending}\\n\\n"
            "🎁 GAME PAYOUTS\\n"
            "Lucky Number: $0.10 per correct guess\\n"
            "Daily Quiz: $0.05 per correct answer\\n"
            "Daily Spin: $0.00 / $0.05 / $0.10 / $0.15 / $0.20\\n\\n"
            "━━━━━━━━━━━━━━━━━━\\n"
            "Game rewards are added to Task Rewards.\\n"
            "Withdrawals are reviewed and approved by an admin."
        )
        await safe_edit(query, message,
            grid_keyboard([[InlineKeyboardButton("💸 Review Withdrawals",callback_data="admin_task_withdrawals")],[InlineKeyboardButton("🔄 Refresh",callback_data="admin_games")],[InlineKeyboardButton("⬅️ Admin Panel",callback_data="admin_home")]]))
        return

    if data == "admin_stars_home":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        await safe_edit(
            query,
            "⭐ TELEGRAM STARS MANAGEMENT\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "Manage Stars received by TON/GRAM Exchange.\n\n"
            "Choose an option:",
            grid_keyboard([
                [InlineKeyboardButton("💰 View Stars Balance", callback_data="admin_stars_balance")],
                [InlineKeyboardButton("📊 Transaction History", callback_data="admin_stars_history")],
                [InlineKeyboardButton("🛡️ 50⭐ Join Fee Records", callback_data="admin_join_fee_stars")],
                [InlineKeyboardButton("💸 Withdrawal Guide", callback_data="admin_stars_withdrawal")],
                [InlineKeyboardButton("🔄 Refresh Balance", callback_data="admin_stars_balance")],
                [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_panel")]
            ])
        )
        return

    if data == "admin_stars_history":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        try:
            result = await ctx.bot.get_star_transactions(offset=0, limit=10)
            transactions = getattr(result, "transactions", []) or []
            if not transactions:
                history_text = "📊 No Stars transactions were returned."
            else:
                lines = []
                for tx in transactions[:10]:
                    tx_date = getattr(tx, "date", None)
                    date_text = tx_date.strftime("%Y-%m-%d %H:%M") if hasattr(tx_date, "strftime") else str(tx_date or "Date unavailable")
                    source = getattr(tx, "source", None)
                    source_user = getattr(source, "user", None) if source else None
                    who = f"User {source_user.id}" if source_user else "Telegram Stars transaction"
                    lines.append(f"• {getattr(tx, 'amount', '?')} XTR — {date_text}\n  {who}")
                history_text = "\n\n".join(lines)
            await safe_edit(
                query,
                "📊 RECENT STARS TRANSACTIONS\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"{history_text}",
                grid_keyboard([
                    [InlineKeyboardButton("🔄 Refresh History", callback_data="admin_stars_history")],
                    [InlineKeyboardButton("⬅️ Stars Management", callback_data="admin_stars_home")]
                ])
            )
        except Exception:
            logging.exception("Could not retrieve Telegram Stars transactions")
            await safe_edit(
                query,
                "⚠️ Transaction history is unavailable right now. Please try again.",
                grid_keyboard([[InlineKeyboardButton("⬅️ Stars Management", callback_data="admin_stars_home")]])
            )
        return

    if data == "admin_join_fee_stars":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        try:
            with connect() as db:
                summary = db.execute(
                    "SELECT COUNT(*) AS payments, COALESCE(SUM(stars),0) AS total "
                    "FROM join_verification_payments"
                ).fetchone()
                records = db.execute(
                    "SELECT user_id, stars, paid_at FROM join_verification_payments "
                    "ORDER BY paid_at DESC LIMIT 20"
                ).fetchall()
            total_payments = int(summary["payments"] or 0)
            total_stars = int(summary["total"] or 0)
            if records:
                lines = []
                for row in records:
                    paid_at = str(row["paid_at"] or "Date unavailable").replace("T", " ")[:16]
                    lines.append(
                        f"• User {row['user_id']} — {row['stars']}⭐\n  {paid_at} UTC"
                    )
                record_text = "\n\n".join(lines)
            else:
                record_text = "No 50-Star join verification payments have been recorded yet."
            await safe_edit(
                query,
                "🛡️ 50-STAR JOIN VERIFICATION FEES\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"Successful payments: {total_payments}\n"
                f"Total received: {total_stars} Telegram Stars\n\n"
                "Recent payments (latest 20):\n"
                f"{record_text}",
                grid_keyboard([
                    [InlineKeyboardButton("🔄 Refresh", callback_data="admin_join_fee_stars")],
                    [InlineKeyboardButton("⬅️ Stars Management", callback_data="admin_stars_home")]
                ])
            )
        except Exception:
            logging.exception("Could not retrieve join verification Stars payments")
            await safe_edit(
                query,
                "⚠️ Join-fee payment records are unavailable right now.",
                grid_keyboard([[InlineKeyboardButton("⬅️ Stars Management", callback_data="admin_stars_home")]])
            )
        return

    if data == "admin_stars_withdrawal":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        await safe_edit(
            query,
            "💸 WITHDRAW BOT TELEGRAM STARS\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "Follow these steps using the Telegram account that OWNS this bot:\n\n"
            "1️⃣ Open this bot's profile in Telegram.\n"
            "2️⃣ Tap Edit.\n"
            "3️⃣ Tap Balance to open the bot's Stars balance.\n"
            "4️⃣ Check Available Balance, then tap Withdraw if Telegram makes it available.\n"
            "5️⃣ Complete Telegram's security check. Telegram will open a one-time Fragment page.\n"
            "6️⃣ Enter your TON wallet address on Fragment and confirm.\n\n"
            "⭐ Usually, Stars become withdrawable 21 days after they are earned, and the minimum is 1,000 eligible Stars. Telegram decides the actual available amount and eligibility.\n\n"
            "🔐 Never send your Telegram password or 2-step verification code to this bot or anyone else. Only the bot owner can withdraw. This panel cannot create the private Fragment link.",
            grid_keyboard([
                [InlineKeyboardButton("🤖 Open TON/GRAM Bot Profile", url="https://t.me/tonGramExchangebot")],
                [InlineKeyboardButton("🔄 Check Stars Balance", callback_data="admin_stars_balance")],
                [InlineKeyboardButton("⬅️ Stars Management", callback_data="admin_stars_home")]
            ])
        )
        return

    if data == "admin_stars_balance":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        try:
            balance = await ctx.bot.get_my_star_balance()
            amount = getattr(balance, "amount", balance)
            nanostar_amount = getattr(balance, "nanostar_amount", 0) or 0
            if nanostar_amount:
                stars_text = f"{amount + nanostar_amount / 1_000_000_000:.9f}".rstrip("0").rstrip(".")
            else:
                stars_text = str(amount)
            await safe_edit(
                query,
                "⭐ BOT TELEGRAM STARS BALANCE\\n\\n"
                f"Available Stars: {stars_text} XTR\\n\\n"
                "This is the Stars balance held by this bot, not your personal Telegram balance.",
                grid_keyboard([
                    [InlineKeyboardButton("🔄 Refresh", callback_data="admin_stars_balance")],
                    [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_panel")]
                ])
            )
        except Exception:
            logging.exception("Could not retrieve the bot's Telegram Stars balance")
            await safe_edit(
                query,
                "⚠️ I couldn't retrieve the bot's Stars balance right now. Please try again later.",
                grid_keyboard([[InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_panel")]])
            )
        return

    if data == "admin_panel":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        await safe_edit(
            query,
            "🛠️ TON/GRAM EXCHANGE\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "👑 ADMIN CONTROL CENTRE\n\n"
            "Manage orders, payments, users, promotions and bot settings.\n"
            "Select a section below:",
            admin_panel_keyboard()
        )
        return

    # --------------------------------------
    # MAIN MENU
    # --------------------------------------

    if data in ("menu", "back"):
        ctx.user_data.clear()
        # Send a fresh main-menu message so the full button keyboard is always visible.
        try:
            await query.message.delete()
        except Exception:
            logging.warning("Could not delete the previous menu message for user %s", uid)
        user = get_user(uid)
        balance = Decimal(user["balance"]) if user else Decimal("0.00")
        await ctx.bot.send_message(
            chat_id=query.message.chat_id,
            text=(
                "👋 Welcome to Ton/Gram Exchange!\n\n"
                "⭐ Sell Stars\n"
                "⭐ Buy Stars\n"
                "💎 Premium\n"
                "🛡️ Escrow\n\n"
                f"Rate: ${get_sell_rate()} per Star\n"
                f"Your USDT Balance: ${balance:.2f}\n\n"
                "👇 Choose an option:"
            ),
            reply_markup=main_menu(uid)
        )
        return

    # --------------------------------------
    # BUY & SELL SUBMENU
    # --------------------------------------

    if data == "buy_sell_menu":
        await safe_edit(
            query,
            "💱 BUY & SELL\n━━━━━━━━━━━━━━━━━━\nChoose the service you need:",
            grid_keyboard([
                [InlineKeyboardButton("⭐ Buy Stars", callback_data="buy_menu"),
                 InlineKeyboardButton("⭐ Sell Stars", callback_data="sell_menu")],
                [InlineKeyboardButton("🕒 My Orders", callback_data="my_orders"),
                 InlineKeyboardButton("⬅️ Main Menu", callback_data="menu")]
            ])
        )
        return

    # --------------------------------------
    # MORE OPTIONS SUBMENU
    # --------------------------------------

    if data == "more_options":
        more_buttons = [
            [InlineKeyboardButton("👥 Referral", callback_data="referral"),
             InlineKeyboardButton("🕒 My Orders", callback_data="my_orders")],
            [InlineKeyboardButton("🛡️ Verification Help", callback_data="verification_menu"),
             InlineKeyboardButton("🛡️ Escrow", callback_data="escrow")],
            [InlineKeyboardButton("💬 Support", callback_data="support"),
             InlineKeyboardButton("📖 FAQ", callback_data="faq")],
            [InlineKeyboardButton("ℹ️ About Us", callback_data="about")],
        ]
        if is_admin(uid):
            more_buttons.append([InlineKeyboardButton("🔐 Admin Panel", callback_data="admin_panel")])
        more_buttons.append([InlineKeyboardButton("⬅️ Main Menu", callback_data="menu")])
        await safe_edit(
            query,
            "☰ MORE OPTIONS\n━━━━━━━━━━━━━━━━━━\nChoose another TON/GRAM Exchange feature:",
            grid_keyboard(more_buttons)
        )
        return

    # --------------------------------------
    # SELL STARS
    # --------------------------------------

    if data == "sell_menu":
        ctx.user_data["mode"] = "sell"
        await safe_edit(
            query,
            "⭐ SELL YOUR TELEGRAM STARS\n\n"
            "Enter the number of Telegram Stars you want to sell.\n\n"
            f"Rate: ${get_sell_rate()} per Star\n"
            f"Bonus: {BONUS * 100}% for orders of {BONUS_MIN} Stars or more.\n\n"
            "Send only the amount as a number."
        )
        return

    # --------------------------------------
    # LIVE TON PAYMENT LINK FROM BUY STARS
    if data == "buy_ton_wallet":
        pending = ctx.user_data.get("pending_purchase")
        if not pending or pending.get("kind") != "BUY_STARS":
            await safe_answer(query, "Please select a Buy Stars package first.", show_alert=True)
            return
        oid = create_order(uid, pending["kind"], pending["details"], pending["amount"])
        try:
            ton_usd, ton_amount, tonkeeper_link = await build_tonkeeper_payment(pending["amount"], oid)
        except Exception:
            logging.exception("Could not create live TON payment link")
            with connect() as db:
                db.execute(
                    "UPDATE orders SET status='CANCELLED', reference='PAYMENT:RATE_ERROR' WHERE id=? AND user_id=?",
                    (oid, uid)
                )
            await safe_answer(query, "Live TON price is temporarily unavailable. Please try again shortly.", show_alert=True)
            return
        with connect() as db:
            db.execute(
                "UPDATE orders SET reference=?, details=? WHERE id=? AND user_id=?",
                (
                    "PAYMENT:TON_PENDING:TON=" + str(ton_amount) + ":TON_USD=" + str(ton_usd),
                    pending["details"] + " | TON due: " + str(ton_amount) + " TON (rate locked at USD " + str(ton_usd) + "/TON)",
                    oid,
                    uid
                )
            )
        ctx.user_data.pop("pending_purchase", None)
        ctx.user_data["wallet_payment_order_id"] = oid
        await safe_edit(
            query,
            "💎 TONKEEPER WALLET PAYMENT\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            f"🧾 Order: #{oid}\n"
            f"⭐ Package: {pending['details']}\n"
            f"💵 Order value: USD {Decimal(pending['amount']):.2f}\n"
            f"📈 Live TON rate: USD {ton_usd:.4f}\n\n"
            f"💎 Send exactly: {ton_amount:.9f} TON\n"
            "💳 Tonkeeper receiving address:\n"
            f"{TON_RECEIVING_WALLET}\n\n"
            "1. Tap Open Tonkeeper below.\n"
            "2. Confirm the TON amount and complete the transfer.\n"
            "3. Return here and tap I've Paid.\n"
            "4. Send your transaction hash for admin verification.\n\n"
            "⚠️ Your order is not approved until an admin verifies the transfer.",
            grid_keyboard([
                [InlineKeyboardButton("💸 Open Tonkeeper", url=tonkeeper_link)],
                [InlineKeyboardButton("✅ I've Paid", callback_data=f"ton_paid:{oid}")],
                [InlineKeyboardButton("❌ Cancel", callback_data="back")]
            ])
        )
        return

    if data.startswith("ton_paid:"):
        try:
            oid = int(data.split(":", 1)[1])
        except (ValueError, IndexError):
            await safe_answer(query, "Invalid payment order.", show_alert=True)
            return
        order = get_order(oid)
        if (
            not order
            or int(order["user_id"]) != uid
            or str(order["status"]).upper() != "PENDING"
            or not str(order["reference"] or "").startswith("PAYMENT:TON_PENDING:")
        ):
            await safe_answer(query, "This TON payment order is not available.", show_alert=True)
            return
        ctx.user_data["wallet_payment_order_id"] = oid
        ctx.user_data["mode"] = "wallet_reference"
        await safe_answer(query, "Please submit your TON transaction hash.")
        await query.message.reply_text(
            f"✅ PAYMENT SUBMISSION — ORDER #{oid}\n\n"
            "Please send the TON transaction hash in this chat. "
            "Your payment will remain pending until an admin verifies it."
        )
        return

    if data == "buy_bank_transfer":
        pending = ctx.user_data.get("pending_purchase")
        if not pending or pending.get("kind") != "BUY_STARS":
            await safe_answer(query, "Please select a Buy Stars package first.", show_alert=True)
            return
        await safe_edit(
            query,
            "🌍 SELECT YOUR COUNTRY\\n━━━━━━━━━━━━━━━━━━\\n"
            "Choose your country from the list. I'll calculate the amount using the latest exchange rate.",
            bank_country_keyboard(0)
        )
        return

    # --------------------------------------
    # BUY STARS
    # --------------------------------------

    if data == "premium_menu":
        package_buttons = [
            [InlineKeyboardButton(f"💎 {name} — ${price:.2f} USDT", callback_data=f"premium_plan:{days}")]
            for name, price, days in (("3 Months", PREMIUM_PACKAGES["3 Months"], 90), ("6 Months", PREMIUM_PACKAGES["6 Months"], 180), ("12 Months", PREMIUM_PACKAGES["12 Months"], 365))
        ]
        await safe_edit(
            query,
            "💎 TELEGRAM PREMIUM SUBSCRIPTION\\n"
            "━━━━━━━━━━━━━━━━━━\\n\\n"
            "Choose your subscription duration.\\n\\n"
            "💳 Pay securely with Telegram Stars or TON through Tonkeeper.\\n"
            "Premium activates after Telegram confirms Stars payment or an admin verifies your TON transfer.",
            grid_keyboard(package_buttons + [[InlineKeyboardButton("⬅️ Back", callback_data="menu")]])
        )
        return

    if data.startswith("premium_plan:"):
        try:
            days = int(data.split(":", 1)[1])
            plan = {90: ("3 Months", PREMIUM_PACKAGES["3 Months"]), 180: ("6 Months", PREMIUM_PACKAGES["6 Months"]), 365: ("12 Months", PREMIUM_PACKAGES["12 Months"])}[days]
        except (ValueError, KeyError):
            await safe_answer(query, "Invalid Premium package.", show_alert=True)
            return
        name, price = plan
        ctx.user_data["premium_plan"] = {"days": days, "name": name, "amount": str(price)}
        await safe_edit(
            query,
            f"💎 {name.upper()} PREMIUM\\n"
            "━━━━━━━━━━━━━━━━━━\\n\\n"
            f"Price: ${price:.2f} USDT\\nChoose your payment method:",
            grid_keyboard([
                [InlineKeyboardButton("⭐ Pay with Telegram Stars", callback_data="premium_subscribe:stars")],
                [InlineKeyboardButton("💎 Pay with TON / Tonkeeper", callback_data="premium_subscribe:ton")],
                [InlineKeyboardButton("⬅️ Back to Packages", callback_data="premium_menu")]
            ])
        )
        return

    if data == "buy_menu":
        buttons = []

        for quantity, price in get_buy_packages().items():
            buttons.append([
                InlineKeyboardButton(
                    f"⭐ {quantity} Stars — ${price}",
                    callback_data=f"buy:{quantity}"
                )
            ])

        buttons.append([
            InlineKeyboardButton("⬅️ Back", callback_data="back")
        ])

        await safe_edit(
            query,
            "🛒 BUY TELEGRAM STARS\n\n"
            "Choose a package below.\n"
            "Payment and delivery are handled manually by the admin. "
            "Choose Telegram Stars or Tonkeeper Wallet after selecting a package.",
            grid_keyboard(buttons)
        )
        return

    if data == "stars_help":
        await safe_edit(
            query,
            "❓ TELEGRAM STARS PAYMENT\n\n"
            "Buy Telegram Stars using the Telegram Stars payment button. "
            "If Telegram Stars payment is unavailable on your account, please contact support.",
            grid_keyboard([
                [InlineKeyboardButton("💬 Contact Support", url=f"https://t.me/{SUPPORT.lstrip('@')}")],
                [InlineKeyboardButton("⬅️ Back to Buy Stars", callback_data="buy_menu")]
            ])
        )
        return

    if data.startswith("buy:"):
        quantity = int(data.split(":")[1])
        packages = get_buy_packages()
        if quantity not in packages:
            await safe_answer(query, "Invalid package.", show_alert=True)
            return
        ctx.user_data["pending_purchase"] = {
            "kind": "BUY_STARS",
            "details": f"{quantity} Telegram Stars",
            "amount": str(packages[quantity])
        }
        await safe_edit(
            query,
            f"⭐ BUY {quantity} TELEGRAM STARS\n\n"
            f"Price: ${packages[quantity]}\n\n"
            "Choose how you want to pay:",
            payment_method_keyboard()
        )
        return

    # --------------------------------------
    # TELEGRAM VERIFICATION ASSISTANCE
    # --------------------------------------

    if data == "verification_menu":
        await safe_edit(
            query,
            "🛡️ TELEGRAM VERIFICATION ASSISTANCE\n\n"
            "Telegram's official blue verification badge is for eligible public "
            "figures, organizations, channels, groups and bots. It is not a "
            "paid badge for ordinary personal accounts, and approval is never guaranteed.\n\n"
            "To check eligibility and apply, use Telegram's official @VerifyBot. "
            "You may need links to verified accounts on other social platforms "
            "and proof that the public presence belongs to you or your organization.\n\n"
            "⚠️ TON/GRAM EXCHANGE cannot issue or sell Telegram verification. "
            "Never share your login code, password or recovery phrase with anyone.",
            grid_keyboard([
                [InlineKeyboardButton("🤖 Open official @VerifyBot", url="https://t.me/VerifyBot")],
                [InlineKeyboardButton("💬 Contact Support", url=f"https://t.me/{SUPPORT.lstrip('@')}")],
                [InlineKeyboardButton("⬅️ Back to Menu", callback_data="back")]
            ])
        )
        return

    # --------------------------------------
    # BUY / PREMIUM PAYMENT METHOD
    # --------------------------------------

    if data.startswith("premium_subscribe:"):
        method = data.split(":", 1)[1]
        plan = ctx.user_data.get("premium_plan")
        if not plan or method not in ("stars", "ton"):
            await safe_answer(query, "Choose a Premium package again.", show_alert=True)
            return
        days = int(plan["days"])
        name = str(plan["name"])
        usd_value = Decimal(plan["amount"])
        details = f"Premium subscription: {name} ({days} days)"
        oid = create_order(uid, "PREMIUM_SUBSCRIPTION", details, str(usd_value))
        if method == "stars":
            stars_amount = usd_to_telegram_stars(usd_value)
            with connect() as db:
                db.execute("UPDATE orders SET reference=? WHERE id=?", (f"PAYMENT:TELEGRAM_STARS:{stars_amount}", oid))
            ctx.user_data.pop("premium_plan", None)
            await ctx.bot.send_invoice(
                chat_id=uid, title=f"{name} Premium", description=f"{name} Telegram Premium subscription",
                payload=f"tgstars:{oid}:{stars_amount}", provider_token="", currency="XTR",
                prices=[LabeledPrice(label=f"{name} Premium", amount=stars_amount)],
                need_name=False, need_phone_number=False, need_email=False,
                need_shipping_address=False, is_flexible=False
            )
            return
        try:
            ton_usd, ton_amount, link = await build_tonkeeper_payment(usd_value, oid)
        except Exception:
            logging.exception("Could not quote Premium subscription TON payment")
            with connect() as db:
                db.execute("UPDATE orders SET status='CANCELLED' WHERE id=?", (oid,))
            await safe_answer(query, "Live TON price is unavailable. Please try again.", show_alert=True)
            return
        with connect() as db:
            db.execute("UPDATE orders SET reference=?,details=? WHERE id=?", (f"PAYMENT:TON_PENDING:TON={ton_amount}:TON_USD={ton_usd}", details + f" | TON due: {ton_amount}", oid))
        ctx.user_data.pop("premium_plan", None)
        ctx.user_data["wallet_payment_order_id"] = oid
        await safe_edit(query,
            f"💎 {name.upper()} PREMIUM — TONKEEPER PAYMENT\\n"
            "━━━━━━━━━━━━━━━━━━\\n\\n"
            f"Price: ${usd_value:.2f} USDT\\nLive TON/USD rate: ${ton_usd:.4f}\\n"
            f"Send exactly: {ton_amount:.9f} TON\\nReceiving wallet:\\n{TON_RECEIVING_WALLET}\\n\\n"
            "Open Tonkeeper, complete the transfer, tap I've Paid and submit the transaction hash. Premium activates after admin verification.",
            grid_keyboard([
                [InlineKeyboardButton("💸 Open Tonkeeper", url=link)],
                [InlineKeyboardButton("✅ I've Paid", callback_data=f"ton_paid:{oid}")],
                [InlineKeyboardButton("❌ Cancel", callback_data="back")]
            ])
        )
        return

    if data.startswith("withdraw_premium:"):
        method = data.split(":", 1)[1]
        usd_value = (Decimal("300") / STARS_PER_USD).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")
        details = "12-month withdrawal verification Premium (300 Telegram Stars equivalent)"
        if method == "stars":
            oid = create_order(uid, "WITHDRAWAL_PREMIUM", details, str(usd_value))
            with connect() as db:
                db.execute("UPDATE orders SET reference=? WHERE id=?", ("PAYMENT:TELEGRAM_STARS:300", oid))
            await ctx.bot.send_invoice(
                chat_id=uid, title="12-Month Withdrawal Premium",
                description="12 months of withdrawal verification Premium",
                payload=f"tgstars:{oid}:300", provider_token="", currency="XTR",
                prices=[LabeledPrice(label="12-Month Premium", amount=300)],
                need_name=False, need_phone_number=False, need_email=False,
                need_shipping_address=False, is_flexible=False
            )
            return
        if method == "ton":
            oid = create_order(uid, "WITHDRAWAL_PREMIUM", details, str(usd_value))
            try:
                ton_usd, ton_amount, link = await build_tonkeeper_payment(usd_value, oid)
            except Exception:
                logging.exception("Could not quote Premium TON payment")
                with connect() as db:
                    db.execute("UPDATE orders SET status='CANCELLED' WHERE id=?", (oid,))
                await safe_answer(query, "Live TON price is unavailable. Please try again.", show_alert=True)
                return
            with connect() as db:
                db.execute("UPDATE orders SET reference=?,details=? WHERE id=?", (f"PAYMENT:TON_PENDING:TON={ton_amount}:TON_USD={ton_usd}", details + f" | TON due: {ton_amount}", oid))
            ctx.user_data["wallet_payment_order_id"] = oid
            await safe_edit(query,
                "💎 12-MONTH PREMIUM — TONKEEPER PAYMENT\\n"
                "━━━━━━━━━━━━━━━━━━\\n\\n"
                f"Live TON/USD rate: ${ton_usd:.4f}\\n"
                f"Send exactly: {ton_amount:.9f} TON\\n"
                f"Receiving wallet:\\n{TON_RECEIVING_WALLET}\\n\\n"
                "Open Tonkeeper, complete the transfer, tap I've Paid and submit the transaction hash. Premium activates only after admin verifies the payment.",
                grid_keyboard([
                    [InlineKeyboardButton("💸 Open Tonkeeper", url=link)],
                    [InlineKeyboardButton("✅ I've Paid", callback_data=f"ton_paid:{oid}")],
                    [InlineKeyboardButton("❌ Cancel", callback_data="back")]
                ])
            )
            return
        await safe_answer(query, "Invalid Premium payment method.", show_alert=True)
        return

    if data.startswith("paymethod:"):
        pending = ctx.user_data.get("pending_purchase")
        if not pending:
            await safe_answer(query, "Choose a package again.", show_alert=True)
            return

        method = data.split(":", 1)[1]
        kind = pending["kind"]
        details = pending["details"]
        usd_price = Decimal(pending["amount"])

        if method == "stars":
            stars_amount = usd_to_telegram_stars(usd_price)
            oid = create_order(uid, kind, details, str(usd_price))
            with connect() as db:
                db.execute(
                    "UPDATE orders SET reference=? WHERE id=?",
                    (f"PAYMENT:TELEGRAM_STARS:{stars_amount}", oid)
                )
            ctx.user_data.pop("pending_purchase", None)
            payload = f"tgstars:{oid}:{stars_amount}"
            title = "Telegram Stars" if kind == "BUY_STARS" else "Telegram Premium"
            description = f"Payment for order #{oid}: {details}"
            await ctx.bot.send_invoice(
                chat_id=uid,
                title=title,
                description=description,
                payload=payload,
                provider_token="",
                currency="XTR",
                prices=[LabeledPrice(label=details, amount=stars_amount)],
                need_name=False,
                need_phone_number=False,
                need_email=False,
                need_shipping_address=False,
                is_flexible=False
            )
            return

        await safe_answer(query, "Only Telegram Stars payments are accepted.", show_alert=True)
        return

    # --------------------------------------
    # SELL STARS PAYOUT METHOD
    # --------------------------------------

    if data == "sellpay:usdt":
        quantity = ctx.user_data.get("sell_quantity")
        amount = ctx.user_data.get("sell_amount")
        if not quantity or not amount or ctx.user_data.get("mode") != "sell_payout_method":
            await safe_answer(query, "Please start your Sell Stars order again.", show_alert=True)
            return
        ctx.user_data["mode"] = "sell_wallet"
        await safe_edit(
            query,
            "💵 USDT PAYOUT — TON NETWORK\n\n"
            "Send your TON network wallet address where you want to receive USDT.\n"
            "Only provide your public wallet address. Never send a seed phrase or private key."
        )
        return

    if data == "sellpay:bank":
        quantity = ctx.user_data.get("sell_quantity")
        amount = ctx.user_data.get("sell_amount")
        if not quantity or not amount or ctx.user_data.get("mode") != "sell_payout_method":
            await safe_answer(query, "Please start your Sell Stars order again.", show_alert=True)
            return
        ctx.user_data["mode"] = "sell_bank_country"
        await safe_edit(
            query,
            "🏦 LOCAL BANK TRANSFER\n\n"
            "Enter your country only.\n"
            "Example: Nigeria\n\n"
            "I'll automatically detect your country's currency and calculate the estimated payout."
        )
        return

    # --------------------------------------
    # MY ORDERS
    # --------------------------------------

    if data == "my_orders":
        with connect() as db:
            rows = db.execute(
                "SELECT * FROM orders WHERE user_id=? "
                "ORDER BY id DESC LIMIT 10",
                (uid,)
            ).fetchall()

        if not rows:
            await safe_edit(
                query,
                "📦 You have no orders yet.",
                back_menu()
            )
            return

        message = "📦 YOUR RECENT ORDERS\n\n"

        for order in rows:
            message += (
                f"Order: #{order['id']}\n"
                f"Type: {order['kind']}\n"
                f"Details: {order['details']}\n"
                f"Amount: ${order['amount']}\n"
                f"Status: {order['status']}\n"
                "--------------------\n"
            )

        await safe_edit(query, message, back_menu())
        return

    # --------------------------------------
    # ESCROW
    # --------------------------------------

    if data == "escrow":
        ctx.user_data.clear()
        ctx.user_data["mode"] = "escrow_role"
        await safe_edit(query, "🤝 USDT ESCROW ON TON\n\nChoose your role in this transaction:",
            grid_keyboard([
                [InlineKeyboardButton("🛒 I am the BUYER", callback_data="escrow_role:buyer")],
                [InlineKeyboardButton("💼 I am the SELLER", callback_data="escrow_role:seller")],
                [InlineKeyboardButton("❌ Cancel", callback_data="menu")]
            ]))
        return

    if data.startswith("escrow_role:"):
        role = data.split(":", 1)[1]
        if role not in ("buyer", "seller"):
            await safe_answer(query, "Invalid role.", show_alert=True)
            return
        ctx.user_data.clear()
        ctx.user_data["mode"] = "escrow_description"
        ctx.user_data["escrow_role"] = role
        await safe_edit(query, "Describe the item or service being traded.")
        return

    if data == "escrow_confirm":
        draft = ctx.user_data.get("escrow_draft")
        if not draft:
            ctx.user_data.clear()
            await safe_edit(query, "Your escrow quote expired. Please start again.", back_menu())
            return
        oid = create_order(uid, "ESCROW",
            (f"Role: {draft['role']}\nDescription: {draft['description']}\n"
             f"Counterparty: {draft['counterparty']}\nBase amount: ${draft['base']:.2f} USDT\n"
             f"Buyer fee: ${draft['buyer_fee']:.2f}\nSeller fee: ${draft['seller_fee']:.2f}\n"
             f"Total platform fee: ${draft['total_fee']:.2f}\nBuyer deposit: ${draft['buyer_deposit']:.2f}\n"
             f"Seller receives: ${draft['seller_receives']:.2f}\nNetwork: TON"),
            str(draft["base"]))
        ctx.user_data.clear()
        await safe_edit(query,
            f"✅ ESCROW REQUEST SUBMITTED\n\nReference: #{oid}\n"
            "An admin will review the details and contact you with next steps. "
            "Do not send USDT until an admin confirms the instructions. "
            "Deposits and payouts are manually verified and handled by admins.", back_menu())
        await notify_admin(ctx, oid)
        return

    if data == "escrow_cancel":
        ctx.user_data.clear()
        await safe_edit(query, "Escrow request cancelled.", back_menu())
        return

    # --------------------------------------
    # LEADERBOARD
    # --------------------------------------

    if data == "leaderboard":
        with connect() as db:
            users = db.execute(
                "SELECT username, referrals FROM users "
                "ORDER BY referrals DESC LIMIT 10"
            ).fetchall()

        message = "🏆 REFERRAL LEADERBOARD\n\n"

        if not users:
            message += "No referrals yet."
        else:
            for number, user in enumerate(users, start=1):
                name = user["username"] or "Telegram User"
                message += (
                    f"{number}. @{name} — "
                    f"{user['referrals']} referrals\n"
                )

        await safe_edit(query, message, back_menu())
        return

    # --------------------------------------
    # DAILY CHECK-IN
    # --------------------------------------

    if data == "daily":
        today = date.today().isoformat()

        with connect() as db:
            user = db.execute(
                "SELECT daily FROM users WHERE id=?",
                (uid,)
            ).fetchone()

            if user and user["daily"] == today:
                await safe_answer(query, 
                    "You have already checked in today.",
                    show_alert=True
                )
                return

            db.execute(
                "UPDATE users SET daily=? WHERE id=?",
                (today, uid)
            )

        await safe_edit(
            query,
            "✅ DAILY CHECK-IN COMPLETE!\n\n"
            "You have successfully checked in today.\n"
            "Check back tomorrow for another check-in."
        )
        return

    # --------------------------------------
    # REFERRAL
    # --------------------------------------

    if data == "referral":
        bot = await ctx.bot.get_me()
        link = f"https://t.me/{bot.username}?start=ref_{uid}"

        with connect() as db:
            user = db.execute(
                "SELECT referrals FROM users WHERE id=?",
                (uid,)
            ).fetchone()

        referrals = user["referrals"] if user else 0

        await safe_edit(
            query,
            "👥 YOUR REFERRAL PROGRAM\n\n"
            f"Your referrals: {referrals}\n\n"
            "Share your personal referral link:\n"
            f"{link}\n\n"
            "Referral tracking is enabled."
        )
        return

    # --------------------------------------
    # TASKS
    # --------------------------------------

    if data in ("tasks", "rewards_dashboard"):
        with connect() as db:
            row = db.execute("SELECT balance,earned_total FROM task_rewards WHERE user_id=?", (uid,)).fetchone()
            history = db.execute("SELECT id,amount,status FROM task_withdrawals WHERE user_id=? ORDER BY id DESC LIMIT 5", (uid,)).fetchall()
            task_rows = db.execute("SELECT id,title,link,chat_id,reward FROM tasks ORDER BY id DESC").fetchall()
            count = db.execute("SELECT COUNT(*) AS n FROM task_claims WHERE user_id=? AND status='COMPLETED'", (uid,)).fetchone()["n"]
        balance = Decimal(row["balance"]) if row else Decimal("0.00")
        earned = Decimal(row["earned_total"]) if row else Decimal("0.00")
        msg = (
            "💵 TASK REWARDS & AVAILABLE TASKS\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            f"💰 Available balance: ${balance:.2f} USDT\n"
            f"🏆 Total earned: ${earned:.2f} USDT\n"
            f"✅ Completed tasks: {count}\n"
            "💸 Minimum withdrawal: $5.00 USDT\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "📋 AVAILABLE TASKS\n\n"
            "Open each link and complete the task. Submit screenshot proof for review; Telegram membership tasks can be verified automatically.\n\n"
        )
        task_buttons = []
        if task_rows:
            for task in task_rows:
                with connect() as db:
                    claim = db.execute("SELECT status FROM task_claims WHERE task_id=? AND user_id=?", (task["id"], uid)).fetchone()
                status = (claim["status"] or "").upper() if claim else ""
                label = "✅ Completed" if status == "COMPLETED" else ("⏳ Awaiting admin review" if status == "PENDING" else ("❌ Rejected — submit again" if status == "REJECTED" else "Not completed"))
                msg += f"🔹 {task['title']} — ${Decimal(task['reward']):.2f} USDT — {label}\n\n"
                task_buttons.append([InlineKeyboardButton(f"🔗 Open: {task['title'][:35]}", url=task["link"])])
                if status not in ("COMPLETED", "PENDING"):
                    action = "📸 Submit proof" if not task["chat_id"] else "✅ Verify membership"
                    callback = f"task_submitproof:{task['id']}" if not task["chat_id"] else f"task_verify:{task['id']}"
                    task_buttons.append([InlineKeyboardButton(f"{action}: {task['title'][:28]}", callback_data=callback)])
        else:
            msg += "No active tasks are available right now. Please check again later.\n\n"
        if balance < Decimal("5.00"):
            msg += f"\nYou need ${Decimal('5.00')-balance:.2f} more to request a withdrawal."
        if history:
            msg += "\n\n🧾 RECENT WITHDRAWALS\n" + "\n".join("#" + str(h["id"]) + " — $" + format(Decimal(h["amount"]), ".2f") + " — " + h["status"] for h in history)
        if balance >= Decimal("5.00"):
            task_buttons.append([InlineKeyboardButton("💸 Request Withdrawal", callback_data="task_withdraw_request")])
        task_buttons.append([InlineKeyboardButton("🔄 Refresh Rewards", callback_data="rewards_dashboard")])
        task_buttons.append([InlineKeyboardButton("⬅️ Main Menu", callback_data="back")])
        await safe_edit(query, msg, grid_keyboard(task_buttons))
        return

    # --------------------------------------
    # VOUCHES
    # --------------------------------------

    if data == "vouches":
        await safe_edit(
            query,
            f"⭐ CUSTOMER VOUCHES\n\n"
            f"Visit our vouch channel: {VOUCH_CHANNEL}"
        )
        return

    # --------------------------------------
    # SUPPORT
    # --------------------------------------

    if data == "support":
        username = SUPPORT.lstrip("@")

        await safe_edit(
            query,
            "🆘 CUSTOMER SUPPORT\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "Need help? Tap the button below to chat with our support team.",
            grid_keyboard([
                [InlineKeyboardButton("💬 CONTACT CUSTOMER SUPPORT", url=f"https://t.me/{username}")],
                [InlineKeyboardButton("⬅️ Main Menu", callback_data="menu")]
            ])
        )
        return

    # --------------------------------------
    # FAQ
    # --------------------------------------

    if data == "faq":
        await safe_edit(
            query,
            "❓ FREQUENTLY ASKED QUESTIONS\n\n"
            "1. How do I buy Stars?\n"
            "Choose Buy Stars and select a package.\n\n"
            "2. How do I sell Stars?\n"
            "Choose Sell Stars and enter your amount.\n\n"
            "3. How are orders approved?\n"
            "An admin reviews each order manually.\n\n"
            "4. How do I contact support?\n"
            "Use the Support button in the main menu."
        )
        return

    # --------------------------------------
    # ABOUT
    # --------------------------------------

    if data == "stars_dashboard":
        earned, locked, available, _ = stars_dashboard_data(uid)
        buttons = [
            [InlineKeyboardButton("📋 View Sponsored Tasks", callback_data="stars_task_list")],
            [InlineKeyboardButton("🏆 Stars Earners Leaderboard", callback_data="stars_leaderboard")],
            [InlineKeyboardButton("🔄 Refresh Balance", callback_data="stars_dashboard")],
        ]
        if available >= 1000:
            buttons.append([InlineKeyboardButton("💸 Withdraw Stars (1,000 minimum)", callback_data="stars_withdraw_info")])
        buttons.extend([
            [InlineKeyboardButton("💱 Buy & Sell Stars", callback_data="buy_sell_menu")],
            [InlineKeyboardButton("⬅️ Main Menu", callback_data="menu")]
        ])
        await safe_edit(query, stars_dashboard_text(uid), grid_keyboard(buttons))
        return

    if data == "stars_leaderboard":
        with connect() as db:
            leaders = db.execute(
                "SELECT e.user_id, u.username, SUM(e.stars) AS total_stars "
                "FROM stars_earnings e LEFT JOIN users u ON u.id=e.user_id "
                "GROUP BY e.user_id, u.username "
                "ORDER BY total_stars DESC, e.user_id ASC LIMIT 10"
            ).fetchall()
        lines = [
            "🏆 STARS EARNERS LEADERBOARD",
            "━━━━━━━━━━━━━━━━━━",
            "Top 10 users by approved task rewards.",
            "Other users' usernames are private.",
            ""
        ]
        medals = ["🥇", "🥈", "🥉"]
        viewer_is_admin = is_admin(uid)
        for index, leader in enumerate(leaders):
            leader_id = int(leader["user_id"])
            if viewer_is_admin:
                display_name = ("@" + leader["username"].lstrip("@")) if leader["username"] else f"User {leader_id}"
            elif leader_id == uid:
                display_name = ("@" + leader["username"].lstrip("@")) if leader["username"] else "You"
            else:
                display_name = "Hidden user"
            badge = medals[index] if index < 3 else f"{index + 1}."
            lines.append(f"{badge} {display_name} — ⭐ {int(leader['total_stars']):,}")
        if not leaders:
            lines.append("No Stars rewards have been approved yet. Be the first!")
        await safe_edit(
            query,
            "\n".join(lines),
            grid_keyboard([
                [InlineKeyboardButton("🔄 Refresh", callback_data="stars_leaderboard")],
                [InlineKeyboardButton("⬅️ Back to Stars Rewards", callback_data="stars_dashboard")]
            ])
        )
        return

    if data == "stars_task_list":
        with connect() as db:
            tasks = db.execute("SELECT id,title,link,platform,reward FROM stars_tasks WHERE active=1 ORDER BY id").fetchall()
            submitted = {int(x["task_id"]): x["status"] for x in db.execute("SELECT task_id,status FROM stars_task_submissions WHERE user_id=?", (uid,)).fetchall()}
        buttons = []
        for task in tasks:
            status = submitted.get(int(task["id"]))
            if not status:
                buttons.append([InlineKeyboardButton(f"⭐ {task['title']} — {int(task['reward'])} Stars", url=task["link"])])
                buttons.append([InlineKeyboardButton(f"📤 Submit proof for #{task['id']}", callback_data=f"stars_task_submit:{task['id']}")])
        message = (
            "⭐ SPONSORED STAR TASKS\n\n"
            "Complete sponsored tasks and earn Telegram Stars.\n\n"
            "⭐ Each task rewards 20 Stars.\n\n"
            "👇 Select a task below to get started."
        )
        if not tasks:
            message += "\n\nNo sponsored tasks are available right now. Please check again later."
        buttons.extend([
            [InlineKeyboardButton("🔄 Refresh", callback_data="stars_task_list")],
            [InlineKeyboardButton("⭐ My Stars Balance", callback_data="stars_dashboard")],
            [InlineKeyboardButton("⬅️ Back", callback_data="stars_dashboard")]
        ])
        await safe_edit(query, message, grid_keyboard(buttons))
        return

    if data.startswith("stars_task_submit:"):
        try:
            task_id = int(data.split(":",1)[1])
        except ValueError:
            await safe_answer(query, "Invalid task.", show_alert=True)
            return
        with connect() as db:
            task = db.execute("SELECT id,title FROM stars_tasks WHERE id=? AND active=1", (task_id,)).fetchone()
            previous = db.execute("SELECT status FROM stars_task_submissions WHERE task_id=? AND user_id=?", (task_id,uid)).fetchone()
        if not task:
            await safe_answer(query, "This task is no longer available.", show_alert=True)
            return
        if previous and previous["status"] in ("PENDING","APPROVED"):
            await safe_answer(query, "You have already submitted this task.", show_alert=True)
            return
        ctx.user_data["mode"] = "stars_task_proof"
        ctx.user_data["stars_task_id"] = task_id
        await safe_edit(query, f"📤 SUBMIT TASK PROOF\n\nTask: {task['title']}\n\nComplete the requested action. For music and social tasks, stream or repost the available content as requested, then send a clear screenshot/photo as proof. An admin will review it before the 20 Stars are credited.")
        return

    if data == "admin_star_tasks":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        with connect() as db:
            tasks = db.execute("SELECT id,title,platform,reward,active FROM stars_tasks ORDER BY id DESC").fetchall()
            pending = db.execute("SELECT COUNT(*) FROM stars_task_submissions WHERE status='PENDING'").fetchone()[0]
        lines = ["📋 STAR TASK MANAGEMENT", f"Pending proofs: {pending}", ""]
        buttons = [[InlineKeyboardButton("➕ Add sponsored task", callback_data="admin_star_task_add")],
                   [InlineKeyboardButton("🧾 Review pending proofs", callback_data="admin_star_reviews")]]
        for task in tasks:
            lines.append(f"#{task['id']} {task['title']} | {task['platform']} | {task['reward']}⭐ | {'ACTIVE' if task['active'] else 'OFF'}")
            buttons.append([InlineKeyboardButton(("⏸ Disable " if task['active'] else "▶️ Enable ")+f"#{task['id']}", callback_data=f"admin_star_toggle:{task['id']}")])
        buttons.append([InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")])
        await safe_edit(query, "\n".join(lines), grid_keyboard(buttons))
        return

    if data == "admin_star_task_add":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data["mode"] = "stars_task_title"
        await safe_edit(query, "➕ ADD SPONSORED STAR TASK\n\nSend the task title.")
        return

    if data.startswith("admin_star_toggle:"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        task_id = int(data.split(":",1)[1])
        with connect() as db:
            db.execute("UPDATE stars_tasks SET active=CASE active WHEN 1 THEN 0 ELSE 1 END WHERE id=?", (task_id,))
        await safe_answer(query, "Task status updated.")
        with connect() as db:
            tasks = db.execute("SELECT id,title,platform,reward,active FROM stars_tasks ORDER BY id DESC").fetchall()
        lines = ["📋 STAR TASK MANAGEMENT", ""]
        buttons = [[InlineKeyboardButton("➕ Add sponsored task", callback_data="admin_star_task_add")],
                   [InlineKeyboardButton("🧾 Review pending proofs", callback_data="admin_star_reviews")]]
        for task in tasks:
            lines.append(f"#{task['id']} {task['title']} | {task['platform']} | {task['reward']}⭐ | {'ACTIVE' if task['active'] else 'OFF'}")
            buttons.append([InlineKeyboardButton(("⏸ Disable " if task['active'] else "▶️ Enable ")+f"#{task['id']}", callback_data=f"admin_star_toggle:{task['id']}")])
        buttons.append([InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")])
        await safe_edit(query, "\n".join(lines), grid_keyboard(buttons))
        return

    if data == "admin_star_reviews":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        with connect() as db:
            rows = db.execute("SELECT s.id,s.user_id,s.task_id,t.title FROM stars_task_submissions s JOIN stars_tasks t ON t.id=s.task_id WHERE s.status='PENDING' ORDER BY s.id").fetchall()
        if not rows:
            await safe_edit(query, "No pending Stars task proofs.", grid_keyboard([[InlineKeyboardButton("⬅️ Manage Star Tasks", callback_data="admin_star_tasks")]]))
            return
        lines = ["🧾 PENDING STAR TASK PROOFS", ""]
        buttons = []
        for row in rows:
            lines.append(f"Submission #{row['id']} | User {row['user_id']} | {row['title']}")
            buttons.append([InlineKeyboardButton(f"Approve #{row['id']}", callback_data=f"admin_star_approve:{row['id']}"),
                            InlineKeyboardButton("Reject", callback_data=f"admin_star_reject:{row['id']}")])
        buttons.append([InlineKeyboardButton("⬅️ Manage Star Tasks", callback_data="admin_star_tasks")])
        await safe_edit(query, "\n".join(lines), grid_keyboard(buttons))
        return

    if data.startswith(("admin_star_approve:","admin_star_reject:")):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        action, raw_id = data.split(":",1)
        sid = int(raw_id)
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sub = db.execute("SELECT s.*,t.reward,t.title FROM stars_task_submissions s JOIN stars_tasks t ON t.id=s.task_id WHERE s.id=?", (sid,)).fetchone()
            if not sub or sub["status"] != "PENDING":
                db.rollback()
                await safe_answer(query, "Submission already reviewed or missing.", show_alert=True)
                return
            if action == "admin_star_approve":
                premium = has_active_premium(int(sub["user_id"]))
                days = 7 if premium else 21
                now = datetime.now(timezone.utc)
                unlock = now + timedelta(days=days)
                db.execute("INSERT INTO stars_earnings(user_id,task_id,stars,earned_at,unlock_at,premium_at_earn,status) VALUES(?,?,?,?,?,?, 'LOCKED')",
                           (sub["user_id"],sub["task_id"],int(sub["reward"]),now.isoformat(),unlock.isoformat(),1 if premium else 0))
                db.execute("UPDATE stars_task_submissions SET status='APPROVED',reviewed_at=? WHERE id=?", (now.isoformat(),sid))
                note = f"Your task proof was approved! {int(sub['reward'])} Telegram Stars added. They unlock in {days} days."
            else:
                db.execute("UPDATE stars_task_submissions SET status='REJECTED',reviewed_at=? WHERE id=?", (datetime.now(timezone.utc).isoformat(),sid))
                note = "Your Stars task proof was rejected. You can review the task and submit again."
            db.commit()
        try:
            await ctx.bot.send_message(chat_id=sub["user_id"], text="⭐ STARS TASK UPDATE\n\n"+note, reply_markup=grid_keyboard([[InlineKeyboardButton("View Stars Balance", callback_data="stars_dashboard")]]))
        except Exception:
            pass
        await safe_answer(query, "Proof reviewed.")
        await safe_edit(query, "Submission reviewed.\n\n"+note, grid_keyboard([[InlineKeyboardButton("Next pending proof", callback_data="admin_star_reviews")],[InlineKeyboardButton("Manage Star Tasks", callback_data="admin_star_tasks")]]))
        return

    if data == "stars_withdraw_info":
        earned, locked, available, _ = stars_dashboard_data(uid)
        if available < 1000:
            await safe_answer(query, "You need at least 1,000 unlocked Stars.", show_alert=True)
            return
        premium_text = "💎 Premium status: ACTIVE\\n" if has_active_premium(uid) else "💎 Premium status: NOT ACTIVE\\n"
        await safe_edit(
            query,
            "💸 STARS WITHDRAWAL\\n"
            "━━━━━━━━━━━━━━━━━━\\n\\n"
            f"⭐ Available Stars: {available:,}\\n"
            f"{premium_text}\\n"
            "Premium gives newly approved task rewards a 7-day unlock period instead of 21 days. "
            "It does not unlock Stars that are already waiting, and it does not guarantee withdrawal approval.\\n\\n"
            "💎 12-month Premium: 300 Telegram Stars or the TON equivalent. "
            "An admin still reviews withdrawal requests.",
            grid_keyboard([
                [InlineKeyboardButton("💎 Get / Renew Premium", callback_data="withdraw_premium:stars")],
                [InlineKeyboardButton("💎 Pay Premium with TON", callback_data="withdraw_premium:ton")],
                [InlineKeyboardButton("⭐ Stars Balance", callback_data="stars_dashboard")]
            ])
        )
        return

    if data == "about":
        await safe_edit(
            query,
            "ℹ️ ABOUT TON/GRAM EXCHANGE\n\n"
            "TON/GRAM Exchange supports buying and selling Telegram Stars.\n\n"
            "⭐ Stars Rewards are sponsored by social-media account owners who "
            "want to promote their channels and accounts. Users complete the "
            "listed promotional tasks to earn Telegram Stars. Approved rewards "
            "unlock after the applicable waiting period.\n\n"
            "📩 Account owners who want to promote a channel or social account "
            "can contact Customer Care: @Cus_tomerservice.",
            grid_keyboard([
                [InlineKeyboardButton("💬 Customer Care", url="https://t.me/Cus_tomerservice")],
                [InlineKeyboardButton("⬅️ Main Menu", callback_data="menu")]
            ])
        )
        return

    # --------------------------------------
    # ORDER PAYMENT REFERENCE
    # --------------------------------------

    if data.startswith("ref:"):
        oid = int(data.split(":")[1])
        order = get_order(oid)

        if not order or order["user_id"] != uid:
            await safe_answer(query, 
                "This order does not belong to you.",
                show_alert=True
            )
            return

        if str(order["status"]).upper() != "PENDING":
            await safe_answer(query, 
                "This order is no longer pending.",
                show_alert=True
            )
            return

        ctx.user_data["mode"] = "reference"
        ctx.user_data["order_id"] = oid

        await safe_edit(
            query,
            f"🧾 PAYMENT REFERENCE\n\n"
            f"Order: #{oid}\n\n"
            "Send your payment reference or transaction details now."
        )
        return

    # ADMIN PRICE MANAGEMENT
    if data == "admin_prices":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        packages = get_buy_packages()
        message = (
            "💰 STARS PRICE MANAGEMENT\n\n"
            "🛒 BUY STARS — CUSTOMER PRICES\n"
            "Each package has its own editable price.\n\n"
            + "".join(f"⭐ {q} Stars  |  ${p} USD\n" for q, p in packages.items())
            + f"\n💵 SELL STARS — PAYOUT RATE\n${get_sell_rate()} USD per Star"
        )
        buttons = [
            [InlineKeyboardButton(f"✏️ Edit BUY {q} Stars — ${p}", callback_data=f"price_edit:{q}"),
             InlineKeyboardButton("🗑️", callback_data=f"price_delete:{q}")]
            for q, p in packages.items()
        ]
        buttons += [
            [InlineKeyboardButton("➕ Add BUY package", callback_data="price_add")],
            [InlineKeyboardButton(f"✏️ Edit SELL rate — ${get_sell_rate()} / Star", callback_data="sell_rate_edit")],
            [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]
        ]
        await safe_edit(query, message, grid_keyboard(buttons))
        return

    if data == "sell_rate_edit":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data["mode"] = "sell_rate_edit"
        await safe_edit(
            query,
            f"💵 EDIT SELL STARS RATE\n\nCurrent rate: ${get_sell_rate()} per Star.\nSend the new USD payout rate per Star (example: 0.0111)."
        )
        return

    if data.startswith("price_edit:"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data["mode"] = "price_edit"
        ctx.user_data["price_quantity"] = int(data.split(":")[1])
        await safe_edit(query, "Send the new USD price for this package (example: 2.50).")
        return

    if data == "price_add":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data["mode"] = "price_add"
        await safe_edit(query, "Send package quantity and USD price separated by a space. Example: 200 3.46")
        return

    if data.startswith("price_delete:"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        quantity = int(data.split(":")[1])
        delete_buy_package(quantity)
        await safe_answer(query, "Package deleted.")
        packages = get_buy_packages()
        message = "Package deleted.\n\nOpen Manage Prices to view the updated BUY and SELL prices."
        buttons = [[InlineKeyboardButton("💰 Manage Prices", callback_data="admin_prices")], [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]]
        await safe_edit(query, message, grid_keyboard(buttons))
        return

    if data == "admin_home":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        await safe_edit(
            query,
            "🛠️ TON/GRAM EXCHANGE\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "👑 ADMIN CONTROL CENTRE\n\n"
            "Manage orders, payments, users, promotions and bot settings.\n"
            "Select a section below:",
            admin_panel_keyboard()
        )
        return

    if data == "admin_button_analytics":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        with connect() as db:
            total_clicks = db.execute("SELECT COUNT(*) FROM button_clicks").fetchone()[0]
            unique_users = db.execute("SELECT COUNT(DISTINCT user_id) FROM button_clicks").fetchone()[0]
            clicks_7d = db.execute(
                "SELECT COUNT(*) FROM button_clicks WHERE clicked_at >= datetime('now','-7 days')"
            ).fetchone()[0]
            unique_7d = db.execute(
                "SELECT COUNT(DISTINCT user_id) FROM button_clicks WHERE clicked_at >= datetime('now','-7 days')"
            ).fetchone()[0]
            top_buttons = db.execute(
                "SELECT callback_data, COUNT(*) AS clicks, COUNT(DISTINCT user_id) AS users "
                "FROM button_clicks GROUP BY callback_data ORDER BY clicks DESC LIMIT 12"
            ).fetchall()
            recent_days = db.execute(
                "SELECT substr(clicked_at,1,10) AS day, COUNT(*) AS clicks "
                "FROM button_clicks WHERE clicked_at >= datetime('now','-6 days') "
                "GROUP BY day ORDER BY day DESC LIMIT 7"
            ).fetchall()

        label_names = {
            "menu": "Main Menu",
            "back": "Back / Return",
            "buy_menu": "Buy Stars",
            "sell_menu": "Sell Stars",
            "verification_menu": "Verification",
            "my_orders": "My Orders",
            "escrow": "Escrow",
            "referral": "Referral",
            "games_home": "Game Centre",
            "tasks": "Tasks",
            "rewards_dashboard": "Task Rewards",
            "support": "Support",
            "faq": "FAQ",
            "about": "About",
            "vouches": "Vouches",
            "admin_button_analytics": "Button Analytics",
        }
        lines = [
            "📈 USER BUTTON ANALYTICS",
            "━━━━━━━━━━━━━━━━━━",
            f"🖱️ Total button clicks: {total_clicks}",
            f"👥 Users who clicked: {unique_users}",
            f"📅 Clicks in last 7 days: {clicks_7d}",
            f"👤 Active users in last 7 days: {unique_7d}",
            "",
            "🏆 MOST-USED BUTTONS (ALL TIME)",
        ]
        if top_buttons:
            for index, row in enumerate(top_buttons, 1):
                raw = row["callback_data"]
                label = label_names.get(raw, raw.replace("_", " ").replace(":", " · "))
                lines.append(f"{index}. {label} — {row['clicks']} clicks / {row['users']} users")
        else:
            lines.append("No user button clicks recorded yet. New clicks will appear here.")
        lines.extend(["", "📆 DAILY CLICKS (LAST 7 DAYS)"])
        if recent_days:
            for row in recent_days:
                lines.append(f"• {row['day']}: {row['clicks']} clicks")
        else:
            lines.append("No activity recorded yet.")
        lines.append("\nOnly non-admin user clicks are counted. Tracking starts after this update.")
        keyboard = grid_keyboard([
            [InlineKeyboardButton("🔄 Refresh Analytics", callback_data="admin_button_analytics")],
            [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]
        ])
        await safe_edit(query, "\n".join(lines), keyboard)
        return

    if data == "admin_user_stats":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return

        now = datetime.now(timezone.utc)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
        active_start = (now - timedelta(days=30)).isoformat(timespec="seconds")
        with connect() as db:
            total_users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            new_this_month = db.execute(
                "SELECT COUNT(*) FROM users WHERE created_at IS NOT NULL AND created_at >= ?",
                (month_start,)
            ).fetchone()[0]
            active_30d = db.execute(
                "SELECT COUNT(*) FROM users WHERE last_active_at IS NOT NULL AND last_active_at >= ?",
                (active_start,)
            ).fetchone()[0]
            visits_30d = db.execute(
                "SELECT COUNT(*) FROM button_clicks WHERE clicked_at >= ?",
                (active_start,)
            ).fetchone()[0]
            new_today = db.execute(
                "SELECT COUNT(*) FROM users WHERE created_at IS NOT NULL AND created_at >= ?",
                (now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds"),)
            ).fetchone()[0]

        stats_text = (
            "👥 LIVE USER STATISTICS\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            f"👤 Total registered users: {total_users}\n\n"
            f"🆕 New users this month: {new_this_month}\n"
            f"📅 New users today: {new_today}\n\n"
            f"🟢 Active users (last 30 days): {active_30d}\n"
            f"🖱️ Button clicks (last 30 days): {visits_30d}\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🔄 Tap Refresh to update these figures.\n\n"
            "ℹ️ Registration tracking started with this update. Older accounts without a saved registration date are included in the total, but not in the new-user counts."
        )
        await safe_edit(query, stats_text, grid_keyboard([
            [InlineKeyboardButton("🔄 Refresh User Statistics", callback_data="admin_user_stats")],
            [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]
        ]))
        return

    if data == "admin_chatcheck":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        await safe_answer(query, "Checking configured Telegram chats…")
        bot_user = await ctx.bot.get_me()
        lines = ["🔎 TELEGRAM CHAT ACCESS CHECK", "━━━━━━━━━━━━━━━━━━", ""]
        for chat_id in sorted(ALL_TON_GRAM_CHAT_IDS):
            try:
                chat = await ctx.bot.get_chat(chat_id)
                try:
                    member = await ctx.bot.get_chat_member(chat_id, bot_user.id)
                    status = member.status
                except Exception as exc:
                    status = f"Could not verify ({type(exc).__name__})"
                title = getattr(chat, "title", None) or getattr(chat, "full_name", None) or "No title returned"
                username = getattr(chat, "username", None)
                lines.extend([
                    f"✅ {title}",
                    f"ID: {chat.id}",
                    f"Type: {chat.type}",
                    f"Username: @{username}" if username else "Username: private / not set",
                    f"Bot status: {status}",
                    ""
                ])
            except Exception as exc:
                lines.extend([
                    f"❌ Chat ID: {chat_id}",
                    f"Telegram lookup failed: {type(exc).__name__}: {str(exc)[:160]}",
                    ""
                ])
        lines.append("This is a read-only check. No messages or chat settings are changed.")
        await safe_edit(query, "\n".join(lines), grid_keyboard([
            [InlineKeyboardButton("🔄 Check Again", callback_data="admin_chatcheck")],
            [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]
        ]))
        return

    if data == "admin_chat_stats":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        with connect() as db:
            totals = {
                kind: db.execute(
                    "SELECT COUNT(*) FROM bot_chats WHERE chat_type=?",
                    (kind,)
                ).fetchone()[0]
                for kind in ("channel", "group", "supergroup")
            }
            active = {
                kind: db.execute(
                    "SELECT COUNT(*) FROM bot_chats WHERE chat_type=? AND is_present=1",
                    (kind,)
                ).fetchone()[0]
                for kind in ("channel", "group", "supergroup")
            }
            recent = db.execute(
                "SELECT chat_type, title, username, status, last_update_at "
                "FROM bot_chats ORDER BY last_update_at DESC LIMIT 10"
            ).fetchall()

        total_groups = totals["group"] + totals["supergroup"]
        active_groups = active["group"] + active["supergroup"]
        lines = [
            "📡 BOT CHANNEL & GROUP STATISTICS",
            "━━━━━━━━━━━━━━━━━━",
            "",
            f"📢 Channels recorded: {totals['channel']}",
            f"🟢 Channels bot is currently in: {active['channel']}",
            "",
            f"👥 Groups recorded: {total_groups}",
            f"🟢 Groups bot is currently in: {active_groups}",
            "",
            f"📊 Total chats recorded: {totals['channel'] + total_groups}",
            f"🟢 Total chats bot is currently in: {active['channel'] + active_groups}",
            "",
            "━━━━━━━━━━━━━━━━━━",
            "RECENT CHAT MEMBERSHIP UPDATES",
        ]
        if recent:
            for row in recent:
                label = "Channel" if row["chat_type"] == "channel" else "Group"
                name = row["title"] or (f"@{row['username']}" if row["username"] else str(row["chat_type"]))
                presence = "In chat" if row["status"] in {"member", "administrator", "creator"} else f"Status: {row['status']}"
                lines.append(f"• {label}: {name[:48]} — {presence}")
        else:
            lines.append("No channel or group membership updates have been recorded yet.")

        lines.extend([
            "",
            "ℹ️ Counts begin when Telegram sends a bot membership update. "
            "This tracks chats where the bot was added or removed; it cannot discover chats that used the bot before tracking was enabled."
        ])
        await safe_edit(query, "\n".join(lines), grid_keyboard([
            [InlineKeyboardButton("🔄 Refresh", callback_data="admin_chat_stats")],
            [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]
        ]))
        return

    if data == "admin_stats":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        with connect() as db:
            total_users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            total_visits = db.execute("SELECT value FROM bot_analytics WHERE metric='total_visits'").fetchone()[0]
            total_orders = db.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
            pending = db.execute("SELECT COUNT(*) FROM orders WHERE UPPER(status)='PENDING'").fetchone()[0]
            approved = db.execute("SELECT COUNT(*) FROM orders WHERE UPPER(status)='APPROVED'").fetchone()[0]
            rejected = db.execute("SELECT COUNT(*) FROM orders WHERE UPPER(status)='REJECTED'").fetchone()[0]
            buyers = db.execute("SELECT COUNT(DISTINCT user_id) FROM orders WHERE UPPER(kind)='BUY_STARS'").fetchone()[0]
            sellers = db.execute("SELECT COUNT(DISTINCT user_id) FROM orders WHERE UPPER(kind)='SELL_STARS'").fetchone()[0]
        stats_text = (
            "📊 TELEGRAM USER & BOT ANALYTICS\n\n"
            f"👁️ Total bot visits (/start activations): {total_visits}\n"
            f"👥 Unique users registered with bot: {total_users}\n"
            f"🛡️ Configured admins: {len(ADMIN_IDS)}\n\n"
            f"🛒 Users who placed BUY orders: {buyers}\n"
            f"⭐ Users who placed SELL orders: {sellers}\n\n"
            f"📦 Total orders: {total_orders}\n"
            f"⏳ Pending orders: {pending}\n"
            f"✅ Approved orders: {approved}\n"
            f"❌ Rejected orders: {rejected}\n\n"
            "Note: This counts users registered with this bot, not all Telegram users worldwide."
        )
        await safe_edit(query, stats_text, grid_keyboard([[InlineKeyboardButton("🔄 Refresh", callback_data="admin_stats")], [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]]))
        return

    if data == "admin_private_messages":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data.clear()
        await safe_edit(query, "💬 PRIVATE MESSAGING\n━━━━━━━━━━━━━━━━━━\n\nSearch existing TON/GRAM Exchange users by username. Only users who have already started this bot can be found and contacted.", grid_keyboard([
            [InlineKeyboardButton("🔎 Search Username", callback_data="admin_pm_search")],
            [InlineKeyboardButton("📋 Recent Messages", callback_data="admin_pm_history")],
            [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]
        ]))
        return

    if data == "admin_pm_search":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data.clear()
        ctx.user_data["mode"] = "admin_pm_search"
        await safe_edit(query, "🔎 USERNAME SEARCH\n━━━━━━━━━━━━━━━━━━\n\nSend a username, for example @username. Only existing bot users can be searched.")
        return

    if data.startswith("admin_pm_user:"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        try:
            recipient_id = int(data.split(":", 1)[1])
        except ValueError:
            await safe_answer(query, "Invalid user.", show_alert=True)
            return
        with connect() as db:
            target = db.execute("SELECT id,username FROM users WHERE id=?", (recipient_id,)).fetchone()
        if not target:
            await safe_answer(query, "User not found.", show_alert=True)
            return
        ctx.user_data.clear()
        ctx.user_data["pm_recipient_id"] = recipient_id
        label = ("@" + target["username"].lstrip("@")) if target["username"] else str(recipient_id)
        await safe_edit(query, f"👤 USER FOUND\nUsername: {label}\nTelegram ID: {recipient_id}\n🟢 User has started this bot.\n\nChoose message type:", grid_keyboard([
            [InlineKeyboardButton("🆓 Send Free Message", callback_data="admin_pm_free")],
            [InlineKeyboardButton("⭐ Send Paid Message", callback_data="admin_pm_paid")],
            [InlineKeyboardButton("🔎 Search Another", callback_data="admin_pm_search")],
            [InlineKeyboardButton("⬅️ Messaging Menu", callback_data="admin_private_messages")]
        ]))
        return

    if data in ("admin_pm_free", "admin_pm_paid"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        if not ctx.user_data.get("pm_recipient_id"):
            await safe_answer(query, "Search for a recipient first.", show_alert=True)
            return
        ctx.user_data["mode"] = "admin_pm_free_body" if data == "admin_pm_free" else "admin_pm_paid_body"
        await safe_edit(query, "Send the text message now.\n\nRecipient heading:\n⚠️ TELEGRAM SERVICE NOTIFICATION")
        return

    if data == "admin_pm_history":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        with connect() as db:
            rows = db.execute("SELECT id,recipient_id,stars,status,created_at FROM admin_private_messages ORDER BY id DESC LIMIT 10").fetchall()
        lines = ["📋 PRIVATE MESSAGE HISTORY", "━━━━━━━━━━━━━━━━━━"]
        for row in rows:
            lines.append(f"#{row['id']} → {row['recipient_id']} | {row['stars']}⭐ | {row['status']} | {row['created_at']}")
        if not rows:
            lines.append("No private messages yet.")
        await safe_edit(query, "\n".join(lines), grid_keyboard([
            [InlineKeyboardButton("🔄 Refresh", callback_data="admin_pm_history")],
            [InlineKeyboardButton("⬅️ Messaging Menu", callback_data="admin_private_messages")]
        ]))
        return

    if data == "admin_broadcast":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data["mode"] = "broadcast"
        await safe_edit(query, "📢 Send the message you want to broadcast to all bot users.")
        return

    if data == "admin_vouch":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data["mode"] = "add_vouch"
        await safe_edit(query, "⭐ Send the vouch text to add.")
        return

    if data == "admin_join_verification":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data["mode"] = "join_verification_edit"
        await safe_edit(
            query,
            "🛡️ CURRENT JOIN REQUEST VERIFICATION MESSAGE\n\n"
            + get_join_verification_message()
            + "\n\nSend the replacement message now. This is sent privately to people who request to join the configured group, before approval. The channel buttons and verification button are added automatically."
        )
        return

    if data == "admin_join_welcome":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data["mode"] = "join_welcome_edit"
        await safe_edit(
            query,
            "✉️ CURRENT JOIN WELCOME MESSAGE\n\n"
            + get_join_welcome_message()
            + "\n\nSend the new message now. This message will be sent privately "
              "to approved members after they open the personal bot link and press Start."
        )
        return

    if data.startswith("join_verify:"):
        token = data.split(":", 1)[1]
        with connect() as db:
            verification = db.execute(
                "SELECT user_id,target_chat_id,approved FROM join_verifications WHERE token=?",
                (token,)
            ).fetchone()
        if not verification or int(verification["user_id"]) != uid:
            await safe_answer(query, "This verification request is invalid.", show_alert=True)
            return
        if verification["approved"]:
            await safe_answer(query, "Your group request has already been approved.", show_alert=True)
            return
        missing = []
        try:
            for channel_id, _link in VERIFICATION_CHANNELS:
                member = await ctx.bot.get_chat_member(channel_id, uid)
                if member.status not in ("member", "administrator", "creator") and not (
                    member.status == "restricted" and getattr(member, "is_member", False)
                ):
                    missing.append(channel_id)
        except Exception:
            logging.exception("Join request channel membership check failed")
            await safe_answer(query, 
                "I couldn't check channel membership. The bot must be an admin in the required channel.",
                show_alert=True
            )
            return
        if missing:
            await safe_answer(query, "Join both required channels, then verify again.", show_alert=True)
            return
        try:
            await ctx.bot.approve_chat_join_request(
                chat_id=int(verification["target_chat_id"]),
                user_id=uid
            )
            with connect() as db:
                db.execute("UPDATE join_verifications SET approved=1 WHERE token=?", (token,))
            await safe_edit(
                query,
                "✅ Membership verified! Your request has been approved. Welcome to TON/GRAM Exchange!"
            )
        except Exception:
            logging.exception("Automatic join request approval failed")
            await safe_answer(query, 
                "Verification passed, but Telegram could not approve the request. Please contact an admin.",
                show_alert=True
            )
        return

    if data.startswith("task_submitproof:"):
        try:
            task_id = int(data.split(":", 1)[1])
        except ValueError:
            await safe_answer(query, "Invalid task.", show_alert=True)
            return
        with connect() as db:
            task = db.execute("SELECT id,title,chat_id,reward FROM tasks WHERE id=?", (task_id,)).fetchone()
            claim = db.execute("SELECT status FROM task_claims WHERE task_id=? AND user_id=?", (task_id, uid)).fetchone()
        if not task:
            await safe_answer(query, "Task not found.", show_alert=True)
            return
        if task["chat_id"]:
            await safe_answer(query, "Use membership verification for this Telegram task.", show_alert=True)
            return
        if claim and claim["status"] == "COMPLETED":
            await safe_answer(query, "This task is already completed.", show_alert=True)
            return
        if claim and claim["status"] == "PENDING":
            await safe_answer(query, "Your proof is already awaiting admin review.", show_alert=True)
            return
        ctx.user_data["mode"] = "task_proof"
        ctx.user_data["task_proof_id"] = task_id
        await safe_edit(query, f"📸 SUBMIT TASK PROOF\n\nTask: {task['title']}\nReward: ${Decimal(task['reward']):.2f} USDT\n\nSend a screenshot showing that you completed this task. Your proof will be reviewed by an admin before the reward is credited.")
        return

    if data.startswith("task_proof_approve:") or data.startswith("task_proof_reject:"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        action, raw_id = data.split(":", 1)
        try:
            claim_id = int(raw_id)
        except ValueError:
            await safe_answer(query, "Invalid proof request.", show_alert=True)
            return
        with connect() as db:
            row = db.execute(
                "SELECT tc.id,tc.task_id,tc.user_id,tc.status,t.title,t.reward FROM task_claims tc JOIN tasks t ON t.id=tc.task_id WHERE tc.id=?",
                (claim_id,)
            ).fetchone()
            if not row or row["status"] != "PENDING":
                await safe_answer(query, "This proof has already been reviewed.", show_alert=True)
                return
            if action == "task_proof_approve":
                cur = db.execute("UPDATE task_claims SET status='COMPLETED' WHERE id=? AND status='PENDING'", (claim_id,))
                if cur.rowcount:
                    db.execute("INSERT OR IGNORE INTO task_rewards(user_id,balance,earned_total) VALUES(?,?,?)", (row["user_id"],"0.00","0.00"))
                    db.execute("UPDATE task_rewards SET balance=printf('%.2f',CAST(balance AS REAL)+?), earned_total=printf('%.2f',CAST(earned_total AS REAL)+?) WHERE user_id=?", (row["reward"], row["reward"], row["user_id"]))
            else:
                cur = db.execute("UPDATE task_claims SET status='REJECTED' WHERE id=? AND status='PENDING'", (claim_id,))
        if not cur.rowcount:
            await safe_answer(query, "This proof has already been reviewed.", show_alert=True)
            return
        if action == "task_proof_approve":
            try:
                await ctx.bot.send_message(row["user_id"], f"✅ Your proof for “{row['title']}” was approved. ${Decimal(row['reward']):.2f} USDT has been added to your task rewards balance.")
            except Exception:
                logging.warning("Could not notify user %s about approved task proof", row["user_id"])
            await safe_answer(query, f"Proof approved. ${Decimal(row['reward']):.2f} credited.")
            await safe_edit(query, f"✅ PROOF APPROVED\n\nUser ID: {row['user_id']}\nTask: {row['title']}\nReward: ${Decimal(row['reward']):.2f} USDT")
        else:
            try:
                await ctx.bot.send_message(row["user_id"], f"❌ Your proof for “{row['title']}” was rejected. Please open Community Tasks and submit a clearer screenshot.")
            except Exception:
                logging.warning("Could not notify user %s about rejected task proof", row["user_id"])
            await safe_answer(query, "Proof rejected.")
            await safe_edit(query, f"❌ PROOF REJECTED\n\nUser ID: {row['user_id']}\nTask: {row['title']}")
        return

    if data.startswith("task_verify:"):
        try:
            task_id = int(data.split(":", 1)[1])
        except ValueError:
            await safe_answer(query, "Invalid task.", show_alert=True)
            return
        with connect() as db:
            task = db.execute("SELECT id,title,link,chat_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            existing = db.execute("SELECT id FROM task_claims WHERE task_id=? AND user_id=?", (task_id,uid)).fetchone()
        if not task:
            await safe_answer(query, "Task not found.", show_alert=True)
            return
        if existing:
            await safe_answer(query, "You have already submitted this task.", show_alert=True)
            return
        if not task["chat_id"]:
            await safe_answer(query, "Please submit proof using the Submit proof button.", show_alert=True)
            return
        try:
            member = await ctx.bot.get_chat_member(int(task["chat_id"]), uid)
        except Exception as exc:
            logging.warning("Private channel verification failed: %s", exc)
            await safe_answer(query, "Verification failed. Confirm the bot is an administrator in this channel and the channel ID is correct.", show_alert=True)
            return
        if member.status not in ("member", "administrator", "creator"):
            await safe_answer(query, "Join the channel first, then verify again.", show_alert=True)
            return
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute("INSERT OR IGNORE INTO task_claims(task_id,user_id,status,created) VALUES(?,?,?,?)", (task_id,uid,"COMPLETED",datetime.utcnow().isoformat()))
            if cur.rowcount:
                db.execute("INSERT OR IGNORE INTO task_rewards(user_id,balance,earned_total) VALUES(?,?,?)", (uid,"0.00","0.00"))
                db.execute("UPDATE task_rewards SET balance=printf('%.2f',CAST(balance AS REAL)+0.50), earned_total=printf('%.2f',CAST(earned_total AS REAL)+0.50) WHERE user_id=?", (uid,))
        if not cur.rowcount:
            await safe_answer(query, "This task was already credited.", show_alert=True)
            return
        await safe_answer(query, "Verified! $0.50 USDT added.")
        await safe_edit(query, "TASK COMPLETED. $0.50 USDT has been added to your task rewards balance.", grid_keyboard([[InlineKeyboardButton("View Rewards", callback_data="rewards_dashboard")], [InlineKeyboardButton("Back to Tasks", callback_data="tasks")]]))
        return

    if data == "task_withdraw_request":
        with connect() as db:
            row = db.execute("SELECT balance FROM task_rewards WHERE user_id=?", (uid,)).fetchone()
        balance = Decimal(row["balance"]) if row else Decimal("0.00")
        if balance < Decimal("5.00"):
            await safe_answer(query, "Minimum withdrawal is $5.00 USDT.", show_alert=True)
            return
        if not has_active_premium(uid):
            await safe_edit(
                query,
                "🛡️ HUMAN VERIFICATION — PREMIUM REQUIRED\n"
                "━━━━━━━━━━━━━━━━━━\n\n"
                "Activate Premium before requesting a withdrawal. This paid step helps deter automated accounts, but cannot guarantee that every account is human.\n\n"
                "💎 12 months Premium\n"
                "⭐ 300 Telegram Stars OR the TON equivalent at the live rate.\n\n"
                "Your earned rewards stay safely in your balance. No task earnings are deducted for Premium.",
                grid_keyboard([
                    [InlineKeyboardButton("⭐ Pay 300 Telegram Stars", callback_data="withdraw_premium:stars")],
                    [InlineKeyboardButton("💎 Pay with Tonkeeper", callback_data="withdraw_premium:ton")],
                    [InlineKeyboardButton("⬅️ Back to Rewards", callback_data="rewards_dashboard")]
                ])
            )
            return
        ctx.user_data["mode"] = "task_withdraw_wallet"
        await safe_edit(
            query,
            "💎 TON WITHDRAWAL\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "Send your TON wallet address (Tonkeeper address) below.\n\n"
            "Your USDT rewards will be converted to TON using the current TON/USD rate when you submit your request.\n\n"
            "An admin will review your request and send the TON payout."
        )
        return

    if data == "admin_task_withdrawals":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        with connect() as db:
            rows = db.execute("SELECT * FROM task_withdrawals WHERE status='PENDING' ORDER BY id").fetchall()
        if not rows:
            await safe_edit(query, "No pending task withdrawals.", grid_keyboard([[InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]]))
            return
        msg = "💸 PENDING TASK WITHDRAWALS\n\n"
        buttons = []
        for w in rows:
            ton_amount = Decimal(w["ton_amount"] or "0")
            msg += "Request #" + str(w["id"]) + "\nUser: " + str(w["user_id"]) + "\nReward value: $" + format(Decimal(w["amount"]), ".2f") + " USDT\nTON payout: " + format(ton_amount, ".6f") + " TON\nRate: $" + format(Decimal(w["ton_usd_price"] or "0"), ".4f") + " per TON\nTON wallet: " + w["wallet"] + "\n\n"
            buttons.append([InlineKeyboardButton("Mark #" + str(w["id"]) + " Paid", callback_data="task_withdraw_paid:" + str(w["id"])), InlineKeyboardButton("Reject", callback_data="task_withdraw_reject:" + str(w["id"]))])
        buttons.append([InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")])
        await safe_edit(query, msg, grid_keyboard(buttons))
        return

    if data.startswith(("task_withdraw_paid:", "task_withdraw_reject:")):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        action, raw_id = data.split(":", 1)
        try:
            wid = int(raw_id)
        except ValueError:
            await safe_answer(query, "Invalid request.", show_alert=True)
            return
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            w = db.execute("SELECT * FROM task_withdrawals WHERE id=?", (wid,)).fetchone()
            if not w or w["status"] != "PENDING":
                db.rollback()
                await safe_answer(query, "Already processed or not found.", show_alert=True)
                return
            if action == "task_withdraw_paid":
                changed = db.execute(
                    "UPDATE task_withdrawals SET status='PAID',paid_at=? WHERE id=? AND status='PENDING'",
                    (datetime.utcnow().isoformat(), wid)
                ).rowcount
            else:
                changed = db.execute(
                    "UPDATE task_withdrawals SET status='REJECTED' WHERE id=? AND status='PENDING'",
                    (wid,)
                ).rowcount
                if changed:
                    # Restore the full USDT reward amount to the user's withdrawable task wallet.
                    db.execute(
                        "INSERT INTO task_rewards(user_id,balance,earned_total) VALUES(?,?, '0.00') "
                        "ON CONFLICT(user_id) DO UPDATE SET "
                        "balance=printf('%.2f',CAST(task_rewards.balance AS REAL)+CAST(excluded.balance AS REAL))",
                        (w["user_id"], w["amount"])
                    )
            if not changed:
                db.rollback()
                await safe_answer(query, "This withdrawal was already processed.", show_alert=True)
                return
            db.commit()
        try:
            note = "Your TON payout was marked as sent by the admin." if action == "task_withdraw_paid" else "Your withdrawal was rejected and the amount was returned to your rewards balance."
            await ctx.bot.send_message(w["user_id"], "Task withdrawal #" + str(wid) + ": " + note)
        except Exception:
            pass
        await safe_answer(query, "Withdrawal updated.")
        await safe_edit(query, "Withdrawal #" + str(wid) + " updated.", grid_keyboard([[InlineKeyboardButton("Refresh", callback_data="admin_task_withdrawals")], [InlineKeyboardButton("Admin Panel", callback_data="admin_home")]]))
        return

    if data == "admin_tasks":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        with connect() as db:
            task_rows = db.execute("SELECT id, title, link FROM tasks ORDER BY id DESC").fetchall()
        task_text = "📋 TASK MANAGEMENT\n\n"
        task_buttons = []
        if task_rows:
            for task in task_rows:
                task_text += f"#{task['id']} — {task['title']}\n{task['link']}\n"
                task_text += "\n"
                task_buttons.append([InlineKeyboardButton(f"🗑️ Remove: {task['title'][:30]}", callback_data=f"task_delete:{task['id']}")])
        else:
            task_text += "No tasks have been added yet.\n\n"
        task_buttons.extend([
            [InlineKeyboardButton("🏆 Task Leaderboard (Admin)", callback_data="admin_task_leaderboard")],
            [InlineKeyboardButton("➕ Add Join Task", callback_data="task_add")],
            [InlineKeyboardButton("🔄 Refresh", callback_data="admin_tasks")],
            [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]
        ])
        await safe_edit(query, task_text, grid_keyboard(task_buttons))
        return

    if data == "admin_task_leaderboard":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        with connect() as db:
            leaders = db.execute(
                "SELECT tc.user_id, u.username, COUNT(*) AS completed_tasks, "
                "COUNT(DISTINCT tc.task_id) AS unique_tasks, "
                "COALESCE(tr.earned_total, '0.00') AS earned_total "
                "FROM task_claims tc "
                "LEFT JOIN users u ON u.id=tc.user_id "
                "LEFT JOIN task_rewards tr ON tr.user_id=tc.user_id "
                "WHERE tc.status='COMPLETED' "
                "GROUP BY tc.user_id, u.username, tr.earned_total "
                "ORDER BY completed_tasks DESC, CAST(earned_total AS REAL) DESC, tc.user_id ASC "
                "LIMIT 20"
            ).fetchall()
            totals = db.execute(
                "SELECT COUNT(*) AS completed_claims, COUNT(DISTINCT user_id) AS participants "
                "FROM task_claims WHERE status='COMPLETED'"
            ).fetchone()
        leaderboard = (
            "🏆 ADMIN TASK LEADERBOARD\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"✅ Approved task completions: {totals['completed_claims']}\n"
            f"👥 Users with approved tasks: {totals['participants']}\n\n"
            "TOP TASK COMPLETERS\n"
        )
        if not leaders:
            leaderboard += "\nNo approved task completions yet."
        else:
            for rank, row in enumerate(leaders, start=1):
                username = ("@" + row["username"]) if row["username"] else f"User {row['user_id']}"
                leaderboard += (
                    f"\n{rank}. {username}\n"
                    f"   ✅ Tasks completed: {row['completed_tasks']}\n"
                    f"   💵 Task rewards earned: ${float(row['earned_total']):.2f} USDT"
                )
        await safe_edit(
            query,
            leaderboard,
            grid_keyboard([
                [InlineKeyboardButton("🔄 Refresh", callback_data="admin_task_leaderboard")],
                [InlineKeyboardButton("📋 Manage Tasks", callback_data="admin_tasks")],
                [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]
            ])
        )
        return

    if data == "task_add":
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        ctx.user_data["mode"] = "task_add_title"
        await safe_edit(query, "➕ ADD COMMUNITY TASK\n\nSend the task title (example: Join TON Community).")
        return

    if data.startswith("task_delete:"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return
        try:
            task_id = int(data.split(":", 1)[1])
        except ValueError:
            await safe_answer(query, "Invalid task.", show_alert=True)
            return
        with connect() as db:
            db.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        await safe_answer(query, "Task removed.")
        with connect() as db:
            task_rows = db.execute("SELECT id, title, link FROM tasks ORDER BY id DESC").fetchall()
        task_text = "📋 TASK MANAGEMENT\n\n"
        task_buttons = []
        if task_rows:
            for task in task_rows:
                task_text += f"#{task['id']} — {task['title']}\n{task['link']}\n"
                task_text += "\n"
                task_buttons.append([InlineKeyboardButton(f"🗑️ Remove: {task['title'][:30]}", callback_data=f"task_delete:{task['id']}")])
        else:
            task_text += "No tasks have been added yet.\n\n"
        task_buttons.extend([[InlineKeyboardButton("➕ Add Join Task", callback_data="task_add")], [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]])
        await safe_edit(query, task_text, grid_keyboard(task_buttons))
        return
    # --------------------------------------
    # ADMIN: VIEW PENDING ORDERS
    # --------------------------------------

    if data in ("admin_orders", "admin_pending"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return

        with connect() as db:
            rows = db.execute(
                "SELECT * FROM orders WHERE UPPER(status) IN ('PENDING','PAID') "
                "ORDER BY id DESC LIMIT 20"
            ).fetchall()

        if not rows:
            await safe_edit(query, "✅ No pending orders.")
            return

        message = "📋 ORDERS AWAITING REVIEW / FULFILMENT\n\n"

        buttons = []

        for order in rows:
            customer = get_user(order["user_id"])
            customer_name = ("@" + customer["username"]) if customer and customer["username"] else f"User ID: {order['user_id']} (no username)"
            message += (
                f"Order #{order['id']} — {order['kind']}\n"
                f"Customer: {customer_name}\n"
                f"Amount: ${order['amount']}\n"
                f"Details: {order['details']}\n"
                f"Status: {order['status']}\n"
                "--------------------\n"
            )

            buttons.append([
                InlineKeyboardButton(
                    f"View #{order['id']}",
                    callback_data=f"view:{order['id']}"
                )
            ])

        await safe_edit(
            query,
            message,
            grid_keyboard(buttons)
        )
        return

    # --------------------------------------
    # ADMIN: VIEW ORDER
    # --------------------------------------

    if data.startswith("view:"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return

        oid = int(data.split(":")[1])
        order = get_order(oid)

        if not order:
            await safe_answer(query, "Order not found.", show_alert=True)
            return

        customer = get_user(order["user_id"])
        customer_name = ("@" + customer["username"]) if customer and customer["username"] else f"User ID: {order['user_id']} (no username)"
        message = (
            f"📦 ORDER #{oid}\n\n"
            f"Customer: {customer_name}\n"
            f"Type: {order['kind']}\n"
            f"Details: {order['details']}\n"
            f"Amount: ${order['amount']}\n"
            f"Reference: {order['reference'] or 'Not submitted'}\n"
            f"Status: {order['status']}"
        )

        buttons = [
            [
                InlineKeyboardButton(
                    "🏦 Review bank payout" if order["kind"] == "SELL_STARS" and "Payout method: Local bank transfer" in (order["details"] or "") else ("💵 Confirm Stars & Release USDT" if order["kind"] == "SELL_STARS" else "✅ Approve"),
                    callback_data=f"approve:{oid}"
                ),
                InlineKeyboardButton(
                    "❌ Reject",
                    callback_data=f"reject:{oid}"
                )
            ],
            [
                InlineKeyboardButton(
                    "⬅️ Pending orders",
                    callback_data="admin_orders"
                )
            ]
        ]

        await safe_edit(
            query,
            message,
            grid_keyboard(buttons)
        )
        return

    # --------------------------------------
    # ADMIN: APPROVE ORDER
    # --------------------------------------

    if data.startswith("approve:"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return

        oid = int(data.split(":")[1])

        with connect() as db:
            order = db.execute(
                "SELECT * FROM orders WHERE id=?",
                (oid,)
            ).fetchone()

            if not order:
                await safe_answer(query, "Order not found.", show_alert=True)
                return

            current_status = str(order["status"]).upper()
            order_reference = str(order["reference"] or "")

            # A Stars invoice order cannot be approved until Telegram's
            # successful_payment update has recorded the charge ID.
            if order_reference.startswith((
                "PAYMENT:TELEGRAM_STARS:",
                "PAYMENT:SELL_STARS:",
                "PAYMENT:TON_PENDING"
            )):
                await safe_answer(query, 
                    "Payment is NOT verified yet. Do not approve this order.",
                    show_alert=True
                )
                return
            if order_reference.startswith("TON_TX:"):
                # A TON transaction hash is only a claim until the admin checks it on-chain.
                logging.info("Admin reviewing TON transaction reference for order %s", oid)

            if current_status not in ("PENDING", "PAID"):
                await safe_answer(query, 
                    "This order has already been processed.",
                    show_alert=True
                )
                return

            db.execute(
                "UPDATE orders SET status='approved' WHERE id=?",
                (oid,)
            )

            premium_expiry_value = None
            if order["kind"] in ("WITHDRAWAL_PREMIUM", "PREMIUM_SUBSCRIPTION") and order_reference.startswith("TON_TX:"):
                duration_match = re.search(r"\((\d+) days\)", order["details"] or "")
                duration_days = int(duration_match.group(1)) if duration_match else 365
                premium_expiry_value = activate_premium(order["user_id"], oid, "TON_ADMIN_VERIFIED", duration_days)

            # SELL_STARS payout is sent manually by the admin in USDT on TON.

        try:
            await ctx.bot.send_message(
                chat_id=order["user_id"],
                text=(
                    (f"💎 PREMIUM ACTIVATED — Order #{oid}\n\nYour Premium is active until {premium_expiry_value.strftime('%d %b %Y')}." if premium_expiry_value else f"✅ ORDER #{oid} APPROVED\n\n")
                    + ("Your Telegram Stars have been received. The admin will now process your payout to the bank account you provided. You will receive another notification when the transfer is completed." if order["kind"] == "SELL_STARS" and "Payout method: Local bank transfer" in (order["details"] or "") else (f"Your Telegram Stars have been received. The admin will now send ${Decimal(order['amount']):.2f} USDT to your TON wallet. You will receive another confirmation after the transfer." if order["kind"] == "SELL_STARS" else "Your order has been approved by the admin."))
                )
            )
        except Exception:
            pass

        await safe_edit(
            query,
            f"✅ Order #{oid} approved. " + ("Stars receipt confirmed. Send the payout manually to the seller's bank account, then update the order status." if order["kind"] == "SELL_STARS" and "Payout method: Local bank transfer" in (order["details"] or "") else ("Stars receipt confirmed. Send the USDT manually to the seller, then mark the payout complete." if order["kind"] == "SELL_STARS" else ""))
        )
        return

    # --------------------------------------
    # ADMIN: REJECT ORDER
    # --------------------------------------

    if data.startswith("reject:"):
        if not is_admin(uid):
            await safe_answer(query, "Admin access only.", show_alert=True)
            return

        oid = int(data.split(":")[1])

        with connect() as db:
            order = db.execute(
                "SELECT * FROM orders WHERE id=?",
                (oid,)
            ).fetchone()

            if not order:
                await safe_answer(query, "Order not found.", show_alert=True)
                return

            if str(order["status"]).upper() != "PENDING":
                await safe_answer(query, 
                    "This order has already been processed.",
                    show_alert=True
                )
                return

            db.execute(
                "UPDATE orders SET status='rejected' WHERE id=?",
                (oid,)
            )

        try:
            await ctx.bot.send_message(
                chat_id=order["user_id"],
                text=(
                    f"❌ ORDER #{oid} REJECTED\n\n"
                    "Your order was rejected. Please contact support "
                    "if you need assistance."
                )
            )
        except Exception:
            pass

        await safe_edit(
            query,
            f"❌ Order #{oid} has been rejected."
        )
        return

    await safe_answer(query, "Unknown button.", show_alert=True)
  # ==========================================
# PART 4: TEXT HANDLER AND BOT STARTUP
# ==========================================

async def text_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message
    # Channel posts and some service messages have no effective_user.
    if user is None or message is None or (not message.text and not message.photo):
        return
    uid = user.id
    text = message.text.strip() if message.text else ""

    ensure_user(user)

    mode = ctx.user_data.get("mode")

    # Gate fresh customer messages, but never interrupt an active payment, proof,
    # withdrawal, or other multi-step input flow.
    if not mode and not is_admin(uid) and await show_mgram_tasks(message, user):
        return

    if mode == "stars_task_title":
        if not is_admin(uid):
            ctx.user_data.clear()
            await message.reply_text("Admin access only.")
            return
        if not text or len(text)>100:
            await message.reply_text("Send a task title up to 100 characters.")
            return
        ctx.user_data["star_task_title"] = text
        ctx.user_data["mode"] = "stars_task_platform"
        await message.reply_text("Send platform name: Telegram, Instagram, TikTok, YouTube, or another platform.")
        return

    if mode == "stars_task_platform":
        if not text or len(text)>40:
            await message.reply_text("Send a short platform name.")
            return
        ctx.user_data["star_task_platform"] = text
        ctx.user_data["mode"] = "stars_task_link"
        await message.reply_text("Send the full task URL beginning with https://")
        return

    if mode == "stars_task_link":
        parsed = urllib.parse.urlparse(text)
        if parsed.scheme != "https" or not parsed.netloc:
            await message.reply_text("Please send a valid https:// link.")
            return
        ctx.user_data["star_task_link"] = text
        ctx.user_data["mode"] = "stars_task_reward"
        await message.reply_text("Send the reward amount in Stars (20–100).")
        return

    if mode == "stars_task_reward":
        if not text.isdigit() or not 20 <= int(text) <= 100:
            await message.reply_text("Reward must be between 20 and 100 Stars.")
            return
        title=ctx.user_data.get("star_task_title"); platform=ctx.user_data.get("star_task_platform"); link=ctx.user_data.get("star_task_link")
        if not all((title,platform,link)):
            ctx.user_data.clear()
            await message.reply_text("Task setup expired. Start again.")
            return
        with connect() as db:
            db.execute("INSERT INTO stars_tasks(title,link,platform,reward,created) VALUES(?,?,?,?,?)",(title,link,platform,int(text),datetime.now(timezone.utc).isoformat()))
        ctx.user_data.clear()
        await message.reply_text(f"✅ Sponsored task added: {title}\nReward: {int(text)} Telegram Stars.", reply_markup=grid_keyboard([[InlineKeyboardButton("Manage Star Tasks",callback_data="admin_star_tasks")]]))
        return

    if mode == "stars_task_proof":
        task_id=ctx.user_data.get("stars_task_id")
        if not task_id:
            ctx.user_data.clear()
            await message.reply_text("Submission expired. Reopen the task list.")
            return
        if not message.photo:
            await message.reply_text("Please send a screenshot/photo as proof.")
            return
        with connect() as db:
            task=db.execute("SELECT title FROM stars_tasks WHERE id=? AND active=1",(task_id,)).fetchone()
            previous=db.execute("SELECT id,status FROM stars_task_submissions WHERE task_id=? AND user_id=?",(task_id,uid)).fetchone()
            if not task:
                ctx.user_data.clear()
                await message.reply_text("Task no longer available.")
                return
            if previous and previous["status"] in ("PENDING","APPROVED"):
                ctx.user_data.clear()
                await message.reply_text("You already have a submission for this task.")
                return
            db.execute("INSERT INTO stars_task_submissions(task_id,user_id,proof,status,created) VALUES(?,?,?,'PENDING',?) ON CONFLICT(task_id,user_id) DO UPDATE SET proof=excluded.proof,status='PENDING',created=excluded.created,reviewed_at=NULL",
                       (task_id,uid,message.photo[-1].file_id,datetime.now(timezone.utc).isoformat()))
            sid=db.execute("SELECT id FROM stars_task_submissions WHERE task_id=? AND user_id=?",(task_id,uid)).fetchone()["id"]
        ctx.user_data.clear()
        await message.reply_text("✅ Proof submitted. Your Stars will be credited after admin approval.")
        for admin_id in ADMIN_IDS:
            try:
                await ctx.bot.send_photo(chat_id=admin_id,photo=message.photo[-1].file_id,
                    caption=f"⭐ NEW STAR TASK PROOF\nSubmission: #{sid}\nUser: {uid}\nTask: {task['title']}",
                    reply_markup=grid_keyboard([[InlineKeyboardButton("Review pending proofs",callback_data="admin_star_reviews")]]))
            except Exception:
                logging.exception("Could not send Stars proof to admin %s",admin_id)
        return

    if mode == "sell":
        if not text.isdigit():
            await message.reply_text("Please enter the Stars quantity as a whole number, for example 100.")
            return
        quantity = int(text)
        if quantity < 1 or quantity > 100000:
            await message.reply_text("Please enter a quantity between 1 and 100,000 Stars.")
            return
        rate = get_sell_rate()
        bonus_rate = BONUS if quantity >= BONUS_MIN else Decimal("0")
        payout = (Decimal(quantity) * rate * (Decimal("1") + bonus_rate)).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")
        ctx.user_data["sell_quantity"] = quantity
        ctx.user_data["sell_amount"] = str(payout)
        ctx.user_data["mode"] = "sell_payout_method"
        await message.reply_text(
            f"⭐ SELL STARS QUOTE\n━━━━━━━━━━━━━━━━━━\n\n"
            f"Stars to sell: {quantity:,}\n"
            f"Rate: ${rate} per Star\n"
            f"Bonus: {BONUS * 100}% " + ("(applied)\n" if quantity >= BONUS_MIN else "(not applied)\n") +
            f"💵 Estimated payout: ${payout:.2f} USDT\n\n"
            "Choose how you want to receive your payout:",
            reply_markup=grid_keyboard([
                [InlineKeyboardButton("💎 USDT on TON", callback_data="sellpay:usdt")],
                [InlineKeyboardButton("🏦 Local Bank Transfer", callback_data="sellpay:bank")],
                [InlineKeyboardButton("❌ Cancel", callback_data="back")]
            ])
        )
        return

    if mode == "sell_wallet":
        wallet = text.strip()
        is_friendly = bool(re.fullmatch(r"(?:EQ|UQ)[A-Za-z0-9_-]{46}", wallet))
        is_raw = bool(re.fullmatch(r"-?\d+:[0-9a-fA-F]{64}", wallet))
        if not (is_friendly or is_raw):
            await message.reply_text("That TON wallet address is not valid. Send your public Tonkeeper address (usually starts with EQ or UQ).")
            return
        quantity = ctx.user_data.get("sell_quantity")
        amount = ctx.user_data.get("sell_amount")
        if not quantity or not amount:
            ctx.user_data.clear()
            await message.reply_text("Your Sell Stars quote expired. Please start again from Sell Stars.")
            return
        details = f"Stars quantity: {quantity} | Payout method: USDT on TON | TON wallet: {wallet}"
        oid = create_order(uid, "SELL_STARS", details, amount)
        with connect() as db:
            db.execute("UPDATE orders SET reference=? WHERE id=?", (f"PAYMENT:SELL_STARS:{int(quantity)}", oid))
        ctx.user_data.clear()
        await ctx.bot.send_invoice(
            chat_id=uid, title=f"Sell {quantity} Telegram Stars",
            description=f"Transfer {quantity} Telegram Stars to TON/GRAM Exchange. Estimated payout: ${Decimal(amount):.2f} USDT to your TON wallet.",
            payload=f"tgstars:{oid}:{int(quantity)}", provider_token="", currency="XTR",
            prices=[LabeledPrice(label=f"{quantity} Telegram Stars", amount=int(quantity))],
            need_name=False, need_phone_number=False, need_email=False,
            need_shipping_address=False, is_flexible=False
        )
        return

    if mode == "sell_bank_country":
        if not text or len(text) > 60:
            await message.reply_text("Please enter a valid country name.")
            return
        ctx.user_data["sell_bank_country"] = text
        ctx.user_data["mode"] = "sell_bank_details"
        await message.reply_text("Now send your bank details in one message: bank name, account holder name, and account number. Do not send card PINs, passwords, or OTPs.")
        return

    if mode == "sell_bank_details":
        if len(text) < 8 or len(text) > 300:
            await message.reply_text("Please send complete bank details (maximum 300 characters).")
            return
        quantity = ctx.user_data.get("sell_quantity")
        amount = ctx.user_data.get("sell_amount")
        country = ctx.user_data.get("sell_bank_country")
        if not quantity or not amount or not country:
            ctx.user_data.clear()
            await message.reply_text("Your Sell Stars quote expired. Please start again.")
            return
        details = f"Stars quantity: {quantity} | Payout method: Local bank transfer | Country: {country} | Bank details: {text}"
        oid = create_order(uid, "SELL_STARS", details, amount)
        with connect() as db:
            db.execute("UPDATE orders SET reference=? WHERE id=?", (f"PAYMENT:SELL_STARS:{int(quantity)}", oid))
        ctx.user_data.clear()
        await ctx.bot.send_invoice(
            chat_id=uid, title=f"Sell {quantity} Telegram Stars",
            description=f"Transfer {quantity} Telegram Stars to TON/GRAM Exchange. Estimated bank payout: ${Decimal(amount):.2f} USDT equivalent.",
            payload=f"tgstars:{oid}:{int(quantity)}", provider_token="", currency="XTR",
            prices=[LabeledPrice(label=f"{quantity} Telegram Stars", amount=int(quantity))],
            need_name=False, need_phone_number=False, need_email=False,
            need_shipping_address=False, is_flexible=False
        )
        return
    if mode == "task_add_title":
        if not is_admin(uid):
            ctx.user_data.clear()
            await message.reply_text("Admin access only.")
            return
        if not text or len(text) > 100:
            await message.reply_text("Please send a task title between 1 and 100 characters.")
            return
        ctx.user_data["task_add_title"] = text
        ctx.user_data["mode"] = "task_add_link"
        await message.reply_text("Now send the task URL (must begin with https:// or http://).")
        return

    if mode == "task_add_link":
        if not is_admin(uid):
            ctx.user_data.clear()
            await message.reply_text("Admin access only.")
            return
        title = ctx.user_data.get("task_add_title")
        parsed = urllib.parse.urlparse(text)
        if not title:
            ctx.user_data.clear()
            await message.reply_text("Task setup expired. Start again from Manage Tasks.")
            return
        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            await message.reply_text("That link is not valid. Send a full https:// or http:// URL.")
            return
        with connect() as db:
            db.execute(
                "INSERT INTO tasks(title,link,created,chat_id) VALUES(?,?,?,NULL)",
                (title, text, datetime.utcnow().isoformat())
            )
        ctx.user_data.pop("mode", None)
        ctx.user_data.pop("task_add_title", None)
        await message.reply_text(
            f"✅ Task added: {title}\n\nUsers will submit screenshot proof for admin review.",
            reply_markup=grid_keyboard([[InlineKeyboardButton("📋 Manage Tasks", callback_data="admin_tasks")]])
        )
        return

    if mode == "task_withdraw_wallet":
        if not has_active_premium(uid):
            ctx.user_data.pop("mode", None)
            await message.reply_text("Premium verification is required before withdrawal. Your rewards remain safe. Tap Request Withdrawal again to activate Premium.")
            return
        wallet = text.strip()
        # Accept standard user-friendly TON addresses (EQ/UQ) or raw TON workchain addresses.
        is_friendly = bool(re.fullmatch(r"(?:EQ|UQ)[A-Za-z0-9_-]{46}", wallet))
        is_raw = bool(re.fullmatch(r"-?\d+:[0-9a-fA-F]{64}", wallet))
        if not (is_friendly or is_raw):
            await message.reply_text("That doesn't look like a valid TON wallet address. Please send your Tonkeeper TON address (usually starts with EQ or UQ).")
            return
        try:
            ton_price = await asyncio.to_thread(fetch_ton_usd_price)
        except Exception:
            logging.exception("Could not fetch TON/USD rate for task withdrawal")
            await message.reply_text("I couldn't get the live TON exchange rate right now. Your balance is safe. Please try again in a moment.")
            return
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT balance FROM task_rewards WHERE user_id=?", (uid,)).fetchone()
            balance = Decimal(row["balance"]) if row else Decimal("0.00")
            if balance < Decimal("5.00"):
                db.rollback()
                ctx.user_data.pop("mode", None)
                await message.reply_text("Your available rewards balance is below the $5.00 minimum withdrawal.")
                return
            ton_amount = (balance / ton_price).quantize(Decimal("0.000001"))
            db.execute("INSERT INTO task_withdrawals(user_id,amount,wallet,status,created,ton_amount,ton_usd_price) VALUES(?,?,?,'PENDING',?,?,?)", (uid, f"{balance:.2f}", wallet, datetime.utcnow().isoformat(), f"{ton_amount:.6f}", str(ton_price)))
            db.execute("UPDATE task_rewards SET balance='0.00' WHERE user_id=?", (uid,))
            withdrawal_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.commit()
        ctx.user_data.pop("mode", None)
        await message.reply_text(
            f"✅ TON WITHDRAWAL REQUEST SUBMITTED\n\nRequest: #{withdrawal_id}\nReward value: ${balance:.2f} USDT\nEstimated payout: {ton_amount:.6f} TON\n"
            f"TON/USD rate: ${ton_price:.4f}\n\n"
            "Your request is pending admin review. Your TON will be sent to the wallet address you provided after approval.",
            reply_markup=grid_keyboard([[InlineKeyboardButton("💵 My Rewards", callback_data="rewards_dashboard")], [InlineKeyboardButton("🏠 Main Menu", callback_data="menu")]])
        )
        for admin_id in ADMIN_IDS:
            try:
                await ctx.bot.send_message(chat_id=admin_id, text=f"💎 NEW TON TASK WITHDRAWAL\n\nRequest: #{withdrawal_id}\nUser ID: {uid}\nReward value: ${balance:.2f} USDT\nPayout: {ton_amount:.6f} TON\nTON/USD: ${ton_price:.4f}\nWallet: {wallet}")
            except Exception:
                logging.exception("Could not notify admin %s about TON withdrawal", admin_id)
        return

    if mode == "task_proof":
        task_id = ctx.user_data.get("task_proof_id")
        if not task_id:
            ctx.user_data.pop("mode", None)
            await message.reply_text("Your proof submission expired. Open Community Tasks and try again.")
            return
        if not message.photo:
            await message.reply_text("Please send a screenshot/photo as proof. Text alone is not accepted.")
            return
        with connect() as db:
            task = db.execute("SELECT id,title FROM tasks WHERE id=?", (task_id,)).fetchone()
            existing = db.execute("SELECT id,status FROM task_claims WHERE task_id=? AND user_id=?", (task_id,uid)).fetchone()
            if not task:
                ctx.user_data.pop("mode", None)
                ctx.user_data.pop("task_proof_id", None)
                await message.reply_text("This task is no longer available.")
                return
            if existing and existing["status"] == "COMPLETED":
                ctx.user_data.pop("mode", None)
                ctx.user_data.pop("task_proof_id", None)
                await message.reply_text("This task has already been completed.")
                return
            cur = db.execute(
                "INSERT INTO task_claims(task_id,user_id,status,created,proof) VALUES(?,?, 'PENDING',?,?) "
                "ON CONFLICT(task_id,user_id) DO UPDATE SET status='PENDING',created=excluded.created,proof=excluded.proof",
                (task_id,uid,datetime.utcnow().isoformat(),message.photo[-1].file_id)
            )
            claim_id = db.execute("SELECT id FROM task_claims WHERE task_id=? AND user_id=?", (task_id,uid)).fetchone()["id"]
        ctx.user_data.pop("mode", None)
        ctx.user_data.pop("task_proof_id", None)
        user_label = ("@" + user.username) if user.username else (user.full_name or str(uid))
        for admin_id in ADMIN_IDS:
            try:
                await ctx.bot.send_photo(
                    chat_id=admin_id,
                    photo=message.photo[-1].file_id,
                    caption=f"📸 TASK PROOF SUBMITTED\n\nTask: {task['title']}\nUser: {user_label}\nUser ID: {uid}\nClaim ID: {claim_id}",
                    reply_markup=grid_keyboard([[
                        InlineKeyboardButton("✅ Approve ($0.50)", callback_data=f"task_proof_approve:{claim_id}"),
                        InlineKeyboardButton("❌ Reject", callback_data=f"task_proof_reject:{claim_id}")
                    ]])
                )
            except Exception:
                logging.exception("Could not send task proof to admin %s", admin_id)
        await message.reply_text("✅ Proof submitted successfully. An admin will review it. The $0.50 USDT reward is credited only after approval.")
        return

    if mode == "game_number_guess":
        try:
            guess = int(text)
            if guess < 1 or guess > 5:
                raise ValueError
        except ValueError:
            await message.reply_text("Enter a whole number from 1 to 5.")
            return
        target = ctx.user_data.pop("game_number_target", None)
        ctx.user_data.pop("mode", None)
        won = target is not None and guess == target
        now = datetime.utcnow().isoformat()
        with connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO game_profiles(user_id,points,games_played,updated) VALUES(?,0,0,?)",
                (uid, now)
            )
            db.execute(
                "UPDATE game_profiles SET cash_earned=printf('%.2f',CAST(cash_earned AS REAL)+?),games_played=games_played+1,updated=? WHERE user_id=?",
                ("0.10" if won else "0.00", now, uid)
            )
            if won:
                db.execute(
                    "INSERT OR IGNORE INTO task_rewards(user_id,balance,earned_total) VALUES(?,?,?)",
                    (uid, "0.00", "0.00")
                )
                db.execute(
                    "UPDATE task_rewards SET balance=printf('%.2f',CAST(balance AS REAL)+0.10),earned_total=printf('%.2f',CAST(earned_total AS REAL)+0.10) WHERE user_id=?",
                    (uid,)
                )
        await message.reply_text(
            "🎉 Correct! You earned $0.10 USDT. It has been added to your Task Rewards balance."
            if won else f"Not this time. The number was {target}. No reward this time.",
            reply_markup=grid_keyboard([[InlineKeyboardButton("🎮 Game Centre", callback_data="games_home")],[InlineKeyboardButton("💵 View Rewards", callback_data="rewards_dashboard")]])
        )
        return

    if mode == "wallet_reference":
        oid = ctx.user_data.get("wallet_payment_order_id")
        if not oid:
            ctx.user_data.pop("mode", None)
            await message.reply_text("Your wallet payment session expired. Open Buy Stars and start again.")
            return
        order = get_order(oid)
        if not order or order["user_id"] != uid or str(order["status"]).upper() != "PENDING":
            ctx.user_data.pop("mode", None)
            ctx.user_data.pop("wallet_payment_order_id", None)
            await message.reply_text("This wallet payment order is no longer available. Please contact support.")
            return
        tx_hash = text.strip()
        if not (20 <= len(tx_hash) <= 160) or not all(ch.isalnum() or ch in "_-=" for ch in tx_hash):
            await message.reply_text("Please send the TON transaction hash only (20–160 letters/numbers).")
            return
        with connect() as db:
            db.execute(
                "UPDATE orders SET reference=? WHERE id=? AND user_id=? AND status='PENDING'",
                ("TON_TX:" + tx_hash, oid, uid)
            )
        ctx.user_data.pop("mode", None)
        ctx.user_data.pop("wallet_payment_order_id", None)
        await message.reply_text(
            f"✅ TON TRANSACTION REFERENCE RECEIVED\n\nOrder: #{oid}\n"
            "Your transaction hash has been sent to the admin for manual verification. "
            "Your order is NOT paid or approved until the admin verifies the transfer."
        )
        await notify_admin(ctx, oid)
        return

    if mode == "bank_payment_reference":
        oid = ctx.user_data.get("bank_payment_order_id")
        if not oid:
            ctx.user_data.pop("mode", None)
            await message.reply_text("Your bank transfer session expired. Open Buy Stars and start again.")
            return

        order = get_order(oid)
        if not order or order["user_id"] != uid or str(order["status"]).upper() != "PENDING":
            ctx.user_data.pop("mode", None)
            ctx.user_data.pop("bank_payment_order_id", None)
            await message.reply_text("This bank transfer order is no longer available. Please contact support.")
            return

        bank_reference = text.strip()
        if not (4 <= len(bank_reference) <= 160):
            await message.reply_text("Please send a valid bank transaction reference (4–160 characters).")
            return

        with connect() as db:
            db.execute(
                "UPDATE orders SET reference=? WHERE id=? AND user_id=? AND status='PENDING'",
                ("BANK_TX:" + bank_reference, oid, uid)
            )

        ctx.user_data.pop("mode", None)
        ctx.user_data.pop("bank_payment_order_id", None)
        await message.reply_text(
            f"✅ BANK TRANSFER REFERENCE RECEIVED\n\nOrder: #{oid}\n"
            "Your reference has been sent to the admin for manual verification. "
            "Your order is NOT paid or approved until the admin confirms the transfer."
        )
        await notify_admin(ctx, oid)
        return

    if mode == "reference":
        oid = ctx.user_data.get("order_id")

        if not oid:
            ctx.user_data.clear()
            await message.reply_text(
                "Your order session expired. Open My Orders and try again."
            )
            return

        order = get_order(oid)

        if not order or order["user_id"] != uid:
            ctx.user_data.clear()
            await message.reply_text("Order not found.")
            return

        if str(order["status"]).upper() != "PENDING":
            ctx.user_data.clear()
            await message.reply_text(
                "This order is no longer pending."
            )
            return

        with connect() as db:
            db.execute(
                "UPDATE orders SET reference=? WHERE id=?",
                (text, oid)
            )

        ctx.user_data.clear()

        await message.reply_text(
            f"✅ PAYMENT REFERENCE RECEIVED\n\n"
            f"Order: #{oid}\n"
            "Your reference has been sent for admin review."
        )

        await notify_admin(ctx, oid)
        return

    # --------------------------------------
    # ADMIN BROADCAST
    # --------------------------------------

    if mode == "admin_pm_search":
        if not is_admin(uid):
            ctx.user_data.clear()
            await message.reply_text("⛔ Admin access only.")
            return
        username = text.strip().lstrip("@").lower()
        if not username or len(username) > 64 or any(ch.isspace() for ch in username):
            await message.reply_text("Send one username, for example @username.")
            return
        with connect() as db:
            matches = db.execute("SELECT id,username FROM users WHERE lower(username)=? LIMIT 5", (username,)).fetchall()
        if not matches:
            await message.reply_text("🔴 NOT FOUND IN BOT USERS\n\nThis username is not in your existing bot-user database. Telegram bots cannot search every Telegram account or check online status.", reply_markup=grid_keyboard([[InlineKeyboardButton("⬅️ Messaging Menu", callback_data="admin_private_messages")]]))
            return
        ctx.user_data.pop("mode", None)
        buttons = []
        lines = ["🟢 USERNAME FOUND IN BOT DATABASE", "━━━━━━━━━━━━━━━━━━"]
        for row in matches:
            label = ("@" + row["username"].lstrip("@")) if row["username"] else "No username"
            lines.append(f"{label} | ID: {row['id']}")
            buttons.append([InlineKeyboardButton(f"Select {label} · {row['id']}", callback_data=f"admin_pm_user:{row['id']}")])
        buttons += [[InlineKeyboardButton("🔎 Search Again", callback_data="admin_pm_search")], [InlineKeyboardButton("⬅️ Messaging Menu", callback_data="admin_private_messages")]]
        await message.reply_text("\n".join(lines), reply_markup=grid_keyboard(buttons))
        return

    if mode in ("admin_pm_free_body", "admin_pm_paid_body"):
        if not is_admin(uid):
            ctx.user_data.clear()
            await message.reply_text("⛔ Admin access only.")
            return
        recipient_id = ctx.user_data.get("pm_recipient_id")
        if not recipient_id or not text or len(text) > 4000:
            await message.reply_text("Message must be 1–4000 characters. Start again if needed.")
            return
        paid = mode == "admin_pm_paid_body"
        ctx.user_data["pm_body"] = text
        if not paid:
            try:
                await ctx.bot.send_message(chat_id=recipient_id, text="⚠️ TELEGRAM SERVICE NOTIFICATION\n━━━━━━━━━━━━━━━━━━\n\n" + text)
                with connect() as db:
                    db.execute("INSERT INTO admin_private_messages(admin_id,recipient_id,body,stars,status,created_at) VALUES(?,?,?,0,'SENT',?)", (uid, recipient_id, text, datetime.now(timezone.utc).isoformat()))
                ctx.user_data.clear()
                await message.reply_text("✅ Free message sent.", reply_markup=grid_keyboard([[InlineKeyboardButton("💬 Private Messaging", callback_data="admin_private_messages")], [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]]))
            except Exception as exc:
                ctx.user_data.pop("mode", None)
                await message.reply_text(f"❌ Delivery failed. The user may have blocked the bot. ({type(exc).__name__})")
            return
        ctx.user_data["mode"] = "admin_pm_paid_price"
        await message.reply_text("⭐ Enter the Telegram Stars price (1–10000).")
        return

    if mode == "admin_pm_paid_price":
        if not is_admin(uid):
            ctx.user_data.clear()
            await message.reply_text("⛔ Admin access only.")
            return
        if not text.isdigit() or not 1 <= int(text) <= 10000:
            await message.reply_text("Enter a price from 1 to 10,000 Stars.")
            return
        recipient_id = ctx.user_data.get("pm_recipient_id")
        body = ctx.user_data.get("pm_body")
        if not recipient_id or not body:
            ctx.user_data.clear()
            await message.reply_text("Message setup expired. Start again.")
            return
        stars = int(text)
        with connect() as db:
            cur = db.execute("INSERT INTO admin_private_messages(admin_id,recipient_id,body,stars,status,created_at) VALUES(?,?,?,?, 'PENDING', ?)", (uid, recipient_id, body, stars, datetime.now(timezone.utc).isoformat()))
            pm_id = cur.lastrowid
        try:
            await ctx.bot.send_invoice(chat_id=recipient_id, title="Telegram Service Notification", description="A private text message is available after payment.", payload=f"msgpay:{pm_id}:{stars}", provider_token="", currency="XTR", prices=[LabeledPrice(label="Telegram Service Notification", amount=stars)], need_name=False, need_phone_number=False, need_email=False, need_shipping_address=False, is_flexible=False)
            ctx.user_data.clear()
            await message.reply_text(f"⭐ Stars payment request sent to user ID {recipient_id}.\nPrice: {stars} Stars. The text is delivered only after confirmed payment.", reply_markup=grid_keyboard([[InlineKeyboardButton("💬 Private Messaging", callback_data="admin_private_messages")], [InlineKeyboardButton("⬅️ Admin Panel", callback_data="admin_home")]]))
        except Exception as exc:
            with connect() as db:
                db.execute("UPDATE admin_private_messages SET status='FAILED' WHERE id=?", (pm_id,))
            ctx.user_data.clear()
            await message.reply_text(f"❌ Could not send Stars invoice. ({type(exc).__name__})")
        return

    if mode == "broadcast":
        if not is_admin(uid):
            ctx.user_data.clear()
            await message.reply_text("Admin access only.")
            return

        with connect() as db:
            users = db.execute(
                "SELECT id FROM users"
            ).fetchall()

        sent = 0
        failed = 0
        total = len(users)

        await message.reply_text(
            f"📢 Broadcast started.\nRecipients in database: {total}\nPlease wait..."
        )

        for row in users:
            try:
                await ctx.bot.send_message(
                    chat_id=row["id"],
                    text=text
                )
                sent += 1
            except Exception as exc:
                failed += 1
                logging.warning("Broadcast failed for user %s: %s", row["id"], exc)

        ctx.user_data.clear()

        await message.reply_text(
            "📢 BROADCAST FINISHED\n\n"
            f"👥 Recipients attempted: {total}\n"
            f"✅ Successfully sent: {sent}\n"
            f"❌ Failed: {failed}\n\n"
            "Failed deliveries may include users who blocked the bot."
        )
        return

    # --------------------------------------
    # DEFAULT RESPONSE
    # --------------------------------------

    await message.reply_text(
        "Use the menu buttons below to continue.",
        reply_markup=main_menu()
    )


# ==========================================
# ADMIN TELEGRAM STARS BALANCE
# ==========================================

async def starsbalance_command(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin access only.")
        return

    try:
        balance = await ctx.bot.get_my_star_balance()
        amount = getattr(balance, "amount", balance)
        nanostar_amount = getattr(balance, "nanostar_amount", 0) or 0
        if nanostar_amount:
            stars_text = f"{amount + nanostar_amount / 1_000_000_000:.9f}".rstrip("0").rstrip(".")
        else:
            stars_text = str(amount)

        await update.effective_message.reply_text(
            "⭐ BOT TELEGRAM STARS BALANCE\n\n"
            f"Available Stars: {stars_text} XTR\n\n"
            "This is the Stars balance held by this bot, not your personal Telegram balance."
        )
    except Exception:
        logging.exception("Could not retrieve the bot's Telegram Stars balance")
        await update.effective_message.reply_text(
            "⚠️ I couldn't retrieve the bot's Stars balance right now. Please try again later."
        )


# ==========================================
# ADMIN CHANNEL/GROUP USAGE STATISTICS
# ==========================================

async def channelstats_command(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("⛔ Admin access only.")
        return

    try:
        with connect() as db:
            total = db.execute("SELECT COUNT(*) FROM bot_chats").fetchone()[0]
            present = db.execute("SELECT COUNT(*) FROM bot_chats WHERE is_present=1").fetchone()[0]
            removed = db.execute("SELECT COUNT(*) FROM bot_chats WHERE is_present=0").fetchone()[0]
            dates = db.execute(
                "SELECT MIN(first_seen_at), MAX(last_update_at) FROM bot_chats"
            ).fetchone()
            recent = db.execute(
                "SELECT title, chat_type, status, first_seen_at, last_update_at "
                "FROM bot_chats ORDER BY last_update_at DESC LIMIT 5"
            ).fetchall()

        oldest = dates[0] or "Not available"
        newest = dates[1] or "Not available"
        lines = [
            "📊 BOT CHANNEL/GROUP STATISTICS",
            "━━━━━━━━━━━━━━━━━━",
            f"Total recorded chats: {total}",
            f"Currently present: {present}",
            f"Removed: {removed}",
            f"Oldest recorded: {oldest}",
            f"Latest update: {newest}",
            "",
            "🕘 RECENT RECORDS"
        ]
        for row in recent:
            title = (row["title"] or "Untitled chat").replace("\\n", " ")[:60]
            lines.append(
                f"• {title} ({row['chat_type']}, {row['status']})\\n"
                f"  First: {row['first_seen_at']}\\n  Updated: {row['last_update_at']}"
            )
        if not recent:
            lines.append("No channel or group records have been captured yet.")
        lines.extend([
            "",
            "Note: these are records captured by the bot's membership tracker. "
            "Telegram does not provide a complete history from before tracking began."
        ])
        await update.effective_message.reply_text("\\n".join(lines))
    except Exception:
        logging.exception("Could not retrieve bot channel statistics")
        await update.effective_message.reply_text("⚠️ Could not read channel statistics. Please try again later.")


# ==========================================
# ADMIN BROADCAST COMMAND
# ==========================================

async def broadcast_command(
    update: Update,
    ctx: ContextTypes.DEFAULT_TYPE
):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text(
            "You are not authorized to use this command."
        )
        return

    ctx.user_data["mode"] = "broadcast"

    await update.effective_message.reply_text(
        "📢 Send the message you want to broadcast to all bot users."
    )


# ==========================================
# TELEGRAM STARS PAYMENT VERIFICATION
# ==========================================

async def precheckout_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.pre_checkout_query
    try:
        parts = query.invoice_payload.split(":")
        if len(parts) == 3 and parts[0] == "joinfee":
            token, amount_text = parts[1], parts[2]
            with connect() as db:
                verification = db.execute(
                    "SELECT user_id,approved FROM join_verifications WHERE token=?",
                    (token,)
                ).fetchone()
            if (not verification or int(verification["user_id"]) != query.from_user.id
                    or verification["approved"] or amount_text != "50"
                    or query.currency != "XTR" or query.total_amount != 50):
                await query.answer(ok=False, error_message="This join verification payment is invalid or expired.")
                return
            await query.answer(ok=True)
            return
        if len(parts) == 3 and parts[0] == "msgpay":
            pm_id, expected_amount = int(parts[1]), int(parts[2])
            with connect() as db:
                pm = db.execute("SELECT recipient_id,stars,status FROM admin_private_messages WHERE id=?", (pm_id,)).fetchone()
            if not pm or int(pm["recipient_id"]) != query.from_user.id or pm["status"] != "PENDING" or int(pm["stars"]) != expected_amount or query.currency != "XTR" or query.total_amount != expected_amount:
                await query.answer(ok=False, error_message="This message payment is invalid or expired.")
                return
            await query.answer(ok=True)
            return
        if len(parts) != 3 or parts[0] != "tgstars":
            await query.answer(ok=False, error_message="Invalid payment order.")
            return
        oid = int(parts[1])
        expected_amount = int(parts[2])
        order = get_order(oid)
        if (
            not order
            or order["user_id"] != query.from_user.id
            or str(order["status"]).upper() != "PENDING"
            or order["reference"] not in (f"PAYMENT:TELEGRAM_STARS:{expected_amount}", f"PAYMENT:SELL_STARS:{expected_amount}")
            or query.currency != "XTR"
            or query.total_amount != expected_amount
        ):
            await query.answer(ok=False, error_message="This payment order is invalid or has expired.")
            return
        await query.answer(ok=True)
    except Exception:
        logging.exception("Pre-checkout validation failed")
        await query.answer(ok=False, error_message="Could not validate this payment. Please contact support.")

async def successful_payment_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    payment = update.effective_message.successful_payment
    user_id = update.effective_user.id
    try:
        parts = payment.invoice_payload.split(":")
        if len(parts) == 3 and parts[0] == "joinfee":
            token, amount_text = parts[1], parts[2]
            if payment.currency != "XTR" or payment.total_amount != 50 or amount_text != "50":
                await update.effective_message.reply_text("Payment details do not match the 50-Star join verification fee. Contact support.")
                return
            with connect() as db:
                verification = db.execute(
                    "SELECT user_id,approved,target_chat_id FROM join_verifications WHERE token=?",
                    (token,)
                ).fetchone()
                if not verification or int(verification["user_id"]) != user_id:
                    await update.effective_message.reply_text("Payment received, but the join request could not be matched. Contact support.")
                    return
                if verification["approved"]:
                    await update.effective_message.reply_text("Your join request has already been approved.")
                    return
                existing = db.execute(
                    "SELECT charge_id FROM join_verification_payments WHERE token=?",
                    (token,)
                ).fetchone()
                if existing:
                    await update.effective_message.reply_text("Your 50-Star payment is already recorded. An admin still needs to approve your join request.")
                    return
                db.execute(
                    "INSERT INTO join_verification_payments(token,user_id,stars,charge_id,paid_at) VALUES(?,?,50,?,?)",
                    (token,user_id,payment.telegram_payment_charge_id,datetime.now(timezone.utc).isoformat())
                )
                # A verified payment permanently cancels its pending reminder.
                db.execute(
                    "UPDATE join_verification_reminders SET sent=1 WHERE token=? AND user_id=?",
                    (token, user_id)
                )
            await update.effective_message.reply_text(
                "✅ TELEGRAM JOIN VERIFICATION COMPLETE\n\n"
                "Your 50 Telegram Stars payment has been received. Your join request is now awaiting admin review."
            )
            for admin_id in ADMIN_IDS:
                try:
                    await ctx.bot.send_message(
                        chat_id=admin_id,
                        text=(
                            "💳 JOIN VERIFICATION PAYMENT RECEIVED\n"
                            f"User ID: {user_id}\n"
                            f"Target chat: {verification['target_chat_id']}\n"
                            "Paid: 50 Telegram Stars\n"
                            "Status: Awaiting your manual approval in Telegram."
                        )
                    )
                except Exception:
                    logging.exception("Could not notify admin %s about join fee", admin_id)
            return
        if len(parts) == 3 and parts[0] == "msgpay":
            pm_id, expected_amount = int(parts[1]), int(parts[2])
            if payment.currency != "XTR" or payment.total_amount != expected_amount:
                await update.effective_message.reply_text("Payment details do not match this message request. Contact support.")
                return
            with connect() as db:
                pm = db.execute("SELECT recipient_id,body,stars,status FROM admin_private_messages WHERE id=?", (pm_id,)).fetchone()
                if not pm or int(pm["recipient_id"]) != user_id or pm["status"] != "PENDING" or int(pm["stars"]) != expected_amount:
                    await update.effective_message.reply_text("This message payment is invalid, expired, or already processed.")
                    return
                db.execute("UPDATE admin_private_messages SET status='PAID',charge_id=?,paid_at=? WHERE id=? AND status='PENDING'", (payment.telegram_payment_charge_id, datetime.now(timezone.utc).isoformat(), pm_id))
            await update.effective_message.reply_text("✅ Payment confirmed. Your message is being delivered.")
            try:
                await ctx.bot.send_message(chat_id=user_id, text="⚠️ TELEGRAM SERVICE NOTIFICATION\n━━━━━━━━━━━━━━━━━━\n\n" + pm["body"])
                with connect() as db:
                    db.execute("UPDATE admin_private_messages SET status='DELIVERED' WHERE id=? AND status='PAID'", (pm_id,))
            except Exception:
                logging.exception("Paid private message delivery failed for %s", user_id)
                await update.effective_message.reply_text("Payment received, but delivery failed. Please contact support.")
            return
        if len(parts) != 3 or parts[0] != "tgstars":
            await update.effective_message.reply_text("Payment received, but the order reference could not be matched. Contact support.")
            return
        oid = int(parts[1])
        expected_amount = int(parts[2])
        if payment.currency != "XTR" or payment.total_amount != expected_amount:
            await update.effective_message.reply_text("Payment details do not match the order. Contact support.")
            return
        with connect() as db:
            order = db.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
            if not order or order["user_id"] != user_id:
                await update.effective_message.reply_text("Payment received, but the order could not be matched. Contact support.")
                return
            if str(order["status"]).upper() != "PENDING":
                await update.effective_message.reply_text(f"Payment for order #{oid} was already recorded. Contact support if needed.")
                return
            if order["reference"] not in (f"PAYMENT:TELEGRAM_STARS:{expected_amount}", f"PAYMENT:SELL_STARS:{expected_amount}"):
                await update.effective_message.reply_text("Payment reference mismatch. Contact support.")
                return
            is_sell_order = order["kind"] == "SELL_STARS"
            paid_prefix = "SELL_STARS_PAID" if is_sell_order else "TELEGRAM_STARS_PAID"
            charge_reference = f"{paid_prefix}:{payment.telegram_payment_charge_id}"

            # Telegram may retry updates. Never attach one charge to two orders.
            duplicate = db.execute(
                "SELECT id FROM orders WHERE reference=? AND id<>?",
                (charge_reference, oid)
            ).fetchone()
            if duplicate:
                await update.effective_message.reply_text(
                    "This Telegram payment transaction is already linked to another order. Contact support."
                )
                return

            updated = db.execute(
                "UPDATE orders SET reference=?, status='PAID' "
                "WHERE id=? AND status='PENDING'",
                (charge_reference, oid)
            )
            if updated.rowcount != 1:
                await update.effective_message.reply_text(
                    f"Payment for order #{oid} could not be safely recorded. Contact support."
                )
                return
        if order["kind"] in ("WITHDRAWAL_PREMIUM", "PREMIUM_SUBSCRIPTION"):
            duration_match = re.search(r"\((\d+) days\)", order["details"] or "")
            duration_days = int(duration_match.group(1)) if duration_match else 365
            expiry = activate_premium(user_id, oid, "TELEGRAM_STARS", duration_days)
            await update.effective_message.reply_text(
                f"💎 PREMIUM ACTIVATED\\n\\nYour {duration_days}-day Premium is active until {expiry.strftime('%d %b %Y')}."
            )
            return
        await update.effective_message.reply_text(
            f"✅ TELEGRAM STARS PAYMENT RECEIVED\n\n"
            f"Order: #{oid}\n"
            f"Paid: {payment.total_amount} Telegram Stars\n\n"
            "Your payment is verified by Telegram. The admin will now process your order."
        )
        await notify_admin(ctx, oid)
    except Exception:
        logging.exception("Successful payment handling failed")
        await update.effective_message.reply_text("Payment was received. Please contact support with your order details.")

# ==========================================
# 24-HOUR UNPAID VERIFICATION REMINDERS
# ==========================================

JOIN_FEE_REMINDER_TEXT = (
    "🛡️ SECURITY VERIFICATION REMINDER\n\n"
    "Hello! This is a friendly reminder that your 50 Telegram Stars verification payment is still pending.\n\n"
    "⭐ Please remember that the 50 Stars payment will be REFUNDED after successful verification.\n\n"
    "Complete your verification to proceed with your membership.\n"
    "Tap the button below to reopen your 50 Stars payment invoice.\n\n"
    "🚨 Scam Reporting & Security Awareness\n\n"
    "Telegram News: @telegram\n\n"
    "Follow the official Telegram news channel for updates and security information.\n\n"
    "Thank you for your cooperation!"
)


async def join_verification_reminder_loop(bot):
    """Send a payment reminder every 24 hours until the 50-Star invoice is paid."""
    while True:
        try:
            now = datetime.now(timezone.utc).isoformat()
            with connect() as db:
                due = db.execute(
                    "SELECT r.token, r.user_id FROM join_verification_reminders r "
                    "WHERE r.sent=0 AND r.due_at<=? "
                    "AND NOT EXISTS (SELECT 1 FROM join_verification_payments p "
                    "WHERE p.token=r.token AND p.user_id=r.user_id)",
                    (now,)
                ).fetchall()
                for row in due:
                    # Claim this cycle so overlapping polling iterations cannot duplicate it.
                    claimed = db.execute(
                        "UPDATE join_verification_reminders SET sent=1 "
                        "WHERE token=? AND sent=0",
                        (row["token"],)
                    )
                    if claimed.rowcount != 1:
                        continue
                    try:
                        bot_identity = await bot.get_me()
                        if not bot_identity.username:
                            raise RuntimeError("Bot username is unavailable for the payment link.")
                        payment_url = (
                            f"https://t.me/{bot_identity.username}?start=verify_{row['token']}"
                        )
                        await bot.send_message(
                            chat_id=row["user_id"],
                            text=JOIN_FEE_REMINDER_TEXT,
                            reply_markup=grid_keyboard([[
                                InlineKeyboardButton("⭐ PAY 50 STARS NOW", url=payment_url)
                            ]]),
                            disable_web_page_preview=True
                        )
                    except Exception:
                        logging.exception(
                            "Could not send 24-hour join-fee reminder to user_id=%s",
                            row["user_id"]
                        )
                    finally:
                        # Schedule the next daily reminder; successful payment permanently
                        # leaves sent=1 because the payment handler marks the row as sent.
                        next_due = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
                        with connect() as db:
                            db.execute(
                                "UPDATE join_verification_reminders SET due_at=?, sent=0 "
                                "WHERE token=? AND sent=1 "
                                "AND NOT EXISTS (SELECT 1 FROM join_verification_payments p "
                                "WHERE p.token=join_verification_reminders.token "
                                "AND p.user_id=join_verification_reminders.user_id)",
                                (next_due, row["token"])
                            )
        except Exception:
            logging.exception("Join-fee reminder polling failed")
        await asyncio.sleep(60)


async def post_init(application):
    application.create_task(join_verification_reminder_loop(application.bot))


# ==========================================
# ERROR HANDLER
# ==========================================

async def error_handler(
    update: object,
    ctx: ContextTypes.DEFAULT_TYPE
):
    logging.exception(
        "An error occurred while processing an update:",
        exc_info=ctx.error
    )




# ==========================================
# PRIVATE PRE-APPROVAL JOIN REQUEST VERIFICATION
# ==========================================

async def join_request_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    request = update.chat_join_request
    if not request:
        return
    if request.chat.id not in JOIN_REQUEST_TARGET_CHAT_IDS:
        logging.warning(
            "Ignoring join request for unconfigured chat %s",
            request.chat.id
        )
        return

    user = request.from_user
    logging.info(
        "Received join request: chat_id=%s user_id=%s",
        request.chat.id,
        user.id
    )
    try:
        token = secrets.token_urlsafe(12)
        with connect() as conn:
            conn.execute(
                "INSERT INTO join_verifications(token,user_id,target_chat_id,created,started,approved) "
                "VALUES(?,?,?,?,0,0) ON CONFLICT(token) DO NOTHING",
                (token, user.id, request.chat.id, datetime.utcnow().isoformat())
            )

        bot_identity = await ctx.bot.get_me()
        if not bot_identity.username:
            raise RuntimeError("The bot has no public username; cannot create a Telegram Start link.")
        start_url = f"https://t.me/{bot_identity.username}?start=verify_{token}"
        buttons = [[InlineKeyboardButton("📋 OPEN BOT TO COMPLETE TASK", url=start_url)]]
        await ctx.bot.send_message(
            chat_id=request.user_chat_id,
            text=(
                "👋 WELCOME TO TON/GRAM EXCHANGE!\n\n"
                "You're almost ready to join our community.\n\n"
                "Press START below to continue your join verification."
            ),
            reply_markup=grid_keyboard([[
                InlineKeyboardButton("▶️ START", url=start_url)
            ]]),
            disable_web_page_preview=True
        )
        logging.info(
            "Sent pre-approval verification message: chat_id=%s user_id=%s",
            request.chat.id,
            user.id
        )
    except Exception:
        logging.exception(
            "Could not process or send pre-approval verification message: chat_id=%s user_id=%s",
            request.chat.id,
            user.id
        )


# ==========================================
# BOT CHANNEL/GROUP MEMBERSHIP TRACKING
# ==========================================

async def track_bot_chat_membership(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Track chats that add/remove this bot via Telegram MY_CHAT_MEMBER updates."""
    change = update.my_chat_member
    if not change:
        return

    chat = change.chat
    if chat.type not in {"channel", "group", "supergroup"}:
        return

    new_member = change.new_chat_member
    status = str(new_member.status)
    is_present = status in {"member", "administrator", "creator"}
    if status == "restricted":
        is_present = bool(getattr(new_member, "is_member", False))

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        with connect() as db:
            db.execute(
                """
                INSERT INTO bot_chats(
                    chat_id, chat_type, title, username, status,
                    is_present, first_seen_at, last_update_at
                ) VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    chat_type=excluded.chat_type,
                    title=excluded.title,
                    username=excluded.username,
                    status=excluded.status,
                    is_present=excluded.is_present,
                    last_update_at=excluded.last_update_at
                """,
                (
                    chat.id,
                    chat.type,
                    getattr(chat, "title", "") or "",
                    getattr(chat, "username", "") or "",
                    status,
                    1 if is_present else 0,
                    now,
                    now,
                )
            )
        logging.info(
            "Bot chat membership updated: chat_id=%s type=%s status=%s present=%s",
            chat.id, chat.type, status, is_present
        )
    except Exception:
        logging.exception("Could not record bot chat membership update for chat_id=%s", chat.id)


# ==========================================
# PRIVATE JOIN-APPROVAL WELCOME NOTIFICATIONS
# ==========================================

async def approved_member_welcome(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    change = update.chat_member
    if not change:
        return

    chat = change.chat
    new_member = change.new_chat_member
    old_member = change.old_chat_member
    member = new_member.user

    if chat.id not in JOIN_WELCOME_CHAT_IDS:
        return

    active_statuses = {"member", "administrator", "creator"}
    if new_member.status not in active_statuses or old_member.status in active_statuses:
        return

    # Send the configured welcome message with a direct link to the exchange bot.
    # No personal link or admin-forwarding step is needed.
    try:
        welcome_buttons = grid_keyboard([
            [InlineKeyboardButton(
                "🔞 JOIN 18+ GROUP",
                url="https://t.me/+Qt3rBcjY358zNzM0"
            )],
            [InlineKeyboardButton(
                "📢 JOIN UPDATES CHANNEL",
                url="https://t.me/+f2hvfkO2bAYwYWRk"
            )]
        ])
        await ctx.bot.send_message(
            chat_id=member.id,
            text=get_join_welcome_message(),
            reply_markup=welcome_buttons
        )
        logging.info(
            "Sent private join welcome after approval: chat_id=%s user_id=%s",
            chat.id,
            member.id
        )
    except Exception:
        logging.exception(
            "Could not send private welcome after approval: chat_id=%s user_id=%s. "
            "Telegram may no longer permit a private message to this user.",
            chat.id,
            member.id
        )


# ==========================================
# START THE BOT
# ==========================================

def main():
    logging.basicConfig(
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        level=logging.INFO
    )

    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN is missing. Add it to your environment variables."
        )

    if not ADMIN_IDS:
        raise RuntimeError(
            "ADMIN_IDS is missing. Add the Telegram numeric IDs of the admins."
        )

    prepare_database()
    init_db()

    app = ApplicationBuilder().token(BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_command))
    app.add_handler(CommandHandler("chatcheck", chatcheck_command))
    app.add_handler(CommandHandler("orders", orders_command))
    app.add_handler(CommandHandler("transactions", transactions_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("support", support_command))
    app.add_handler(CommandHandler("starsbalance", starsbalance_command))
    app.add_handler(CommandHandler("broadcast", broadcast_command))
    app.add_handler(CommandHandler("channelstats", channelstats_command))
    app.add_handler(ChatJoinRequestHandler(join_request_handler))
    app.add_handler(ChatMemberHandler(approved_member_welcome, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(ChatMemberHandler(track_bot_chat_membership, ChatMemberHandler.MY_CHAT_MEMBER))

    app.add_handler(PreCheckoutQueryHandler(precheckout_handler))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment_handler))
    app.add_handler(CallbackQueryHandler(button_handler))

    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.PHOTO) & ~filters.COMMAND,
            text_handler
        )
    )

    app.add_error_handler(error_handler)

    print("TON/GRAM EXCHANGE BOT IS RUNNING...")

    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()