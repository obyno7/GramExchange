import os, random
from datetime import datetime, date
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters
from dotenv import load_dotenv

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
VOUCH_CHANNEL = os.getenv("VOUCH_CHANNEL", "@TonGramVouches")

CONFIG = {"RATE": 0.0111, "BONUS_RATE": 0.03, "BONUS_MIN": 50, "REF_BONUS": 0.05, "ESCROW_FEE": 0.02}
orders = {}
order_counter = [1000]
users_db = {}
VOUCHES = []
ESCROWS = {}
TASKS_DONE = {}

BUY_PACKAGES = {50: 0.86, 100: 1.73, 500: 8.64, 1000: 17.28, 2500: 43.20}
PREMIUM_PACKAGES = {"3 Months": 12.00, "6 Months": 20.00, "12 Months": 35.00}
NAIRA_RATE = 1550

def get_user(uid):
    if uid not in users_db:
        users_db[uid] = {"balance": 0, "referrals": 0, "total_sold": 0, "last_daily": None, "ref_by": None, "daily_bonus": 0}
    return users_db[uid]

def calc_sell(stars, uid=None):
    usdt = stars * CONFIG["RATE"]
    bonus = usdt * CONFIG["BONUS_RATE"] if stars >= CONFIG["BONUS_MIN"] else 0
    daily = 0
    if uid:
        u = get_user(uid)
        if u.get("daily_bonus", 0) > 0:
            daily = usdt * 0.02
            u["daily_bonus"] = 0
    return usdt, bonus, daily, usdt + bonus + daily

def auto_price_update():
    CONFIG["RATE"] = round(CONFIG["RATE"] * random.uniform(0.99, 1.01), 5)
    return CONFIG["RATE"]

def main_menu(uid=None):
    kb = [
        [InlineKeyboardButton("⭐ Sell Stars", callback_data="shop_sell"),
         InlineKeyboardButton("⭐ Buy Stars", callback_data="shop_buy")],
        [InlineKeyboardButton("💎 Premium", callback_data="shop_premium"),
         InlineKeyboardButton("🕒 My Orders", callback_data="my_orders")],
        [InlineKeyboardButton("💵 Buy with Naira", callback_data="naira"),
         InlineKeyboardButton("🛡️ Escrow", callback_data="escrow_menu")],
        [InlineKeyboardButton("🏆 Leaderboard", callback_data="leaderboard"),
         InlineKeyboardButton("🎁 Daily Bonus", callback_data="daily")],
        [InlineKeyboardButton("👥 Referral", callback_data="referral"),
         InlineKeyboardButton("📋 Tasks", callback_data="tasks")],
        [InlineKeyboardButton("⭐ Vouches", callback_data="vouches"),
         InlineKeyboardButton("💬 Support", callback_data="support")],
        [InlineKeyboardButton("📖 FAQ", callback_data="faq"),
         InlineKeyboardButton("ℹ️ About Us", callback_data="about")],
    ]
    return InlineKeyboardMarkup(kb)

def back_menu():
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back to Menu", callback_data="menu")]])

def is_admin(uid):
    return uid == ADMIN_ID

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    u = get_user(uid)
    if context.args and context.args[0].startswith("ref_"):
        try:
            ref_id = int(context.args[0].replace("ref_", ""))
            if ref_id != uid and not u.get("ref_by"):
                u["ref_by"] = ref_id
                ref_user = get_user(ref_id)
                ref_user["referrals"] += 1
                ref_user["balance"] += 0.50
                try:
                    await context.bot.send_message(ref_id, f"🎉 New referral! @{update.effective_user.username or uid} joined via your link.\nYou earned $0.50 bonus. Total referrals: {ref_user['referrals']}")
                except:
                    pass
                await update.message.reply_text("🎉 You joined via referral link! You get +2% bonus on first sell.")
                u["daily_bonus"] = 1
        except:
            pass
    text = f"👋 Welcome to Ton/Gram Exchange ⭐🛒\n\n⭐ Sell Stars for USDT\n⭐ Buy Stars - Cheap\n💎 Premium\n💵 Buy with Naira (Opay/Palmpay)\n🛡️ Escrow - Safe Trading\n\nRate: 1 ⭐ = ${CONFIG['RATE']}\nBonus: +{int(CONFIG['BONUS_RATE']*100)}% for {CONFIG['BONUS_MIN']}+\n\nYour Balance: ${u['balance']:.2f}\nReferrals: {u['referrals']}\n\n👇 Choose:"
    if update.message:
        await update.message.reply_text(text, reply_markup=main_menu(uid))
    else:
        await update.callback_query.edit_message_text(text, reply_markup=main_menu(uid))

async def daily_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    u = get_user(uid)
    today = str(date.today())
    if u.get("last_daily") == today:
        await update.message.reply_text("❌ You already claimed today. Come back tomorrow!")
        return
    u["last_daily"] = today
    u["daily_bonus"] = 1
    await update.message.reply_text("🎁 Daily Bonus Claimed!\nYou get +2% extra on your next Sell!\nCome back tomorrow for another bonus.")

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_admin(uid):
        await update.message.reply_text("❌ You are not admin.")
        return
    new_rate = auto_price_update()
    kb = [
        [InlineKeyboardButton(f"💰 Rate: ${CONFIG['RATE']} (Auto)", callback_data="admin_set_rate")],
        [InlineKeyboardButton(f"🎁 Bonus: {int(CONFIG['BONUS_RATE']*100)}%", callback_data="admin_set_bonus")],
        [InlineKeyboardButton(f"💵 Naira Rate: ₦{NAIRA_RATE}", callback_data="admin_set_naira")],
        [InlineKeyboardButton("✅ Approve Order", callback_data="admin_approve")],
        [InlineKeyboardButton("❌ Reject Order", callback_data="admin_reject")],
        [InlineKeyboardButton("📢 Broadcast", callback_data="admin_broadcast")],
        [InlineKeyboardButton("📊 Stats", callback_data="admin_stats")],
        [InlineKeyboardButton("⭐ Add Vouch", callback_data="admin_add_vouch")],
        [InlineKeyboardButton("🔙 Back", callback_data="menu")],
    ]
    await update.message.reply_text(f"🛠️ ADMIN PANEL\n\nRate auto-updated to ${new_rate}\nTotal Users: {len(users_db)}\nTotal Orders: {len(orders)}\n\nTap to edit:", reply_markup=InlineKeyboardMarkup(kb))

async def show_sell_list(query):
    text = "🛒 Sell Stars ⭐\nChoose amount to sell:"
    kb = [
        [InlineKeyboardButton("⭐ Sell 50 Stars", callback_data="sell_product_50")],
        [InlineKeyboardButton("⭐ Sell 100 Stars", callback_data="sell_product_100")],
        [InlineKeyboardButton("⭐ Sell 50 Stars", callback_data="sell_50")],
        [InlineKeyboardButton("⭐ Sell 100 Stars", callback_data="sell_100")],
        [InlineKeyboardButton("⭐ Sell 500 Stars", callback_data="sell_500")],
        [InlineKeyboardButton("⬅️ Back", callback_data="back")],
    ]
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb))

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "menu" or query.data == "back":
        uid = query.from_user.id
        u = get_user(uid)
        text = f"👋 Welcome to Ton/Gram Exchange ⭐🛒\n\nRate: 1 ⭐ = ${CONFIG['RATE']}\nYour Balance: ${u['balance']:.2f}\n\n👇 Choose:"
        await query.edit_message_text(text, reply_markup=main_menu(uid))
    elif query.data == "shop_sell":
        await show_sell_list(query)
    elif query.data == "daily":
        uid = query.from_user.id
        u = get_user(uid)
        today = str(date.today())
        if u.get("last_daily") == today:
            await query.edit_message_text("❌ You already claimed today.", reply_markup=back_menu())
        else:
            u["last_daily"] = today
            u["daily_bonus"] = 1
            await query.edit_message_text("🎁 Daily Bonus Claimed! +2% on next Sell!", reply_markup=back_menu())
    elif query.data == "vouches":
        await query.edit_message_text(f"⭐ Vouches: {VOUCH_CHANNEL}\nTrusted by many users!", reply_markup=back_menu())
    elif query.data == "support":
        await query.edit_message_text("💬 Support: Message Admin for help.", reply_markup=back_menu())
    else:
        await query.edit_message_text("Coming soon! Tap Back.", reply_markup=back_menu())

def main():
    if not BOT_TOKEN:
        print("BOT_TOKEN not set!")
        return
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("daily", daily_cmd))
    app.add_handler(CallbackQueryHandler(button_handler))
    print("Bot started...")
    app.run_polling()

if __name__ == "__main__":
    main()
