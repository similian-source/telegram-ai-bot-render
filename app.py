import asyncio
import hashlib
import hmac
import logging
import os
from collections import defaultdict, deque
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("telegram_ai_bot")

TELEGRAM_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
OPENROUTER_API_KEY = os.environ["OPENROUTER_API_KEY"]
RENDER_URL = os.environ["RENDER_EXTERNAL_URL"].rstrip("/")
WEBHOOK_SECRET = hashlib.sha256(("render-telegram-webhook:" + TELEGRAM_TOKEN).encode()).hexdigest()[:48]
WEBHOOK_PATH = hashlib.sha256(("render-telegram-path:" + TELEGRAM_TOKEN).encode()).hexdigest()[:32]
WEBHOOK_URL = f"{RENDER_URL}/telegram/{WEBHOOK_PATH}"
MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free")
SYSTEM_PROMPT = os.getenv(
    "BOT_INSTRUCTIONS",
    "Ты дружелюбный помощник. Отвечай кратко и ясно на языке собеседника. "
    "Если не знаешь ответа, так и скажи. Не проси личные данные и не обещай действий, "
    "которые не можешь выполнить.",
)
api_client = httpx.AsyncClient(
    base_url="https://openrouter.ai/api/v1",
    headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json"},
    timeout=90.0,
)
history = defaultdict(lambda: deque(maxlen=12))
last_request = {}
MIN_INTERVAL_SECONDS = 2
telegram_app = Application.builder().token(TELEGRAM_TOKEN).updater(None).build()


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    await message.reply_text(
        "Привет! Напиши сообщение — я отвечу. Команда /reset очищает контекст беседы.",
        business_connection_id=message.business_connection_id,
    )


async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    history.pop((message.business_connection_id or "", update.effective_chat.id), None)
    await message.reply_text(
        "Контекст очищен.", business_connection_id=message.business_connection_id
    )


async def reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat_id = update.effective_chat.id
    business_connection_id = message.business_connection_id
    history_key = (business_connection_id or "", chat_id)
    text = (message.text or "").strip()
    if not text:
        return
    now = asyncio.get_running_loop().time()
    if now - last_request.get(history_key, 0) < MIN_INTERVAL_SECONDS:
        await message.reply_text(
            "Подожди пару секунд и отправь сообщение ещё раз.",
            business_connection_id=business_connection_id,
        )
        return
    last_request[history_key] = now
    turns = history[history_key]
    turns.append({"role": "user", "content": text[:4000]})
    try:
        if not business_connection_id:
            await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        response = await api_client.post(
            "/chat/completions",
            json={
                "model": MODEL,
                "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *list(turns)],
                "max_tokens": 400,
            },
        )
        response.raise_for_status()
        body = response.json()
        answer = body["choices"][0]["message"]["content"].strip()
        if not answer:
            answer = "Не получилось подготовить ответ. Попробуй ещё раз."
        if len(answer) > 4000:
            answer = answer[:3990] + "…"
        turns.append({"role": "assistant", "content": answer})
        await message.reply_text(answer, business_connection_id=business_connection_id)
    except Exception:
        log.exception("Reply failed for chat %s", chat_id)
        if turns and turns[-1].get("role") == "user":
            turns.pop()
        await message.reply_text(
            "Сейчас не получилось ответить. Возможно, исчерпан лимит бесплатной модели.",
            business_connection_id=business_connection_id,
        )


telegram_app.add_handler(CommandHandler("start", start))
telegram_app.add_handler(CommandHandler("reset", reset))
telegram_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, reply))


@asynccontextmanager
async def lifespan(_: FastAPI):
    await telegram_app.initialize()
    await telegram_app.start()
    await telegram_app.bot.set_webhook(
        url=WEBHOOK_URL,
        secret_token=WEBHOOK_SECRET,
        allowed_updates=Update.ALL_TYPES,
    )
    log.info("Telegram webhook ready; model is %s", MODEL)
    try:
        yield
    finally:
        await telegram_app.stop()
        await telegram_app.shutdown()
        await api_client.aclose()


api = FastAPI(lifespan=lifespan)


@api.get("/")
async def health():
    return {"status": "ok"}


@api.post(f"/telegram/{WEBHOOK_PATH}")
async def telegram_webhook(request: Request):
    provided = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(provided, WEBHOOK_SECRET):
        raise HTTPException(status_code=403, detail="Forbidden")
    payload = await request.json()
    update = Update.de_json(payload, telegram_app.bot)
    await telegram_app.process_update(update)
    return {"ok": True}
