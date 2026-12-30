"""Optional: post through a Telegram *Premium user account* (MTProto) so premium/custom emoji survive in channels.

Why: the Bot API does not allow bots to send premium emoji into channels (only bots with an extra Fragment username can).
A normal Premium account can. If PREMIUM_SESSION / API_ID / API_HASH are not set this module is inactive and the bot works
exactly as before.

The Premium account must be an ADMIN (post messages) of the target channel. Buttons are added afterwards by the bot
(user accounts cannot attach inline URL buttons through this path), so the bot needs "Edit messages" as well.
"""
import asyncio, io, logging, os
from types import SimpleNamespace
import config

log = logging.getLogger("userpost")
_client = None
_lock = asyncio.Lock()


def enabled(session=None) -> bool:
    """A session must be selected for this specific publisher."""
    return bool(config.API_ID and config.API_HASH and session)


_clients: dict = {}                          # session string -> connected client (small LRU)
MAX_CLIENTS = 30


async def _get_client(session=None):
    if not session:
        raise ValueError("No linked session")
    async with _lock:
        c = _clients.pop(session, None)
        if c is not None and c.is_connected():
            _clients[session] = c            # most recently used goes last
            return c
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        c = TelegramClient(StringSession(session), int(config.API_ID), config.API_HASH)
        await c.connect()
        if not await c.is_user_authorized():
            await c.disconnect()
            raise RuntimeError("Premium login is no longer valid")
        _clients[session] = c
        while len(_clients) > MAX_CLIENTS:   # drop the least recently used connection
            old = _clients.pop(next(iter(_clients)))
            try: await old.disconnect()
            except Exception: pass
        return c


async def _entity(c, chat_id):
    try:
        return await c.get_entity(chat_id)
    except ValueError:                      # fresh session: peer cache is empty -> load dialogs once
        await c.get_dialogs()
        return await c.get_entity(chat_id)


async def send(bot, chat_id, kind, file_id, html_text, markup=None, session=None):
    """Send as the Premium account. Returns an object with .message_id / .chat.id (like an aiogram Message)."""
    from telethon.extensions import html as thtml
    c = await _get_client(session)
    text, ents = thtml.parse(html_text or "")
    ent = await _entity(c, chat_id)
    if file_id and kind != "text":
        f = await bot.get_file(file_id)
        buf = io.BytesIO()
        await bot.download_file(f.file_path, buf)
        buf.seek(0)
        buf.name = os.path.basename(f.file_path or "file")
        kw = {}
        if kind == "animation":
            from telethon.tl.types import DocumentAttributeAnimated
            kw["attributes"] = [DocumentAttributeAnimated()]
        if len(text) > 2048:                 # too long for a caption (Premium limit 2048): media first, text as 2nd message
            first = await c.send_file(ent, buf, force_document=(kind == "document"), **kw)
            last = await c.send_message(ent, text, formatting_entities=ents or None)
            sent = first
        else:
            sent = last = await c.send_file(ent, buf, caption=text or None, formatting_entities=ents or None,
                                            force_document=(kind == "document"), **kw)
    else:
        sent = last = await c.send_message(ent, text, formatting_entities=ents or None)
    if markup:                               # inline buttons: added by the bot (must be admin with Edit messages)
        try:
            await bot.edit_message_reply_markup(chat_id=chat_id, message_id=last.id, reply_markup=markup)
        except Exception as e:
            log.warning("could not add buttons to premium post %s/%s: %s", chat_id, last.id, e)
    return SimpleNamespace(message_id=sent.id, chat=SimpleNamespace(id=chat_id))


async def forget(session):
    """Drop (and log out) a session - used by 'Remove login'."""
    c = _clients.pop(session, None)
    try:
        if c is None:
            from telethon import TelegramClient
            from telethon.sessions import StringSession
            c = TelegramClient(StringSession(session), int(config.API_ID), config.API_HASH)
            await c.connect()
        if await c.is_user_authorized():
            await c.log_out()                # really revokes the session on Telegram
        else:
            await c.disconnect()
    except Exception as e:
        log.warning("session logout failed: %s", e)
