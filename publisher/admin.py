# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: publisher/admin.py
import re

from telegram import (InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup,
                      ReplyKeyboardRemove, Update)
from telegram.ext import (Application, CallbackQueryHandler, ContextTypes, ConversationHandler, MessageHandler,
                          filters)

from session import manager as sessions

API_ID, API_HASH, PHONE, CODE, PASSWORD = range(5)
CANCEL_LABEL = "✕ Cancel"
CANCEL_CB = "PUB_LOGIN_CANCEL"


def _ok(update: Update) -> bool:
    from heysolo_settings import is_admin
    return bool(update.effective_user and update.effective_user.id and is_admin(update.effective_user.id))


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(CANCEL_LABEL, callback_data=CANCEL_CB)]])


def _sessions_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("◈ Sessions", callback_data="ADM_PB_SS")]])


def guard(fn):
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not _ok(update):
            return ConversationHandler.END
        return await fn(update, ctx)
    return wrapper


async def _wipe(update: Update):
    try:
        await update.message.delete()
    except Exception:
        pass


@guard
async def login_start(update, ctx):
    ctx.user_data.pop("pub_login", None)
    try:
        await update.callback_query.answer()
    except Exception:
        pass
    known = sessions.last_api()
    if known:
        ctx.user_data["pub_login"] = {"api_id": known[0], "api_hash": known[1]}
        await _ask_phone(update)
        return PHONE
    await update.effective_chat.send_message("Send your api_id (digits only, from my.telegram.org).",
                                             reply_markup=_cancel_kb())
    return API_ID


@guard
async def login_api_id(update, ctx):
    text = (update.message.text or "").strip()
    await _wipe(update)
    if not text.isdigit():
        await update.effective_chat.send_message("api_id must be digits only. Send it again.",
                                                 reply_markup=_cancel_kb())
        return API_ID
    ctx.user_data["pub_login"] = {"api_id": int(text)}
    await update.effective_chat.send_message("Now send your api_hash.", reply_markup=_cancel_kb())
    return API_HASH


@guard
async def login_api_hash(update, ctx):
    text = (update.message.text or "").strip()
    await _wipe(update)
    if not re.fullmatch(r"[0-9a-fA-F]{32}", text):
        await update.effective_chat.send_message("api_hash is 32 letters/digits. Send it again.",
                                                 reply_markup=_cancel_kb())
        return API_HASH
    ctx.user_data.setdefault("pub_login", {})["api_hash"] = text.lower()
    await _ask_phone(update)
    return PHONE


async def _ask_phone(update: Update):
    kb = ReplyKeyboardMarkup([[KeyboardButton("📱 Share my number", request_contact=True)],
                              [KeyboardButton(CANCEL_LABEL)]],
                             resize_keyboard=True, one_time_keyboard=True)
    await update.effective_chat.send_message(
        "Share your number with the button below, or type it with country code (e.g. +49...).",
        reply_markup=kb)


@guard
async def login_phone(update, ctx):
    st = ctx.user_data.get("pub_login") or {}
    phone = update.message.contact.phone_number if update.message.contact else update.message.text
    await update.message.reply_text("⏳ Contacting Telegram, this can take up to a minute...",
                                    reply_markup=ReplyKeyboardRemove())
    try:
        await sessions.begin_login(update.effective_user.id, st["api_id"], st["api_hash"], phone)
    except Exception as e:
        await update.message.reply_text(f"Could not send the code: {e}", reply_markup=_sessions_kb())
        return ConversationHandler.END
    await update.message.reply_text(
        "Code sent in Telegram. Type it with dashes between digits (1-2-3-4-5) so Telegram does not block it.",
        reply_markup=_cancel_kb())
    return CODE


@guard
async def login_code(update, ctx):
    uid = update.effective_user.id
    await _wipe(update)
    try:
        res = await sessions.submit_code(uid, update.message.text)
    except sessions.SessionError as e:
        await update.effective_chat.send_message(str(e), reply_markup=_cancel_kb())
        return CODE
    except Exception as e:
        await update.effective_chat.send_message(f"Failed: {e}", reply_markup=_sessions_kb())
        return ConversationHandler.END
    if res == "password":
        await update.effective_chat.send_message("2FA is on. Send the password (your message will be deleted).",
                                                 reply_markup=_cancel_kb())
        return PASSWORD
    await update.effective_chat.send_message("✔ Session added.", reply_markup=_sessions_kb())
    return ConversationHandler.END


@guard
async def login_password(update, ctx):
    await _wipe(update)
    try:
        res = await sessions.submit_password(update.effective_user.id, update.message.text)
    except sessions.SessionError as e:
        await update.effective_chat.send_message(str(e), reply_markup=_cancel_kb())
        return PASSWORD
    except Exception as e:
        await update.effective_chat.send_message(f"Failed: {e}", reply_markup=_sessions_kb())
        return ConversationHandler.END
    await update.effective_chat.send_message(f"✔ Session {res['name']} ({res['label']}) added.",
                                             reply_markup=_sessions_kb())
    return ConversationHandler.END


async def login_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if _ok(update):
        await sessions.cancel_login(update.effective_user.id)
        if update.callback_query:
            try:
                await update.callback_query.answer()
            except Exception:
                pass
        await update.effective_chat.send_message("Cancelled.", reply_markup=ReplyKeyboardRemove())
        await update.effective_chat.send_message("◈ Sessions", reply_markup=_sessions_kb())
    return ConversationHandler.END


def register_admin_handlers(app: Application) -> None:
    cancel_text = filters.Regex(f"^{re.escape(CANCEL_LABEL)}$") & filters.ChatType.PRIVATE
    text = filters.TEXT & ~filters.COMMAND & ~filters.Regex(f"^{re.escape(CANCEL_LABEL)}$") & filters.ChatType.PRIVATE
    app.add_handler(ConversationHandler(
        entry_points=[CallbackQueryHandler(login_start, pattern="^PUB_LOGIN$")],
        states={
            API_ID: [MessageHandler(text, login_api_id)],
            API_HASH: [MessageHandler(text, login_api_hash)],
            PHONE: [MessageHandler(text | (filters.CONTACT & filters.ChatType.PRIVATE), login_phone)],
            CODE: [MessageHandler(text, login_code)],
            PASSWORD: [MessageHandler(text, login_password)],
        },
        fallbacks=[CallbackQueryHandler(login_cancel, pattern=f"^{CANCEL_CB}$"),
                   MessageHandler(cancel_text, login_cancel)],
        allow_reentry=True,
    ))
