"""Force Join + maintenance gate. Used by the master bot (middleware) and by every clone bot (manager._route).

Membership is always checked with the MASTER bot, so only the master bot has to be an admin of the
Force Join channels (user ids are the same in every bot). If Telegram errors out for a channel
(e.g. the master bot was removed), that channel is skipped - users are never locked out by a mistake.
"""
import logging, time
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
import appcfg, config, db

log = logging.getLogger("forcejoin")
TTL = 60                        # a verified user is not re-checked for 60 s
_chans: list = []
_ok: dict = {}                  # uid -> time of the last successful check


async def load():
    global _chans
    try: _chans = await db.fj_list()
    except Exception as e:
        _chans = []; log.warning("force_join table not available (check your database schema): %s", e)


def channels(): return list(_chans)
def enabled(): return bool(appcfg.get("fj_enabled") and _chans)


def button_label(ch):
    return ch.get("label") or f"Join {ch.get('title') or 'Channel'}"


def keyboard(miss):
    rows = [[InlineKeyboardButton(text=button_label(ch)[:60], url=ch["url"], style=appcfg.style_of(ch.get("style")))] for ch in miss if ch.get("url")]
    rows.append([InlineKeyboardButton(text=appcfg.get("fj_verify_label")[:60], callback_data="fj:check",
                                      style=appcfg.style_of(appcfg.get("fj_verify_style")))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def missing(master_bot, uid, fresh=False):
    if not fresh and time.time() - _ok.get(uid, 0) < TTL:
        return []
    miss = []
    for ch in _chans:
        try:
            m = await master_bot.get_chat_member(ch["chat_id"], uid)
            if m.status in ("left", "kicked") or (m.status == "restricted" and not getattr(m, "is_member", True)):
                miss.append(ch)
        except Exception as e:
            log.warning("could not check %s in %s (is the master bot an admin there?): %s", uid, ch["chat_id"], e)
    if not miss: _ok[uid] = time.time()
    else: _ok.pop(uid, None)
    return miss


async def gate(master_bot, uid):
    """None = allowed, else (html_text, reply_markup) to show instead."""
    if uid in config.ADMIN_IDS or master_bot is None:
        return None
    if appcfg.get("maintenance"):
        return appcfg.get("maintenance_text"), None
    if enabled():
        miss = await missing(master_bot, uid)
        if miss: return appcfg.get("fj_text"), keyboard(miss)
    return None


async def handle_check(bot, master_bot, cb):
    """The 'I've Joined' button. True = verified."""
    miss = await missing(master_bot, cb.from_user.id, fresh=True)
    if miss:
        await cb.answer("Please join all the channels first, then tap again.", show_alert=True)
        return False
    await cb.answer("✅ Verified")
    try: await cb.message.delete()
    except Exception: pass
    await bot.send_message(cb.message.chat.id, "✅ <b>You're verified!</b>\nSend /start to continue.")
    return True
