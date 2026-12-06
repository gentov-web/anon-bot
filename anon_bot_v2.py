import asyncio
import html
import logging
import os
import random
import secrets
import sqlite3
import time
from datetime import datetime
from typing import Any, Dict, Optional
from urllib.parse import quote

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.deep_linking import create_start_link

TOKEN = os.getenv("BOT_TOKEN")

COOLDOWN_SECONDS = 10

logging.basicConfig(level=logging.INFO)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

ANON_MASKS = [
    "🐺 Ночной Волк",
    "🦊 Тень Лиса",
    "🦉 Полуночный Филин",
    "🐈‍⬛ Чёрный Кот",
    "🐆 Призрачная Пантера",
    "🦅 Сокол в тумане",
    "🐉 Дымчатый Дракон",
    "🦈 Глубоководный Гость",
    "🦌 Лесной Дух",
    "🦋 Неоновый Мотылёк",
    "🦂 Скорпион",
    "🦢 Белый Лебедь",
    "🦝 Тайный Енот",
    "🐍 Зелёная Мамба",
    "🦩 Розовый Фламинго",
    "🐻‍❄️ Полярный Медведь",
]

PROMO_PROMPTS = [
    "Задай мне любой вопрос анонимно — я никогда не узнаю, кто написал 👀",
    "Напиши всё, что давно хотел(а) сказать в лицо, но стеснялся(ась) 🤫",
    "Оцени меня от 1 до 10 или расскажи секрет, который знаешь только ты 🔥",
    "Три слова, с которыми я у тебя ассоциируюсь? Пиши анонимно 👇",
    "Спроси что угодно — отвечу честно в канале/сторис ⚡️",
]


class BotStates(StatesGroup):
    waiting_anon_message = State()
    waiting_reply_message = State()


class Database:
    def __init__(self, db_path: str = "anon_bot.db") -> None:
        self.db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    full_name TEXT,
                    ref_code TEXT UNIQUE NOT NULL,
                    is_paused INTEGER NOT NULL DEFAULT 0,
                    sent_count INTEGER NOT NULL DEFAULT 0,
                    received_count INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sender_id INTEGER NOT NULL,
                    recipient_id INTEGER NOT NULL,
                    content_type TEXT NOT NULL,
                    text_content TEXT,
                    file_id TEXT,
                    mask_name TEXT,
                    created_at INTEGER NOT NULL
                )
                """
            )
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()]
            if "mask_name" not in cols:
                conn.execute("ALTER TABLE messages ADD COLUMN mask_name TEXT")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS blocks (
                    blocker_id INTEGER NOT NULL,
                    blocked_id INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    PRIMARY KEY (blocker_id, blocked_id)
                )
                """
            )
            conn.commit()

    def ensure_user(self, user_id: int, username: Optional[str], full_name: str) -> sqlite3.Row:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if row:
                conn.execute(
                    "UPDATE users SET username = ?, full_name = ? WHERE user_id = ?",
                    (username, full_name, user_id),
                )
                conn.commit()
                return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()

            while True:
                ref_code = secrets.token_urlsafe(5).replace("-", "").replace("_", "")[:8]
                exists = conn.execute("SELECT 1 FROM users WHERE ref_code = ?", (ref_code,)).fetchone()
                if not exists:
                    break

            conn.execute(
                """
                INSERT INTO users (user_id, username, full_name, ref_code, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, username, full_name, ref_code, int(time.time())),
            )
            conn.commit()
            return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()

    def get_user_by_ref(self, ref_code: str) -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute("SELECT * FROM users WHERE ref_code = ?", (ref_code,)).fetchone()

    def get_user_by_id(self, user_id: int) -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()

    def rotate_ref_code(self, user_id: int) -> str:
        while True:
            new_code = secrets.token_urlsafe(5).replace("-", "").replace("_", "")[:8]
            with self._connect() as conn:
                exists = conn.execute("SELECT 1 FROM users WHERE ref_code = ?", (new_code,)).fetchone()
                if not exists:
                    conn.execute("UPDATE users SET ref_code = ? WHERE user_id = ?", (new_code, user_id))
                    conn.commit()
                    return new_code

    def toggle_pause(self, user_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT is_paused FROM users WHERE user_id = ?", (user_id,)).fetchone()
            new_val = 0 if (row and row["is_paused"]) else 1
            conn.execute("UPDATE users SET is_paused = ? WHERE user_id = ?", (new_val, user_id))
            conn.commit()
            return bool(new_val)

    def is_blocked(self, blocker_id: int, blocked_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM blocks WHERE blocker_id = ? AND blocked_id = ?",
                (blocker_id, blocked_id),
            ).fetchone()
            return row is not None

    def block_user(self, blocker_id: int, blocked_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO blocks (blocker_id, blocked_id, created_at) VALUES (?, ?, ?)",
                (blocker_id, blocked_id, int(time.time())),
            )
            conn.commit()

    def save_message(
        self,
        sender_id: int,
        recipient_id: int,
        content_type: str,
        text_content: Optional[str],
        file_id: Optional[str],
        mask_name: str,
    ) -> int:
        now = int(time.time())
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO messages (sender_id, recipient_id, content_type, text_content, file_id, mask_name, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (sender_id, recipient_id, content_type, text_content, file_id, mask_name, now),
            )
            conn.execute("UPDATE users SET sent_count = sent_count + 1 WHERE user_id = ?", (sender_id,))
            conn.execute("UPDATE users SET received_count = received_count + 1 WHERE user_id = ?", (recipient_id,))
            conn.commit()
            return int(cur.lastrowid)

    def get_message(self, msg_id: int) -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()


db = Database()
last_send_time: Dict[int, float] = {}


def esc(text: Optional[str]) -> str:
    return html.escape(text or "")


def pick_anon_mask(sender_id: int, recipient_id: int) -> str:
    idx = (sender_id * 31 + recipient_id * 17) % len(ANON_MASKS)
    return ANON_MASKS[idx]


def get_rank_badge(received: int, sent: int) -> str:
    total = received + sent
    if total >= 50:
        return "👑 Легенда Теней"
    if total >= 20:
        return "🔥 Магнит Секретов"
    if total >= 5:
        return "⚡️ Свой в клубе"
    return "🌑 Новичок Тени"


def format_target_label(user_row: sqlite3.Row) -> str:
    if user_row["username"]:
        return f"@{esc(user_row['username'])}"
    return f"<b>{esc(user_row['full_name'])}</b>" if user_row["full_name"] else f"ID {user_row['user_id']}"


def main_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔮 Моя секретная ссылка"), KeyboardButton(text="🪪 Карточка профиля")],
            [KeyboardButton(text="🎛 Управление"), KeyboardButton(text="✨ Идеи для сторис")],
        ],
        resize_keyboard=True,
    )


def link_actions_kb(share_url: str, prompt_idx: int = 0) -> InlineKeyboardMarkup:
    promo = quote(PROMO_PROMPTS[prompt_idx % len(PROMO_PROMPTS)])
    tg_share = f"https://t.me/share/url?url={quote(share_url, safe='')}&text={promo}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚀 Закинуть в сторис / чат", url=tg_share)],
            [
                InlineKeyboardButton(text="🎲 Сменить призыв", callback_data=f"next_prompt:{prompt_idx + 1}"),
                InlineKeyboardButton(text="🔄 Новая ссылка", callback_data="rotate_link"),
            ],
        ]
    )


def cancel_kb(callback_data: str = "cancel_action") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="✖️ Передумал(а)", callback_data=callback_data)]]
    )


def incoming_msg_kb(msg_id: int, sender_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💬 Ответить анонимно", callback_data=f"reply:{msg_id}"),
                InlineKeyboardButton(text="🛡 В бан", callback_data=f"block:{sender_id}"),
            ]
        ]
    )


def build_link_card_text(link: str, user_row: sqlite3.Row, prompt_idx: int = 0, banner: str = "") -> str:
    status_badge = "⏸ <i>на паузе</i>" if user_row["is_paused"] else "🟢 <i>в эфире</i>"
    promo = esc(PROMO_PROMPTS[prompt_idx % len(PROMO_PROMPTS)])
    header = (banner + "\n") if banner else ""
    return (
        f"{header}"
        f"🔮 <b>ТВОЙ ПОРТАЛ АНОНИМНЫХ СООБЩЕНИЙ</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📎 <b>Личная ссылка</b> <i>(нажми, чтобы скопировать)</i>:\n"
        f"<code>{link}</code>\n\n"
        f"💬 <b>Готовый текст для поста или био:</b>\n"
        f"<blockquote>{promo}</blockquote>\n"
        f"📡 Статус приёма: {status_badge}  •  📥 Входящих: <b>{user_row['received_count']}</b>"
    )


async def send_personal_link_card(
    bot: Bot,
    message: Message,
    user_row: sqlite3.Row,
    banner: str = "",
    prompt_idx: int = 0,
) -> None:
    link = await create_start_link(bot, payload=user_row["ref_code"], encode=False)
    body = build_link_card_text(link, user_row, prompt_idx=prompt_idx, banner=banner)
    await message.answer(
        body,
        parse_mode="HTML",
        reply_markup=link_actions_kb(link, prompt_idx=prompt_idx),
        disable_web_page_preview=True,
    )


async def start_writing_to_target(
    bot: Bot,
    message: Message,
    state: FSMContext,
    sender_id: int,
    target_row: sqlite3.Row,
    is_reply_to_msg_id: Optional[int] = None,
) -> None:
    if target_row["user_id"] == sender_id and not is_reply_to_msg_id:
        await message.answer(
            "🪞 <b>Это твой собственный портал!</b>\n\n"
            "Перешли свою ссылку друзьям, в канал или поставь в описание профиля — тогда тебе начнут приходить тайные послания.",
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
        return

    if db.is_blocked(target_row["user_id"], sender_id):
        await message.answer(
            "🛡 <b>Доступ закрыт</b>\n\nЭтот пользователь ограничил приём сообщений от тебя.",
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
        return

    if target_row["is_paused"] and not is_reply_to_msg_id:
        await message.answer(
            f"⏸ <b>Приём на паузе</b>\n\n{format_target_label(target_row)} временно закрыл(а) личку для анонимок. Попробуй заглянуть позже!",
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
        return

    mask = pick_anon_mask(sender_id, target_row["user_id"])

    if is_reply_to_msg_id:
        await state.set_state(BotStates.waiting_reply_message)
        await state.update_data(target_id=target_row["user_id"], reply_to_msg_id=is_reply_to_msg_id)
        await message.answer(
            "🕵️‍♂️ <b>РЕЖИМ АНОНИМНОГО ОТВЕТА</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🎭 Твоя маска в этом диалоге: <b>{mask}</b>\n\n"
            "Напиши ответ или отправь <i>фото, видео, голосовое, кружок, гифку или стикер</i> — "
            "собеседник увидит только твою маску.",
            parse_mode="HTML",
            reply_markup=cancel_kb(),
        )
    else:
        await state.set_state(BotStates.waiting_anon_message)
        await state.update_data(target_id=target_row["user_id"])
        target_label = format_target_label(target_row)
        await message.answer(
            "✉️ <b>НОВОЕ ТАЙНОЕ ПОСЛАНИЕ</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🎯 Получатель: <b>{target_label}</b>\n"
            f"🎭 Твоя маска: <b>{mask}</b>\n\n"
            "Отправь сюда <i>текст, фото, голосовое, кружок, видео или стикер</i>.\n"
            "<blockquote>🔒 Ник, имя и ID полностью скрыты — получатель увидит только сообщение и твою маску.</blockquote>",
            parse_mode="HTML",
            reply_markup=cancel_kb(),
        )


def extract_payload(message: Message) -> Optional[Dict[str, Any]]:
    if message.text:
        return {"content_type": "text", "text_content": message.text, "file_id": None}
    if message.photo:
        return {
            "content_type": "photo",
            "text_content": message.caption,
            "file_id": message.photo[-1].file_id,
        }
    if message.voice:
        return {"content_type": "voice", "text_content": message.caption, "file_id": message.voice.file_id}
    if message.video_note:
        return {"content_type": "video_note", "text_content": None, "file_id": message.video_note.file_id}
    if message.video:
        return {"content_type": "video", "text_content": message.caption, "file_id": message.video.file_id}
    if message.sticker:
        return {"content_type": "sticker", "text_content": None, "file_id": message.sticker.file_id}
    if message.animation:
        return {"content_type": "animation", "text_content": message.caption, "file_id": message.animation.file_id}
    return None


async def deliver_anon_content(
    bot: Bot,
    recipient_id: int,
    header_html: str,
    payload: Dict[str, Any],
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> None:
    ctype = payload["content_type"]
    text = esc(payload["text_content"]) if payload["text_content"] else ""
    fid = payload["file_id"]

    if ctype == "text":
        body = f"{header_html}\n<blockquote>{text}</blockquote>"
        await bot.send_message(recipient_id, body, parse_mode="HTML", reply_markup=reply_markup)
    elif ctype == "photo":
        cap = f"{header_html}\n<blockquote>{text}</blockquote>" if text else header_html
        await bot.send_photo(recipient_id, photo=fid, caption=cap, parse_mode="HTML", reply_markup=reply_markup)
    elif ctype == "voice":
        cap = f"{header_html}\n<blockquote>{text}</blockquote>" if text else header_html
        await bot.send_voice(recipient_id, voice=fid, caption=cap, parse_mode="HTML", reply_markup=reply_markup)
    elif ctype == "video_note":
        await bot.send_message(recipient_id, header_html, parse_mode="HTML")
        await bot.send_video_note(recipient_id, video_note=fid, reply_markup=reply_markup)
    elif ctype == "video":
        cap = f"{header_html}\n<blockquote>{text}</blockquote>" if text else header_html
        await bot.send_video(recipient_id, video=fid, caption=cap, parse_mode="HTML", reply_markup=reply_markup)
    elif ctype == "sticker":
        await bot.send_message(recipient_id, header_html, parse_mode="HTML")
        await bot.send_sticker(recipient_id, sticker=fid, reply_markup=reply_markup)
    elif ctype == "animation":
        cap = f"{header_html}\n<blockquote>{text}</blockquote>" if text else header_html
        await bot.send_animation(recipient_id, animation=fid, caption=cap, parse_mode="HTML", reply_markup=reply_markup)


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    user = message.from_user
    if not user:
        return

    user_row = db.ensure_user(user.id, user.username, user.full_name)
    parts = (message.text or "").split(maxsplit=1)
    ref_code = parts[1].strip() if len(parts) > 1 else ""

    if ref_code:
        target_row = db.get_user_by_ref(ref_code)
        if not target_row:
            await message.answer(
                "⚠️ <b>Эта ссылка уже не работает</b> (владелец обновил её).\n"
                "Но ты можешь запустить свой собственный анонимный ящик прямо сейчас:",
                parse_mode="HTML",
                reply_markup=main_menu_kb(),
            )
            await send_personal_link_card(bot, message, user_row)
            return
        await start_writing_to_target(bot, message, state, user.id, target_row)
        return

    welcome_banner = (
        f"🕶 <b>Добро пожаловать в клуб теней, {esc(user.first_name)}!</b>\n"
        "Получай честные признания, вопросы и мемы без имён.\n"
    )
    await message.answer("⚡️ Панель управления готова.", reply_markup=main_menu_kb())
    await send_personal_link_card(bot, message, user_row, banner=welcome_banner, prompt_idx=0)


@dp.message(Command("link"))
@dp.message(F.text == "🔮 Моя секретная ссылка")
async def btn_my_link(message: Message, bot: Bot) -> None:
    user = message.from_user
    if not user:
        return
    user_row = db.ensure_user(user.id, user.username, user.full_name)
    await send_personal_link_card(bot, message, user_row, prompt_idx=random.randint(0, len(PROMO_PROMPTS) - 1))


@dp.message(Command("profile"))
@dp.message(F.text == "🪪 Карточка профиля")
async def btn_profile(message: Message, bot: Bot) -> None:
    user = message.from_user
    if not user:
        return
    row = db.ensure_user(user.id, user.username, user.full_name)
    link = await create_start_link(bot, payload=row["ref_code"], encode=False)
    rank = get_rank_badge(row["received_count"], row["sent_count"])
    reg_date = datetime.fromtimestamp(row["created_at"]).strftime("%d.%m.%Y")
    status = "⏸ На паузе" if row["is_paused"] else "🟢 Принимает сообщения"

    text = (
        f"🪪 <b>ДОСЬЕ УЧАСТНИКА</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Имя: <b>{esc(row['full_name'])}</b>\n"
        f"🏅 Статус: <b>{rank}</b>\n"
        f"📡 Эфир: {status}\n"
        f"📅 В клубе с: <code>{reg_date}</code>\n\n"
        f"📥 Получено посланий: <b>{row['received_count']}</b>\n"
        f"📤 Отправлено посланий: <b>{row['sent_count']}</b>\n\n"
        f"🔗 Твой портал:\n<code>{link}</code>"
    )
    await message.answer(text, parse_mode="HTML", reply_markup=main_menu_kb(), disable_web_page_preview=True)


@dp.message(F.text == "🎛 Управление")
async def btn_settings(message: Message) -> None:
    user = message.from_user
    if not user:
        return
    row = db.ensure_user(user.id, user.username, user.full_name)
    status = "⏸ <b>На паузе</b> (новые сообщения временно закрыты)" if row["is_paused"] else "🟢 <b>Активен</b> (портал открыт для всех)"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="▶️ Открыть приём сообщений" if row["is_paused"] else "⏸ Поставить приём на паузу",
                    callback_data="toggle_pause",
                )
            ],
            [InlineKeyboardButton(text="🔄 Сбросить и выпустить новую ссылку", callback_data="rotate_link")],
        ]
    )
    await message.answer(
        f"🎛 <b>УПРАВЛЕНИЕ ПОРТАЛОМ</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Состояние: {status}\n\n"
        f"<i>Если старую ссылку заспамили — выпусти новую в один клик, старая мгновенно перестанет работать.</i>",
        parse_mode="HTML",
        reply_markup=kb,
    )


@dp.message(F.text == "✨ Идеи для сторис")
async def btn_help(message: Message, bot: Bot) -> None:
    user = message.from_user
    if not user:
        return
    row = db.ensure_user(user.id, user.username, user.full_name)
    link = await create_start_link(bot, payload=row["ref_code"], encode=False)
    text = (
        "✨ <b>КАК СОБРАТЬ МАКСИМУМ ВОПРОСОВ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "1️⃣ <b>В описание профиля (Био):</b>\n"
        f"<code>Тайные послания 👉 {link}</code>\n\n"
        "2️⃣ <b>В Telegram-канал или сторис:</b>\n"
        "Выложи кружок или фото с подписью: <i>«Напиши мне всё, что думаешь — бот скроет твоё имя»</i> и прикрепи ссылку.\n\n"
        "3️⃣ <b>Живой диалог:</b>\n"
        "На каждое входящее можно нажать <b>«💬 Ответить анонимно»</b> — бот присвоит собеседнику случайную маску (например, <i>🐺 Ночной Волк</i>), чтобы ты не путал разных людей!"
    )
    await message.answer(text, parse_mode="HTML", reply_markup=main_menu_kb(), disable_web_page_preview=True)


@dp.callback_query(F.data == "cancel_action")
async def cb_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if callback.message:
        await callback.message.edit_text("✖️ Отправка отменена.")
    await callback.answer()


@dp.callback_query(F.data.startswith("next_prompt:"))
async def cb_next_prompt(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or not callback.message or not callback.data:
        return
    try:
        idx = int(callback.data.split(":", 1)[1])
    except ValueError:
        idx = 0

    user = callback.from_user
    row = db.ensure_user(user.id, user.username, user.full_name)
    link = await create_start_link(bot, payload=row["ref_code"], encode=False)
    new_text = build_link_card_text(link, row, prompt_idx=idx)
    await callback.message.edit_text(
        new_text,
        parse_mode="HTML",
        reply_markup=link_actions_kb(link, prompt_idx=idx),
        disable_web_page_preview=True,
    )
    await callback.answer("Подобрали другой призыв 🎲")


@dp.callback_query(F.data == "toggle_pause")
async def cb_toggle_pause(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.message:
        return
    paused = db.toggle_pause(callback.from_user.id)
    status = "⏸ <b>На паузе</b> (новые сообщения временно закрыты)" if paused else "🟢 <b>Активен</b> (портал открыт для всех)"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="▶️ Открыть приём сообщений" if paused else "⏸ Поставить приём на паузу",
                    callback_data="toggle_pause",
                )
            ],
            [InlineKeyboardButton(text="🔄 Сбросить и выпустить новую ссылку", callback_data="rotate_link")],
        ]
    )
    await callback.message.edit_text(
        f"🎛 <b>УПРАВЛЕНИЕ ПОРТАЛОМ</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Состояние: {status}\n\n"
        f"<i>Если старую ссылку заспамили — выпусти новую в один клик, старая мгновенно перестанет работать.</i>",
        parse_mode="HTML",
        reply_markup=kb,
    )
    await callback.answer("Режим обновлён")


@dp.callback_query(F.data == "rotate_link")
async def cb_rotate_link(callback: CallbackQuery, bot: Bot) -> None:
    if not callback.from_user or not callback.message:
        return
    user = callback.from_user
    db.ensure_user(user.id, user.username, user.full_name)
    db.rotate_ref_code(user.id)
    updated_row = db.get_user_by_id(user.id)
    if updated_row:
        await send_personal_link_card(
            bot,
            callback.message,
            updated_row,
            banner="🔄 <b>Старая ссылка аннулирована! Вот новый адрес:</b>",
        )
    await callback.answer("Новая ссылка готова")


@dp.callback_query(F.data.startswith("block:"))
async def cb_block_sender(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.data:
        return
    try:
        blocked_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Ошибка", show_alert=True)
        return

    db.block_user(callback.from_user.id, blocked_id)
    await callback.answer("🛡 Отправитель заблокирован — он больше не сможет вам писать.", show_alert=True)


@dp.callback_query(F.data.startswith("reply:"))
async def cb_reply_prompt(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not callback.from_user or not callback.message or not callback.data:
        return
    try:
        msg_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Ошибка", show_alert=True)
        return

    orig = db.get_message(msg_id)
    if not orig:
        await callback.answer("Сообщение не найдено в архиве.", show_alert=True)
        return

    sender_row = db.get_user_by_id(orig["sender_id"])
    if not sender_row:
        await callback.answer("Собеседник недоступен.", show_alert=True)
        return

    await callback.answer()
    await start_writing_to_target(
        bot,
        callback.message,
        state,
        sender_id=callback.from_user.id,
        target_row=sender_row,
        is_reply_to_msg_id=msg_id,
    )


@dp.message(BotStates.waiting_anon_message)
@dp.message(BotStates.waiting_reply_message)
async def handle_anon_payload(message: Message, state: FSMContext, bot: Bot) -> None:
    user = message.from_user
    if not user:
        return

    now = time.time()
    prev = last_send_time.get(user.id, 0.0)
    if now - prev < COOLDOWN_SECONDS:
        wait_left = int(COOLDOWN_SECONDS - (now - prev)) + 1
        await message.answer(f"⏳ Подожди <b>{wait_left} сек.</b> перед следующей отправкой.", parse_mode="HTML")
        return

    payload = extract_payload(message)
    if not payload:
        await message.answer(
            "Поддерживаются <b>текст, фото, видео, голосовые, кружки, гифки и стикеры</b>. Отправь что-нибудь из этого:",
            parse_mode="HTML",
        )
        return

    data = await state.get_data()
    target_id = data.get("target_id")
    current_state = await state.get_state()
    is_reply = current_state == BotStates.waiting_reply_message.state

    if not target_id:
        await state.clear()
        await message.answer("Сессия истекла. Перейди по ссылке ещё раз.", reply_markup=main_menu_kb())
        return

    target_row = db.get_user_by_id(int(target_id))
    if not target_row:
        await state.clear()
        await message.answer("Получатель не найден.", reply_markup=main_menu_kb())
        return

    if db.is_blocked(int(target_id), user.id):
        await state.clear()
        await message.answer("🛡 Этот пользователь ограничил приём сообщений от тебя.", reply_markup=main_menu_kb())
        return

    if target_row["is_paused"] and not is_reply:
        await state.clear()
        await message.answer("⏸ Пользователь поставил приём сообщений на паузу.", reply_markup=main_menu_kb())
        return

    db.ensure_user(user.id, user.username, user.full_name)
    mask = pick_anon_mask(user.id, int(target_id))
    msg_id = db.save_message(
        sender_id=user.id,
        recipient_id=int(target_id),
        content_type=payload["content_type"],
        text_content=payload["text_content"],
        file_id=payload["file_id"],
        mask_name=mask,
    )
    last_send_time[user.id] = now

    now_str = datetime.now().strftime("%H:%M")
    if is_reply:
        header = (
            f"💬 <b>АНОНИМНЫЙ ОТВЕТ</b>  •  <code>{now_str}</code>\n"
            f"🎭 От кого: <b>{mask}</b>"
        )
    else:
        header = (
            f"🔮 <b>НОВОЕ ТАЙНОЕ ПОСЛАНИЕ</b>  •  <code>{now_str}</code>\n"
            f"🎭 Маска отправителя: <b>{mask}</b>"
        )
    kb = incoming_msg_kb(msg_id=msg_id, sender_id=user.id)

    try:
        await deliver_anon_content(bot, int(target_id), header, payload, reply_markup=kb)
    except Exception:
        logging.exception("Failed to deliver anon message")
        await message.answer(
            "Не удалось доставить сообщение (возможно, пользователь остановил бота).",
            reply_markup=main_menu_kb(),
        )
        await state.clear()
        return

    await state.clear()
    again_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✍️ Отправить ещё одно послание", callback_data=f"write_again:{target_id}")]
        ]
    )
    await message.answer(
        f"✨ <b>Послание доставлено!</b>\n"
        f"Получатель увидел его под твоей маской <b>{mask}</b>.",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )
    await message.answer("Хочешь дописать что-то ещё?", reply_markup=again_kb)


@dp.callback_query(F.data.startswith("write_again:"))
async def cb_write_again(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not callback.from_user or not callback.message or not callback.data:
        return
    try:
        target_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Ошибка", show_alert=True)
        return

    target_row = db.get_user_by_id(target_id)
    if not target_row:
        await callback.answer("Пользователь не найден", show_alert=True)
        return

    await callback.answer()
    await start_writing_to_target(bot, callback.message, state, sender_id=callback.from_user.id, target_row=target_row)


@dp.message()
async def fallback_message(message: Message, bot: Bot) -> None:
    user = message.from_user
    if not user:
        return
    user_row = db.ensure_user(user.id, user.username, user.full_name)
    await send_personal_link_card(
        bot,
        message,
        user_row,
        banner="💡 <i>Чтобы написать кому-то, открой его личную ссылку. А вот твой портал:</i>",
    )


async def main() -> None:
    if not TOKEN:
        raise RuntimeError("Не задана переменная окружения BOT_TOKEN")
    bot = Bot(token=TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
