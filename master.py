"""Master bot: users create their own bots; the owner manages the platform from the admin panel."""
import asyncio, csv, html, io, re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, Message
import appcfg, config, db, forcejoin, ui
from ui import M, ib, kb, pb, rb, rkb

router = Router()
mgr = None                  # set by main.py
banned: set[int] = set()
TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,}$")
ADMIN = F.from_user.id.in_(config.ADMIN_IDS)
PAGE = 8
esc = html.escape


class S(StatesGroup):
    token = State(); broadcast = State(); ban = State(); emoji = State(); bulk = State(); setval = State(); find = State()
    fjadd = State(); fjurl = State(); fjlbl = State(); fjlink = State()


class Ban(BaseMiddleware):
    async def __call__(self, handler, event, data):
        u = data.get("event_from_user")
        if u and u.id in banned and u.id not in config.ADMIN_IDS:
            return
        return await handler(event, data)

router.message.outer_middleware(Ban())
router.callback_query.outer_middleware(Ban())


class Gate(BaseMiddleware):
    """Force Join + maintenance for the master bot (clone bots use the same rules in manager._route)."""
    async def __call__(self, handler, event, data):
        u = data.get("event_from_user")
        if not u or u.id in config.ADMIN_IDS:
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            if event.data == "fj:check" or not event.message:
                return await handler(event, data)
            chat = event.message.chat
        else:
            chat = event.chat
        if chat.type != "private":
            return await handler(event, data)
        res = await forcejoin.gate(data["bot"], u.id)
        if not res:
            return await handler(event, data)
        await data["bot"].send_message(chat.id, res[0], reply_markup=res[1])
        if isinstance(event, CallbackQuery):
            await event.answer()

router.message.outer_middleware(Gate())
router.callback_query.outer_middleware(Gate())


@router.callback_query(F.data == "fj:check")
async def fj_check(c: CallbackQuery):
    await forcejoin.handle_check(c.bot, c.bot, c)


def main_kb(uid):
    rows = [[rb("create"), rb("mybots")], [rb("help")]]
    if uid in config.ADMIN_IDS:
        rows.append([rb("admin")])
    return rkb(rows)

def admin_kb():
    on = appcfg.get("maintenance")
    return kb([[ib("stats", "adm:stats"), ib("allbots", "adm:bots:0")],
               [ib("users", "adm:users:0"), ib("find", "adm:find")],
               [ib("forcejoin", "adm:fj"), ib("asettings", "adm:set")],
               [ib("broadcast", "adm:bc"), ib("export", "adm:export")],
               [ib("maint", "adm:maint", label=f"Maintenance: {'ON' if on else 'OFF'}"), ib("emoji", "adm:emoji")],
               [ib("ban", "adm:ban"), ib("unban", "adm:unban")]])

ADMIN_TEXT = "<b>🛠 Admin Panel</b>\nManage users, bots, Force Join, settings and broadcasts."
STATUS = {"active": "Active", "paused": "Paused", "invalid": "Invalid token"}


async def alert(bot, text):
    """Message every admin from the master bot (admins must have started it once)."""
    for aid in config.ADMIN_IDS:
        try: await bot.send_message(aid, text, disable_web_page_preview=True)
        except Exception: pass

def who(u):
    """u = aiogram User or bot_users row -> clickable name."""
    g = (lambda k: getattr(u, k, None)) if not isinstance(u, dict) else u.get
    uid = g("id") or g("tg_id"); name = esc(g("full_name") or g("name") or str(uid))
    return f'<a href="tg://user?id={uid}">{name}</a>' + (f" (@{g('username')})" if g("username") else "")

def chan_lines(rows):
    return "\n".join(f"  • {esc(x['title'] or '—')} · <code>{x['chat_id']}</code>" for x in rows) or "  Not set"

async def detail(r, admin=False):
    cid = r["id"]; ts = await db.list_targets(cid)
    pend = await db.count("scheduled_posts", clone_id=cid, sent=False)
    members = await db.count("clones", parent_id=cid)
    text = (f"<b>🤖 @{r['bot_username']}</b>\n\n🆔 ID: <code>{cid}</code>\n📌 Status: <b>{STATUS.get(r['status'], r['status'])}</b>\n"
            f"📅 Created: {r['created_at'][:10]}\n👥 Users of this bot: {members}\n")
    if admin:
        text += f"Owner: {who(await db.get_user(r['owner_id']) or {'tg_id': r['owner_id']})} · <code>{r['owner_id']}</code>\n"
    text += (f"\n<b>📤 Target channels ({len(ts)})</b>\n{chan_lines([{'title': t['title'], 'chat_id': t['chat_id']} for t in ts])}\n\n"
             f"🗓 Scheduled posts: <b>{pend}</b>")
    return text

def detail_kb(r, uid):
    tog = ib("pause", f"mba:pause:{r['id']}") if r["status"] == "active" else ib("resume", f"mba:resume:{r['id']}")
    adm = uid in config.ADMIN_IDS
    back = "mbl" if r["owner_id"] == uid else "adm:bots:0"
    rows = [[tog, ib("delete", f"mba:del:{r['id']}", style="danger")]]
    if adm:
        rows.append([pb("👤 Owner & all their bots", f"adm:user:{r['owner_id']}")])
    return kb(rows + [[ib("back", back)]])


# ================= user side =================
@router.message(CommandStart())
async def start(m: Message, state: FSMContext):
    await state.clear()
    u = m.from_user
    try:
        known = await db.get_user(u.id)
        await db.upsert_user(u)
        if not known and u.id not in config.ADMIN_IDS and appcfg.get("notify_users"):
            await alert(m.bot, "🆕 <b>New user started the bot</b>\n\n"
                        f"User: {who(u)}\nID: <code>{u.id}</code>\nLanguage: {u.language_code or '—'}\n"
                        f"Telegram Premium: {'Yes' if u.is_premium else 'No'}\nTotal users: <b>{await db.count('bot_users')}</b>")
    except Exception:
        await db.upsert_user(u)
    await m.answer("<b>📅 Schedule Master</b>\n<i>Your channel's autopilot publisher.</i>\n\n"
                   f"Hi {esc(u.first_name or 'there')} 👋 Create your own scheduling bot in a minute — "
                   "it posts to your channels for you, 24×7.\n\n"
                   "<b>What you get</b>\n"
                   f"• 📤 Connect up to {appcfg.get('max_targets')} channels\n"
                   "• 📝 Posts with media, text and coloured buttons\n"
                   "• 🗓 Exact date & time with a built-in picker\n"
                   "• 🔁 Repeat every few hours, daily or weekly\n"
                   "• ⏱ Live countdown for every post\n"
                   "• ✏️ Edit or cancel any scheduled post, anytime\n\n"
                   "Tap <b>Create Bot</b> to get started 👇", reply_markup=main_kb(m.from_user.id))

@router.message(M("help"))
async def help_(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("<b>❓ How it works</b>\n\n<b>1.</b> Create a bot in @BotFather and copy its token.\n"
                   "<b>2.</b> Tap <b>Create Bot</b> here and send the token.\n"
                   "<b>3.</b> Open your new bot, connect your <b>Target Channel</b> (add the bot as an administrator) and use <b>Scheduler</b>.\n\n"
                   "Your bot then publishes to your channels at the time you choose.")

@router.message(M("create"))
async def create(m: Message, state: FSMContext):
    await state.set_state(S.token)
    await m.answer("<b>🤖 Create your bot</b>\n\n<b>1.</b> Open @BotFather and create a new bot.\n<b>2.</b> Copy the bot token.\n"
                   "<b>3.</b> Send the token here.\n\n🔒 <i>For your security, your message is deleted immediately.</i>")

@router.message(S.token)
async def got_token(m: Message, state: FSMContext):
    tok = (m.text or "").strip()
    try: await m.delete()
    except Exception: pass
    uid = m.from_user.id
    if not TOKEN_RE.match(tok):
        return await m.answer("⚠️ That doesn't look like a valid bot token. Please check it and send it again.")
    if await db.token_exists(tok):
        return await m.answer("⚠️ This bot is already registered.")
    if uid not in config.ADMIN_IDS and await db.count_root_clones(uid) >= appcfg.get("max_bots"):
        await state.clear()
        return await m.answer(f"⚠️ <b>Limit reached</b>\nYou can create up to <b>{appcfg.get('max_bots')}</b> bots.")
    try:
        tb = Bot(tok); me = await tb.get_me(); await tb.session.close()
    except Exception:
        return await m.answer("⚠️ Telegram rejected this token. Please verify it in @BotFather and try again.")
    row = await db.add_clone(uid, tok, me.username, premium=bool(m.from_user.is_premium))   # Telegram Premium (button emoji), not a paid plan
    await mgr.start_clone(row)
    await state.clear()
    if appcfg.get("notify_bots") and uid not in config.ADMIN_IDS:
        try:
            await alert(m.bot, "🤖 <b>New bot created</b>\n\n"
                        f"Bot: @{me.username} (id <code>{row['id']}</code>)\nOwner: {who(m.from_user)} · <code>{uid}</code>\n"
                        f"Owner's bots: {len(await db.list_clones(owner=uid, roots_only=True))}\nTotal bots: <b>{await db.count('clones')}</b>")
        except Exception: pass
    await m.answer(f"✅ <b>Your bot is ready:</b> @{me.username}\n\nOpen it and send /start to finish the setup.",
                   reply_markup=main_kb(uid))

async def _my_bots_view(uid):
    rows = await db.list_clones(owner=uid, roots_only=True)
    if not rows:
        return "<b>📋 My Bots</b>\n\nYou haven't created a bot yet. Tap <b>Create Bot</b> to begin.", None
    return "<b>📋 My Bots</b>\nSelect a bot to manage it.", kb(
        [[pb(f"@{r['bot_username']} · {STATUS.get(r['status'], r['status'])}", f"mb:{r['id']}")] for r in rows])

@router.message(M("mybots"))
async def my_bots(m: Message, state: FSMContext):
    await state.clear()
    text, mk = await _my_bots_view(m.from_user.id)
    await m.answer(text, reply_markup=mk)

@router.callback_query(F.data == "mbl")
async def mbl(c: CallbackQuery):
    text, mk = await _my_bots_view(c.from_user.id)
    await c.message.edit_text(text, reply_markup=mk); await c.answer()

async def _allowed(c: CallbackQuery, cid):
    r = await db.get_clone(cid)
    if not r or (r["owner_id"] != c.from_user.id and c.from_user.id not in config.ADMIN_IDS):
        await c.answer("Access denied.", show_alert=True); return None
    return r

@router.callback_query(F.data.startswith("mb:"))
async def mb(c: CallbackQuery):
    r = await _allowed(c, int(c.data[3:]))
    if r:
        await c.message.edit_text(await detail(r, c.from_user.id in config.ADMIN_IDS), reply_markup=detail_kb(r, c.from_user.id)); await c.answer()

@router.callback_query(F.data.startswith("mba:"))
async def mba(c: CallbackQuery):
    _, act, cid = c.data.split(":"); cid = int(cid)
    r = await _allowed(c, cid)
    if not r: return
    if act == "del":
        return await c.message.edit_text(
            f"<b>🗑 Delete @{r['bot_username']}?</b>\n\nThis permanently removes the bot, its channels and "
            "all scheduled posts. This can't be undone.", reply_markup=kb([[ib("confirm", f"mba:delok:{cid}", style="danger"), ib("cancel", f"mb:{cid}")]]))
    if act == "delok":
        await mgr.stop_clone(cid); await db.delete_clone(cid)
        return await c.message.edit_text("✅ <b>Bot deleted.</b>")
    if act == "pause":
        await db.set_status(cid, "paused"); await mgr.stop_clone(cid)
    elif act == "resume":
        await db.set_status(cid, "active"); await mgr.start_clone(await db.get_clone(cid))
    r = await db.get_clone(cid)
    await c.message.edit_text(await detail(r, c.from_user.id in config.ADMIN_IDS), reply_markup=detail_kb(r, c.from_user.id)); await c.answer("Updated.")


# ================= admin panel =================
@router.message(M("admin"), ADMIN)
async def admin(m: Message, state: FSMContext):
    await state.clear()
    await m.answer(ADMIN_TEXT, reply_markup=admin_kb())

@router.callback_query(F.data == "adm:home", ADMIN)
async def adm_home(c: CallbackQuery):
    await c.message.edit_text(ADMIN_TEXT, reply_markup=admin_kb()); await c.answer()

@router.callback_query(F.data == "adm:stats", ADMIN)
async def stats(c: CallbackQuery):
    tz = ZoneInfo(config.TZ)
    day0 = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    today, week = day0.isoformat(), (day0 - timedelta(days=6)).isoformat()
    roots = len(await db.list_clones(roots_only=True))
    total_clones = await db.count("clones")
    await c.message.edit_text(
        "<b>📊 Platform Statistics</b>\n\n"
        f"<b>Users</b>\n• Total: <b>{await db.count('bot_users')}</b>\n"
        f"• New today: {await db.count_since('bot_users', today)} · last 7 days: {await db.count_since('bot_users', week)}\n"
        f"• Banned: {len(banned)}\n\n"
        f"<b>Bots</b>\n• Created: <b>{roots}</b> (new today {await db.count_since('clones', today)})\n"
        f"• Running now: {len(mgr.bots)} · Paused: {await db.count('clones', status='paused')}\n"
        f"• People using clone bots: <b>{total_clones - roots}</b>\n"
        f"• Target channels set: <b>{await db.count_targets()}</b>\n\n"
        f"<b>Scheduler</b>\n• Pending posts: <b>{await db.count('scheduled_posts', sent=False)}</b>\n"
        f"• Published today: {await db.count_published_since(today)} · last 7 days: {await db.count_published_since(week)}\n"
        f"• Published in total: {await db.count('scheduled_posts', sent=True)}\n\n"
        f"<b>System</b>\n• Force Join: {'🟢 On' if forcejoin.enabled() else '🔴 Off'} ({len(forcejoin.channels())} channel(s))\n"
        f"• Maintenance: {'🟠 ON' if appcfg.get('maintenance') else '🟢 Off'}",
        reply_markup=kb([[ib("back", "adm:home")]])); await c.answer()

@router.callback_query(F.data.startswith("adm:bots:"), ADMIN)
async def all_bots(c: CallbackQuery):
    p = int(c.data.split(":")[2]); rows = await db.list_clones(roots_only=True)
    chunk = rows[p * PAGE:(p + 1) * PAGE]
    keys = [[pb(f"@{r['bot_username']} · {STATUS.get(r['status'], r['status'])}", f"mb:{r['id']}")] for r in chunk]
    nav = ([ib("prev", f"adm:bots:{p-1}")] if p > 0 else []) + ([ib("next", f"adm:bots:{p+1}")] if (p + 1) * PAGE < len(rows) else [])
    if nav: keys.append(nav)
    keys.append([ib("back", "adm:home")])
    await c.message.edit_text(f"<b>All Bots</b> ({len(rows)} cloned)\nTap a bot to see its owner and target channel.", reply_markup=kb(keys)); await c.answer()


# ---- users
@router.callback_query(F.data.startswith("adm:users:"), ADMIN)
async def users_list(c: CallbackQuery):
    p = int(c.data.split(":")[2]); total = await db.count("bot_users")
    rows, per = await db.list_users(p * PAGE, PAGE), await db.bots_per_owner()
    keys = [[pb(f"{'🚫 ' if r.get('banned') else ''}{(r.get('name') or r['tg_id'])[:22]} · {per.get(r['tg_id'], 0)} bot(s)", f"adm:user:{r['tg_id']}")] for r in rows]
    nav = ([ib("prev", f"adm:users:{p-1}")] if p > 0 else []) + ([ib("next", f"adm:users:{p+1}")] if (p + 1) * PAGE < total else [])
    if nav: keys.append(nav)
    keys.append([ib("back", "adm:home")])
    await c.message.edit_text(f"<b>Users</b> ({total}) — newest first\nTap a user to see all the bots they cloned.", reply_markup=kb(keys)); await c.answer()

async def user_view(uid):
    u = await db.get_user(uid) or {"tg_id": uid}; bots = await db.list_clones(owner=uid, roots_only=True)
    text = (f"<b>User</b>\n\n{who(u)}\nID: <code>{uid}</code>\nJoined: {(u.get('created_at') or '—')[:10]}\n"
            f"Status: <b>{'Banned' if uid in banned else 'Active'}</b>\nBots cloned: <b>{len(bots)}</b>")
    keys = [[pb(f"@{b['bot_username']} · {STATUS.get(b['status'], b['status'])}", f"mb:{b['id']}")] for b in bots]
    if uid not in config.ADMIN_IDS:
        keys.append([pb("✅ Unban" if uid in banned else "🚫 Ban", f"adm:uban:{uid}")])
    keys.append([ib("back", "adm:users:0")])
    return text, kb(keys)

@router.callback_query(F.data.startswith("adm:user:"), ADMIN)
async def user_detail(c: CallbackQuery):
    t, mk = await user_view(int(c.data.split(":")[2])); await c.message.edit_text(t, reply_markup=mk); await c.answer()

@router.callback_query(F.data.startswith("adm:uban:"), ADMIN)
async def user_ban_toggle(c: CallbackQuery):
    uid = int(c.data.split(":")[2])
    if uid in config.ADMIN_IDS: return await c.answer("Admins cannot be banned.", show_alert=True)
    ban = uid not in banned
    await db.set_ban(uid, ban); (banned.add if ban else banned.discard)(uid)
    t, mk = await user_view(uid); await c.message.edit_text(t, reply_markup=mk); await c.answer("Banned." if ban else "Unbanned.")

@router.callback_query(F.data == "adm:find", ADMIN)
async def find_ask(c: CallbackQuery, state: FSMContext):
    await state.set_state(S.find)
    await c.message.answer("Send a <b>@bot_username</b>, an <b>@owner_username</b>, an <b>owner Telegram ID</b> or a <b>bot ID</b>:"); await c.answer()

@router.message(S.find, ADMIN)
async def find_do(m: Message, state: FSMContext):
    await state.clear(); rows = await db.search_clones(m.text or "")
    if not rows: return await m.answer("No bot found.")
    await m.answer(f"<b>{len(rows)} bot(s) found</b>", reply_markup=kb(
        [[pb(f"@{r['bot_username']} · owner {r['owner_id']}", f"mb:{r['id']}")] for r in rows[:20]]))


# ---- settings (max bots, alerts)
def settings_page():
    keys = appcfg.GENERAL
    lines = "\n".join(f"• {appcfg.FIELDS[k][2]}: <b>{esc(appcfg.show(k))}</b>" for k in keys)
    def label(k):
        name, v = appcfg.FIELDS[k][2], appcfg.show(k)
        return (f"{'✅' if appcfg.get(k) else '❌'} {name}" if appcfg.FIELDS[k][0] == "bool" else f"{name}: {v}")[:40]
    rows = [[pb(label(k), f"af:{k}")] for k in keys] + [[ib("back", "adm:home")]]
    return f"<b>⚙️ Settings</b>\n\n{lines}\n\n<i>Stored in the database and applied immediately. Tap a setting to change it.</i>", kb(rows)

async def show_back(msg, back):
    """After a value is saved: show the panel the admin came from."""
    if back == "fj": t, mk = fj_home()
    else: t, mk = settings_page()
    await msg.answer(t, reply_markup=mk)

@router.callback_query(F.data == "adm:set", ADMIN)
async def set_home(c: CallbackQuery):
    t, mk = settings_page(); await c.message.edit_text(t, reply_markup=mk); await c.answer()

async def ask_value(c: CallbackQuery, state: FSMContext, key, back):
    await state.set_state(S.setval); await state.update_data(key=key, back=back)
    _, _, label, help_ = appcfg.FIELDS[key]
    await c.message.answer(f"<b>{label}</b>\nCurrent: <b>{esc(appcfg.show(key))}</b>\n\n{help_}\n\n<i>Send /admin to cancel.</i>"); await c.answer()

@router.callback_query(F.data.startswith("af:"), ADMIN)
async def set_field(c: CallbackQuery, state: FSMContext):
    key = c.data[3:]
    if key not in appcfg.FIELDS: return await c.answer("Unknown setting.", show_alert=True)
    if appcfg.FIELDS[key][0] == "bool":
        try: await appcfg.toggle(key)
        except Exception as e: return await c.answer(f"Could not save (run the SQL?): {str(e)[:120]}", show_alert=True)
        t, mk = settings_page(); await c.message.edit_text(t, reply_markup=mk); return await c.answer("Saved.")
    await ask_value(c, state, key, "set")

@router.message(S.setval, ADMIN)
async def set_value(m: Message, state: FSMContext):
    d = await state.get_data(); key, back = d["key"], d.get("back", "set")
    raw = m.html_text if (appcfg.FIELDS[key][0] == "str" and (m.text or "").strip() != "-") else m.text
    try: stored = appcfg.parse(key, raw)
    except ValueError as e: return await m.answer(f"{esc(str(e))}\nTry again, or send /admin to cancel.")
    try: await appcfg.set_(key, stored)
    except Exception as e: await state.clear(); return await m.answer(f"Could not save (did you run the SQL?): {esc(str(e)[:200])}")
    await state.clear(); await m.answer("✅ Saved."); await show_back(m, back)

@router.callback_query(F.data == "adm:maint", ADMIN)
async def maint_toggle(c: CallbackQuery):
    await appcfg.toggle("maintenance")
    await c.message.edit_text(ADMIN_TEXT, reply_markup=admin_kb())
    await c.answer("Maintenance mode is ON — only admins can use the bots." if appcfg.get("maintenance") else "Maintenance mode is OFF.", show_alert=True)


# ---- export users (CSV)
@router.callback_query(F.data == "adm:export", ADMIN)
async def export_users(c: CallbackQuery):
    await c.answer("Preparing…")
    per, buf = await db.bots_per_owner(), io.StringIO()
    w = csv.writer(buf); w.writerow(["tg_id", "name", "username", "banned", "bots_created", "joined"])
    rows = await db.all_users()
    for u in rows: w.writerow([u["tg_id"], u.get("name") or "", u.get("username") or "", u.get("banned"), per.get(u["tg_id"], 0), (u.get("created_at") or "")[:19]])
    await c.message.answer_document(BufferedInputFile(buf.getvalue().encode("utf-8-sig"), "users.csv"), caption=f"{len(rows)} users")


# ---- broadcast (preview + confirm)
@router.callback_query(F.data.in_({"adm:bc", "adm:ban", "adm:unban"}), ADMIN)
async def adm_input(c: CallbackQuery, state: FSMContext):
    if c.data == "adm:bc":
        await state.set_state(S.broadcast)
        await c.message.answer("Send the message to broadcast to all users (text, photo, video — any format). You will see a preview first.")
    else:
        await state.set_state(S.ban); await state.update_data(act=c.data[4:])
        await c.message.answer("Send the Telegram user ID:")
    await c.answer()

@router.message(S.broadcast, ADMIN)
async def do_bc(m: Message, state: FSMContext):
    n = len(await db.user_ids())
    await state.clear()
    await state.update_data(src_chat=m.chat.id, src_msg=m.message_id)
    await m.answer("👆 <b>Preview</b> — this is exactly what users will receive.", reply_to_message_id=m.message_id)
    await m.answer(f"Send this to <b>{n}</b> users?", reply_markup=kb([[pb(f"✅ Send to {n} users", "bc:go", style="success"), pb("✖️ Cancel", "bc:no")]]))

@router.callback_query(F.data == "bc:no", ADMIN)
async def bc_no(c: CallbackQuery, state: FSMContext):
    await state.clear(); await c.message.edit_text("Broadcast cancelled."); await c.answer()

@router.callback_query(F.data == "bc:go", ADMIN)
async def bc_go(c: CallbackQuery, state: FSMContext):
    d = await state.get_data(); await state.clear()
    if "src_msg" not in d: return await c.answer("Session expired. Start the broadcast again.", show_alert=True)
    await c.message.edit_text("📢 Sending…"); await c.answer()
    ids, ok, bad = await db.user_ids(), 0, 0
    for uid in ids:
        try: await c.bot.copy_message(uid, d["src_chat"], d["src_msg"]); ok += 1
        except Exception: bad += 1
        await asyncio.sleep(0.05)
    await c.message.edit_text(f"<b>📢 Broadcast complete</b>\n\n✅ Delivered: {ok}\n❌ Failed (blocked / inactive): {bad}")

@router.message(S.ban, ADMIN)
async def do_ban(m: Message, state: FSMContext):
    act = (await state.get_data())["act"]
    if not (m.text or "").strip().isdigit():
        return await m.answer("Please send a numeric user ID.")
    await state.clear(); uid = int(m.text)
    await db.set_ban(uid, act == "ban")
    (banned.add if act == "ban" else banned.discard)(uid)
    await m.answer(f"User <code>{uid}</code> has been {'banned' if act == 'ban' else 'unbanned'}.")


# ================= Force Join =================
def fj_home():
    chans, on = forcejoin.channels(), appcfg.get("fj_enabled")
    lines = "\n".join(f"{i}. {esc(c['title'] or c['chat_id'])} — {appcfg.STYLES.get(c.get('style') or 'default')}" for i, c in enumerate(chans, 1)) or "No channels added yet."
    text = ("<b>🔒 Force Join</b>\n\n"
            f"Status: <b>{'🟢 On' if on else '🔴 Off'}</b>\n"
            f"Verify button: <b>{esc(appcfg.get('fj_verify_label'))}</b> · {appcfg.show('fj_verify_style')}\n\n"
            f"<b>Channels ({len(chans)})</b>\n{lines}\n\n"
            "<i>Users of the master bot and of every clone bot must join all channels. "
            "The <b>master bot</b> must be an admin of each channel (it checks membership). Admins are never blocked.</i>")
    rows = [[pb("🔴 Turn OFF" if on else "🟢 Turn ON", "fj:tog")]]
    rows += [[pb(f"📢 {(c['title'] or str(c['chat_id']))[:34]}", f"fj:ch:{c['id']}")] for c in chans]
    rows += [[pb("➕ Add channel", "fj:add")],
             [pb("✏️ Join message", "fj:set:fj_text"), pb("👁 Preview", "fj:prev")],
             [pb("🎨 Verify colour", "fj:vcol"), pb("✏️ Verify text", "fj:set:fj_verify_label")],
             [ib("back", "adm:home")]]
    return text, kb(rows)

def fj_channel(ch):
    cur = ch.get("style") or "default"
    text = (f"<b>📢 {esc(ch['title'] or '—')}</b>\n\nID: <code>{ch['chat_id']}</code>\nLink: {esc(ch['url'] or '—')}\n"
            f"Button text: <b>{esc(forcejoin.button_label(ch))}</b>\nButton colour: <b>{appcfg.STYLES.get(cur, cur)}</b>\n\n<i>Choose the button colour users see:</i>")
    cols = [pb(("✔ " if cur == k else "") + v, f"fj:col:{ch['id']}:{k}") for k, v in appcfg.STYLES.items()]
    return text, kb([cols[:2], cols[2:],
                     [pb("✏️ Button text", f"fj:lbl:{ch['id']}"), pb("🔗 Link", f"fj:link:{ch['id']}")],
                     [pb("🗑 Remove channel", f"fj:rm:{ch['id']}", style="danger")], [ib("back", "adm:fj")]])

@router.callback_query(F.data == "adm:fj", ADMIN)
async def fj_open(c: CallbackQuery, state: FSMContext):
    await state.clear(); t, mk = fj_home(); await c.message.edit_text(t, reply_markup=mk); await c.answer()

@router.callback_query(F.data == "fj:tog", ADMIN)
async def fj_tog(c: CallbackQuery):
    if not appcfg.get("fj_enabled") and not forcejoin.channels():
        return await c.answer("Add at least one channel first.", show_alert=True)
    await appcfg.toggle("fj_enabled"); forcejoin._ok.clear()
    t, mk = fj_home(); await c.message.edit_text(t, reply_markup=mk); await c.answer("Saved.")

@router.callback_query(F.data.startswith("fj:set:"), ADMIN)
async def fj_set(c: CallbackQuery, state: FSMContext):
    await ask_value(c, state, c.data[7:], "fj")

@router.callback_query(F.data == "fj:prev", ADMIN)
async def fj_prev(c: CallbackQuery):
    await c.message.answer("👁 <b>Preview</b> (what users see):"); await c.message.answer(appcfg.get("fj_text"), reply_markup=forcejoin.keyboard(forcejoin.channels())); await c.answer()

@router.callback_query(F.data == "fj:vcol", ADMIN)
async def fj_vcol(c: CallbackQuery):
    cur = appcfg.get("fj_verify_style")
    cols = [pb(("✔ " if cur == k else "") + v, f"fj:vc:{k}") for k, v in appcfg.STYLES.items()]
    await c.message.edit_text("<b>🎨 Verify button colour</b>\n\nThe colour of the “I've Joined” button:", reply_markup=kb([cols[:2], cols[2:], [ib("back", "adm:fj")]])); await c.answer()

@router.callback_query(F.data.startswith("fj:vc:"), ADMIN)
async def fj_vc(c: CallbackQuery):
    await appcfg.set_("fj_verify_style", c.data[6:])
    t, mk = fj_home(); await c.message.edit_text(t, reply_markup=mk); await c.answer("Saved.")

async def reload_fj():
    await forcejoin.load()

@router.callback_query(F.data.startswith("fj:ch:"), ADMIN)
async def fj_ch(c: CallbackQuery):
    ch = await db.fj_get(int(c.data.split(":")[2]))
    if not ch: return await c.answer("Not found.", show_alert=True)
    t, mk = fj_channel(ch); await c.message.edit_text(t, reply_markup=mk, disable_web_page_preview=True); await c.answer()

@router.callback_query(F.data.startswith("fj:col:"), ADMIN)
async def fj_col(c: CallbackQuery):
    _, _, i, key = c.data.split(":")
    if key not in appcfg.STYLES: return await c.answer()
    await db.fj_update(int(i), style=key); await reload_fj()
    ch = await db.fj_get(int(i)); t, mk = fj_channel(ch); await c.message.edit_text(t, reply_markup=mk, disable_web_page_preview=True); await c.answer("Colour saved.")

@router.callback_query(F.data.startswith("fj:rm:"), ADMIN)
async def fj_rm(c: CallbackQuery):
    await db.fj_del(int(c.data.split(":")[2])); await reload_fj()
    if not forcejoin.channels() and appcfg.get("fj_enabled"): await appcfg.set_("fj_enabled", "0")
    t, mk = fj_home(); await c.message.edit_text(t, reply_markup=mk); await c.answer("Removed.")

@router.callback_query(F.data.startswith("fj:lbl:"), ADMIN)
async def fj_lbl(c: CallbackQuery, state: FSMContext):
    await state.set_state(S.fjlbl); await state.update_data(i=int(c.data.split(":")[2]))
    await c.message.answer("Send the button text (e.g. <code>Join Updates</code>). Send <code>-</code> for the default (“Join &lt;channel&gt;”)."); await c.answer()

@router.message(S.fjlbl, ADMIN)
async def fj_lbl_in(m: Message, state: FSMContext):
    i = (await state.get_data())["i"]; v = (m.text or "").strip()
    await db.fj_update(i, label=None if v == "-" else v[:60]); await reload_fj(); await state.clear()
    t, mk = fj_channel(await db.fj_get(i)); await m.answer("✅ Saved."); await m.answer(t, reply_markup=mk, disable_web_page_preview=True)

@router.callback_query(F.data.startswith("fj:link:"), ADMIN)
async def fj_link(c: CallbackQuery, state: FSMContext):
    await state.set_state(S.fjlink); await state.update_data(i=int(c.data.split(":")[2]))
    await c.message.answer("Send the join link for this channel (<code>https://t.me/…</code>):"); await c.answer()

@router.message(S.fjlink, ADMIN)
async def fj_link_in(m: Message, state: FSMContext):
    u = (m.text or "").strip()
    if not u.startswith(("https://t.me/", "http://t.me/", "https://telegram.me/")): return await m.answer("Please send a valid https://t.me/… link.")
    i = (await state.get_data())["i"]
    await db.fj_update(i, url=u); await reload_fj(); await state.clear()
    t, mk = fj_channel(await db.fj_get(i)); await m.answer("✅ Saved."); await m.answer(t, reply_markup=mk, disable_web_page_preview=True)

@router.callback_query(F.data == "fj:add", ADMIN)
async def fj_add(c: CallbackQuery, state: FSMContext):
    await state.set_state(S.fjadd)
    await c.message.answer("First make the <b>master bot an administrator</b> of the channel (it checks who has joined).\n\n"
                           "Then send the channel <code>@username</code>, a t.me link or the numeric ID (<code>-100…</code>):"); await c.answer()

async def fj_save(m: Message, state: FSMContext, chat, url):
    await db.fj_add(chat.id, chat.title, url); await reload_fj(); await state.clear()
    t, mk = fj_home(); await m.answer(f"✅ <b>{esc(chat.title or '')}</b> added."); await m.answer(t, reply_markup=mk)

@router.message(S.fjadd, ADMIN)
async def fj_add_in(m: Message, state: FSMContext):
    v = (m.text or "").strip()
    if re.fullmatch(r"-?\d+", v): ref = int(v)
    else:
        mo = re.search(r"(?:t\.me|telegram\.me)/([A-Za-z]\w{3,})", v)
        ref = "@" + (mo.group(1) if mo else v.lstrip("@"))
    try: chat = await m.bot.get_chat(ref)
    except Exception: return await m.answer("I can't find that channel. Add the master bot as an admin there and send the @username or ID again (private channels need the numeric ID).")
    try:
        me = await m.bot.get_chat_member(chat.id, m.bot.id); ok = me.status in ("administrator", "creator")
    except Exception: ok = False
    if not ok: return await m.answer("The master bot is not an admin of that channel. Make it an admin, then send the channel again.")
    url = f"https://t.me/{chat.username}" if chat.username else getattr(chat, "invite_link", None)
    if not url:
        try: url = await m.bot.export_chat_invite_link(chat.id)
        except Exception: url = None
    if not url:
        await state.set_state(S.fjurl); await state.update_data(chat_id=chat.id, title=chat.title)
        return await m.answer("This is a private channel. Send its invite link (<code>https://t.me/+…</code>):")
    await fj_save(m, state, chat, url)

@router.message(S.fjurl, ADMIN)
async def fj_url_in(m: Message, state: FSMContext):
    u = (m.text or "").strip()
    if not u.startswith(("https://t.me/", "http://t.me/", "https://telegram.me/")): return await m.answer("Please send a valid https://t.me/… link.")
    d = await state.get_data()
    class _C: pass
    chat = _C(); chat.id, chat.title = d["chat_id"], d["title"]
    await fj_save(m, state, chat, u)


# ================= premium emoji manager =================
KEYS = list(ui.BTN)

def emoji_home():
    on = ui.STATE["on"]
    text = ("<b>Premium Emoji</b>\n\n"
            f"Status: <b>{'Enabled' if on else 'Disabled'}</b>\nConfigured: <b>{len(ui.EMOJI_IDS)}/{len(KEYS)}</b> buttons\n\n"
            "Premium emoji are shown on buttons only when the bot owner has Telegram Premium. "
            "Otherwise standard emoji are displayed automatically.")
    return text, kb([[ib("emoji_set", "emo:list:0"), ib("emoji_bulk", "emo:bulk")],
                     [ib("emoji_toggle", "emo:toggle", label="Disable" if on else "Enable")],
                     [ib("emoji_reset", "emo:reset", style="danger")], [ib("back", "adm:home")]])

@router.callback_query(F.data == "adm:emoji", ADMIN)
async def emo_home(c: CallbackQuery):
    t, mk = emoji_home(); await c.message.edit_text(t, reply_markup=mk); await c.answer()

@router.callback_query(F.data == "emo:toggle", ADMIN)
async def emo_toggle(c: CallbackQuery):
    await ui.set_enabled(not ui.STATE["on"])
    t, mk = emoji_home(); await c.message.edit_text(t, reply_markup=mk); await c.answer("Updated.")

@router.callback_query(F.data == "emo:reset", ADMIN)
async def emo_reset(c: CallbackQuery):
    await ui.clear_emoji()
    t, mk = emoji_home(); await c.message.edit_text(t, reply_markup=mk); await c.answer("All premium emoji cleared.")

@router.callback_query(F.data.startswith("emo:list:"), ADMIN)
async def emo_list(c: CallbackQuery):
    p = int(c.data.split(":")[2]); chunk = KEYS[p * 10:(p + 1) * 10]
    rows = [[pb(f"{'✅' if k in ui.EMOJI_IDS else '▫️'} {ui.BTN[k][1]}", f"emo:set:{k}")] for k in chunk]
    nav = ([ib("prev", f"emo:list:{p-1}")] if p else []) + ([ib("next", f"emo:list:{p+1}")] if (p + 1) * 10 < len(KEYS) else [])
    if nav: rows.append(nav)
    rows.append([ib("back", "adm:emoji")])
    await c.message.edit_text("<b>Select a button</b> to assign a premium emoji:", reply_markup=kb(rows)); await c.answer()

@router.callback_query(F.data.startswith("emo:set:"), ADMIN)
async def emo_pick(c: CallbackQuery, state: FSMContext):
    key = c.data.split(":")[2]
    await state.set_state(S.emoji); await state.update_data(key=key)
    await c.message.answer(f"Send one message containing a single <b>premium emoji</b> for <b>{ui.BTN[key][1]}</b>.\n"
                           "Send <code>-</code> to remove the current one."); await c.answer()

@router.message(S.emoji, ADMIN)
async def emo_save(m: Message, state: FSMContext):
    key = (await state.get_data())["key"]
    if (m.text or "").strip() == "-":
        await ui.clear_emoji(key); await state.clear()
        return await m.answer(f"Removed the premium emoji for <b>{ui.BTN[key][1]}</b>.")
    ents = [e for e in (m.entities or []) if e.type == "custom_emoji"]
    if not ents:
        return await m.answer("No premium emoji found. Send a message that contains one premium emoji, or <code>-</code> to remove.")
    await ui.set_emoji(key, ents[0].custom_emoji_id); await state.clear()
    await m.answer(f"Saved for <b>{ui.BTN[key][1]}</b>. Open the bots and tap /start to refresh the keyboard.")

@router.callback_query(F.data == "emo:bulk", ADMIN)
async def emo_bulk(c: CallbackQuery, state: FSMContext):
    await state.set_state(S.bulk)
    listing = "\n".join(f"{k} – {v[1]}" for k, v in ui.BTN.items())
    await c.message.answer("<b>Bulk import</b>\n\nSend ONE message with one line per button: the key, then the premium emoji.\n"
                           "Example:\n<code>login</code> ⟨premium emoji⟩\n<code>status</code> ⟨premium emoji⟩\n\n"
                           f"<b>Available keys</b>\n<blockquote expandable>{esc(listing)}</blockquote>"); await c.answer()

@router.message(S.bulk, ADMIN)
async def emo_bulk_save(m: Message, state: FSMContext):
    found = ui.parse_bulk(m.text, m.entities)
    if not found:
        return await m.answer("No valid lines found. Use: <code>key</code> followed by a premium emoji on each line.")
    for k, v in found.items():
        await ui.set_emoji(k, v)
    await state.clear()
    await m.answer(f"Imported <b>{len(found)}</b> premium emoji. Send /start in the bots to refresh the keyboards.")
