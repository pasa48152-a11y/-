#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
✨ Анонимный чат-бот для Telegram ✨
Жалоба только после диалога, модератор получает лог переписки.
Исправлено: инлайн-кнопки для выбора жалоб в панели модератора.
"""

import logging
import sqlite3
import datetime
import random
import string
import asyncio
import time
from pathlib import Path
from typing import Optional, Dict, Tuple, List
from io import BytesIO

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    PreCheckoutQueryHandler,
    ContextTypes,
    filters,
)
from telegram.error import BadRequest

from aiohttp import web
from yookassa import Configuration, Payment
import uuid

# ========================= НАСТРОЙКИ ===========================
BOT_TOKEN = "7961394382:AAGvV2ltm0a1KVsGkKLkalvW57tX3l1egXQ"
MODERATOR_IDS = [7793866111]
ADMIN_IDS = [1344982649]
DOWNLOAD_PATH = Path("downloads")
DB_PATH = "anon_chat.db"
MAX_WARNS = 5
DAILY_FREE_LIMIT = 300
DEFAULT_EMOJI = "📌"

PREMIUM_PRICE_RUB = 79.99
PREMIUM_PRICE_STARS = 30
PREMIUM_PRICE_CRYPTO = 0.89

YOOKASSA_SHOP_ID = "your_shop_id"
YOOKASSA_SECRET_KEY = "your_secret_key"
YOOKASSA_RETURN_URL = "https://t.me/your_bot"
YOOKASSA_WEBHOOK_URL = "https://ваш-домен/webhook"
PAYMENT_PROVIDER_TOKEN = "xtr"
CRYPTOBOT_API_KEY = "533844:AA59Ae1FFM2ydZnSvCyJcDrr6kGWnaobcsq"
CRYPTOBOT_WEBHOOK_URL = "https://pay.crypt.bot/533844:AA59Ae1FFM2ydZnSvCyJcDrr6kGWnaobcsq/%method"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

waiting_queue: Dict[int, list] = {}
bot_app = None

Configuration.account_id = YOOKASSA_SHOP_ID
Configuration.secret_key = YOOKASSA_SECRET_KEY

# ======================== БАЗА ДАННЫХ ===========================
def execute_db(query: str, params: tuple = (), fetchone=False, fetchall=False, commit=False):
    for attempt in range(5):
        try:
            conn = sqlite3.connect(DB_PATH, timeout=10)
            cur = conn.cursor()
            cur.execute(query, params)
            if commit:
                conn.commit()
            if fetchone:
                result = cur.fetchone()
            elif fetchall:
                result = cur.fetchall()
            else:
                result = None
            conn.close()
            return result
        except sqlite3.OperationalError as e:
            if "locked" in str(e) and attempt < 4:
                wait = 0.1 * (2 ** attempt)
                logger.warning(f"БД заблокирована, повтор через {wait:.2f} сек")
                time.sleep(wait)
            else:
                logger.error(f"Ошибка БД после {attempt+1} попыток: {e}")
                raise
    return None

def init_db():
    execute_db("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            last_name TEXT,
            warned INTEGER DEFAULT 0,
            banned INTEGER DEFAULT 0,
            donated INTEGER DEFAULT 0,
            daily_messages INTEGER DEFAULT 0,
            last_message_date TEXT,
            warn_date TEXT,
            ban_date TEXT
        )
    """, commit=True)

    execute_db("""
        CREATE TABLE IF NOT EXISTS topics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE,
            emoji TEXT DEFAULT '📌'
        )
    """, commit=True)

    try:
        execute_db("SELECT emoji FROM topics LIMIT 1")
    except:
        execute_db("ALTER TABLE topics ADD COLUMN emoji TEXT DEFAULT '📌'", commit=True)
    try:
        execute_db("SELECT warn_date FROM users LIMIT 1")
    except:
        execute_db("ALTER TABLE users ADD COLUMN warn_date TEXT", commit=True)
        execute_db("ALTER TABLE users ADD COLUMN ban_date TEXT", commit=True)

    topics = execute_db("SELECT COUNT(*) FROM topics", fetchone=True)[0]
    if topics == 0:
        default_topics = [
            ("Общение", "💬"), ("Флуд", "🌀"), ("Знакомства", "💕"),
            ("IT", "💻"), ("Игры", "🎮"), ("Музыка", "🎵"),
            ("Кино", "🎬"), ("Спорт", "⚽")
        ]
        for name, emoji in default_topics:
            try:
                execute_db("INSERT INTO topics (name, emoji) VALUES (?, ?)", (name, emoji), commit=True)
            except:
                pass

    execute_db("""
        CREATE TABLE IF NOT EXISTS pairs (
            user1 INTEGER,
            user2 INTEGER,
            topic_id INTEGER,
            start_time TEXT,
            PRIMARY KEY (user1, user2)
        )
    """, commit=True)

    execute_db("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user INTEGER,
            to_user INTEGER,
            type TEXT,
            file_path TEXT,
            caption TEXT,
            timestamp TEXT
        )
    """, commit=True)

    execute_db("""
        CREATE TABLE IF NOT EXISTS complaints (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user INTEGER,
            reported_user INTEGER,
            message_ids TEXT,
            status TEXT DEFAULT 'pending',
            timestamp TEXT,
            resolved_by INTEGER,
            resolved_at TEXT
        )
    """, commit=True)

    execute_db("""
        CREATE TABLE IF NOT EXISTS ratings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user INTEGER,
            to_user INTEGER,
            rating INTEGER CHECK(rating BETWEEN 1 AND 5),
            timestamp TEXT,
            UNIQUE(from_user, to_user)
        )
    """, commit=True)

    execute_db("""
        CREATE TABLE IF NOT EXISTS premium_codes (
            code TEXT PRIMARY KEY,
            used INTEGER DEFAULT 0,
            used_by INTEGER,
            used_at TEXT,
            created_by INTEGER,
            created_at TEXT
        )
    """, commit=True)

    execute_db("""
        CREATE TABLE IF NOT EXISTS payments (
            payment_id TEXT PRIMARY KEY,
            user_id INTEGER,
            amount REAL,
            status TEXT DEFAULT 'pending',
            created_at TEXT,
            activated_at TEXT
        )
    """, commit=True)

    try:
        execute_db("SELECT currency FROM payments LIMIT 1")
    except:
        execute_db("ALTER TABLE payments ADD COLUMN currency TEXT", commit=True)
        execute_db("ALTER TABLE payments ADD COLUMN method TEXT", commit=True)

    logger.info("✅ База данных инициализирована")

# ---------------------- Работа с пользователями ----------------------
def get_user(user_id: int):
    return execute_db("SELECT * FROM users WHERE user_id = ?", (user_id,), fetchone=True)

def save_user(user_id: int, username="", first_name="", last_name=""):
    execute_db("""
        INSERT OR IGNORE INTO users (user_id, username, first_name, last_name)
        VALUES (?, ?, ?, ?)
    """, (user_id, username, first_name, last_name), commit=True)

def update_user_premium(user_id: int, donated: int = 1):
    execute_db("UPDATE users SET donated = ? WHERE user_id = ?", (donated, user_id), commit=True)

def increment_daily_messages(user_id: int) -> int:
    today = datetime.date.today().isoformat()
    row = execute_db("SELECT last_message_date, daily_messages FROM users WHERE user_id = ?", (user_id,), fetchone=True)
    if row:
        last_date, daily = row
        if last_date == today:
            daily += 1
        else:
            daily = 1
        execute_db("UPDATE users SET last_message_date = ?, daily_messages = ? WHERE user_id = ?",
                   (today, daily, user_id), commit=True)
    else:
        daily = 1
        execute_db("INSERT INTO users (user_id, last_message_date, daily_messages) VALUES (?, ?, ?)",
                   (user_id, today, daily), commit=True)
    return daily

def check_message_limit(user_id: int) -> bool:
    user = get_user(user_id)
    if not user or user[6] == 1:
        return True
    today = datetime.date.today().isoformat()
    if user[8] != today:
        return True
    return user[7] < DAILY_FREE_LIMIT

def get_remaining_messages(user_id: int) -> int:
    user = get_user(user_id)
    if not user or user[6] == 1:
        return float('inf')
    today = datetime.date.today().isoformat()
    if user[8] != today:
        return DAILY_FREE_LIMIT
    return max(0, DAILY_FREE_LIMIT - user[7])

# ---------------------- Варны и бан ----------------------
def update_warns(user_id: int, increment: int = 1) -> int:
    row = execute_db("SELECT warned, banned FROM users WHERE user_id = ?", (user_id,), fetchone=True)
    if not row:
        return 0
    warns, banned = row
    if banned:
        return warns
    warns += increment
    now = datetime.datetime.now().isoformat()
    if warns >= MAX_WARNS:
        execute_db("UPDATE users SET warned = ?, banned = 1, ban_date = ? WHERE user_id = ?",
                   (warns, now, user_id), commit=True)
        asyncio.create_task(auto_unban(user_id))
    else:
        execute_db("UPDATE users SET warned = ?, warn_date = ? WHERE user_id = ?",
                   (warns, now, user_id), commit=True)
        asyncio.create_task(auto_remove_warn(user_id))
    return warns

async def auto_remove_warn(user_id: int):
    await asyncio.sleep(7 * 24 * 3600)
    row = execute_db("SELECT warned, banned FROM users WHERE user_id = ?", (user_id,), fetchone=True)
    if row and not row[1] and row[0] > 0:
        new_warns = row[0] - 1
        execute_db("UPDATE users SET warned = ? WHERE user_id = ?", (new_warns, user_id), commit=True)
        try:
            await bot_app.bot.send_message(user_id, "✅ Одно предупреждение снято (прошла неделя).")
        except:
            pass

async def auto_unban(user_id: int):
    await asyncio.sleep(14 * 24 * 3600)
    row = execute_db("SELECT banned FROM users WHERE user_id = ?", (user_id,), fetchone=True)
    if row and row[0] == 1:
        execute_db("UPDATE users SET banned = 0, warned = 0 WHERE user_id = ?", (user_id,), commit=True)
        try:
            await bot_app.bot.send_message(user_id, "✅ Ваш бан истёк. Можете снова пользоваться ботом.")
        except:
            pass

def get_user_warns(user_id: int) -> int:
    user = get_user(user_id)
    return user[4] if user else 0

# ---------------------- Темы ----------------------
def get_all_topics() -> List[Tuple[int, str, str]]:
    return execute_db("SELECT id, name, emoji FROM topics ORDER BY name", fetchall=True) or []

def get_topic_name_with_emoji(topic_id: int) -> str:
    for tid, name, emoji in get_all_topics():
        if tid == topic_id:
            return f"{emoji} {name}"
    return "📌 ?"

def get_random_topic_id() -> Optional[int]:
    topics = get_all_topics()
    if not topics:
        return None
    return random.choice(topics)[0]

def add_topic(name: str, emoji: str = DEFAULT_EMOJI) -> bool:
    try:
        execute_db("INSERT INTO topics (name, emoji) VALUES (?, ?)", (name, emoji), commit=True)
        return True
    except:
        return False

def get_queue_stats() -> Dict[str, int]:
    stats = {}
    for tid, users in waiting_queue.items():
        topic_name = get_topic_name_with_emoji(tid)
        stats[topic_name] = len(users)
    return stats

def get_active_pairs_by_topic() -> Dict[int, int]:
    rows = execute_db("SELECT topic_id, COUNT(*) FROM pairs GROUP BY topic_id", fetchall=True) or []
    return {topic_id: count for topic_id, count in rows}

def get_topic_stats() -> List[Tuple[int, str, str, int, int]]:
    topics = get_all_topics()
    active_counts = get_active_pairs_by_topic()
    result = []
    for tid, name, emoji in topics:
        queue_count = len(waiting_queue.get(tid, []))
        active_count = active_counts.get(tid, 0)
        result.append((tid, name, emoji, queue_count, active_count))
    return result

# ---------------------- Пары ----------------------
def create_pair(user1: int, user2: int, topic_id: int):
    execute_db("""
        INSERT INTO pairs (user1, user2, topic_id, start_time)
        VALUES (?, ?, ?, ?)
    """, (user1, user2, topic_id, datetime.datetime.now().isoformat()), commit=True)

def delete_pair(user1: int, user2: int):
    execute_db("DELETE FROM pairs WHERE (user1 = ? AND user2 = ?) OR (user1 = ? AND user2 = ?)",
               (user1, user2, user2, user1), commit=True)

def get_partner(user_id: int) -> Optional[int]:
    row = execute_db("SELECT user1, user2 FROM pairs WHERE user1 = ? OR user2 = ?", (user_id, user_id), fetchone=True)
    if row:
        return row[1] if row[0] == user_id else row[0]
    return None

def get_active_pairs_count() -> int:
    return execute_db("SELECT COUNT(*) FROM pairs", fetchone=True)[0]

# ---------------------- Сообщения ----------------------
def add_message(from_user: int, to_user: int, msg_type: str, file_path: str = None, caption: str = None):
    execute_db("""
        INSERT INTO messages (from_user, to_user, type, file_path, caption, timestamp)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (from_user, to_user, msg_type, file_path, caption, datetime.datetime.now().isoformat()), commit=True)

def get_messages_between_users(user1: int, user2: int) -> List[Tuple]:
    return execute_db("""
        SELECT id, from_user, to_user, type, file_path, caption, timestamp
        FROM messages
        WHERE (from_user = ? AND to_user = ?) OR (from_user = ? AND to_user = ?)
        ORDER BY timestamp
    """, (user1, user2, user2, user1), fetchall=True) or []

# ---------------------- Жалобы ----------------------
def add_complaint(from_user: int, reported_user: int, message_ids_str: str):
    execute_db("""
        INSERT INTO complaints (from_user, reported_user, message_ids, timestamp)
        VALUES (?, ?, ?, ?)
    """, (from_user, reported_user, message_ids_str, datetime.datetime.now().isoformat()), commit=True)

def get_pending_complaints(page: int = 0, per_page: int = 5) -> List[Tuple]:
    offset = page * per_page
    return execute_db("""
        SELECT id, from_user, reported_user, message_ids, timestamp
        FROM complaints
        WHERE status = 'pending'
        ORDER BY timestamp DESC
        LIMIT ? OFFSET ?
    """, (per_page, offset), fetchall=True) or []

def get_complaints_count() -> int:
    row = execute_db("SELECT COUNT(*) FROM complaints WHERE status = 'pending'", fetchone=True)
    return row[0] if row else 0

def resolve_complaint(complaint_id: int, moderator_id: int, action: str):
    now = datetime.datetime.now().isoformat()
    execute_db("""
        UPDATE complaints SET status = ?, resolved_by = ?, resolved_at = ?
        WHERE id = ?
    """, (action, moderator_id, now, complaint_id), commit=True)

# ---------------------- Рейтинг ----------------------
def get_user_rating(user_id: int) -> Tuple[float, int]:
    row = execute_db("SELECT AVG(rating), COUNT(*) FROM ratings WHERE to_user = ?", (user_id,), fetchone=True)
    avg = row[0] if row[0] else 0.0
    count = row[1] if row[1] else 0
    return round(avg, 1), count

def add_rating(from_user: int, to_user: int, rating: int) -> bool:
    try:
        execute_db("""
            INSERT INTO ratings (from_user, to_user, rating, timestamp)
            VALUES (?, ?, ?, ?)
        """, (from_user, to_user, rating, datetime.datetime.now().isoformat()), commit=True)
        return True
    except sqlite3.IntegrityError:
        return False

# ---------------------- Премиум-коды ----------------------
def generate_premium_codes(admin_id: int, count: int = 1) -> List[str]:
    codes = []
    for _ in range(count):
        code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=8))
        while True:
            existing = execute_db("SELECT code FROM premium_codes WHERE code = ?", (code,), fetchone=True)
            if not existing:
                break
            code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=8))
        execute_db("""
            INSERT INTO premium_codes (code, created_by, created_at)
            VALUES (?, ?, ?)
        """, (code, admin_id, datetime.datetime.now().isoformat()), commit=True)
        codes.append(code)
    return codes

def activate_premium_code(user_id: int, code: str) -> bool:
    row = execute_db("SELECT used FROM premium_codes WHERE code = ?", (code,), fetchone=True)
    if not row or row[0] == 1:
        return False
    execute_db("""
        UPDATE premium_codes SET used = 1, used_by = ?, used_at = ?
        WHERE code = ?
    """, (user_id, datetime.datetime.now().isoformat(), code), commit=True)
    update_user_premium(user_id, 1)
    return True

# ---------------------- ЮKassa ----------------------
def create_yookassa_payment(user_id: int) -> Optional[str]:
    try:
        idempotence_key = str(uuid.uuid4())
        payment = Payment.create({
            "amount": {"value": f"{PREMIUM_PRICE_RUB:.2f}", "currency": "RUB"},
            "confirmation": {"type": "redirect", "return_url": YOOKASSA_RETURN_URL},
            "capture": True,
            "description": f"Премиум для {user_id}",
            "metadata": {"user_id": user_id},
            "notification_url": YOOKASSA_WEBHOOK_URL
        }, idempotence_key)

        execute_db("INSERT INTO payments (payment_id, user_id, amount, currency, method, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                   (payment.id, user_id, PREMIUM_PRICE_RUB, "RUB", "yookassa", datetime.datetime.now().isoformat()), commit=True)
        return payment.confirmation.confirmation_url
    except Exception as e:
        logger.error(f"Ошибка создания платежа ЮKassa: {e}")
        return None

async def activate_premium_by_payment(payment_id: str):
    row = execute_db("SELECT user_id FROM payments WHERE payment_id = ? AND status = 'pending'", (payment_id,), fetchone=True)
    if not row:
        return
    user_id = row[0]
    update_user_premium(user_id, 1)
    execute_db("UPDATE payments SET status='succeeded', activated_at=? WHERE payment_id=?",
               (datetime.datetime.now().isoformat(), payment_id), commit=True)
    try:
        await bot_app.bot.send_message(user_id, "✅ Премиум активирован! Спасибо!")
    except:
        pass

# ---------------------- Telegram Stars ----------------------
async def buy_premium_stars(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    title = "Премиум доступ"
    description = "Снимает лимит сообщений, приоритетный поиск"
    payload = f"premium_stars_{user_id}_{datetime.datetime.now().timestamp()}"
    currency = "XTR"
    prices = [LabeledPrice("Премиум", PREMIUM_PRICE_STARS)]

    await context.bot.send_invoice(
        chat_id=user_id,
        title=title,
        description=description,
        payload=payload,
        provider_token=PAYMENT_PROVIDER_TOKEN,
        currency=currency,
        prices=prices,
        start_parameter="premium"
    )

async def precheckout_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.pre_checkout_query
    if query.invoice_payload.startswith("premium_stars_"):
        await query.answer(ok=True)
    else:
        await query.answer(ok=False, error_message="Неверный платёж")

async def successful_payment_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    payload = update.message.successful_payment.invoice_payload
    try:
        parts = payload.split('_')
        if len(parts) >= 3 and parts[0] == "premium" and parts[1] == "stars":
            user_id_from_payload = int(parts[2])
            if user_id_from_payload != user_id:
                logger.warning(f"Несовпадение user_id в платеже: {user_id} != {user_id_from_payload}")
                return
    except:
        logger.error(f"Не удалось распарсить payload: {payload}")
        return

    update_user_premium(user_id, 1)
    execute_db("INSERT INTO payments (payment_id, user_id, amount, currency, method, status, created_at, activated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
               (update.message.successful_payment.provider_payment_charge_id, user_id, PREMIUM_PRICE_STARS, "XTR", "stars", "succeeded",
                datetime.datetime.now().isoformat(), datetime.datetime.now().isoformat()), commit=True)
    await update.message.reply_text("✅ Премиум активирован! Спасибо за поддержку звёздами!")

# ---------------------- CryptoBot ----------------------
async def create_cryptobot_invoice(user_id: int) -> Optional[str]:
    import aiohttp
    url = "https://pay.crypt.bot/api/createInvoice"
    headers = {
        "Crypto-Pay-API-Token": CRYPTOBOT_API_KEY,
        "Content-Type": "application/json"
    }
    payload = {
        "asset": "USDT",
        "amount": PREMIUM_PRICE_CRYPTO,
        "description": f"Премиум для {user_id}",
        "paid_btn_name": "viewItem",
        "paid_btn_url": "https://t.me/your_bot",
        "payload": str(user_id)
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if data.get("ok"):
                        invoice = data["result"]
                        execute_db("INSERT INTO payments (payment_id, user_id, amount, currency, method, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                                   (str(invoice["invoice_id"]), user_id, PREMIUM_PRICE_CRYPTO, "USDT", "cryptobot", datetime.datetime.now().isoformat()), commit=True)
                        return invoice["pay_url"]
    except Exception as e:
        logger.error(f"Ошибка создания счета CryptoBot: {e}")
    return None

async def cryptobot_webhook(request):
    try:
        data = await request.json()
        logger.info(f"CryptoBot webhook: {data}")
        if data.get("status") == "paid":
            invoice_id = data.get("invoice_id")
            row = execute_db("SELECT user_id FROM payments WHERE payment_id = ? AND status = 'pending'", (str(invoice_id),), fetchone=True)
            if row:
                user_id = row[0]
                update_user_premium(user_id, 1)
                execute_db("UPDATE payments SET status='succeeded', activated_at=? WHERE payment_id=?",
                           (datetime.datetime.now().isoformat(), str(invoice_id)), commit=True)
                try:
                    await bot_app.bot.send_message(user_id, "✅ Премиум активирован! Спасибо за оплату через CryptoBot!")
                except:
                    pass
        return web.Response(text='OK', status=200)
    except Exception as e:
        logger.error(f"Ошибка CryptoBot webhook: {e}")
        return web.Response(text='Error', status=500)

# ======================== КЛАВИАТУРЫ ========================
def get_main_menu_keyboard(user_id: int):
    remaining = get_remaining_messages(user_id)
    warns = get_user_warns(user_id)
    if remaining == float('inf'):
        status = f"♾ Безлимит (Premium) | ⚠️ Варнов: {warns}/{MAX_WARNS}"
    else:
        status = f"📨 Осталось: {remaining}/{DAILY_FREE_LIMIT} | ⚠️ Варнов: {warns}/{MAX_WARNS}"
    keyboard = [
        [InlineKeyboardButton("🔍 Найти собеседника", callback_data="find_chat")],
        [InlineKeyboardButton("💰 Премиум", callback_data="premium_info")],
        [InlineKeyboardButton("⭐ Мой рейтинг", callback_data="my_rating")],
        [InlineKeyboardButton(status, callback_data="noop")],
        [InlineKeyboardButton("❓ Помощь", callback_data="help")]
    ]
    if user_id in MODERATOR_IDS:
        keyboard.append([InlineKeyboardButton("🛡 Панель модератора", callback_data="moderator_panel")])
    return InlineKeyboardMarkup(keyboard)

def get_topics_keyboard():
    topics = get_all_topics()
    keyboard = []
    for tid, name, emoji in topics:
        keyboard.append([InlineKeyboardButton(f"{emoji} {name}", callback_data=f"topic_{tid}")])
    keyboard.append([InlineKeyboardButton("🎲 Случайная тема", callback_data="topic_random")])
    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data="back_main")])
    return InlineKeyboardMarkup(keyboard)

def get_dialog_keyboard():
    # Во время диалога только кнопка завершения
    keyboard = [
        [InlineKeyboardButton("🚪 Закончить диалог", callback_data="stop_chat")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_search_keyboard():
    keyboard = [
        [InlineKeyboardButton("❌ Отменить поиск", callback_data="cancel_search")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_rating_keyboard(partner_id: int):
    keyboard = [
        [
            InlineKeyboardButton("1", callback_data=f"rate_{partner_id}_1"),
            InlineKeyboardButton("2", callback_data=f"rate_{partner_id}_2"),
            InlineKeyboardButton("3", callback_data=f"rate_{partner_id}_3"),
            InlineKeyboardButton("4", callback_data=f"rate_{partner_id}_4"),
            InlineKeyboardButton("5", callback_data=f"rate_{partner_id}_5"),
        ],
        [InlineKeyboardButton("⚠️ Пожаловаться на диалог", callback_data=f"report_dialog_{partner_id}")],
        [InlineKeyboardButton("🔙 Пропустить", callback_data="back_main")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_complaints_panel_keyboard(complaints: List[Tuple], page: int, total_pages: int):
    keyboard = []
    for c in complaints:
        cid, from_u, to_u, msg_ids, ts = c
        btn_text = f"Жалоба #{cid} (от {from_u} на {to_u})"
        keyboard.append([InlineKeyboardButton(btn_text, callback_data=f"complaint_{cid}")])
    nav_buttons = []
    if page > 0:
        nav_buttons.append(InlineKeyboardButton("◀️ Назад", callback_data=f"complaints_page_{page-1}"))
    nav_buttons.append(InlineKeyboardButton(f"{page+1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav_buttons.append(InlineKeyboardButton("Вперёд ▶️", callback_data=f"complaints_page_{page+1}"))
    if nav_buttons:
        keyboard.append(nav_buttons)
    keyboard.append([InlineKeyboardButton("🔙 В меню", callback_data="back_main")])
    return InlineKeyboardMarkup(keyboard)

def get_complaint_detail_keyboard(complaint_id: int, reported_user: int):
    keyboard = [
        [
            InlineKeyboardButton("✅ Выдать варн", callback_data=f"mod_warn_{complaint_id}_{reported_user}"),
            InlineKeyboardButton("❌ Отклонить", callback_data=f"mod_reject_{complaint_id}")
        ],
        [InlineKeyboardButton("📄 Получить лог диалога", callback_data=f"mod_log_{complaint_id}")],
        [InlineKeyboardButton("🔙 К списку", callback_data="moderator_panel")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_admin_panel_keyboard():
    keyboard = [
        [InlineKeyboardButton("🎟 Сгенерировать 1 ключ", callback_data="admin_gen_1")],
        [InlineKeyboardButton("🎟 Сгенерировать 5 ключей", callback_data="admin_gen_5")],
        [InlineKeyboardButton("🎟 Сгенерировать 10 ключей", callback_data="admin_gen_10")],
        [InlineKeyboardButton("🔙 Назад", callback_data="back_main")]
    ]
    return InlineKeyboardMarkup(keyboard)

def get_premium_methods_keyboard():
    keyboard = [
        [InlineKeyboardButton("💳 ЮKassa (Рубли)", callback_data="buy_yookassa")],
        [InlineKeyboardButton("⭐ Telegram Stars", callback_data="buy_stars")],
        [InlineKeyboardButton("₿ CryptoBot (USDT)", callback_data="buy_cryptobot")],
        [InlineKeyboardButton("🔙 Назад", callback_data="back_main")]
    ]
    return InlineKeyboardMarkup(keyboard)

# ======================== ОБРАБОТЧИКИ КОМАНД ========================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    save_user(user.id, user.username or "", user.first_name or "", user.last_name or "")
    warns = get_user_warns(user.id)
    remaining = get_remaining_messages(user.id)
    if remaining == float('inf'):
        limit_text = "безлимит (Premium)"
    else:
        limit_text = f"{remaining} из {DAILY_FREE_LIMIT}"
    await update.message.reply_text(
        f"🌟 Привет, {user.first_name}! 🌟\n\n"
        f"У тебя {limit_text} сообщений на сегодня.\n"
        f"⚠️ Варнов: {warns}/{MAX_WARNS}\n\n"
        "Добро пожаловать в анонимный чат!\n\n"
        "🔹 Полная анонимность\n"
        "🔹 Обмен текстом, фото, видео, кружками\n"
        "🔹 Система рейтинга и модерации\n"
        "🔹 Премиум для снятия лимитов\n\n"
        "Выбери действие:",
        reply_markup=get_main_menu_keyboard(user.id)
    )

async def stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    removed = False
    for tid, users in waiting_queue.items():
        if user_id in users:
            users.remove(user_id)
            removed = True
            break
    partner = get_partner(user_id)
    if partner:
        delete_pair(user_id, partner)
        await context.bot.send_message(
            partner,
            "🔴 Собеседник покинул чат. Оцените его:",
            reply_markup=get_rating_keyboard(user_id)
        )
        await update.message.reply_text(
            "🚪 Чат завершён. Оцените собеседника:",
            reply_markup=get_rating_keyboard(partner)
        )
    elif removed:
        await update.message.reply_text(
            "⏹ Поиск отменён.",
            reply_markup=get_main_menu_keyboard(user_id)
        )
    else:
        await update.message.reply_text(
            "🌀 Вы не в диалоге.",
            reply_markup=get_main_menu_keyboard(user_id)
        )

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        return
    queue_stats = get_queue_stats()
    active_pairs = get_active_pairs_count()
    pending_complaints = get_complaints_count()
    text = "📊 Статистика\n\n"
    text += f"👥 Активных диалогов: {active_pairs}\n"
    text += f"⚠️ Ожидающих жалоб: {pending_complaints}\n"
    text += "⏳ Очередь по темам:\n"
    if queue_stats:
        for topic, count in queue_stats.items():
            text += f"  {topic}: {count} чел.\n"
    else:
        text += "  Очередь пуста\n"
    await update.message.reply_text(text)

async def my_rating_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    avg, count = get_user_rating(user_id)
    warns = get_user_warns(user_id)
    await update.message.reply_text(
        f"⭐ Твой рейтинг: {avg} (на основе {count} оценок)\n"
        f"⚠️ Варнов: {warns}/{MAX_WARNS}",
        reply_markup=get_main_menu_keyboard(user_id)
    )

async def activate_premium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    args = context.args
    if not args:
        await update.message.reply_text("⚠️ Использование: /activate_premium <код>")
        return
    code = args[0].strip().upper()
    success = activate_premium_code(user_id, code)
    if success:
        await update.message.reply_text("✅ Премиум активирован!")
    else:
        await update.message.reply_text("❌ Неверный или использованный код.")

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        return
    await update.message.reply_text(
        "🛠 Панель администратора\nВыберите действие:",
        reply_markup=get_admin_panel_keyboard()
    )

# ======================== ОБРАБОТЧИКИ INLINE КНОПОК ========================
async def safe_edit_message(query, text, reply_markup=None):
    try:
        await query.edit_message_text(text, reply_markup=reply_markup)
    except BadRequest as e:
        if "Message is not modified" in str(e) or "There is no text in the message to edit" in str(e):
            pass
        else:
            raise

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = query.from_user.id

    if data == "noop":
        return

    user = get_user(user_id)
    if user and user[5] == 1:
        await safe_edit_message(query, "⛔ Вы забанены.")
        return

    # Главное меню
    if data == "back_main":
        await safe_edit_message(
            query,
            "🌟 Главное меню",
            get_main_menu_keyboard(user_id)
        )
        return

    if data == "find_chat":
        remaining = get_remaining_messages(user_id)
        if remaining == 0:
            await safe_edit_message(
                query,
                "❌ У вас закончились бесплатные сообщения на сегодня. Приобретите Премиум, чтобы продолжить.",
                get_main_menu_keyboard(user_id)
            )
            return
        stats_list = get_topic_stats()
        text = "📊 Статистика по темам:\n\n"
        for tid, name, emoji, queue, active in stats_list:
            text += f"{emoji} {name}: в очереди {queue}, в диалогах {active}\n"
        text += "\n🔍 Выберите тему:"
        await safe_edit_message(query, text, get_topics_keyboard())
        return

    if data == "premium_info":
        text = (
            "💰 Премиум\n\n"
            f"• Снимает лимит {DAILY_FREE_LIMIT} сообщений/день\n"
            "• Приоритетный поиск\n\n"
            f"💳 Способы оплаты:\n"
            f"1️⃣ ЮKassa — {PREMIUM_PRICE_RUB} руб.\n"
            f"2️⃣ Telegram Stars — {PREMIUM_PRICE_STARS} ⭐\n"
            f"3️⃣ CryptoBot (USDT) — {PREMIUM_PRICE_CRYPTO} USD\n"
            f"4️⃣ Код активации — /activate_premium <код>\n\n"
            "Выберите способ:"
        )
        await safe_edit_message(query, text, get_premium_methods_keyboard())
        return

    if data == "buy_yookassa":
        payment_url = create_yookassa_payment(user_id)
        if payment_url:
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("💳 Оплатить", url=payment_url)],
                [InlineKeyboardButton("🔙 Назад", callback_data="premium_info")]
            ])
            await safe_edit_message(query, "🔗 Ссылка для оплаты создана", keyboard)
        else:
            await safe_edit_message(query, "❌ Ошибка создания платежа.", get_main_menu_keyboard(user_id))
        return

    if data == "buy_stars":
        await buy_premium_stars(update, context)
        await query.message.delete()
        return

    if data == "buy_cryptobot":
        payment_url = await create_cryptobot_invoice(user_id)
        if payment_url:
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("₿ Оплатить", url=payment_url)],
                [InlineKeyboardButton("🔙 Назад", callback_data="premium_info")]
            ])
            await safe_edit_message(query, "🔗 Счёт в CryptoBot создан", keyboard)
        else:
            await safe_edit_message(query, "❌ Ошибка создания счёта.", get_main_menu_keyboard(user_id))
        return

    if data == "my_rating":
        avg, count = get_user_rating(user_id)
        warns = get_user_warns(user_id)
        await safe_edit_message(
            query,
            f"⭐ Твой рейтинг: {avg} (на основе {count} оценок)\n"
            f"⚠️ Варнов: {warns}/{MAX_WARNS}",
            get_main_menu_keyboard(user_id)
        )
        return

    if data == "help":
        help_text = (
            "❓ Помощь\n\n"
            "/start — главное меню\n"
            "/stop — выйти из чата/очереди\n"
            "/rating — мой рейтинг и варны\n"
            "/activate_premium <код> — активировать код\n\n"
            "После завершения диалога можно оценить собеседника или пожаловаться."
        )
        await safe_edit_message(query, help_text, get_main_menu_keyboard(user_id))
        return

    # Панель модератора
    if data == "moderator_panel":
        if user_id not in MODERATOR_IDS:
            await safe_edit_message(query, "🚫 Доступ запрещён.", get_main_menu_keyboard(user_id))
            return
        total = get_complaints_count()
        page = 0
        per_page = 5
        complaints = get_pending_complaints(page, per_page)
        total_pages = (total + per_page - 1) // per_page
        text = f"🛡 Панель модератора\nВсего жалоб: {total}\n\n"
        if complaints:
            await safe_edit_message(
                query,
                text,
                get_complaints_panel_keyboard(complaints, page, total_pages)
            )
        else:
            text += "Нет ожидающих жалоб."
            await safe_edit_message(query, text, get_main_menu_keyboard(user_id))
        return

    if data.startswith("complaints_page_"):
        if user_id not in MODERATOR_IDS:
            return
        page = int(data.split("_")[2])
        total = get_complaints_count()
        per_page = 5
        complaints = get_pending_complaints(page, per_page)
        total_pages = (total + per_page - 1) // per_page
        text = f"🛡 Панель модератора\nВсего жалоб: {total}\n\n"
        if complaints:
            await safe_edit_message(
                query,
                text,
                get_complaints_panel_keyboard(complaints, page, total_pages)
            )
        else:
            text += "Нет ожидающих жалоб."
            await safe_edit_message(query, text, get_main_menu_keyboard(user_id))
        return

    if data.startswith("complaint_"):
        if user_id not in MODERATOR_IDS:
            return
        complaint_id = int(data.split("_")[1])
        row = execute_db("SELECT from_user, reported_user, message_ids, timestamp FROM complaints WHERE id = ?", (complaint_id,), fetchone=True)
        if not row:
            await safe_edit_message(query, "❌ Жалоба не найдена.", get_main_menu_keyboard(user_id))
            return
        from_u, reported_u, msg_ids, ts = row
        text = (
            f"📝 Жалоба #{complaint_id}\n\n"
            f"От: {from_u}\n"
            f"На: {reported_u}\n"
            f"Сообщений в логе: {len(msg_ids.split(',')) if msg_ids else 0}\n"
            f"Время: {ts}\n\n"
            "Действие:"
        )
        await safe_edit_message(query, text, get_complaint_detail_keyboard(complaint_id, reported_u))
        return

    if data.startswith("mod_log_"):
        if user_id not in MODERATOR_IDS:
            return
        complaint_id = int(data.split("_")[2])
        row = execute_db("SELECT message_ids FROM complaints WHERE id = ?", (complaint_id,), fetchone=True)
        if not row or not row[0]:
            await query.answer("❌ Лог пуст", show_alert=True)
            return
        msg_ids_str = row[0]
        msg_ids = [int(x) for x in msg_ids_str.split(",") if x]
        if not msg_ids:
            await query.answer("❌ Нет сообщений", show_alert=True)
            return
        placeholders = ",".join("?" for _ in msg_ids)
        rows = execute_db(f"SELECT id, from_user, to_user, type, file_path, caption, timestamp FROM messages WHERE id IN ({placeholders}) ORDER BY timestamp", tuple(msg_ids), fetchall=True) or []
        file_content = f"Лог диалога по жалобе #{complaint_id}\n\n"
        for r in rows:
            mid, from_u, to_u, mtype, fpath, cap, ts = r
            file_content += f"[{ts}] {from_u} -> {to_u} | Тип: {mtype}\n"
            if cap:
                file_content += f"Текст: {cap}\n"
            if fpath:
                file_content += f"Файл: {fpath}\n"
            file_content += "\n"
        file_obj = BytesIO(file_content.encode('utf-8'))
        file_obj.name = f"complaint_{complaint_id}_log.txt"
        await context.bot.send_document(chat_id=user_id, document=file_obj, caption=f"Лог жалобы #{complaint_id}")
        await query.answer("✅ Лог отправлен")
        return

    if data.startswith("mod_warn_"):
        if user_id not in MODERATOR_IDS:
            return
        parts = data.split("_")
        complaint_id = int(parts[2])
        reported_user = int(parts[3])
        warns = update_warns(reported_user, 1)
        resolve_complaint(complaint_id, user_id, 'warned')
        try:
            await context.bot.send_message(
                reported_user,
                f"⚠️ Вы получили предупреждение от модератора. Теперь у вас {warns}/{MAX_WARNS} варнов."
            )
        except:
            pass
        await safe_edit_message(
            query,
            f"✅ Варн выдан пользователю {reported_user}. Текущее число варнов: {warns}",
            get_main_menu_keyboard(user_id)
        )
        return

    if data.startswith("mod_reject_"):
        if user_id not in MODERATOR_IDS:
            return
        complaint_id = int(data.split("_")[2])
        resolve_complaint(complaint_id, user_id, 'rejected')
        await safe_edit_message(query, "❌ Жалоба отклонена.", get_main_menu_keyboard(user_id))
        return

    # Выбор темы
    if data == "topic_random":
        topic_id = get_random_topic_id()
        if topic_id is None:
            await safe_edit_message(query, "❌ Нет тем", get_main_menu_keyboard(user_id))
            return
        waiting_queue.setdefault(topic_id, []).append(user_id)
        await safe_edit_message(
            query,
            f"🎲 Случайная тема: {get_topic_name_with_emoji(topic_id)}\n⏳ Ищем...\n"
            "Нажмите кнопку ниже, чтобы отменить поиск.",
            get_search_keyboard()
        )
        await try_match(context, topic_id)
        return

    if data.startswith("topic_"):
        topic_id = int(data.split("_")[1])
        waiting_queue.setdefault(topic_id, []).append(user_id)
        await safe_edit_message(
            query,
            f"⏳ Поиск в теме: {get_topic_name_with_emoji(topic_id)}\n"
            "Нажмите кнопку ниже, чтобы отменить поиск.",
            get_search_keyboard()
        )
        await try_match(context, topic_id)
        return

    if data == "cancel_search":
        removed = False
        for tid, users in waiting_queue.items():
            if user_id in users:
                users.remove(user_id)
                removed = True
                break
        if removed:
            await safe_edit_message(query, "⏹ Поиск отменён.", get_main_menu_keyboard(user_id))
        else:
            await safe_edit_message(query, "❌ Вы не в очереди.", get_main_menu_keyboard(user_id))
        return

    # Диалог
    if data == "stop_chat":
        partner = get_partner(user_id)
        if partner:
            delete_pair(user_id, partner)
            await context.bot.send_message(
                partner,
                "🔴 Собеседник покинул чат. Оцените его:",
                reply_markup=get_rating_keyboard(user_id)
            )
            await safe_edit_message(
                query,
                "🚪 Чат завершён. Оцените собеседника:",
                get_rating_keyboard(partner)
            )
        else:
            await safe_edit_message(query, "🌀 Вы не в диалоге.", get_main_menu_keyboard(user_id))
        return

    # Жалоба на весь диалог (после завершения)
    if data.startswith("report_dialog_"):
        partner_id = int(data.split("_")[2])
        messages = get_messages_between_users(user_id, partner_id)
        msg_ids = [str(m[0]) for m in messages]
        msg_ids_str = ",".join(msg_ids)
        if not msg_ids_str:
            await safe_edit_message(query, "❌ Нет сообщений для жалобы.", get_main_menu_keyboard(user_id))
            return
        add_complaint(user_id, partner_id, msg_ids_str)
        await safe_edit_message(
            query,
            "✅ Жалоба на диалог отправлена модераторам. Спасибо!",
            get_main_menu_keyboard(user_id)
        )
        return

    # Оценка
    if data.startswith("rate_"):
        parts = data.split("_")
        if len(parts) == 3:
            partner_id = int(parts[1])
            rating = int(parts[2])
            if add_rating(user_id, partner_id, rating):
                await safe_edit_message(query, f"✅ Оценка {rating}⭐ сохранена.", get_main_menu_keyboard(user_id))
            else:
                await safe_edit_message(query, "❌ Вы уже оценивали.", get_main_menu_keyboard(user_id))
        return

    # Панель админа (генерация кодов)
    if data.startswith("admin_gen_"):
        if user_id not in ADMIN_IDS:
            return
        count = int(data.split("_")[2])
        codes = generate_premium_codes(user_id, count)
        codes_text = "\n".join(codes)
        await safe_edit_message(
            query,
            f"✅ Сгенерировано {count} кодов:\n{codes_text}",
            get_admin_panel_keyboard()
        )
        return

async def try_match(context: ContextTypes.DEFAULT_TYPE, topic_id: int):
    queue = waiting_queue.get(topic_id, [])
    if len(queue) >= 2:
        user1 = queue.pop(0)
        user2 = queue.pop(0)
        u1 = get_user(user1)
        u2 = get_user(user2)
        if (u1 and u1[5] == 1) or (u2 and u2[5] == 1):
            if u1 and u1[5] != 1:
                queue.insert(0, user1)
            if u2 and u2[5] != 1:
                queue.insert(0, user2)
            return
        create_pair(user1, user2, topic_id)

        rating1, count1 = get_user_rating(user1)
        rating2, count2 = get_user_rating(user2)
        char1 = f"⭐ {rating1} ({count1})" if count1 else "⭐ нет оценок"
        char2 = f"⭐ {rating2} ({count2})" if count2 else "⭐ нет оценок"

        topic_display = get_topic_name_with_emoji(topic_id)
        await context.bot.send_message(
            user1,
            f"✅ Собеседник найден!\n📌 Тема: {topic_display}\n👤 Рейтинг: {char2}\n\n"
            "Отправляйте сообщения. Для завершения диалога нажмите кнопку.",
            reply_markup=get_dialog_keyboard()
        )
        await context.bot.send_message(
            user2,
            f"✅ Собеседник найден!\n📌 Тема: {topic_display}\n👤 Рейтинг: {char1}\n\n"
            "Отправляйте сообщения. Для завершения диалога нажмите кнопку.",
            reply_markup=get_dialog_keyboard()
        )

# ======================== ОБРАБОТКА СООБЩЕНИЙ ========================
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user = get_user(user_id)
    if user and user[5] == 1:
        await update.message.reply_text("⛔ Вы забанены.")
        return

    partner = get_partner(user_id)
    if not partner:
        await update.message.reply_text("🌀 Вы не в диалоге. /start")
        return

    if not check_message_limit(user_id):
        await update.message.reply_text(f"❌ Лимит {DAILY_FREE_LIMIT} сообщений в день. /premium_info")
        return

    msg_type = None
    file_path = None
    caption = None

    if update.message.text:
        msg_type = "text"
        caption = update.message.text
    elif update.message.photo:
        msg_type = "photo"
        file_id = update.message.photo[-1].file_id
        file_path = await save_media_file(context, file_id, "jpg")
        caption = update.message.caption
    elif update.message.video:
        msg_type = "video"
        file_id = update.message.video.file_id
        file_path = await save_media_file(context, file_id, "mp4")
        caption = update.message.caption
    elif update.message.voice:
        msg_type = "voice"
        file_id = update.message.voice.file_id
        file_path = await save_media_file(context, file_id, "ogg")
    elif update.message.video_note:
        msg_type = "video_note"
        file_id = update.message.video_note.file_id
        file_path = await save_media_file(context, file_id, "mp4")
    else:
        await update.message.reply_text("❓ Неподдерживаемый тип.")
        return

    add_message(user_id, partner, msg_type, file_path, caption)
    increment_daily_messages(user_id)

    try:
        if msg_type == "text":
            await context.bot.send_message(chat_id=partner, text=caption)
        elif msg_type == "photo":
            if file_path:
                with open(file_path, 'rb') as f:
                    await context.bot.send_photo(
                        chat_id=partner,
                        photo=f,
                        caption=caption,
                        reply_markup=get_dialog_keyboard()
                    )
            else:
                logger.error("file_path is None")
        elif msg_type == "video":
            if file_path:
                with open(file_path, 'rb') as f:
                    await context.bot.send_video(
                        chat_id=partner,
                        video=f,
                        caption=caption,
                        reply_markup=get_dialog_keyboard()
                    )
        elif msg_type == "voice":
            if file_path:
                with open(file_path, 'rb') as f:
                    await context.bot.send_voice(
                        chat_id=partner,
                        voice=f,
                        reply_markup=get_dialog_keyboard()
                    )
        elif msg_type == "video_note":
            if file_path:
                with open(file_path, 'rb') as f:
                    await context.bot.send_video_note(
                        chat_id=partner,
                        video_note=f,
                        reply_markup=get_dialog_keyboard()
                    )
    except Exception as e:
        logger.error(f"Ошибка пересылки: {e}")

async def save_media_file(context, file_id, ext):
    try:
        file = await context.bot.get_file(file_id)
        DOWNLOAD_PATH.mkdir(exist_ok=True)
        path = DOWNLOAD_PATH / f"{file_id}.{ext}"
        await file.download_to_drive(path)
        logger.info(f"Файл сохранён: {path}")
        return str(path)
    except Exception as e:
        logger.error(f"Ошибка сохранения файла {file_id}: {e}")
        return None

# ======================== ВЕБХУКИ ========================
async def yookassa_webhook(request):
    try:
        data = await request.json()
        logger.info(f"ЮKassa webhook: {data}")
        if data.get('event') == 'payment.succeeded':
            payment_id = data['object']['id']
            asyncio.create_task(activate_premium_by_payment(payment_id))
        return web.Response(text='OK', status=200)
    except Exception as e:
        logger.error(f"ЮKassa webhook error: {e}")
        return web.Response(text='Error', status=500)

async def run_webhooks():
    app = web.Application()
    app.router.add_post('/webhook', yookassa_webhook)
    app.router.add_post('/cryptobot_webhook', cryptobot_webhook)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '0.0.0.0', 8080)
    await site.start()
    logger.info("🌐 Вебхуки слушают порт 8080")

# ======================== ЗАПУСК ========================
async def main():
    init_db()
    DOWNLOAD_PATH.mkdir(exist_ok=True)

    global bot_app
    bot_app = Application.builder().token(BOT_TOKEN).build()

    bot_app.add_handler(CommandHandler("start", start))
    bot_app.add_handler(CommandHandler("stop", stop))
    bot_app.add_handler(CommandHandler("stats", stats))
    bot_app.add_handler(CommandHandler("rating", my_rating_command))
    bot_app.add_handler(CommandHandler("activate_premium", activate_premium))
    bot_app.add_handler(CommandHandler("admin", admin_panel))
    bot_app.add_handler(CommandHandler("buy_stars", buy_premium_stars))
    bot_app.add_handler(PreCheckoutQueryHandler(precheckout_callback))
    bot_app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment_callback))
    bot_app.add_handler(CallbackQueryHandler(button_handler))
    bot_app.add_handler(MessageHandler(
        filters.TEXT | filters.PHOTO | filters.VIDEO | filters.VOICE | filters.VIDEO_NOTE,
        handle_message
    ))

    await run_webhooks()
    await bot_app.initialize()
    await bot_app.start()
    await bot_app.updater.start_polling()

    try:
        await asyncio.Event().wait()
    finally:
        await bot_app.updater.stop()
        await bot_app.stop()
        await bot_app.shutdown()

if __name__ == "__main__":
    asyncio.run(main())