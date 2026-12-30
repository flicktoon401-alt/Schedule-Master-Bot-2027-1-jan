"""Central UI layer: button labels, premium (custom) emoji icons, automatic fallback."""
import logging
from aiogram import F
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup,
                           WebAppInfo)
import db

log = logging.getLogger("ui")

# key: (fallback unicode emoji, professional label)
BTN = {
    # master bot
    "create": ("🤖", "Create Bot"), "mybots": ("📋", "My Bots"), "help": ("❓", "Help"), "admin": ("🛠", "Admin Panel"),
    "stats": ("📊", "Statistics"), "allbots": ("🤖", "All Bots"), "broadcast": ("📢", "Broadcast"),
    "ban": ("🚫", "Ban User"), "users": ("👥", "Users"), "find": ("🔎", "Find Bot"),
    "asettings": ("⚙️", "Settings"), "unban": ("✅", "Unban User"), "emoji": ("🎨", "Premium Emoji"),
    "pause": ("⏸", "Pause"), "resume": ("▶️", "Resume"), "delete": ("🗑", "Delete"),
    "confirm": ("✅", "Confirm"), "cancel": ("✖️", "Cancel"), "back": ("⬅️", "Back"),
    "prev": ("◀️", "Previous"), "next": ("▶️", "Next"),
    "emoji_set": ("🎯", "Set Individually"), "emoji_bulk": ("📥", "Bulk Import"),
    "emoji_toggle": ("🔁", "Toggle"), "emoji_reset": ("♻️", "Reset All"),
    "forcejoin": ("🔒", "Force Join"), "export": ("📤", "Export Users"), "maint": ("🛠", "Maintenance"),
    # clone bot
    "target": ("📤", "Target Channel"), "schedule": ("🗓", "Scheduler"), "menu": ("🏠", "Main Menu"),
    "pick_target": ("📡", "Select Target Channel"), "manual_tgt": ("✍️", "Enter Target Manually"),
    "t_remove": ("❌", "Remove Target"),
    "rep_custom": ("⏱", "Custom (h / m / s)"), "sch_new": ("➕", "New Post"), "sch_list": ("📋", "Pending Posts"), "a_pick": ("📅", "Set Date & Time"),
}
EMOJI_IDS: dict[str, str] = {}
STATE = {"on": True}


async def load():
    m = await db.get_emoji_map()
    STATE["on"] = m.pop("_enabled", "1") != "0"
    EMOJI_IDS.clear(); EMOJI_IDS.update({k: v for k, v in m.items() if k in BTN})

async def set_emoji(key, eid):
    await db.set_emoji(key, eid); EMOJI_IDS[key] = eid

async def clear_emoji(key=None):
    await db.del_emoji(key)
    EMOJI_IDS.pop(key, None) if key else EMOJI_IDS.clear()

async def set_enabled(v: bool):
    await db.set_emoji("_enabled", "1" if v else "0"); STATE["on"] = v


# ---------- button factories ----------
def _icon(key):
    return EMOJI_IDS.get(key) if STATE["on"] else None

def rb(key, **kw):
    emo, label = BTN[key]; eid = _icon(key)
    return KeyboardButton(text=label, icon_custom_emoji_id=eid, **kw) if eid else KeyboardButton(text=f"{emo} {label}", **kw)

def ib(key, data=None, url=None, label=None, style=None):
    emo, lab = BTN[key]; eid = _icon(key); lab = label or lab
    if eid:
        return InlineKeyboardButton(text=lab, icon_custom_emoji_id=eid, callback_data=data, url=url, style=style)
    return InlineKeyboardButton(text=f"{emo} {lab}", callback_data=data, url=url, style=style)

def wb(key, url, label=None):
    """Inline button that opens a Telegram Mini App."""
    emo, lab = BTN[key]; eid = _icon(key); lab = label or lab; app = WebAppInfo(url=url)
    if eid:
        return InlineKeyboardButton(text=lab, icon_custom_emoji_id=eid, web_app=app)
    return InlineKeyboardButton(text=f"{emo} {lab}", web_app=app)

def pb(text, data=None, url=None, style=None):
    return InlineKeyboardButton(text=text, callback_data=data, url=url, style=style)

def kb(rows): return InlineKeyboardMarkup(inline_keyboard=rows)
def rkb(rows): return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

def T(key):                      # both spellings (with / without unicode emoji) so old keyboards keep working
    emo, label = BTN[key]; return {label, f"{emo} {label}"}
def M(key): return F.text.in_(T(key))


# ---------- fallback middleware ----------
def _rev(icon_id):
    for k, v in EMOJI_IDS.items():
        if v == icon_id: return BTN[k][0]
    return "•"

def _rows(mk):
    if isinstance(mk, InlineKeyboardMarkup): return mk.inline_keyboard
    if isinstance(mk, ReplyKeyboardMarkup): return mk.keyboard
    return []

def _has_icons(mk):
    return any(getattr(b, "icon_custom_emoji_id", None) for row in _rows(mk) for b in row)

def _strip(mk):
    rows = [[b.model_copy(update={"icon_custom_emoji_id": None, "text": f"{_rev(b.icon_custom_emoji_id)} {b.text}"})
             if getattr(b, "icon_custom_emoji_id", None) else b for b in row] for row in _rows(mk)]
    if isinstance(mk, InlineKeyboardMarkup): return InlineKeyboardMarkup(inline_keyboard=rows)
    return mk.model_copy(update={"keyboard": rows})


class IconMiddleware(BaseRequestMiddleware):
    """Custom emoji on buttons need a Premium bot owner. If unavailable -> resend with normal emoji."""
    def __init__(self, enabled=lambda: True):
        self.enabled = enabled

    async def __call__(self, make_request, bot, method):
        mk = getattr(method, "reply_markup", None)
        if mk is None or not _has_icons(mk):
            return await make_request(bot, method)
        plain = method.model_copy(update={"reply_markup": _strip(mk)})
        try:
            enabled = self.enabled(bot)
        except TypeError:
            enabled = self.enabled()
        if not (enabled and STATE["on"]):
            return await make_request(bot, plain)
        try:
            return await make_request(bot, method)
        except TelegramBadRequest as e:
            log.warning("custom emoji rejected (%s) -> fallback", e)
            return await make_request(bot, plain)


# ---------- bulk import parser ----------
def _u16(s): return len(s.encode("utf-16-le")) // 2

def parse_bulk(text, entities):
    """Lines like `login 🔐(premium)` -> {key: custom_emoji_id}."""
    out, pos = {}, 0
    ents = [e for e in (entities or []) if e.type == "custom_emoji"]
    for line in (text or "").split("\n"):
        n, words = _u16(line), line.split()
        if words and words[0].lower() in BTN:
            for e in ents:
                if pos <= e.offset < pos + n:
                    out[words[0].lower()] = e.custom_emoji_id; break
        pos += n + 1
    return out
