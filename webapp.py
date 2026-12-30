"""Mini App backend: schedule new posts, and view / edit / delete pending ones.

The page link is permanent (`/schedule?c=<clone_id>`). Access is protected by Telegram's signed
`initData` (owner or member, limited to their own record). A `t=` token in the link carries a *new* post that is
waiting for a date/time; it is one-time, but the page keeps working (manage mode) after it is used.
"""
import hashlib, hmac, html as _html, json, logging, re, secrets, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo
from aiohttp import web
import config, db, repeat

log = logging.getLogger("webapp")
PAGE = Path(__file__).with_name("schedule.html")
INITDATA_MAX_AGE = 7 * 86400     # Mini App stays open/minimized in Telegram for days; hash still proves identity
TTL = 86400                      # a "new post" stays valid for 24 hours
FMT = "%Y-%m-%dT%H:%M"
REP_PAGE = Path(__file__).with_name("repeat.html")
PENDING_REP: dict[str, dict] = {}  # token -> {clone_id, msg, exp}  (custom repeat Mini App)
PENDING: dict[str, dict] = {}    # token -> {clone_id, items, exp}; items = partial scheduled_posts rows
_mgr = None


def create(clone_id, items, msg=None):
    """Remember posts waiting for a date/time and return (token, URL).
    msg = (chat_id, message_id) of the "Set Date & Time" message: it turns into the countdown message."""
    now = time.time()
    for k in [k for k, v in PENDING.items() if v["exp"] < now]:
        PENDING.pop(k, None)
    t = secrets.token_urlsafe(16)
    PENDING[t] = {"clone_id": clone_id, "items": items, "exp": now + TTL, "msg": msg}
    return t, f"{config.BASE_URL}/schedule?c={clone_id}&t={t}&v=3"


def create_rep(clone_id, msg):
    """Mini App URL for the custom repeat interval. msg = (chat_id, message_id) of the Repeat menu message."""
    now = time.time()
    for k in [k for k, v in PENDING_REP.items() if v["exp"] < now]:
        PENDING_REP.pop(k, None)
    t = secrets.token_urlsafe(16)
    PENDING_REP[t] = {"clone_id": clone_id, "msg": msg, "exp": now + TTL}
    return t, f"{config.BASE_URL}/repeat?c={clone_id}&t={t}&v=3"


def manage_url(clone_id) -> str:
    return f"{config.BASE_URL}/schedule?c={clone_id}&v=3"


def verify_init_data(init_data: str, bot_token: str):
    """Validate Telegram WebApp initData (HMAC). Returns the user dict or None."""
    if not isinstance(init_data, str) or len(init_data) > 16384:
        return None
    try:
        fields = parse_qsl(init_data, keep_blank_values=True, max_num_fields=64, errors="strict")
        pairs = dict(fields)
        if len(fields) != len(pairs):
            return None
        got = pairs.pop("hash", "")
        if not re.fullmatch("[0-9a-f]{64}", got):
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), got):
            return None
        age = time.time() - int(pairs.get("auth_date", "0"))
        if not -60 <= age <= INITDATA_MAX_AGE:
            return None
        user = json.loads(pairs.get("user", "{}"))
        if isinstance(user, dict) and type(user.get("id")) is int and user["id"] > 0:
            return user
    except (ValueError, TypeError, RecursionError):
        pass
    return None


class Deny(Exception):
    def __init__(self, msg, status=400):
        self.msg, self.status = msg, status


def api(fn):
    async def wrapper(req):
        try:
            try:
                body = await req.json()
            except (ValueError, UnicodeError, RecursionError):
                raise Deny("Invalid request.")
            if not isinstance(body, dict) or not isinstance(body.get("t", ""), str):
                raise Deny("Invalid request.")
            return web.json_response(await fn(body), headers={"Cache-Control": "no-store"})
        except Deny as e:
            return web.json_response({"ok": False, "error": e.msg}, status=e.status)
        except Exception:
            log.exception("api error")
            return web.json_response({"ok": False, "error": "Server error. Please try again."}, status=500)
    return wrapper


async def _auth(body):
    raw = body.get("initData")
    if not raw or not isinstance(raw, str):
        raise Deny("Telegram did not send a session. Reopen the latest button or use the chat option.", 401)
    if not re.fullmatch(r"[1-9][0-9]{0,18}", str(body.get("c", ""))):
        raise Deny("Invalid link. Open a new button from the bot.")
    cid = int(body["c"])
    if cid > 2**63 - 1:
        raise Deny("Invalid link.")
    row = await db.get_clone(cid)
    if not row or row.get("status") != "active":
        raise Deny("This scheduler is unavailable.", 403)
    # Telegram signs the launch with the actual bot, including for member records.
    root = await db.get_clone(row["parent_id"]) if row.get("parent_id") else row
    if not root or root.get("parent_id") or root.get("status") != "active":
        raise Deny("This bot is unavailable.", 403)
    user = verify_init_data(raw, db.dec(root["bot_token"]))
    if not user:
        raise Deny("Telegram could not verify this session. Reopen the latest button in the bot.", 401)
    if user["id"] != row["owner_id"]:
        raise Deny("Switch to the Telegram account that created this post and reopen the bot.", 403)
    import master
    if user["id"] in master.banned and user["id"] not in config.ADMIN_IDS:
        raise Deny("This account cannot access the scheduler.", 403)
    return cid, row


def _pending(t, cid):
    p = PENDING.get(t or "")
    return p if p and p["exp"] >= time.time() and p["clone_id"] == cid else None


def _label(p):
    text = _html.unescape(re.sub(r"<[^>]+>", "", p.get("html") or "")).strip().replace("\n", " ")
    rep = f" · 🔁 {repeat.label(p.get('repeat_rule'))}" if p.get("repeat_rule") else ""
    return f"{(p['kind'] or 'post').capitalize()}" + (f" · {text[:40]}" if text else "") + rep


async def _posts(cid):
    tz = ZoneInfo(config.TZ)
    return [{"id": p["id"], "label": _label(p),
             "time": db.parse_ts(p["run_at"]).astimezone(tz).strftime(FMT)}
            for p in await db.pending_posts(cid) if p["kind"] != "source"]


HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff"}
# Include our small bootstrap inline so a blocked Telegram CDN cannot block rendering.
def _page(path):
    boot = path.with_name("mini.js").read_text(encoding="utf-8")
    return path.read_text(encoding="utf-8").replace("/* MINI_BOOT */", boot)


SCHEDULE_HTML, REPEAT_HTML = _page(PAGE), _page(REP_PAGE)


async def page(_):
    return web.Response(text=SCHEDULE_HTML, content_type="text/html", headers=HEADERS)


async def rep_page(_):
    return web.Response(text=REPEAT_HTML, content_type="text/html", headers=HEADERS)


@api
async def repeat_info(body):
    cid, _ = await _auth(body)
    _repeat_draft(body.get("t"), cid)
    return {"ok": True}


def _repeat_draft(token, cid):
    p = PENDING_REP.get(token)
    if not p or p["exp"] < time.time() or p["clone_id"] != cid:
        raise Deny("This link expired. Open Repeat in the bot again.", 410)
    return p


@api
async def set_repeat(body):
    cid, row = await _auth(body)
    token = body.get("t")
    p = _repeat_draft(token, cid)
    h, m, s = (body.get(k, 0) for k in ("h", "m", "s"))
    if any(type(x) is not int or x < 0 for x in (h, m, s)) or m > 59 or s > 59:
        raise Deny("Invalid time.")
    try:
        rep = repeat.from_seconds(h * 3600 + m * 60 + s)
    except ValueError as e:
        raise Deny(str(e))
    dp = _mgr.dispatcher_for(row) if _mgr else None
    bot = _mgr.bots.get(row.get("parent_id") or cid) if _mgr else None
    if not dp or not bot:
        raise Deny("Bot is not ready. Please try again.", 503)
    PENDING_REP.pop(token, None)
    if not await dp.apply_rep(bot, p["msg"][0], p["msg"][1], rep, token):
        raise Deny("Session expired. Please start a new post in the bot.", 410)
    return {"ok": True, "label": repeat.label(rep)}


@api
async def info(body):
    cid, _ = await _auth(body)
    p = _pending(body.get("t"), cid)
    posts = await _posts(cid)
    now = datetime.now(ZoneInfo(config.TZ))
    return {"ok": True, "tz": config.TZ, "now": now.strftime(FMT), "seconds": now.second,
            "n": len(p["items"]) if p else 0, "posts": posts}


@api
async def submit(body):
    cid, _ = await _auth(body)
    return await save_schedule(cid, body.get("t"), body.get("times"))


async def save_schedule(cid, t, times, *, chat=False):
    """Both authenticated paths claim the same draft before the first write."""

    p = _pending(t, cid)
    if not p:
        raise Deny("This post expired or was already scheduled. Press Set Date & Time in the bot again.", 410)
    tz, n = ZoneInfo(config.TZ), len(p["items"])
    if not isinstance(times, list) or len(times) != n:
        raise Deny("Invalid schedule.")
    try:
        dts = [datetime.strptime(x, FMT).replace(tzinfo=tz) for x in times]
    except (ValueError, TypeError):
        raise Deny("Invalid date or time.")
    if not dts or any(b <= a for a, b in zip(dts, dts[1:])):
        raise Deny("Times must be in increasing order.")
    if dts[0] <= datetime.now(tz):
        raise Deny("Please choose a time in the future.")

    rows = [{**it, "clone_id": cid, "run_at": d.astimezone(timezone.utc).isoformat()} for it, d in zip(p["items"], dts)]
    PENDING.pop(t, None)                      # one-time: blocks double taps
    try:
        saved = await db.add_scheduled_many(rows)
    except Exception:
        PENDING[t] = p
        raise

    # A failed chat edit or refresh must not turn a committed insert into a failed save.
    if _mgr:
        for i, post in enumerate(saved or []):
            try:
                await _mgr.make_notice(cid, post, p.get("msg") if i == 0 else None)
            except Exception:
                log.exception("Countdown failed for post %s", post.get("id"))
    result = {"ok": True, "n": n}
    if not chat:
        try:
            result["posts"] = await _posts(cid)
        except Exception:
            log.exception("Post list unavailable after scheduling")
    return result


@api
async def reschedule(body):
    cid, _ = await _auth(body)
    tz, changes = ZoneInfo(config.TZ), body.get("changes")
    if not isinstance(changes, list) or not 0 < len(changes) <= 200:
        raise Deny("Invalid request.")
    parsed = []
    for c in changes:
        try:
            parsed.append((int(c["id"]), datetime.strptime(c["time"], FMT).replace(tzinfo=tz)))
        except (KeyError, TypeError, ValueError):
            raise Deny("Invalid date or time.")
    if any(d <= datetime.now(tz) for _, d in parsed):
        raise Deny("Please choose a time in the future.")
    for pid, d in parsed:
        if not await db.update_post_time(cid, pid, d.astimezone(timezone.utc).isoformat()):
            raise Deny("This post is no longer pending. Refresh the list.", 409)
    return {"ok": True, "posts": await _posts(cid)}


@api
async def delete(body):
    cid, row = await _auth(body)
    ids = body.get("ids")
    if not isinstance(ids, list) or not 0 < len(ids) <= 500 or not all(isinstance(i, int) for i in ids):
        raise Deny("Invalid request.")
    pend = {p["id"]: p for p in await db.pending_posts(cid)}
    removed = await db.delete_posts(cid, ids)
    ids = [r["id"] for r in removed]
    bot = _mgr.bots.get(row.get("parent_id") or cid) if _mgr else None   # members use their parent's bot
    for i in ids:                                         # countdown messages: "cancelled"
        p = pend.get(i)
        if bot and p and p.get("notice_msg"):
            try: await bot.edit_message_text("🗑 <b>Post cancelled.</b>", chat_id=p["notice_chat"], message_id=p["notice_msg"], reply_markup=None)
            except Exception: pass
    return {"ok": True, "posts": await _posts(cid)}


def setup(app: web.Application, mgr):
    global _mgr
    _mgr = mgr
    app.router.add_get("/schedule", page)
    app.router.add_get("/repeat", rep_page)
    app.router.add_post("/api/repeat-info", repeat_info)
    app.router.add_post("/api/repeat", set_repeat)
    app.router.add_post("/api/info", info)
    app.router.add_post("/api/schedule", submit)
    app.router.add_post("/api/reschedule", reschedule)
    app.router.add_post("/api/delete", delete)
