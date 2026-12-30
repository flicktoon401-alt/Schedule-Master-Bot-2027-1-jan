"""Runtime settings controlled from the Admin Panel (stored in Supabase `app_settings`).

Every value falls back to the default below, so the bot also works before the table has any rows.
Reads are synchronous (in-memory cache); writes go to the DB first, then the cache.
"""
import logging
import config, db

log = logging.getLogger("appcfg")

STYLES = {"primary": "🔵 Blue", "success": "🟢 Green", "danger": "🔴 Red", "default": "⚪ Default"}
FJ_TEXT = ("<b>🔒 Access required</b>\n\nTo continue using this bot, please join the channel(s) below, "
           "then tap <b>I've Joined</b>.")
MAINT_TEXT = ("<b>🛠 Under maintenance</b>\n\nWe're making improvements and will be back shortly. "
              "Thank you for your patience.")

# key: (kind, default, label, help)   kind: int | bool | str | style
FIELDS = {
    "max_bots": ("int", config.MAX_BOTS, "Max bots per user", "How many bots one user can create (admins are unlimited)."),
    "max_targets": ("int", config.MAX_TARGETS, "Max channels per bot", "How many target channels one bot/user can add (minimum 1)."),
    "notify_users": ("bool", True, "Notify: new users", "Admins get a message in the master bot when a new user starts it."),
    "notify_bots": ("bool", True, "Notify: new bots", "Admins get a message when a user creates a new bot."),
    "maintenance": ("bool", False, "Maintenance mode", "Everyone except admins sees the maintenance message (master bot and all clone bots)."),
    "maintenance_text": ("str", MAINT_TEXT, "Maintenance message", "Message shown to users during maintenance (HTML allowed). Send - to reset."),
    "fj_enabled": ("bool", False, "Force Join", "Users must join the Force Join channels to use any bot."),
    "fj_text": ("str", FJ_TEXT, "Force Join message", "Message shown above the join buttons (HTML allowed). Send - to reset."),
    "fj_verify_label": ("str", "✅ I've Joined", "Verify button text", "Text of the button users tap after joining. Send - to reset."),
    "fj_verify_style": ("style", "success", "Verify button colour", "Colour of the verify button."),
}
GENERAL = ["max_bots", "max_targets", "notify_users", "notify_bots", "maintenance", "maintenance_text"]
_cache: dict = {}


async def load():
    try:
        rows = await db.get_app_settings()
    except Exception as e:
        log.warning("app_settings not available, using defaults (check your database schema): %s", e)
        return
    _cache.clear(); _cache.update(rows)


def _cast(kind, raw, default):
    try:
        if kind == "int": return int(raw)
        if kind == "bool": return str(raw).lower() in ("1", "true", "yes", "on")
    except (TypeError, ValueError):
        return default
    return raw if raw not in (None, "") else default


def get(key):
    kind, default = FIELDS[key][0], FIELDS[key][1]
    if key not in _cache: return default
    return _cast(kind, _cache[key], default)


def parse(key, text):
    """User input -> stored string. Raises ValueError(message) when invalid."""
    kind = FIELDS[key][0]
    t = (text or "").strip()
    if kind == "int":
        if not t.isdigit() or int(t) < 1: raise ValueError("Please send a whole number (minimum 1).")
        return str(int(t))
    if kind == "style":
        if t not in STYLES: raise ValueError("Invalid colour.")
        return t
    return "" if t == "-" else t


async def set_(key, stored):
    await db.set_app_setting(key, stored); _cache[key] = stored


async def toggle(key):
    await set_(key, "0" if get(key) else "1")


def show(key):
    kind = FIELDS[key][0]; v = get(key)
    if kind == "bool": return "✅ On" if v else "❌ Off"
    if kind == "style": return STYLES.get(v, v)
    if kind == "str": return (v[:40] + "…") if len(v) > 40 else v
    return str(v)


def style_of(v):
    """stored style -> value for InlineKeyboardButton(style=...)"""
    return None if v in (None, "", "default") else v
