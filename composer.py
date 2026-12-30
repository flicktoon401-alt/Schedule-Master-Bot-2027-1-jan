"""Send a post created in Scheduler -> New Post (own media / text / buttons). Returns the first sent message.

Used for the preview, for "Post Now" and by the scheduler loop, so all three look identical.
"""
import asyncio, contextlib, html, logging, re
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
import processor, userpost

log = logging.getLogger("composer")


async def _call(fn):
    try:
        return await fn()
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after + 1)
        return await fn()


def plain_len(text) -> int:
    """Telegram's limits count the visible text, not the HTML tags (premium emoji tags are ~45 chars each!)."""
    return len(html.unescape(re.sub(r"<[^>]+>", "", text or "")))


async def _send(bot, chat_id, kind, media, text, kb, pm):
    if media is None:
        if not text.strip():
            raise ValueError("The post is empty.")
        return await _call(lambda: bot.send_message(chat_id, text[:4096], reply_markup=kb, parse_mode=pm))
    meth, param = processor.SEND[kind]
    fits = plain_len(text) <= 1024                 # caption limit (visible characters, not HTML length)
    first = await _call(lambda: getattr(bot, meth)(
        chat_id, **{param: media}, caption=text if (text and fits) else None,
        reply_markup=kb if (fits or not text) else None, parse_mode=pm))
    if text and not fits:
        await _call(lambda: bot.send_message(chat_id, text[:4096], reply_markup=kb, parse_mode=pm))
    return first


NOTES: dict = {}                              # chat_id -> why premium emoji were NOT sent from the user's account


def explain(e) -> str:
    n = type(e).__name__
    if n in ("ChatAdminRequiredError", "ChatWriteForbiddenError", "ChannelPrivateError", "UserNotParticipantError",
             "ChatRestrictedError", "ChannelInvalidError", "PeerIdInvalidError") or "input entity" in str(e):
        return "your Premium account is not an admin of this channel (make the SAME account you logged in with an admin with Post messages)"
    if n in ("AuthKeyUnregisteredError", "SessionRevokedError", "SessionExpiredError", "UserDeactivatedError") or "no longer valid" in str(e):
        return "your Premium login expired - check /premium"
    if n == "FloodWaitError":
        return "Telegram asked to wait a bit (flood limit) - try again later"
    return f"{n}: {str(e)[:120]}"


def notes_text(results) -> str:
    """Lines to append to the owner's message when premium emoji could not be sent from their account."""
    out = []
    for t, msg, _ in results:
        why = NOTES.pop(t["chat_id"], None)
        if why and msg:
            out.append(f"\n⚠️ <b>{html.escape(t.get('title') or str(t['chat_id']))}</b>: premium emoji sent as plain emoji — {html.escape(why)}")
    return "".join(out)


def kept_custom(msg):
    """Number of custom (premium) emoji Telegram kept in a sent Message; None if unknown (copy returns only an id)."""
    ents = getattr(msg, "entities", None) if getattr(msg, "text", None) is not None else getattr(msg, "caption_entities", None)
    if not hasattr(msg, "chat"):
        return None
    return sum(1 for e in (ents or []) if getattr(e, "type", "") == "custom_emoji")


async def send_post(bot, chat_id, kind, file_id, text, buttons=None, src=None, use_copy=True, session=None):
    """buttons = [{"text", "url", "style"}] added on this post.
    Premium (custom) emoji: sent directly first (works in channels only if the bot has an extra username bought on
    Fragment). If Telegram drops them there, the plain post is deleted and the owner's original message is copied."""
    text = text or ""
    kb = processor.keyboard([[(b["text"], b["url"], b.get("style"))] for b in (buttons or [])])
    n_custom = text.count("<tg-emoji")
    media = file_id if (kind != "text" and file_id) else None
    log.info("send_post chat=%s kind=%s custom_emoji=%s src=%s", chat_id, kind, n_custom, src)
    if (n_custom and use_copy and userpost.enabled(session) and str(chat_id).startswith("-100")
            and plain_len(text) <= 4096):                      # Telegram text limit
        try:                                   # Premium user account: the only way to get premium emoji into a channel
            m = await userpost.send(bot, chat_id, kind, media, text, kb, session)
            log.info("premium emoji posted via Premium account chat=%s msg=%s", chat_id, m.message_id)
            return m
        except Exception as e:
            log.warning("Premium-account post FAILED chat=%s: %r -> falling back to bot post", chat_id, e)
            NOTES[chat_id] = explain(e)
    if n_custom and use_copy and str(chat_id).startswith("-100") and not userpost.enabled(session):
        NOTES[chat_id] = "no linked Premium session"
    try:
        m = await _send(bot, chat_id, kind, media, text, kb, "HTML")
    except TelegramBadRequest as e:
        if "parse entities" not in str(e):
            raise
        return await _send(bot, chat_id, kind, media, html.unescape(re.sub(r"<[^>]+>", "", text)), kb, None)
    if not n_custom:
        return m
    k = kept_custom(m)
    if k is None or k >= n_custom:
        log.info("premium emoji kept chat=%s (%s/%s)", chat_id, k, n_custom)
        return m
    log.warning("TELEGRAM DROPPED premium emoji chat=%s (%s of %s kept): channels need a bot with an extra username "
                "bought on Fragment; private/group need the bot owner to have Premium", chat_id, k, n_custom)
    if src and use_copy:
        try:
            c = await _call(lambda: bot.copy_message(chat_id, src[0], src[1], reply_markup=kb))
            with contextlib.suppress(Exception):
                await bot.delete_message(chat_id, m.message_id)
            log.info("copy_message used chat=%s", chat_id)
            return c
        except Exception as e:
            log.warning("copy_message FAILED chat=%s: %s -> keeping the plain-emoji post", chat_id, e)
    return m


async def send_to_targets(bot, targets, kind, file_id, text, buttons=None, src=None, session=None):
    """Send the post to every target channel. Returns [(target_row, message | None, error | None)]."""
    out = []
    for t in targets:
        try:
            out.append((t, await send_post(bot, t["chat_id"], kind, file_id, text, buttons, src, True, session), None))
        except Exception as e:
            log.warning("could not post to %s: %s", t["chat_id"], e)
            out.append((t, None, e))
    return out


def view_buttons(results):
    """'View post' buttons for every channel that got the post (None if no link is available)."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    rows = []
    for t, msg, err in results:
        link = post_link(t["chat_id"], msg) if msg else None
        if link:
            rows.append([InlineKeyboardButton(text=f"🔗 {(t.get('title') or 'View post')[:40]}", url=link)])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def post_link(chat_id, message):
    """https://t.me/c/<id>/<msg> for a message the bot just sent (works for members of the channel)."""
    try:
        cid = str(chat_id)
        if message and cid.startswith("-100"):
            return f"https://t.me/c/{cid[4:]}/{message.message_id}"
    except Exception:
        pass
    return None
