"""Offline tests. Uses synthetic credentials and stubs all Telegram and database I/O."""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib, hmac, json, os, time, unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode
from zoneinfo import ZoneInfo
from cryptography.fernet import Fernet
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from aiogram import Bot
from aiogram.types import Update
from aiogram.utils.web_app import check_webapp_signature

TOKEN = "12345678:OFFLINE_ONLY_FOR_LOCAL_TESTS"
os.environ.update(MASTER_BOT_TOKEN=TOKEN, ENCRYPT_KEY=Fernet.generate_key().decode(),
                  SUPABASE_URL="https://offline.invalid", SUPABASE_KEY="dummy",
                  BASE_URL="https://mini.invalid", TZ_NAME="Asia/Kolkata", ADMIN_IDS="")
with patch("supabase.create_client"):
    import clone, config, db, master, webapp
    from manager import CloneManager

ROOT = {"id":1, "owner_id":11, "bot_token":db.enc(TOKEN), "status":"active"}
MEMBER = {"id":2, "owner_id":22, "parent_id":1, "bot_token":db.enc("old"), "status":"active"}


def signed(uid=22, delta=0, token=TOKEN):
    params = dict(user=json.dumps({"id":uid, "first_name":"आशा + & 🌐"}, ensure_ascii=False),
                  query_id="example+test", auth_date=str(int(time.time())+delta), signature="test-signature")
    key = hmac.digest(b"WebAppData", token.encode(), "sha256")
    message = "\n".join(key+"="+params[key] for key in sorted(params))
    params["hash"] = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
    return urlencode(params)


class Scheduler(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        webapp.PENDING.clear()
        webapp.PENDING_REP.clear()
        self.rows = {1:ROOT.copy(), 2:MEMBER.copy()}
        self.mgr = CloneManager()
        self.bot = Bot(TOKEN)
        self.mgr.bots[1] = self.bot
        self.mgr.routes[1] = dict(row=ROOT, members={}, owner=None)
        self.addAsyncCleanup(self.bot.session.close)
        self.mgr.make_notice = AsyncMock()
        self.mgr.notify_owner = AsyncMock()
        self.writes = []
        async def save(rows):
            await asyncio.sleep(.01)
            result = [dict(p, id=i+1) for i,p in enumerate(rows)]
            self.writes.extend(result)
            return result
        self.patch(db, "get_clone", AsyncMock(side_effect=self.rows.get))
        self.patch(db, "list_targets", AsyncMock(return_value=[{"title":"Test","chat_id":-100123}]))
        self.patch(db, "pending_posts", AsyncMock(return_value=self.writes))
        self.patch(db, "add_scheduled_many", AsyncMock(side_effect=save))
        self.patch(db, "claim_scheduled", AsyncMock(return_value=True))
        self.patch(db, "get_session", AsyncMock(return_value=None))
        app = web.Application()
        webapp.setup(app, self.mgr)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.future = (datetime.now(ZoneInfo(config.TZ))+timedelta(days=1)).replace(second=0,microsecond=0)
        self.item = dict(kind="text", html="Sample", override={"buttons":[]})
        self.calls = []
        async def outgoing(bot, method, **kwargs):
            self.calls.append(method)
            return True
        self.patch(self.bot.session,"make_request",outgoing)

    def patch(self, obj, key, value):
        m = patch.object(obj,key,value)
        self.addCleanup(m.stop)
        return m.start()

    async def api(self, path="info", **over):
        data = dict(c=2,initData=signed())
        data.update(over)
        res = await self.client.post("/api/"+path,json=data)
        return res.status, await res.json()

    async def test_signed_owner_member(self):
        self.assertTrue(check_webapp_signature(TOKEN,signed()))
        self.assertEqual((await self.api())[0],200)
        self.assertEqual((await self.api(c=1,initData=signed(11)))[0],200)
        self.assertEqual((await self.api(c=1))[0],403)
        self.assertEqual((await self.api(initData=signed(11)))[0],403)
        self.rows[1]["status"]="paused"
        self.assertEqual((await self.api())[0],403)

    async def test_rejected_sessions(self):
        for data in ["", None, {}, "hash=😅", signed(delta=-8*86400),signed(delta=600),
                     signed()+"&user=foo",signed(token="other"),signed().replace("example","abc")]:
            self.assertEqual((await self.api(initData=data))[0],401)
        db.pending_posts.assert_not_called()

    async def test_member_after_restart(self):
        post = dict(self.item, clone_id=2, id=99, run_at=datetime.now(timezone.utc).isoformat())
        sent = self.patch(clone.composer,"send_to_targets",AsyncMock(return_value=[
            ({"chat_id":-100123,"title":"Test"},SimpleNamespace(message_id=6),None)]))
        self.assertFalse(self.mgr.member_of)
        await self.mgr._run_due([post],{})
        self.assertIs(sent.await_args.args[0], self.bot)
        self.assertEqual(self.mgr.member_of[2],1)
        db.get_session.assert_not_called()
        self.mgr.notify_owner.assert_awaited_once()

    async def test_one_claim(self):
        token,_ = webapp.create(2,[self.item])
        payload = dict(t=token,times=[self.future.strftime(webapp.FMT)])
        self.assertEqual((await self.api("schedule", c=1,initData=signed(11),**payload))[0],410)
        replies = await asyncio.gather(*(self.api("schedule",**payload) for _ in range(3)))
        self.assertEqual(sorted(s for s,_ in replies),[200,410,410])
        self.assertEqual(len(self.writes),1)
        self.assertEqual(self.writes[0]["run_at"],self.future.astimezone(timezone.utc).isoformat())
        self.mgr.make_notice.assert_awaited_once()

    async def test_expired_draft_and_past(self):
        token,_ = webapp.create(2,[self.item])
        self.assertEqual((await self.api("schedule", t=token,times=["2020-02-01T07:30"]))[0],400)
        webapp.PENDING[token]["exp"]=0
        self.assertEqual((await self.api("schedule", t=token,times=[self.future.strftime(webapp.FMT)]))[0],410)
        self.assertFalse(self.writes)

    async def test_invalid_json(self):
        for payload in ["[]", "{", '{"t":{}}']:
            r = await self.client.post("/api/info",data=payload,headers={"Content-Type":"application/json"})
            self.assertEqual(r.status,400)

    async def test_retry_failed_insert(self):
        token,_ = webapp.create(2,[self.item])
        args = (2,token,[self.future.strftime(webapp.FMT)])
        with patch.object(db, "add_scheduled_many",AsyncMock(side_effect=RuntimeError)):
            with self.assertRaises(RuntimeError):
                await webapp.save_schedule(*args)
        self.assertTrue((await webapp.save_schedule(*args))["ok"])
        self.assertEqual(len(self.writes),1)

    async def test_pages(self):
        for path in ("/repeat", "/schedule"):
            r = await self.client.get(path)
            html = await r.text()
            self.assertEqual(r.headers["Cache-Control"],"no-store")
            self.assertIn("function bootstrap(",html)
            self.assertNotIn("MINI_BOOT",html)

    async def feed(self, text=None, callback=None):
        u = dict(id=22,is_bot=False,first_name="Test")
        msg = dict(message_id=8, date=int(time.time()), chat=dict(id=22,type="private"),
                   from_user=u, text=text or "Menu")
        msg["from"]=msg.pop("from_user")
        update = {"update_id":len(self.calls)+1}
        if callback:
            update["callback_query"]={"id":"123", "from":u,"chat_instance":"test","message":msg,"data":callback}
        else:
            update["message"]=msg
        event=Update.model_validate(update,context={"bot":self.bot})
        await self.dp.feed_update(self.bot,event)
        self.assertFalse(any("Something went wrong" in str(getattr(x,"text","")) for x in self.calls))

    async def prep(self):
        await self.mgr._attach_member(MEMBER)
        self.dp=self.mgr.dispatcher_for(MEMBER)
        self.state=self.dp.fsm.get_context(bot=self.bot,chat_id=22,user_id=22)
        await self.state.update_data(kind="text",html="My post",buttons=[],src=None)

    async def test_chat_pick_and_repeat(self):
        await self.prep()
        await self.feed(callback="np:rep")
        await self.feed(callback="np:rep:custom")
        await self.feed(text="30m")
        await self.feed(callback="np:sch")
        token=(await self.state.get_data())["picker"]
        await self.feed(callback=f"when:{token}:type")
        await self.feed(text="incorrect")
        self.assertFalse(self.writes)
        await self.feed(text=self.future.strftime("%d-%m-%Y %H:%M"))
        self.assertEqual(self.writes[0]["repeat_rule"],{"unit":"seconds","n":1800})
        self.assertEqual(self.writes[0]["clone_id"],2)
        self.assertEqual((await self.api("schedule",t=token,times=[self.future.strftime(webapp.FMT)]))[0],410)

    async def test_chat_quick_double_tap(self):
        await self.prep()
        await self.feed(callback="np:sch")
        token=(await self.state.get_data())["picker"]
        await asyncio.gather(*(self.feed(callback=f"when:{token}:10") for _ in range(2)))
        self.assertEqual(len(self.writes),1)

    async def test_chat_back_invalidates_form(self):
        await self.prep()
        await self.feed(callback="np:sch")
        token=(await self.state.get_data())["picker"]
        await self.feed(callback="np:b:rev")
        self.assertNotIn(token,webapp.PENDING)
        self.assertEqual((await self.state.get_data())["html"],"My post")

    async def test_web_repeat(self):
        await self.prep()
        await self.feed(callback="np:rep")
        token=(await self.state.get_data())["repeat_token"]
        self.assertEqual((await self.api("repeat-info", t=token))[0],200)
        self.assertEqual((await self.api("repeat",t=token,m=60))[0],400)
        self.assertEqual((await self.api("repeat",t=token,m=15))[0],200)
        self.assertEqual((await self.state.get_data())["rep"]["n"],900)
        self.assertEqual((await self.api("repeat",t=token,m=30))[0],410)

    async def test_chat_list_edit_delete(self):
        await self.prep()
        self.writes.append(dict(self.item,id=17,run_at=self.future.isoformat()))
        change=self.patch(db,"update_post_time",AsyncMock(return_value=self.writes))
        remove=self.patch(db,"delete_posts",AsyncMock(return_value=self.writes))
        await self.feed(callback="sch:list")
        await self.feed(callback="sch:edit:17")
        await self.feed(text=self.future.strftime("%d-%m-%Y %H:%M"))
        change.assert_awaited_once_with(2,17,self.future.astimezone(timezone.utc).isoformat())
        await self.feed(callback="sch:ask:17")
        remove.assert_not_called()
        await self.feed(callback="sch:del:17")
        remove.assert_awaited_once_with(2,[17])

    async def test_post_rights(self):
        self.assertFalse(clone.can_publish(SimpleNamespace(status="member")))
        self.assertFalse(clone.can_publish(SimpleNamespace(status="administrator",can_post_messages=False)))
        self.assertTrue(clone.can_publish(SimpleNamespace(status="creator")))
        self.assertTrue(clone.can_publish(SimpleNamespace(status="administrator",can_post_messages=True)))

    async def test_no_owner_fallback_for_stranger(self):
        self.patch(db,"get_member",AsyncMock(return_value=None))
        add=self.patch(db,"add_target",AsyncMock())
        event=SimpleNamespace(chat=SimpleNamespace(id=-10012,type="channel"),
                              from_user=SimpleNamespace(id=33,is_bot=False),
                              new_chat_member=SimpleNamespace(status="administrator",can_post_messages=True))
        await self.mgr._on_bot_status(1,self.bot,event)
        add.assert_not_called()

    async def test_web_edit_and_delete_scope(self):
        edit=self.patch(db,"update_post_time",AsyncMock(return_value=[{"id":3}]))
        delete=self.patch(db,"delete_posts",AsyncMock(return_value=[{"id":3}]))
        changes=[dict(id=3,time=self.future.strftime(webapp.FMT))]
        self.assertEqual((await self.api("reschedule",changes=changes))[0],200)
        edit.assert_awaited_once_with(2,3,self.future.astimezone(timezone.utc).isoformat())
        self.assertEqual((await self.api("delete",ids=[3],initData=signed(11)))[0],403)
        delete.assert_not_called()
        self.assertEqual((await self.api("delete",ids=[3]))[0],200)
        delete.assert_awaited_once_with(2,[3])

    async def test_pause_member(self):
        self.rows[2]["status"]="paused"
        self.assertIsNone(await self.mgr.bot_for(2))
        self.assertEqual((await self.api())[0],403)

    async def test_rejected_claim_skips_delivery(self):
        db.claim_scheduled.return_value=False
        sent = self.patch(clone.composer,"send_to_targets",AsyncMock())
        await self.mgr._run_due([dict(self.item,id=1,clone_id=2)],{})
        sent.assert_not_awaited()

    async def test_slow_member_does_not_block_other_member(self):
        order=[]
        started=asyncio.Event()
        async def send(post,*_):
            if post["id"]==1:
                await asyncio.wait_for(started.wait(),1)
            else:
                started.set()
            order.append(post["id"])
        self.mgr._publish_due=send
        await self.mgr._run_due([dict(id=1,clone_id=1),dict(id=2,clone_id=1),dict(id=3,clone_id=2)],{})
        self.assertEqual(order,[3,1,2])

    async def test_global_session_does_not_leak_to_members(self):
        with patch.object(config,"PREMIUM_SESSION","dummy"),patch.object(config,"ADMIN_IDS",{11}):
            self.assertIsNone(await db.publishing_session(2))
            self.assertEqual(await db.publishing_session(1),"dummy")

    async def test_service_version(self):
        import main
        import aiohttp
        with patch.dict(os.environ, PORT="0"):
            runner=await main.start_web(self.mgr)
            self.addAsyncCleanup(runner.cleanup)
            port=runner.addresses[0][1]
            async with aiohttp.ClientSession() as client:
                async with client.get(f"http://127.0.0.1:{port}/health/version") as result:
                    self.assertEqual(await result.text(),"scheduler-v3.1")

    def test_railway_domain_for_buttons(self):
        env = {"RAILWAY_PUBLIC_DOMAIN":"example.up.railway.app", "RENDER_EXTERNAL_URL":"https://old.onrender.com"}
        with patch.object(config, "BASE_URL", config.public_url(env)):
            base = "https://example.up.railway.app"
            self.assertTrue(webapp.manage_url(2).startswith(base + "/schedule?"))
            self.assertTrue(webapp.create(2, [self.item])[1].startswith(base + "/schedule?"))
            self.assertTrue(webapp.create_rep(2,(22,4))[1].startswith(base + "/repeat?"))
            self.assertEqual(self.mgr.webhook_base, base + "/telegram/webhook")

    async def test_move_webhook_from_render(self):
        old = SimpleNamespace(url="https://old.onrender.com/telegram/webhook/1", last_error_message=None)
        bot = SimpleNamespace(get_webhook_info=AsyncMock(return_value=old), set_webhook=AsyncMock())
        with patch.object(config, "BASE_URL", "https://example.up.railway.app"):
            await self.mgr._ensure_webhook(1, bot, ROOT)
        call = bot.set_webhook.await_args.kwargs
        self.assertEqual(call["url"],"https://example.up.railway.app/telegram/webhook/1")
        self.assertFalse(call["drop_pending_updates"])
        self.assertTrue(call["secret_token"])

    def test_render_and_custom_domain(self):
        self.assertEqual(config.public_url({"RENDER_EXTERNAL_URL":"https://demo.onrender.com/"}),
                         "https://demo.onrender.com")
        env = {"BASE_URL":" https://bot.example.org/ ", "RAILWAY_PUBLIC_DOMAIN":"demo.up.railway.app"}
        self.assertEqual(config.public_url(env), "https://bot.example.org")

    def test_invalid_domain(self):
        for env in ({}, {"RAILWAY_SERVICE_ID":"id","RENDER_EXTERNAL_URL":"https://old.onrender.com"},
                    {"BASE_URL":"http://bot.example.org"}, {"BASE_URL":"https://bot.example.org/schedule"},
                    {"RAILWAY_PUBLIC_DOMAIN":"service.railway.internal"}):
            with self.assertRaises(RuntimeError):
                config.public_url(env)

    async def test_readiness(self):
        import main, aiohttp
        event = asyncio.Event()
        with patch.dict(os.environ, PORT="0"):
            runner = await main.start_web(self.mgr, event)
            self.addAsyncCleanup(runner.cleanup)
            origin = "http://127.0.0.1:" + str(runner.addresses[0][1])
            async with aiohttp.ClientSession() as client:
                async with client.get(origin+"/ready") as r:
                    self.assertEqual(r.status,503)
                event.set()
                async with client.get(origin+"/ready") as r:
                    self.assertEqual(r.status,200)
                    self.assertEqual(await r.text(),"ready")
