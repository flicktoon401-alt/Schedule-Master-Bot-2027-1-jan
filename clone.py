"""Clone bot: set a target channel + schedule posts. Nothing else."""
import asyncio, html, logging, re, time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from aiogram import Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import CallbackQuery, ChatAdministratorRights, ErrorEvent, KeyboardButtonRequestChat, Message
import appcfg, composer, config, db, repeat, userpost, webapp
from ui import M, ib, kb, pb, rb, rkb, wb

esc = html.escape
log = logging.getLogger("clone")
FMT = "<code>DD-MM-YYYY HH:MM</code>"
REPS = {"off": None, "h1": repeat.make("hours", 1), "h6": repeat.make("hours", 6), "h12": repeat.make("hours", 12), "d1": repeat.make("days", 1), "w1": repeat.make("weeks", 1)}
REP_ASK = ("<b>⌨️ Custom repeat</b>\n\nSend how often the post should repeat:\n\n"
           "<code>4</code> — every 4 hours\n<code>30m</code> — every 30 minutes\n<code>45s</code> — every 45 seconds\n"
           "<code>2d</code> — every 2 days\n<code>1w</code> — every week")


class Tgt(StatesGroup):
    manual = State()
class Sched(StatesGroup):
    when = State(); hours = State()
    edit = State()
class New(StatesGroup):
    media = State(); text = State(); btn_name = State(); btn_url = State()


def main_kb():
    return rkb([[rb("target"), rb("schedule")]])

def parse_ref(v):
    v = v.strip()
    if re.fullmatch(r"-?\d+", v): return int(v)
    mo = re.search(r"(?:t\.me|telegram\.me)/([A-Za-z]\w{3,})", v)
    return "@" + (mo.group(1) if mo else v.lstrip("@"))

def rights(**over):
    v = {n: False for n in ChatAdministratorRights.model_fields}      # future-proof: fill every field
    v.update(can_manage_chat=True, can_post_messages=True, can_edit_messages=True)
    v.update(over)
    return ChatAdministratorRights(**v)

def can_publish(member):
    return member.status == "creator" or (
        member.status == "administrator" and bool(getattr(member, "can_post_messages", False)))


def ch_label(t):
    """Channel ka naam + @username (agar public hai)."""
    name = esc(t.get("title") or str(t["chat_id"]))
    return f"{name} (@{esc(t['username'])})" if t.get("username") else name

def norm_url(u):
    u = (u or "").strip()
    if u.startswith(("http://", "https://", "tg://")): return u
    if u.startswith(("t.me/", "telegram.me/")): return "https://" + u
    return None


def build_dispatcher(clone_id: int, owner_id: int, mgr) -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
    r = Router()
    r.message.filter(F.from_user.id == owner_id)
    r.callback_query.filter(F.from_user.id == owner_id)

    async def on_error(event: ErrorEvent, bot):
        log.error("clone %s error", clone_id, exc_info=event.exception)
        try: await bot.send_message(owner_id, f"⚠️ <b>Something went wrong</b>\nPlease try again. If it keeps happening, contact the bot admin.")
        except Exception: pass
        return True
    dp.errors.register(on_error)

    async def discard_links(state):
        d = await state.get_data()
        webapp.PENDING.pop(d.get("picker"), None)
        webapp.PENDING_REP.pop(d.get("repeat_token"), None)
        await state.update_data(picker=None, repeat_token=None)

    async def reset(state):
        await discard_links(state)
        await state.clear()

    async def close(c: CallbackQuery, text=None):
        """Button dabane ke baad us message ka menu hata do (ya message ko final text me badal do)."""
        try:
            if text is None: await c.message.edit_reply_markup(reply_markup=None)
            else: await c.message.edit_text(text, reply_markup=None)
        except Exception: pass

    async def put(msg, text, mk):
        """Edit this very message (Back navigation). If it cannot be edited, send a new one."""
        try: await msg.edit_text(text, reply_markup=mk)
        except TelegramBadRequest as e:
            if "not modified" not in str(e): await msg.answer(text, reply_markup=mk)
        except Exception: await msg.answer(text, reply_markup=mk)

    async def out(msg, text, mk, edit=False):
        if edit: await put(msg, text, mk)
        else: await msg.answer(text, reply_markup=mk)

    SCH_TEXT = "<b>🗓 Scheduler</b>\nCreate a post, then publish it now or schedule it for later."

    def sch_kb():
        rows = [[ib("sch_new", "sch:new")]]
        if config.BASE_URL:
            rows.append([wb("sch_list", webapp.manage_url(clone_id))])
        rows.append([pb("💬 View in chat", "sch:list")])
        return kb(rows)

    async def safe_edit(c: CallbackQuery, text, mk):
        try: await c.message.edit_text(text, reply_markup=mk)
        except Exception: pass                                    # "message is not modified"

    # ================= start / menu =================
    @r.message(CommandStart())
    async def start(m: Message, state: FSMContext):
        await reset(state)
        await m.answer("<b>📅 Schedule Master</b>\n<i>Your channel's autopilot publisher.</i>\n\n"
                       f"Hi {esc(m.from_user.first_name or 'there')} 👋 Set up in two quick steps:\n\n"
                       "1️⃣ <b>Target Channel</b> — connect your channel(s) and make this bot an admin\n"
                       "2️⃣ <b>Scheduler</b> — create a post and pick a date & time\n\n"
                       "I'll publish it for you, right on time ⏰", reply_markup=main_kb())

    @r.message(M("menu"))
    async def menu(m: Message, state: FSMContext):
        await reset(state); await m.answer("🏠 <b>Main Menu</b>\nChoose an option below.", reply_markup=main_kb())

    # ================= target channels (several allowed) =================
    def targets_text(ts):
        lines = "\n".join(f"{i}. <b>{ch_label(t)}</b>" for i, t in enumerate(ts, 1)) or "<i>No channels connected yet.</i>"
        return (f"<b>📤 Target Channels</b>  ·  {len(ts)}/{appcfg.get('max_targets')}\n\n{lines}\n\n"
                "Every post is published to <b>all</b> the channels above.\n\n"
                "<b>⚡ Auto-detect</b>\nJust add this bot as an <b>administrator</b> (with <b>Post messages</b> permission) in your channel — "
                "it is connected automatically and I'll message you its @username here.\n\n"
                "<i>Or tap <b>Select Target Channel</b> / <b>Enter Target Manually</b>.</i>")

    async def admin_row(bot):
        """URL button: Telegram's "add this bot as admin to a channel" picker, rights pre-filled."""
        try: un = (await bot.get_me()).username
        except Exception: return []
        if not un: return []
        return [pb("➕ Make bot admin in channel", url=f"https://t.me/{un}?startchannel=true&admin=post_messages+edit_messages+delete_messages")]

    async def show_targets(m: Message):
        ts = await db.list_targets(clone_id)
        try:
            mk = rkb([[rb("pick_target", request_chat=KeyboardButtonRequestChat(
                request_id=1, chat_is_channel=True,
                user_administrator_rights=rights(can_promote_members=True),     # user rights must be a superset of bot rights
                bot_administrator_rights=rights()))], [rb("manual_tgt")], [rb("menu")]])
            await m.answer(targets_text(ts), reply_markup=mk)
        except Exception:
            log.exception("request_chat keyboard failed")
            await m.answer("<b>Channel picker unavailable</b>\nAdd this bot as an administrator (with permission to post), "
                           "then tap <b>Enter Target Manually</b>.", reply_markup=rkb([[rb("manual_tgt")], [rb("menu")]]))
        ar = await admin_row(m.bot)
        rows = ([ar] if ar else []) + ([[pb("✨ Premium emoji settings", "pm:menu")]] if config.API_ID else []) + [[pb(f"❌ Remove {(t['title'] or str(t['chat_id']))[:30]}", f"tg:rm:{t['id']}")] for t in ts]
        if rows:
            await m.answer("<b>Manage channels</b>\nTap <b>Make bot admin</b> to add me as admin of a channel"
                           + (", or tap a channel below to remove it:" if ts else "."), reply_markup=kb(rows))

    @r.message(M("target"))
    async def tgt(m: Message, state: FSMContext):
        await reset(state); await show_targets(m)

    @r.callback_query(F.data.startswith("tg:rm:"))
    async def tgt_rm(c: CallbackQuery):
        await db.del_target(clone_id, int(c.data.split(":")[2]))
        ts = await db.list_targets(clone_id)
        if ts:
            await put(c.message, "✅ <b>Channel removed.</b>\nTap another channel to remove it:", kb(
                [[pb(f"❌ Remove {(t['title'] or str(t['chat_id']))[:30]}", f"tg:rm:{t['id']}")] for t in ts]))
        else:
            await put(c.message, "✅ <b>Channel removed.</b>\nNo channels are connected now. Open <b>Target Channel</b> to add one.", None)
        await c.answer("Removed.")

    @r.message(M("manual_tgt"))
    async def tgt_manual(m: Message, state: FSMContext):
        await state.set_state(Tgt.manual)
        await m.answer("<b>✍️ Add a channel manually</b>\n\n<b>1.</b> Add this bot as an <b>administrator</b> of your channel with permission to post messages.\n"
                       "<b>2.</b> Send the channel <code>@username</code> or numeric ID (e.g. <code>-1001234567890</code>).")

    async def check_post_access(bot, chat_ref):
        # Check both accounts without sending any test message to the channel.
        for attempt in range(2):
            try:
                chat = await bot.get_chat(chat_ref)
                if chat.type != "channel":
                    return None, "Select a channel."
                member, bot_member = await asyncio.gather(
                    bot.get_chat_member(chat.id, owner_id), bot.get_chat_member(chat.id, bot.id))
                if not can_publish(member):
                    return None, "You need channel admin rights with permission to post."
                if can_publish(bot_member):
                    return chat, ""
            except Exception:
                log.warning("Channel permission check failed for clone %s", clone_id)
            if not attempt:
                await asyncio.sleep(.75)
        return None, "Check that both you and the bot can post in this channel."

    async def set_target(m: Message, bot, chat_ref):
        chat, err = await check_post_access(bot, chat_ref)
        if err:
            me = await bot.get_me()
            add_button = await admin_row(bot)
            return await m.answer(f"<b>⚠️ Couldn't verify the channel</b>\nIs bot <b>@{esc(me.username or '')}</b> ko channel ka <b>administrator</b> banao "
                                  f"(<b>Post messages</b> permission ON). Dhyan rahe: yahi bot add karna hai jisme abhi chat kar rahe ho.\n\n"
                                  f"<i>Reason:</i> <code>{esc(err[:250])}</code>\n\nTap the button below to make the bot admin, then select the channel again.",
                                  reply_markup=kb([add_button]) if add_button else main_kb())
        ts = await db.list_targets(clone_id)
        if chat.id not in {t["chat_id"] for t in ts} and len(ts) >= appcfg.get("max_targets"):
            return await m.answer(f"<b>⚠️ Limit reached</b>\nYou can connect up to <b>{appcfg.get('max_targets')}</b> channels. Remove one to add another.", reply_markup=main_kb())
        try:
            mgr.manual_seen[(clone_id, chat.id)] = time.time() + 120
            await db.add_target(clone_id, chat.id, chat.title, chat.username)
        except Exception as e:
            log.exception("could not save target")
            return await m.answer(f"<b>❌ Couldn't save the channel</b>\n<code>{esc(str(e)[:300])}</code>", reply_markup=main_kb())
        await m.answer(f"✅ <b>Channel connected:</b> {esc(chat.title or '')}\n"
                       + (f"🔗 <b>@{esc(chat.username)}</b>" if chat.username else "🔒 Private channel (no public @username)"))
        await show_targets(m)

    @r.message(F.chat_shared)
    async def shared(m: Message, bot):
        await set_target(m, bot, m.chat_shared.chat_id)

    @r.message(Tgt.manual)
    async def tgt_manual_in(m: Message, state: FSMContext, bot):
        await reset(state); await set_target(m, bot, parse_ref(m.text or ""))

    # ================= scheduler =================
    @r.message(Command("schedule"))
    @r.message(M("schedule"))
    async def sch(m: Message, state: FSMContext):
        await reset(state)
        await m.answer(SCH_TEXT, reply_markup=sch_kb())

    async def ask_media(msg, state, edit=False):
        await state.set_state(New.media)
        await out(msg, "<b>➕ New Post</b>  ·  Step 1 of 4\n<b>Media</b>\n\nSend a photo, video, GIF or file.\n"
                       "<i>Or tap Skip for a text-only post.</i>",
                  kb([[pb("⏭ Skip", "np:skipmedia")], [ib("back", "np:b:sch"), ib("cancel", "np:cancel")]]), edit)

    async def ask_text(msg, state, can_skip, edit=False):
        await state.set_state(New.text)
        back = "np:b:rev" if (await state.get_data()).get("review") else "np:b:media"
        rows = ([[pb("⏭ Skip (no text)", "np:skiptext")]] if can_skip else []) + [[ib("back", back), ib("cancel", "np:cancel")]]
        await out(msg, "<b>➕ New Post</b>  ·  Step 2 of 4\n<b>Text</b>\n\nSend the post text. Bold, italic, links and other formatting are preserved.", kb(rows), edit)

    async def ask_btn_name(msg, state, edit=False, back="np:b:text"):
        await state.set_state(New.btn_name)
        await out(msg, "<b>➕ New Post</b>  ·  Step 3 of 4\n<b>Buttons</b> <i>(optional)</i>\n\nSend a button name.\n"
                       "<i>Tip: send the name and link together —</i> <code>Join now | https://t.me/channel</code>",
                  kb([[pb("✅ Done", "np:nobtn")], [ib("back", back), ib("cancel", "np:cancel")]]), edit)

    async def ask_color(msg, state):
        await state.set_state(None)
        await msg.answer("<b>🎨 Button colour</b>\nChoose a colour for this button:", reply_markup=kb(
            [[pb("🔵 Blue", "np:col:primary"), pb("🟢 Green", "np:col:success")],
             [pb("🔴 Red", "np:col:danger"), pb("⚪ Default", "np:col:none")],
             [ib("back", "np:b:name"), ib("cancel", "np:cancel")]]))

    def pub_text(d):
        return (f"<b>➕ New Post</b>  ·  Step 4 of 4\n<b>Review & publish</b>\n\n👆 The message above is your preview.\n\n"
                f"✨ Premium emoji found: <b>{(d.get('html') or '').count('<tg-emoji')}</b>"
                + ("" )
                + ((" · in channels: sent from <b>your Premium account</b>" if d.get("has_prem") else
                    " · Telegram may show standard emoji") if "<tg-emoji" in (d.get("html") or "") else "") + "\n"
                f"🔘 Buttons: <b>{len(d.get('buttons') or [])}</b>\n🔁 Repeat: <b>{repeat.label(d.get('rep'))}</b>")

    def pub_kb():
        return kb([[pb("🚀 Post Now", "np:now"), pb("📅 Set Date & Time", "np:sch")],
                   [pb("➕ Add Button", "np:addbtn"), pb("🧹 Clear Buttons", "np:clrbtn")],
                   [pb("📝 Edit Text", "np:edit")], [pb("🔁 Repeat", "np:rep"), ib("cancel", "np:cancel")]])

    async def review(msg, state):
        await state.update_data(review=False); await state.set_state(None)
        d = await state.get_data()
        try:
            pm = await composer.send_post(msg.bot, owner_id, d.get("kind", "text"), d.get("file_id"),
                                          d.get("html", ""), d.get("buttons"), d.get("src"), use_copy=False)
            n = (d.get("html") or "").count("<tg-emoji")
            k = composer.kept_custom(pm) if n else None
            await state.update_data(emoji_ok=None if k is None else k >= n, has_prem=bool(n and await db.publishing_session(clone_id)))
            d = await state.get_data()
        except Exception as e:
            await msg.answer(f"⚠️ Preview failed: {esc(str(e)[:200])}")
        await msg.answer(pub_text(d), reply_markup=pub_kb())

    async def rep_menu(msg, current, state):
        token, url = webapp.create_rep(clone_id, (msg.chat.id, msg.message_id))
        await state.update_data(repeat_token=token)
        await put(msg, f"<b>🔁 Repeat</b>\n\nCurrent: <b>{current}</b>\n\nThe post repeats after each publish — works with both <b>Post Now</b> and <b>Set Date & Time</b>.",
                  kb([[pb("⏸ Off", "np:rep:off")],
                      [pb("Every hour", "np:rep:h1"), pb("Every 6 hours", "np:rep:h6")],
                      [pb("Every 12 hours", "np:rep:h12"), pb("Daily", "np:rep:d1")],
                      [pb("Weekly", "np:rep:w1")],
                      *([[wb("rep_custom", url)]] if config.BASE_URL else []),
                      [pb("⌨️ Type interval in chat", "np:rep:custom")],
                      [ib("back", "np:b:rev"), ib("cancel", "np:cancel")]]))

    @r.callback_query(F.data.startswith("np:b:"))
    async def np_back(c: CallbackQuery, state: FSMContext):
        """Back button: go one step back by editing the same message (nothing has to be restarted)."""
        to, d = c.data.split(":")[2], await state.get_data()
        if to != "sch" and d.get("picker") and not webapp._pending(d["picker"], clone_id):
            return await c.answer("Draft closed. Check Pending Posts.", show_alert=True)
        await discard_links(state)
        if to == "sch":
            await reset(state); await put(c.message, SCH_TEXT, sch_kb()); return await c.answer()
        if "kind" not in d:
            return await c.answer("Session expired — please start a new post.", show_alert=True)
        await c.answer()
        if to == "media": await ask_media(c.message, state, edit=True)
        elif to == "text": await ask_text(c.message, state, can_skip=d.get("kind") != "text", edit=True)
        elif to == "name": await ask_btn_name(c.message, state, edit=True)
        elif to == "rev":
            await state.set_state(None); await state.update_data(review=False)
            await put(c.message, pub_text(d), pub_kb())
        elif to == "rep":
            await state.set_state(None); await rep_menu(c.message, repeat.label(d.get("rep")), state)

    @r.callback_query(F.data == "sch:new")
    async def sch_new(c: CallbackQuery, state: FSMContext):
        await reset(state); await ask_media(c.message, state); await c.answer()

    @r.callback_query(F.data == "np:cancel")
    async def np_cancel(c: CallbackQuery, state: FSMContext):
        await reset(state); await close(c, "✖️ <b>Cancelled.</b>"); await c.answer()

    @r.callback_query(F.data == "np:skipmedia")
    async def np_skipmedia(c: CallbackQuery, state: FSMContext):
        await state.update_data(kind="text", file_id=None, html="", src=None, buttons=[], review=False)
        await close(c); await ask_text(c.message, state, can_skip=False); await c.answer()

    @r.message(New.media)
    async def np_media(m: Message, state: FSMContext):
        if m.photo: k, fid = "photo", m.photo[-1].file_id
        elif m.video: k, fid = "video", m.video.file_id
        elif m.animation: k, fid = "animation", m.animation.file_id
        elif m.document: k, fid = "document", m.document.file_id
        else: return await m.answer("⚠️ Please send a photo, video, GIF or file — or tap <b>Skip</b>.")
        await state.update_data(kind=k, file_id=fid, html=m.html_text if m.caption else "",
                                src=[m.chat.id, m.message_id] if m.caption else None, buttons=[], review=False)
        if m.caption: await ask_btn_name(m, state)                 # caption is used as the post text
        else: await ask_text(m, state, can_skip=True)

    @r.message(New.text)
    async def np_text(m: Message, state: FSMContext):
        if not m.text: return await m.answer("⚠️ Please send the text as a regular message.")
        kind0 = (await state.get_data()).get("kind")
        await state.update_data(html=m.html_text, src=[m.chat.id, m.message_id] if kind0 in (None, "text") else None)
        if (await state.get_data()).get("review"): return await review(m, state)
        await ask_btn_name(m, state)

    @r.callback_query(F.data == "np:skiptext")
    async def np_skiptext(c: CallbackQuery, state: FSMContext):
        d = await state.get_data()
        if d.get("kind") in (None, "text"): return await c.answer("A text-only post needs some text.", show_alert=True)
        await state.update_data(html="", src=None); await close(c)
        if d.get("review"): await review(c.message, state)
        else: await ask_btn_name(c.message, state)
        await c.answer()

    @r.message(New.btn_name)
    async def np_btn_name(m: Message, state: FSMContext):
        v = (m.text or "").strip()
        if not v: return await m.answer("⚠️ Please send the button name as text.")
        if "|" in v:
            name, url = [x.strip() for x in v.split("|", 1)]
            u = norm_url(url)
            if not name or not u: return await m.answer("⚠️ Use this format: <code>Button name | https://link</code>")
            await state.update_data(b_name=name[:64], b_url=u); return await ask_color(m, state)
        await state.update_data(b_name=v[:64]); await state.set_state(New.btn_url)
        await m.answer("<b>🔗 Button link</b>\nSend the link for this button (it must start with <code>https://</code>).", reply_markup=kb([[ib("back", "np:b:name"), ib("cancel", "np:cancel")]]))

    @r.message(New.btn_url)
    async def np_btn_url(m: Message, state: FSMContext):
        u = norm_url(m.text)
        if not u: return await m.answer("⚠️ That link isn't valid. Please send a link starting with <code>https://</code>.")
        await state.update_data(b_url=u); await ask_color(m, state)

    @r.callback_query(F.data.startswith("np:col:"))
    async def np_col(c: CallbackQuery, state: FSMContext):
        d = await state.get_data()
        if not d.get("b_name") or not d.get("b_url"):
            return await c.answer("Session expired — please start a new post.", show_alert=True)
        st = c.data.split(":")[2]
        btns = list(d.get("buttons") or []) + [{"text": d["b_name"], "url": d["b_url"], "style": None if st == "none" else st}]
        await state.update_data(buttons=btns, b_name=None, b_url=None)
        await safe_edit(c, f"✅ <b>Button added</b>  ·  {len(btns)} on this post",
                        kb([[pb("➕ Add another button", "np:more")], [pb("✅ Done", "np:nobtn")]]))
        await c.answer()

    @r.callback_query(F.data.in_({"np:more", "np:addbtn"}))
    async def np_more(c: CallbackQuery, state: FSMContext):
        if "kind" not in await state.get_data(): return await c.answer("Session expired — please start a new post.", show_alert=True)
        await close(c); await ask_btn_name(c.message, state, back="np:b:rev"); await c.answer()

    @r.callback_query(F.data == "np:nobtn")
    async def np_nobtn(c: CallbackQuery, state: FSMContext):
        if "kind" not in await state.get_data(): return await c.answer("Session expired — please start a new post.", show_alert=True)
        await close(c); await review(c.message, state); await c.answer()

    @r.callback_query(F.data == "np:clrbtn")
    async def np_clrbtn(c: CallbackQuery, state: FSMContext):
        if "kind" not in await state.get_data(): return await c.answer("Session expired — please start a new post.", show_alert=True)
        await state.update_data(buttons=[]); await close(c); await review(c.message, state); await c.answer()

    @r.callback_query(F.data == "np:edit")
    async def np_edit(c: CallbackQuery, state: FSMContext):
        d = await state.get_data()
        if "kind" not in d: return await c.answer("Session expired — please start a new post.", show_alert=True)
        await state.update_data(review=True); await close(c); await ask_text(c.message, state, can_skip=d["kind"] != "text"); await c.answer()

    @r.callback_query(F.data == "np:now")
    async def np_now(c: CallbackQuery, state: FSMContext, bot):
        d = await state.get_data(); ts = await db.list_targets(clone_id)
        if "kind" not in d: return await c.answer("Session expired — please start a new post.", show_alert=True)
        if not ts: return await c.answer("Please connect a Target Channel first.", show_alert=True)
        if d.get("picker"): return await c.answer("Use the latest post controls.", show_alert=True)
        if d.get("busy"): return await c.answer("Publishing in progress…")           # double-tap = double post
        await state.update_data(busy=True)
        menu = c.message.reply_markup
        await close(c, "⏳ <b>Publishing…</b>"); await c.answer()
        res = await composer.send_to_targets(bot, ts, d["kind"], d.get("file_id"), d.get("html", ""), d.get("buttons"), d.get("src"),
                                             await db.publishing_session(clone_id) if "<tg-emoji" in (d.get("html") or "") else None)
        good = [x for x in res if x[1]]
        if not good:
            await state.update_data(busy=False)                                    # menu wapas, taaki retry ho sake
            err = esc(str(res[0][2])[:200])
            try: await c.message.edit_text(f"❌ <b>Couldn't publish</b>\n{err}\n\nPlease try again:", reply_markup=menu)
            except Exception: pass
            return
        rep, extra, row = repeat.norm(d.get("rep")), "", None
        if rep:                                                                    # published now -> schedule the next runs
            try:
                nxt = repeat.next_run(datetime.now(timezone.utc), rep)
                row = await db.add_scheduled(clone_id, d["kind"], d.get("file_id"), d.get("html", ""), nxt.isoformat(),
                                             {"buttons": d.get("buttons") or [], "src": d.get("src")}, rep)
                extra = f"\n\n🔁 <b>Repeat:</b> {repeat.label(rep)}\n⏭ <b>Next run:</b> {nxt.astimezone(ZoneInfo(config.TZ)):%d-%m-%Y, %H:%M}"
            except Exception:
                log.exception("could not schedule repeat after Post Now")
                extra = "\n\n⚠️ Published, but the repeat could not be saved. Please try Set Date & Time."
        await reset(state)
        names = ", ".join(esc(t["title"] or str(t["chat_id"])) for t, _, _ in good)
        bad = "".join(f"\n⚠️ Not delivered to: {esc(t['title'] or str(t['chat_id']))}" for t, m_, _ in res if not m_)
        extra += composer.notes_text(res)
        await c.message.edit_text(f"✅ <b>Published</b>\n\n📤 {names}{bad}{extra}", reply_markup=composer.view_buttons(res))
        if row: await mgr.make_notice(clone_id, row)                               # live countdown for the next run

    def time_buttons(token):
        return kb([[pb("+10 min", f"when:{token}:10"), pb("+30 min", f"when:{token}:30"),
                    pb("+1 hour", f"when:{token}:60")],
                   [ib("back", "np:b:rev"), ib("cancel", "np:cancel")]])

    def time_prompt():
        example = datetime.now(ZoneInfo(config.TZ)) + timedelta(days=1)
        return (f"<b>Schedule in chat</b> · {esc(config.TZ)}\n\n"
                f"Send a 24-hour date and time in {FMT} format.\n"
                f"Example: <code>{example:%d-%m-%Y} 18:30</code>\n\n"
                "Or tap a shortcut below to schedule immediately.")

    async def begin_schedule(c: CallbackQuery, state: FSMContext, rep=None):
        d = await state.get_data()
        if "kind" not in d or d.get("picker"):
            return await c.answer("Open the latest post controls.", show_alert=True)
        if not await db.list_targets(clone_id):
            return await c.answer("Please connect a Target Channel first.", show_alert=True)
        await c.answer()
        item = {"kind": d["kind"], "file_id": d.get("file_id"), "html": d.get("html", ""),
                "override": {"buttons": d.get("buttons") or [], "src": d.get("src")}}
        if rep:
            item["repeat_rule"] = rep
        msg = c.message
        token, url = webapp.create(clone_id, [item], (msg.chat.id, msg.message_id))
        await state.update_data(picker=token, rep=rep)
        if not config.BASE_URL:
            await state.set_state(Sched.when)
            return await put(msg, time_prompt(), time_buttons(token))
        await state.set_state(None)
        await put(msg, "<b>📅 Choose a time</b>\nUse the calendar or schedule directly in this chat.",
                  kb([[wb("a_pick", url)], [pb("💬 Schedule in chat", f"when:{token}:type")],
                      [ib("back", "np:b:rev"), ib("cancel", "np:cancel")]]))

    async def commit_time(msg, state, token, dt):
        if dt <= datetime.now(ZoneInfo(config.TZ)):
            return await msg.answer("Choose a time in the future.")
        try:
            await webapp.save_schedule(clone_id, token, [dt.strftime(webapp.FMT)], chat=True)
        except webapp.Deny as e:
            if e.status == 410:
                await reset(state)
            return await msg.answer(esc(e.msg))
        await reset(state)
        await msg.answer(f"✅ Scheduled for <b>{dt:%d-%m-%Y %H:%M}</b> · {esc(config.TZ)}",
                         reply_markup=main_kb())

    @r.callback_query(F.data.startswith("when:"))
    async def chat_time(c: CallbackQuery, state: FSMContext):
        _, token, action = c.data.split(":")
        if token != (await state.get_data()).get("picker") or not webapp._pending(token, clone_id):
            return await c.answer("Draft closed. Check Pending Posts.", show_alert=True)
        if action == "type":
            await c.answer()
            await state.set_state(Sched.when)
            return await put(c.message, time_prompt(), time_buttons(token))
        if action not in ("10", "30", "60"):
            return await c.answer("Invalid shortcut.")
        await c.answer()
        now = datetime.now(ZoneInfo(config.TZ))
        dt = (now + timedelta(minutes=int(action), seconds=59)).replace(second=0, microsecond=0)
        await commit_time(c.message, state, token, dt)

    @r.callback_query(F.data == "np:sch")
    async def np_sch(c: CallbackQuery, state: FSMContext):
        await begin_schedule(c, state, (await state.get_data()).get("rep"))

    @r.callback_query(F.data == "np:rep")
    async def np_rep(c: CallbackQuery, state: FSMContext):
        d = await state.get_data()
        if "kind" not in d:
            return await c.answer("Session expired — please start a new post.", show_alert=True)
        await rep_menu(c.message, repeat.label(d.get("rep")), state)
        await c.answer()

    @r.callback_query(F.data.startswith("np:rep:"))
    async def np_rep_pick(c: CallbackQuery, state: FSMContext):
        code = c.data.split(":")[2]
        if "kind" not in await state.get_data():
            return await c.answer("Session expired — please start a new post.", show_alert=True)
        await discard_links(state)
        if code == "custom":
            await state.set_state(Sched.hours)
            await put(c.message, REP_ASK, kb([[ib("back", "np:b:rep"), ib("cancel", "np:cancel")]]))
            return await c.answer()
        if code not in REPS:
            return await c.answer("Invalid repeat option.", show_alert=True)
        rep = REPS[code]
        await state.update_data(rep=rep)
        await c.answer("Repeat updated." if rep else "Repeat turned off.")
        await state.set_state(None)
        await put(c.message, pub_text(await state.get_data()), pub_kb())     # back to review: choose Post Now or Set Date & Time

    @r.message(Sched.hours)
    async def sch_repeat_custom(m: Message, state: FSMContext):
        try:
            rep = repeat.parse(m.text)
        except ValueError as e:
            return await m.answer(str(e), reply_markup=kb([[ib("back", "np:b:rep"), ib("cancel", "np:cancel")]]))
        await state.update_data(rep=rep)
        d = await state.get_data()
        if "kind" not in d:
            await reset(state); return await m.answer("Session expired — please start a new post.", reply_markup=main_kb())
        await state.set_state(None)
        await m.answer(f"🔁 Repeat set to <b>{repeat.label(rep)}</b>.")
        await m.answer(pub_text(d), reply_markup=pub_kb())

    async def apply_rep(bot, chat_id, msg_id, rep, token):
        """Called by the repeat Mini App: save the custom interval and return the chat to the review step."""
        from aiogram.fsm.storage.base import StorageKey
        ctx = FSMContext(storage=dp.storage, key=StorageKey(bot_id=bot.id, chat_id=chat_id, user_id=owner_id))
        data = await ctx.get_data()
        if "kind" not in data or data.get("repeat_token") != token:
            return False
        await ctx.update_data(rep=rep, repeat_token=None); await ctx.set_state(None)
        text = pub_text(await ctx.get_data())
        try: await bot.edit_message_text(text, chat_id=chat_id, message_id=msg_id, reply_markup=pub_kb())
        except Exception: await bot.send_message(chat_id, text, reply_markup=pub_kb())
        return True
    dp.apply_rep = apply_rep

    @r.message(Sched.when)
    @r.message(Sched.edit)
    async def sch_when(m: Message, state: FSMContext):
        tz = ZoneInfo(config.TZ)
        try:
            dt = datetime.strptime((m.text or "").strip(), "%d-%m-%Y %H:%M").replace(tzinfo=tz)
        except ValueError:
            return await m.answer(f"Use {FMT} with a 24-hour clock ({esc(config.TZ)}).")
        if dt <= datetime.now(tz):
            return await m.answer("Please choose a time in the future.")
        d = await state.get_data()
        if await state.get_state() == Sched.edit.state:
            changed = await db.update_post_time(clone_id, d["edit_id"], dt.astimezone(timezone.utc).isoformat())
            await reset(state)
            if not changed:
                return await m.answer("This post is no longer pending.")
            return await m.answer(f"✅ Updated to <b>{dt:%d-%m-%Y %H:%M}</b> · {esc(config.TZ)}")
        await commit_time(m, state, d.get("picker"), dt)

    @r.callback_query(F.data == "sch:list")
    @r.callback_query(F.data.startswith("sch:list:"))
    async def sch_list(c: CallbackQuery, state: FSMContext):
        ps = [p for p in await db.pending_posts(clone_id) if p["kind"] != "source"]
        if await state.get_state() == Sched.edit.state:
            await reset(state)
        await c.answer()
        page = min(int(c.data.split(":")[2]) if c.data.count(":") == 2 else 0, max(0, (len(ps)-1)//6))
        lines = [f"<b>Pending posts · {len(ps)}</b>\n{esc(config.TZ)}"]
        rows = []
        for i, post in enumerate(ps[page*6:page*6+6], 1):
            local = db.parse_ts(post["run_at"]).astimezone(ZoneInfo(config.TZ))
            lines.append(f"<b>{i}. {local:%d %b %Y · %H:%M}</b>\n{esc(webapp._label(post))}")
            rows.append([pb(f"✏️ Edit {i}", f"sch:edit:{post['id']}"), pb(f"🗑 Cancel {i}", f"sch:ask:{post['id']}")])
        nav = []
        if page: nav.append(ib("prev", f"sch:list:{page-1}"))
        if (page+1)*6 < len(ps): nav.append(ib("next", f"sch:list:{page+1}"))
        if nav: rows.append(nav)
        rows.append([ib("back", "np:b:sch")])
        await put(c.message, "\n\n".join(lines), kb(rows))

    @r.callback_query(F.data.startswith("sch:edit:"))
    async def edit_time(c: CallbackQuery, state: FSMContext):
        await reset(state)
        await state.update_data(edit_id=int(c.data.split(":")[2]))
        await state.set_state(Sched.edit)
        await c.answer()
        await put(c.message, f"Send the new time in {FMT} format ({esc(config.TZ)}).",
                  kb([[ib("back", "sch:list")]]))

    @r.callback_query(F.data.startswith("sch:ask:"))
    async def confirm_delete(c: CallbackQuery):
        await c.answer()
        pid = int(c.data.split(":")[2])
        post = next((x for x in await db.pending_posts(clone_id) if x["id"] == pid), None)
        if not post:
            return await put(c.message, "This post is no longer pending.", kb([[ib("back", "sch:list")]]))
        await put(c.message, f"Cancel this post and any future repeats?\n\n{esc(webapp._label(post))}",
                  kb([[pb("Yes, cancel", f"sch:del:{pid}"), ib("back", "sch:list")]]))

    @r.callback_query(F.data.startswith("sch:del:"))
    async def sch_del(c: CallbackQuery):
        removed = await db.delete_posts(clone_id, [int(c.data.split(":")[2])])
        await c.answer()
        await close(c, "🗑 <b>Post cancelled.</b>" if removed else "This post is no longer pending.")
        if removed and removed[0].get("notice_msg") and removed[0]["notice_msg"] != c.message.message_id:
            try:
                await c.bot.edit_message_text("🗑 Post cancelled.", chat_id=owner_id, message_id=removed[0]["notice_msg"], reply_markup=None)
            except TelegramBadRequest:
                pass

    # Existing personal connections can be disconnected. Never collect Telegram login codes or passwords in chat.
    async def prem_show(target):
        info = await db.session_info(clone_id)
        text = ("Your existing Premium connection is linked." if info else "No Premium connection is linked.")
        await target.answer(text + " Never send a login code or 2FA password to a bot.",
                            reply_markup=kb([[pb("Remove login", "pm:rm")]]) if info else None)

    @r.message(Command("premium"))
    async def prem_cmd(m: Message, state: FSMContext):
        await reset(state); await prem_show(m)

    @r.message(Command("premiumtest"))
    async def prem_test(m: Message, state: FSMContext):
        """Self-check: why do premium emoji not go out from the user's account?"""
        await reset(state)
        out = ["🔎 <b>Premium emoji check</b>"]
        out.append(("✅" if (config.API_ID and config.API_HASH) else "❌") + " Server has API_ID / API_HASH" +
                   ("" if (config.API_ID and config.API_HASH) else " — admin must set them in Render env"))
        sess = await db.get_session(clone_id)
        out.append(("✅" if sess else "❌") + " Login saved for THIS bot" + ("" if sess else ""))
        if sess and config.API_ID and config.API_HASH:
            try:
                c = await userpost._get_client(sess)
                me = await c.get_me()
                out.append(f"✅ Login works: <code>{esc(me.first_name or '')}</code> (id <code>{me.id}</code>)")
                out.append(("✅" if getattr(me, "premium", False) else "❌") + " Account has Telegram Premium")
                for t in await db.list_targets(clone_id):
                    name = esc(t.get("title") or str(t["chat_id"]))
                    try:
                        ent = await userpost._entity(c, t["chat_id"])
                        p = await c.get_permissions(ent, me)
                        ok = bool(p and (p.is_creator or (p.is_admin and getattr(p, "post_messages", True) is not False)))
                        out.append(("✅" if ok else "❌") + f" <b>{name}</b>: your account " + ("is admin and can post" if ok else
                                   "is NOT an admin with Post messages — add THIS account as admin"))
                    except Exception as e:
                        out.append(f"❌ <b>{name}</b>: your account can't see this channel ({esc(type(e).__name__)}) — add this account as admin")
            except Exception as e:
                out.append(f"❌ Login problem: <code>{esc(type(e).__name__)}: {esc(str(e)[:150])}</code> — check /premium")
        out.append("\nIf everything is ✅ and it still fails, send a screenshot of the <b>Published</b> message.")
        await m.answer("\n".join(out))

    @r.callback_query(F.data == "pm:menu")
    async def prem_menu(c: CallbackQuery, state: FSMContext):
        await reset(state); await prem_show(c.message); await c.answer()

    @r.callback_query(F.data == "pm:rm")
    async def prem_rm(c: CallbackQuery, state: FSMContext):
        sess = await db.get_session(clone_id)
        await db.del_session(clone_id)
        if sess: await userpost.forget(sess)
        await reset(state)
        await put(c.message, "🗑 <b>Login removed.</b> Check Telegram Settings → Devices to confirm the session is closed.", None)
        await c.answer("Removed.")

    @r.callback_query(F.data.startswith("pm:"))
    async def old_login(c: CallbackQuery):
        await c.answer("In-chat login is disabled. Use /premium to manage an existing connection.", show_alert=True)

    # Koi bhi anjaan message -> menu dikha do
    @r.message(~F.text.startswith("/"))
    async def fallback(m: Message, state: FSMContext):
        if await state.get_state() is None:
            await m.answer("Please use the menu below to continue.", reply_markup=main_kb())

    dp.include_router(r)
    return dp
