"""Scalable clone manager: one shared webhook endpoint for all clone bots.

No per-clone polling tasks. Clone dispatchers are created lazily on first update,
which keeps thousands of inactive clones cheap in RAM.
"""
import asyncio, contextlib, hmac, logging, time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramRetryAfter, TelegramUnauthorizedError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import appcfg, clone, composer, config, db, forcejoin, repeat, ui
from html import escape as html_esc

log = logging.getLogger("manager")
ALLOWED_UPDATES = ["message", "callback_query", "my_chat_member", "channel_post"]   # my_chat_member = bot ko channel me admin banane/hatane ka event


class CloneManager:
    def __init__(self):
        self.bots = {}                 # root clone id -> Bot
        self.routes = {}               # root id -> {row, owner, members}
        self.member_of = {}            # member id -> parent id
        self._locks = {}
        self.manual_seen = {}          # (clone id, chat id) -> until: channel just connected by hand -> no 'auto-connected' message
        self.master_bot = None
        self.webhook_ready = False
        self._session = None
        self._premium_by_bot = {}
        self._webhook_sem = asyncio.Semaphore(10)
        self._seen_chats = {}          # (root id, chat id) -> next allowed check time (channel_post detect)

    @property
    def webhook_base(self):
        return f"{config.BASE_URL}/telegram/webhook" if config.BASE_URL else None

    async def _get_bot(self, row):
        cid = row["id"] if not row.get("parent_id") else row["parent_id"]
        bot = self.bots.get(cid)
        if bot:
            return bot
        if self._session is None:
            self._session = AiohttpSession()
            self._session.middleware(ui.IconMiddleware(lambda b: self._premium_by_bot.get(int(b.token.split(":", 1)[0]), False)))
        root = row if not row.get("parent_id") else await db.get_clone(row["parent_id"])
        bot = Bot(token=db.dec(root["bot_token"]), session=self._session,
                  default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        premium = bool(root.get("premium"))
        self._premium_by_bot[int(bot.token.split(":", 1)[0])] = premium
        self.bots[cid] = bot
        return bot

    async def start_clone(self, row):
        """Register a root clone. Webhook is shared; no polling task is created."""
        if row.get("parent_id"):
            return await self._attach_member(row)
        cid = row["id"]
        if cid not in self.routes:
            self.routes[cid] = {"row": row, "owner": None, "members": {}}
        bot = await self._get_bot(row)
        await self._ensure_webhook(cid, bot, row)
        return bot

    async def _ensure_webhook(self, cid, bot, row):
        if not self.webhook_base:
            raise RuntimeError("BASE_URL is required for scalable webhook mode")
        url = f"{self.webhook_base}/{cid}"
        secret = row.get("token_hash") or db.thash(db.dec(row["bot_token"]))
        try:
            info = await bot.get_webhook_info()
            if info.url != url or info.last_error_message or set(info.allowed_updates or []) != set(ALLOWED_UPDATES):
                async with self._webhook_sem:
                    await bot.set_webhook(url=url, secret_token=secret,
                                          allowed_updates=ALLOWED_UPDATES,
                                          drop_pending_updates=False)
        except TelegramUnauthorizedError:
            await db.set_status(cid, "invalid")
            log.warning("clone %s has an invalid token", cid)
        except Exception:
            log.exception("webhook setup failed for clone %s", cid)

    def _owner_dp(self, cid):
        r = self.routes[cid]
        if r["owner"] is None:
            row = r["row"]
            r["owner"] = clone.build_dispatcher(cid, row["owner_id"], self)
        return r["owner"]

    async def _attach_member(self, row):
        pid, cid = row["parent_id"], row["id"]
        r = self.routes.get(pid)
        if not r:
            parent = await db.get_clone(pid)
            if not parent:
                return None
            await self.start_clone(parent)
            r = self.routes.get(pid)
        uid = row["owner_id"]
        if uid not in r["members"]:
            # Lazy: dispatcher only exists when that member actually sends an update.
            r["members"][uid] = {"cid": cid, "dp": None, "row": row}
            self.member_of[cid] = pid
        return r["members"][uid]

    def _member_dp(self, pid, uid):
        entry = self.routes[pid]["members"][uid]
        if entry["dp"] is None:
            entry["dp"] = clone.build_dispatcher(entry["cid"], uid, self)
        return entry["dp"]

    def dispatcher_for(self, row):
        """Dispatcher of a clone row (owner or member), or None if it is not loaded."""
        pid = row.get("parent_id")
        if not pid:
            return self._owner_dp(row["id"]) if row["id"] in self.routes else None
        r = self.routes.get(pid)
        if r and row["owner_id"] in r["members"]:
            return self._member_dp(pid, row["owner_id"])
        return None

    # ================= auto-detect: bot channel me admin bana -> target set =================
    @staticmethod
    def _chan_label(title, username):
        name = html_esc(title or "Channel")
        return f"<b>{name}</b>\n🔗 <b>@{html_esc(username)}</b>" if username else f"<b>{name}</b>\n🔒 Private channel (no public @username)"

    async def _on_bot_status(self, pid, bot, mcm):
        """Bot ko kisi channel me admin banaya/hataya gaya. Jisne kiya (mcm.from_user) uska target auto set/remove."""
        chat, user = mcm.chat, mcm.from_user
        r = self.routes.get(pid)
        log.info("AUTODETECT my_chat_member bot=%s chat=%s type=%s by=%s new_status=%s", pid, chat.id, chat.type,
                 getattr(user, "id", None), getattr(mcm.new_chat_member, "status", None))
        if chat.type != "channel" or not r or not user or user.is_bot:
            return None
        import master
        if user.id in master.banned and user.id not in config.ADMIN_IDS:
            return None
        new = mcm.new_chat_member
        st = str(getattr(new.status, "value", new.status))
        can_post = st == "creator" or (st == "administrator" and getattr(new, "can_post_messages", None) is not False)

        if can_post:
            # Never assign another admin's channel to the operator of a shared bot.
            uid = user.id
            if uid == r["row"]["owner_id"]:
                cid = pid
            else:
                row = await db.get_member(pid, uid)
                if not row or row.get("status") != "active":
                    return None
                await self._attach_member(row)
                cid = row["id"]
            if clone.can_publish(await bot.get_chat_member(chat.id, uid)):
                await self._connect_channel(bot, cid, uid, chat)
            return None

        # bot admin nahi raha (removed / kicked / post permission gayi) -> is bot ke jin users ne ye channel jode the unse hata do
        for t in await db.targets_by_chat(chat.id):
            c = await db.get_clone(t["clone_id"])
            if not c or (c.get("parent_id") or c["id"]) != pid:
                continue
            await db.del_target(c["id"], t["id"])
            with contextlib.suppress(Exception):
                await bot.send_message(c["owner_id"], f"⚠️ <b>Channel disconnected</b>\n\n📢 {self._chan_label(chat.title, chat.username)}\n\n"
                                                      "I am no longer an admin with permission to post there, so it was removed from your targets. "
                                                      "Make me admin again and it will reconnect automatically.")
        return None

    async def _connect_channel(self, bot, cid, uid, chat):
        ts = await db.list_targets(cid)
        already = any(t["chat_id"] == chat.id for t in ts)
        quiet = self.manual_seen.get((cid, chat.id), 0) > time.time()
        if not already and len(ts) >= appcfg.get("max_targets"):
            with contextlib.suppress(Exception):
                await bot.send_message(uid, f"<b>⚠️ Limit reached</b>\nI found {self._chan_label(chat.title, chat.username)}\n"
                                            f"but you can connect up to <b>{appcfg.get('max_targets')}</b> channels. Remove one in <b>Target Channel</b> to add it.")
            return
        await db.add_target(cid, chat.id, chat.title, chat.username)
        if not already and not quiet:
            with contextlib.suppress(Exception):
                await bot.send_message(uid, f"✅ <b>Channel auto-connected</b>\n\n📢 {self._chan_label(chat.title, chat.username)}\n\n"
                                            "All posts will be published here. Open <b>Target Channel</b> to manage your channels.")

    async def _on_channel_post(self, pid, bot, post):
        """Bot pehle se admin tha: channel me koi bhi post aate hi admins me se is bot ke users dhoondh kar channel connect karo."""
        chat = post.chat
        key = (pid, chat.id)
        r = self.routes.get(pid)
        if chat.type != "channel" or not r or self._seen_chats.get(key, 0) > time.time():
            return None
        self._seen_chats[key] = time.time() + 30            # chhota cooldown; connect ho gaya to neeche lamba ho jata hai
        for t in await db.targets_by_chat(chat.id):          # channel is already connected for this bot -> nothing to announce
            c = await db.get_clone(t["clone_id"])
            if c and (c.get("parent_id") or c["id"]) == pid:
                self._seen_chats[key] = time.time() + 86400
                return None
        try:
            admins = await bot.get_chat_administrators(chat.id)
        except Exception as e:
            log.warning("AUTODETECT get_chat_administrators(%s) failed: %s", chat.id, e); return None
        import master
        hit = 0
        log.info("AUTODETECT channel_post bot=%s chat=%s admins=%s", pid, chat.id, [a.user.id for a in admins])
        for a in admins:
            u = a.user
            if not clone.can_publish(a) or u.is_bot or (u.id in master.banned and u.id not in config.ADMIN_IDS):
                continue
            if u.id == r["row"]["owner_id"]:
                cid = pid
            else:
                row = await db.get_member(pid, u.id)          # sirf wahi jo bot use kar chuke hain
                if not row or row.get("status") != "active":
                    continue
                cid = row["id"]
            await self._connect_channel(bot, cid, u.id, chat); hit += 1
        self._seen_chats[key] = time.time() + (600 if hit else 120)
        return None

    async def _route(self, pid, bot, update):
        if update.my_chat_member:
            return await self._on_bot_status(pid, bot, update.my_chat_member)
        if update.channel_post:
            return await self._on_channel_post(pid, bot, update.channel_post)
        r = self.routes.get(pid)
        ev = update.message or update.callback_query
        user = getattr(ev, "from_user", None)
        if not r or not user or user.is_bot:
            return None
        import master
        if user.id in master.banned and user.id not in config.ADMIN_IDS:
            return None
        chat = update.message.chat if update.message else (update.callback_query.message.chat if update.callback_query and update.callback_query.message else None)
        if not chat or chat.type != "private":
            return None
        cb = update.callback_query
        if cb and cb.data == "fj:check":
            await forcejoin.handle_check(bot, self.master_bot, cb); return None
        res = await forcejoin.gate(self.master_bot, user.id)
        if res:
            with contextlib.suppress(Exception): await bot.send_message(chat.id, res[0], reply_markup=res[1])
            if cb:
                with contextlib.suppress(Exception): await cb.answer()
            return None
        if user.id == r["row"]["owner_id"]:
            return await self._owner_dp(pid).feed_update(bot, update)

        hit = r["members"].get(user.id)
        if not hit:
            lock = self._locks.setdefault((pid, user.id), asyncio.Lock())
            async with lock:
                hit = r["members"].get(user.id)
                if not hit:
                    row = await db.get_member(pid, user.id)
                    if not row:
                        row = await db.add_member(r["row"], user.id, bool(getattr(user, "is_premium", False)))
                        with contextlib.suppress(Exception): await db.upsert_user(user)
                    if row.get("status") != "active":
                        return None
                    hit = await self._attach_member(row)
            if not hit:
                return None
        return await self._member_dp(pid, user.id).feed_update(bot, update)

    async def webhook_handler(self, request):
        """Single HTTP endpoint receives updates for every clone bot."""
        try:
            cid = int(request.match_info["cid"])
        except (TypeError, ValueError):
            from aiohttp import web
            return web.Response(status=404)
        r = self.routes.get(cid)
        if not r:
            row = await db.get_clone(cid)
            if not row or row.get("parent_id") or row.get("status") != "active":
                from aiohttp import web
                return web.Response(status=404)
            await self.start_clone(row)
            r = self.routes.get(cid)
        secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        expected = r["row"].get("token_hash") or db.thash(db.dec(r["row"]["bot_token"]))
        if not hmac.compare_digest(secret.encode(), str(expected).encode()):
            from aiohttp import web
            return web.Response(status=403)
        try:
            from aiogram.types import Update
            update = Update.model_validate(await request.json(), context={"bot": self.bots[cid]})
            await self._route(cid, self.bots[cid], update)
            from aiohttp import web
            return web.Response(text="ok")
        except Exception:
            log.exception("webhook update failed for clone %s", cid)
            from aiohttp import web
            # Telegram retries non-2xx; returning 200 avoids retry storms for bad updates.
            return web.Response(text="ok")

    async def stop_clone(self, cid):
        pid = self.member_of.pop(cid, None)
        if pid is not None:
            r = self.routes.get(pid)
            if r:
                for u, e in list(r["members"].items()):
                    if e["cid"] == cid:
                        r["members"].pop(u, None)
            return
        r = self.routes.pop(cid, None)
        if not r:
            return
        for e in list(r["members"].values()):
            self.member_of.pop(e["cid"], None)
        for member, parent in list(self.member_of.items()):
            if parent == cid: self.member_of.pop(member, None)
        bot = self.bots.pop(cid, None)
        if bot:
            with contextlib.suppress(Exception): await bot.delete_webhook(drop_pending_updates=False)
            with contextlib.suppress(Exception): self._premium_by_bot.pop(int(bot.token.split(":", 1)[0]), None)

    async def close(self):
        # Telegram retains the webhooks between deploys. Only an explicit pause/delete removes one.
        self.routes.clear()
        self.bots.clear()
        self.member_of.clear()
        if self._session:
            with contextlib.suppress(Exception): await self._session.close()
            self._session = None

    async def bot_for(self, cid, row=None):
        """Restore member routing from the DB even if the member has not opened chat since restart."""
        if row is None:
            root = self.member_of.get(cid, cid)
            if root in self.bots:
                return self.bots[root]
            row = await db.get_clone(cid)
        if not row or row.get("status") != "active":
            return None
        pid = row.get("parent_id")
        if pid and pid in self.bots:
            self.member_of[cid] = pid
        return self.bots.get(pid or cid)

    async def notify_owner(self, cid, text, markup=None):
        row = await db.get_clone(cid)
        bot = await self.bot_for(cid, row)
        if bot and row:
            with contextlib.suppress(Exception): await bot.send_message(row["owner_id"], text, reply_markup=markup)

    @staticmethod
    def _left(sec):
        sec = int(sec)
        if sec <= 0: return "🚀 Publishing now…"
        d, h, m_, s = sec // 86400, sec % 86400 // 3600, sec % 3600 // 60, sec % 60
        if d: return f"{d}d {h}h {m_}m"
        if h: return f"{h}h {m_}m"
        return f"{m_}m {s:02d}s" if m_ else f"{s}s"

    @staticmethod
    async def _titles(cid):
        ts = await db.list_targets(cid)
        return ", ".join(t["title"] or str(t["chat_id"]) for t in ts) or None

    def render_notice(self, p, title):
        run_at = db.parse_ts(p["run_at"]); tz = ZoneInfo(config.TZ)
        left = (run_at - datetime.now(timezone.utc)).total_seconds()
        text = ("<b>⏳ Scheduled post</b>\n\n"
                f"📤 <b>Channels:</b> {html_esc(title or '—')}\n"
                f"🗓 <b>Publishes:</b> {run_at.astimezone(tz):%d-%m-%Y, %H:%M}\n"
                f"⏱ <b>Time left:</b> {self._left(left)}" + (f"\n🔁 <b>Repeat:</b> {repeat.label(p.get('repeat_rule'))}" if p.get("repeat_rule") else ""))
        return text, InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🗑 Cancel post", callback_data=f"sch:del:{p['id']}")]])

    async def make_notice(self, cid, p, msg=None):
        crow = await db.get_clone(cid)
        bot = await self.bot_for(cid, crow)
        if not bot or not crow: return
        text, mk = self.render_notice(p, await self._titles(cid))
        try:
            chat = mid = None
            if msg:
                try:
                    await bot.edit_message_text(text, chat_id=msg[0], message_id=msg[1], reply_markup=mk); chat, mid = msg
                except Exception: pass
            if mid is None:
                sent = await bot.send_message(crow["owner_id"], text, reply_markup=mk); chat, mid = sent.chat.id, sent.message_id
            await db.set_notice(p["id"], chat, mid)
        except Exception:
            log.exception("could not create countdown message for post %s", p["id"])

    async def ticker(self):
        last = {}
        while True:
            try:
                titles, alive = {}, set()
                for p in await db.notice_posts():
                    alive.add(p["id"])
                    bot = await self.bot_for(p["clone_id"])
                    if not bot: continue
                    if p["clone_id"] not in titles:
                        titles[p["clone_id"]] = await self._titles(p["clone_id"])
                    text, mk = self.render_notice(p, titles[p["clone_id"]])
                    if last.get(p["id"]) == text: continue
                    last[p["id"]] = text
                    try:
                        await bot.edit_message_text(text, chat_id=p["notice_chat"], message_id=p["notice_msg"], reply_markup=mk)
                    except TelegramRetryAfter:
                        last.pop(p["id"], None)
                    except Exception:
                        pass
                for pid in list(last):
                    if pid not in alive: last.pop(pid, None)
            except Exception:
                log.exception("ticker loop")
            await asyncio.sleep(15)

    async def _revive_repeats(self):
        """One-time rescue at start: repeating posts that the old logic left sent=true (dead chain) run again."""
        try:
            now = datetime.now(timezone.utc)
            for p in await db.stuck_repeats():
                rep = repeat.norm(p.get("repeat_rule"))
                if not rep: continue
                nxt = repeat.next_run(db.parse_ts(p["run_at"]), rep, now)
                await db.reschedule_repeat(p["id"], nxt.isoformat())
                await self.make_notice(p["clone_id"], dict(p, run_at=nxt.isoformat()),
                                       (p.get("notice_chat"), p.get("notice_msg")) if p.get("notice_msg") else None)
                log.info("revived repeating post %s, next run %s", p["id"], nxt)
        except Exception:
            log.exception("revive repeats")

    async def _publish_due(self, p, now_dt, now_iso, fails):
        rep = repeat.norm(p.get("repeat_rule"))
        ts = await db.list_targets(p["clone_id"])
        bot = await self.bot_for(p["clone_id"])
        if not bot or not ts:
            return
        sess = None
        if "<tg-emoji" in (p.get("html") or ""):
            sess = await db.publishing_session(p["clone_id"])
        tz = ZoneInfo(config.TZ)
        nxt = None
        if rep:
            # Repeating post: move it to its next occurrence FIRST (atomic claim). Even if sending fails or the
            # server restarts right now, the next run is already saved -> the repeat can never stop.
            nxt = repeat.next_run(db.parse_ts(p["run_at"]), rep, now_dt)
            if not await db.advance_repeat(p["id"], nxt.isoformat(), now_iso): return
        elif not await db.claim_scheduled(p["id"], now_iso):
            return
        ov = p.get("override") or {}
        buttons, src = ov.get("buttons", []), ov.get("src")
        send = lambda: composer.send_to_targets(bot, ts, p["kind"], p.get("file_id"), p.get("html") or "", buttons, src, sess)
        res = await send()
        good = [x for x in res if x[1]]
        if not good and rep:                                   # repeating: retry a couple of times right away
            for _ in range(2):
                await asyncio.sleep(3)
                res = await send(); good = [x for x in res if x[1]]
                if good: break
        notice = (p.get("notice_chat"), p.get("notice_msg")) if p.get("notice_msg") else None
        if not good:
            if rep:                                            # this run is lost, but the chain continues
                await self.make_notice(p["clone_id"], dict(p, run_at=nxt.isoformat()), notice)
                await self.notify_owner(p["clone_id"], "❌ <b>A repeating post could not be published this time</b>\n"
                    "Please make sure this bot is still an administrator of your target channels.\n\n"
                    f"🔁 <b>Next try:</b> {nxt.astimezone(tz):%d-%m-%Y, %H:%M}")
                return
            fails[p["id"]] = fails.get(p["id"], 0) + 1
            if fails[p["id"]] < 3:
                await db.unclaim_scheduled(p["id"])
            else:
                fails.pop(p["id"], None)
                await self._finish_notice(bot, p, "❌ <b>Publishing failed</b>\nThe post could not be delivered after 3 attempts.")
                await self.notify_owner(p["clone_id"], "❌ <b>A scheduled post could not be published</b>\nWe tried 3 times. Please make sure this bot is still an administrator of your target channels.")
            return
        fails.pop(p["id"], None)
        title = ", ".join(html_esc(t["title"] or str(t["chat_id"])) for t, _, _ in good)
        bad = "".join(f"\n⚠️ Not delivered to: {html_esc(t['title'] or str(t['chat_id']))}" for t, m_, _ in res if not m_)
        bad += composer.notes_text(res)
        if rep:
            await self.make_notice(p["clone_id"], dict(p, run_at=nxt.isoformat()), notice)
            msg = f"✅ <b>Scheduled post published</b>\n\n📤 {title}{bad}\n\n🔁 <b>Next run:</b> {nxt.astimezone(tz):%d-%m-%Y, %H:%M:%S}"
        else:
            await self._finish_notice(bot, p, f"✅ <b>Published</b>\n\n📤 {title}\n🕒 {datetime.now(tz):%d-%m-%Y, %H:%M}{bad}")
            msg = f"✅ <b>Scheduled post published</b>\n\n📤 {title}{bad}"
        if not rep or repeat.seconds(rep) >= 300:             # very short repeats: no owner message on every run
            await self.notify_owner(p["clone_id"], msg, composer.view_buttons(res))

    async def _run_due(self, posts, fails):
        # Preserve order for one account, while allowing independent users to progress.
        groups = {}
        for p in posts:
            groups.setdefault(p["clone_id"], []).append(p)
        limit = asyncio.Semaphore(8)

        async def publish_group(group):
            for p in group:
                async with limit:
                    try:
                        now = datetime.now(timezone.utc)
                        await self._publish_due(p, now, now.isoformat(), fails)
                    except Exception:
                        log.exception("Could not publish scheduled post %s", p.get("id"))
        await asyncio.gather(*(publish_group(g) for g in groups.values()))

    async def scheduler(self):
        fails = {}
        await self._revive_repeats()
        while True:
            try:
                due = await db.due_posts(datetime.now(timezone.utc).isoformat())
                await self._run_due(due, fails)
            except Exception:
                log.exception("scheduler loop")
            await asyncio.sleep(3)

    async def _finish_notice(self, bot, p, text):
        if p.get("notice_chat") and p.get("notice_msg"):
            with contextlib.suppress(Exception):
                await bot.edit_message_text(text, chat_id=p["notice_chat"], message_id=p["notice_msg"], reply_markup=None)
