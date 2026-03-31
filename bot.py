#!/usr/bin/env python3
"""
Door Monitor Telegram Bot — Webhook версия для Railway
"""

import json
import os
import asyncio
from datetime import datetime
from aiohttp import web

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (Application, CommandHandler, MessageHandler,
                           CallbackQueryHandler, ContextTypes, filters)

# ─────────────────────────────────────────────
BOT_TOKEN    = os.environ.get("BOT_TOKEN", "8524102445:AAHi4tA1K5h_qiVrI1s33lT9EYNJZF0_hl8")
PASSWORD     = os.environ.get("PASSWORD", "batman")
PORT         = int(os.environ.get("PORT", 8080))
WEBHOOK_HOST = os.environ.get("WEBHOOK_HOST", "batmandoorsignal-production.up.railway.app")
WEBHOOK_PATH = "/telegram"
WEBHOOK_URL  = f"https://{WEBHOOK_HOST}{WEBHOOK_PATH}"
DATA_FILE    = "users.json"
# ─────────────────────────────────────────────

app_ref: Application = None

# ── Хранилище ────────────────────────────────
def load_users():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_users():
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, ensure_ascii=False, indent=2)

users = load_users()

def get_user(chat_id, name=""):
    uid = str(chat_id)
    if uid not in users:
        users[uid] = {"auth": False, "alarm": False, "name": name}
        save_users()
    # миграция старых записей
    if "notify" in users[uid] and "alarm" not in users[uid]:
        users[uid]["alarm"] = users[uid].pop("notify")
        save_users()
    return users[uid]

# ── Клавиатура ───────────────────────────────
def main_keyboard(alarm_on: bool):
    if alarm_on:
        btn    = InlineKeyboardButton("🔴 Выключить сигнализацию", callback_data="alarm_off")
        status = "🟢 Сигнализация: <b>включена</b>"
    else:
        btn    = InlineKeyboardButton("🟢 Включить сигнализацию", callback_data="alarm_on")
        status = "🔴 Сигнализация: <b>выключена</b>"
    return InlineKeyboardMarkup([[btn]]), status

# ── Telegram хендлеры ────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    name    = update.effective_user.first_name or ""
    user    = get_user(chat_id, name)
    if user["auth"]:
        kb, status = main_keyboard(user.get("alarm", False))
        await update.message.reply_text(f"👋 Привет, {name}!\n\n{status}", reply_markup=kb, parse_mode="HTML")
    else:
        await update.message.reply_text("🔐 <b>Доступ закрыт</b>\n\nВведи пароль:", parse_mode="HTML")

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    name    = update.effective_user.first_name or ""
    user    = get_user(chat_id, name)
    text    = update.message.text.strip()
    if user["auth"]:
        kb, status = main_keyboard(user.get("alarm", False))
        await update.message.reply_text(status, reply_markup=kb, parse_mode="HTML")
        return
    if text == PASSWORD:
        users[str(chat_id)]["auth"] = True
        users[str(chat_id)]["name"] = name
        save_users()
        kb, status = main_keyboard(False)
        await update.message.reply_text(f"✅ <b>Доступ активирован!</b>\n\n{status}", reply_markup=kb, parse_mode="HTML")
        print(f"[AUTH] {name} ({chat_id})")
    else:
        await update.message.reply_text("❌ Неверный пароль. Попробуй ещё раз:")

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query   = update.callback_query
    chat_id = query.message.chat_id
    user    = get_user(chat_id)
    if not user["auth"]:
        await query.answer("Сначала введи пароль")
        return
    if query.data == "alarm_on":
        users[str(chat_id)]["alarm"] = True
        save_users()
        await query.answer("Сигнализация включена ✓")
        kb, status = main_keyboard(True)
        await query.edit_message_text(f"✅ Готово!\n\n{status}", reply_markup=kb, parse_mode="HTML")
        print(f"[ALARM ON] {user.get('name', chat_id)}")
    elif query.data == "alarm_off":
        users[str(chat_id)]["alarm"] = False
        save_users()
        await query.answer("Сигнализация выключена")
        kb, status = main_keyboard(False)
        await query.edit_message_text(f"🔴 Готово!\n\n{status}", reply_markup=kb, parse_mode="HTML")
        print(f"[ALARM OFF] {user.get('name', chat_id)}")

# ── Рассылка ─────────────────────────────────
async def broadcast(text: str):
    sent = 0
    for uid, udata in list(users.items()):
        if udata.get("auth") and udata.get("alarm"):
            try:
                await app_ref.bot.send_message(chat_id=int(uid), text=text, parse_mode="HTML")
                sent += 1
            except Exception as e:
                print(f"[TG ERR] {uid}: {e}")
    print(f"[TG] Отправлено {sent} польз.")

# ── HTTP обработчики ─────────────────────────
MESSAGES = {
    "open":  "🚪 <b>ДВЕРЬ ОТКРЫТА</b>",
    "close": "🔒 <b>ДВЕРЬ ЗАКРЫТА</b>",
    "start": "🟢 <b>Монитор подключён</b>",
}

async def handle_nodemcu(request: web.Request) -> web.Response:
    try:
        data  = await request.json()
        event = data.get("event", "")
        dist  = data.get("dist", 0)
        now   = datetime.now().strftime("%H:%M:%S")

        text = MESSAGES.get(event, f"📡 {event}")
        if event in ("open", "close"):
            text += f"\n📏 Расстояние: <b>{dist:.1f} см</b>"
        text += f"\n🕐 {now}"

        print(f"[NodeMCU] {event}  {dist:.1f} см")
        asyncio.create_task(broadcast(text))
        return web.Response(text="OK")
    except Exception as e:
        print(f"[ERR] {e}")
        return web.Response(status=500)

async def handle_telegram_webhook(request: web.Request) -> web.Response:
    try:
        data   = await request.json()
        update = Update.de_json(data, app_ref.bot)
        await app_ref.process_update(update)
        return web.Response(text="OK")
    except Exception as e:
        print(f"[WEBHOOK ERR] {e}")
        return web.Response(status=500)

async def handle_health(request: web.Request) -> web.Response:
    return web.Response(text="OK")

# ── Запуск ───────────────────────────────────
async def main():
    global app_ref

    app = Application.builder().token(BOT_TOKEN).updater(None).build()
    app_ref = app

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    await app.initialize()
    await app.bot.set_webhook(WEBHOOK_URL)
    await app.start()

    print(f"[WEBHOOK] {WEBHOOK_URL}")

    # aiohttp сервер
    web_app = web.Application()
    web_app.router.add_post(WEBHOOK_PATH, handle_telegram_webhook)
    web_app.router.add_post("/event", handle_nodemcu)
    web_app.router.add_get("/", handle_health)

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()

    print(f"[HTTP] Слушаю порт {PORT}")
    print(f"[BOT] Запущен. Пароль: {PASSWORD}")

    await asyncio.Event().wait()  # держим процесс живым

if __name__ == "__main__":
    asyncio.run(main())
