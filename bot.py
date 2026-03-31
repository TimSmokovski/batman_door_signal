#!/usr/bin/env python3
"""
Door Monitor Telegram Bot
Установка: pip install "python-telegram-bot==22.7" "APScheduler==3.10.4"
Запуск:    python bot.py
"""

import json
import asyncio
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (Application, CommandHandler, MessageHandler,
                           CallbackQueryHandler, ContextTypes, filters)

# ─────────────────────────────────────────────
import os

BOT_TOKEN = os.environ.get("BOT_TOKEN", "8524102445:AAHi4tA1K5h_qiVrI1s33lT9EYNJZF0_hl8")
PASSWORD  = os.environ.get("PASSWORD", "batman")
HTTP_PORT = int(os.environ.get("PORT", 5555))
DATA_FILE = "users.json"
# ─────────────────────────────────────────────

event_queue: asyncio.Queue = None  # события от NodeMCU
loop_ref: asyncio.AbstractEventLoop = None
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
        users[uid] = {"auth": False, "notify": False, "name": name}
        save_users()
    return users[uid]

# ── Клавиатура ───────────────────────────────
def main_keyboard(notify_on: bool):
    if notify_on:
        btn    = InlineKeyboardButton("🔕 Выключить уведомления", callback_data="notify_off")
        status = "🔔 Уведомления: <b>включены</b>"
    else:
        btn    = InlineKeyboardButton("🔔 Включить уведомления", callback_data="notify_on")
        status = "🔕 Уведомления: <b>выключены</b>"
    return InlineKeyboardMarkup([[btn]]), status

# ── Telegram хендлеры ────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    name    = update.effective_user.first_name or ""
    user    = get_user(chat_id, name)

    if user["auth"]:
        kb, status = main_keyboard(user["notify"])
        await update.message.reply_text(
            f"👋 Привет, {name}!\n\n{status}",
            reply_markup=kb, parse_mode="HTML"
        )
    else:
        await update.message.reply_text(
            "🔐 <b>Доступ закрыт</b>\n\nВведи пароль:", parse_mode="HTML"
        )

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    name    = update.effective_user.first_name or ""
    user    = get_user(chat_id, name)
    text    = update.message.text.strip()

    if user["auth"]:
        kb, status = main_keyboard(user["notify"])
        await update.message.reply_text(status, reply_markup=kb, parse_mode="HTML")
        return

    if text == PASSWORD:
        users[str(chat_id)]["auth"] = True
        users[str(chat_id)]["name"] = name
        save_users()
        kb, status = main_keyboard(False)
        await update.message.reply_text(
            f"✅ <b>Доступ активирован!</b>\n\n{status}",
            reply_markup=kb, parse_mode="HTML"
        )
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

    if query.data == "notify_on":
        users[str(chat_id)]["notify"] = True
        save_users()
        await query.answer("Уведомления включены ✓")
        kb, status = main_keyboard(True)
        await query.edit_message_text(f"✅ Готово!\n\n{status}", reply_markup=kb, parse_mode="HTML")
        print(f"[NOTIFY ON] {user.get('name', chat_id)}")

    elif query.data == "notify_off":
        users[str(chat_id)]["notify"] = False
        save_users()
        await query.answer("Уведомления выключены")
        kb, status = main_keyboard(False)
        await query.edit_message_text(f"🔕 Готово!\n\n{status}", reply_markup=kb, parse_mode="HTML")
        print(f"[NOTIFY OFF] {user.get('name', chat_id)}")

# ── Рассылка ─────────────────────────────────
async def broadcast(text: str):
    sent = 0
    for uid, udata in list(users.items()):
        if udata.get("auth") and udata.get("notify"):
            try:
                await app_ref.bot.send_message(chat_id=int(uid), text=text, parse_mode="HTML")
                sent += 1
            except Exception as e:
                print(f"[TG ERR] {uid}: {e}")
    print(f"[TG] Отправлено {sent} польз.")

# ── Обработчик очереди событий от NodeMCU ────
MESSAGES = {
    "open":  "🚪 <b>ДВЕРЬ ОТКРЫТА</b>",
    "close": "🔒 <b>ДВЕРЬ ЗАКРЫТА</b>",
    "start": "🟢 <b>Монитор подключён</b>",
}

async def process_queue():
    while True:
        text = await event_queue.get()
        await broadcast(text)

# ── HTTP сервер для NodeMCU ──────────────────
class NodeMCUHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            body   = self.rfile.read(length).decode("utf-8")
            data   = json.loads(body)

            event = data.get("event", "")
            dist  = data.get("dist", 0)
            now   = datetime.now().strftime("%H:%M:%S")

            text = MESSAGES.get(event, f"📡 {event}")
            if event in ("open", "close"):
                text += f"\n📏 Расстояние: <b>{dist:.1f} см</b>"
            text += f"\n🕐 {now}"

            print(f"[NodeMCU] {event}  {dist:.1f} см")

            if loop_ref and event_queue:
                loop_ref.call_soon_threadsafe(event_queue.put_nowait, text)

            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")

        except Exception as e:
            print(f"[HTTP ERR] {e}")
            self.send_response(500)
            self.end_headers()

    def log_message(self, format, *args):
        pass

def run_http():
    server = HTTPServer(("0.0.0.0", HTTP_PORT), NodeMCUHandler)
    print(f"[HTTP] Слушаю порт {HTTP_PORT}")
    server.serve_forever()

# ── post_init — вызывается внутри event loop ─
async def post_init(application: Application):
    global event_queue, loop_ref, app_ref
    event_queue = asyncio.Queue()
    loop_ref    = asyncio.get_running_loop()
    app_ref     = application
    asyncio.create_task(process_queue())
    print("[ASYNC] Очередь событий запущена")

# ── Запуск ───────────────────────────────────
if __name__ == "__main__":
    print("=" * 40)
    print("  Door Monitor Bot")
    print(f"  Пароль: {PASSWORD}")
    print(f"  HTTP порт: {HTTP_PORT}")
    print(f"  Пользователей в базе: {len(users)}")
    print("=" * 40)

    threading.Thread(target=run_http, daemon=True).start()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    app.run_polling(drop_pending_updates=True)
