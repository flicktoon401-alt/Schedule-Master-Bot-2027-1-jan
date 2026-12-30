import asyncio, hashlib, re
from datetime import datetime, timezone
from cryptography.fernet import Fernet
from supabase import create_client
import config

sb = create_client(config.SUPABASE_URL, config.SUPABASE_KEY)
_f = Fernet(config.ENCRYPT_KEY.encode())
enc = lambda s: _f.encrypt(s.encode()).decode()
dec = lambda s: _f.decrypt(s.encode()).decode()
thash = lambda t: hashlib.sha256(t.encode()).hexdigest()


def parse_ts(v):
    """Supabase timestamptz string -> aware datetime (fractions of any length are ok)."""
    if not v: return None
    v = str(v).replace("Z", "+00:00")
    m = re.match(r"^(.*?T[\d:]+)(\.\d+)?(.*)$", v)
    if m:
        v = f"{m.group(1)}.{(m.group(2) or '.0')[1:].ljust(6, '0')[:6]}{m.group(3)}"
    dt = datetime.fromisoformat(v)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def run(builder):
    return (await asyncio.to_thread(builder.execute)).data


async def count(table, **eq):
    q = sb.table(table).select("*", count="exact").limit(1)
    for k, v in eq.items():
        q = q.eq(k, v)
    return (await asyncio.to_thread(q.execute)).count or 0


# ---- users
async def get_user(uid):
    r = await run(sb.table("bot_users").select("*").eq("tg_id", uid))
    return r[0] if r else None

async def upsert_user(u):
    await run(sb.table("bot_users").upsert({"tg_id": u.id, "name": u.full_name, "username": u.username}))

async def banned_ids():
    return {r["tg_id"] for r in await run(sb.table("bot_users").select("tg_id").eq("banned", True))}

async def set_ban(uid, v):
    await run(sb.table("bot_users").upsert({"tg_id": uid, "banned": v}))

async def user_ids():
    return [r["tg_id"] for r in await run(sb.table("bot_users").select("tg_id").eq("banned", False))]


# ---- clones
async def token_exists(token):
    return bool(await run(sb.table("clones").select("id").eq("token_hash", thash(token))))

async def add_clone(owner, token, username, premium=False):
    """premium = owner has *Telegram* Premium (custom emoji on buttons). Not a paid plan."""
    row = (await run(sb.table("clones").insert(
        {"owner_id": owner, "bot_token": enc(token), "token_hash": thash(token),
         "bot_username": username, "premium": premium})))[0]
    return row

async def get_clone(i):
    r = await run(sb.table("clones").select("*").eq("id", i))
    return r[0] if r else None

async def list_clones(owner=None, status=None, roots_only=False):
    rows = []
    while True:
        q = sb.table("clones").select("*").order("id")
        if owner: q = q.eq("owner_id", owner)
        if status: q = q.eq("status", status)
        if roots_only: q = q.is_("parent_id", "null")
        batch = await run(q.range(len(rows), len(rows) + 499))
        rows.extend(batch)
        if len(batch) < 500:
            return rows

# ---- members: clone bot ko koi bhi /start kare to uska apna alag "member" record banta hai
# (apna target channel + scheduled posts) - parent bot ka hi token share hota hai.
async def list_members(parent_id):
    return await run(sb.table("clones").select("*").eq("parent_id", parent_id).eq("status", "active").order("id"))

async def get_member(parent_id, uid):
    r = await run(sb.table("clones").select("*").eq("parent_id", parent_id).eq("owner_id", uid))
    return r[0] if r else None

async def add_member(parent, uid, premium=False):
    payload = {"owner_id": uid, "bot_token": parent["bot_token"],
               "token_hash": thash(f"member:{parent['id']}:{uid}"),
               "bot_username": parent.get("bot_username"), "premium": premium,
               "parent_id": parent["id"]}
    rows = await run(sb.table("clones").upsert(payload, on_conflict="parent_id,owner_id"))
    return rows[0]

async def count_root_clones(owner):
    q = sb.table("clones").select("id", count="exact").eq("owner_id", owner).is_("parent_id", "null").limit(1)
    return (await asyncio.to_thread(q.execute)).count or 0

async def set_status(i, s):
    await run(sb.table("clones").update({"status": s}).eq("id", i))

async def delete_clone(i):
    await run(sb.table("clones").delete().eq("id", i))


# ---- target channels (ek bot/user ke kai channels)
async def list_targets(cid):
    return await run(sb.table("targets").select("*").eq("clone_id", cid).order("id"))

async def add_target(cid, chat_id, title, username=None):
    row = {"clone_id": cid, "chat_id": chat_id, "title": title, "username": username}
    try:
        r = await run(sb.table("targets").upsert(row, on_conflict="clone_id,chat_id"))
    except Exception:
        # "username" column abhi migrate_autodetect.sql se nahi bana - purane schema par bhi kaam chalta rahe
        row.pop("username")
        r = await run(sb.table("targets").upsert(row, on_conflict="clone_id,chat_id"))
    if not r:
        raise RuntimeError("the channel could not be saved (empty response from the database)")
    return r[0]

async def targets_by_chat(chat_id):
    return await run(sb.table("targets").select("*").eq("chat_id", chat_id))

async def del_target(cid, tid):
    await run(sb.table("targets").delete().eq("clone_id", cid).eq("id", tid))


# ---- schedule
async def add_scheduled(cid, kind, file_id, html, run_at_iso, override=None, repeat_rule=None):
    row = {"clone_id": cid, "kind": kind, "file_id": file_id, "html": html, "run_at": run_at_iso, "override": override}
    if repeat_rule:
        row["repeat_rule"] = repeat_rule
    r = await run(sb.table("scheduled_posts").insert(row))
    return r[0]

async def reschedule_repeat(pid, run_at_iso):
    await run(sb.table("scheduled_posts").update({"run_at": run_at_iso, "sent": False}).eq("id", pid))

async def advance_repeat(pid, next_iso, now_iso):
    """Atomic claim for a REPEATING post: move run_at to the next occurrence *before* sending.
    sent stays false, so the repeat chain can never break (crash / failed send / restart).
    True = this process owns this occurrence (a second instance matches 0 rows because run_at is now in the future)."""
    return bool(await run(sb.table("scheduled_posts").update({"run_at": next_iso})
                          .eq("id", pid).eq("sent", False).lte("run_at", now_iso)))

async def stuck_repeats():
    """Repeating posts that were left sent=true by the old logic (their repeat chain is dead)."""
    return await run(sb.table("scheduled_posts").select("*").eq("sent", True).not_.is_("repeat_rule", "null"))

async def add_scheduled_many(rows):
    return await run(sb.table("scheduled_posts").insert(rows))     # rows wapas do, taaki countdown message ban sake

async def pending_posts(cid):
    return await run(sb.table("scheduled_posts").select("*").eq("clone_id", cid).eq("sent", False).order("run_at"))

async def due_posts(now_iso):
    return await run(sb.table("scheduled_posts").select("*").eq("sent", False).lte("run_at", now_iso).order("run_at"))

async def claim_scheduled(pid, now_iso):
    """Atomic: sent=true sirf tab jab abhi false ho. True = ye process is post ka owner hai."""
    return bool(await run(sb.table("scheduled_posts").update(
        {"sent": True, "sent_at": datetime.now(timezone.utc).isoformat()}).eq("id", pid).eq("sent", False).lte("run_at", now_iso)))

async def unclaim_scheduled(pid):
    await run(sb.table("scheduled_posts").update({"sent": False}).eq("id", pid))

async def set_notice(pid, chat_id, msg_id):
    """Countdown message of a scheduled post (so the bot can keep editing it)."""
    await run(sb.table("scheduled_posts").update({"notice_chat": chat_id, "notice_msg": msg_id}).eq("id", pid))

async def notice_posts():
    return await run(sb.table("scheduled_posts").select("*").eq("sent", False).not_.is_("notice_msg", "null").order("run_at").limit(5000))

async def delete_posts(cid, ids):
    return await run(sb.table("scheduled_posts").delete().eq("clone_id", cid).eq("sent", False).in_("id", ids))

async def update_post_time(cid, pid, run_at_iso):
    return await run(sb.table("scheduled_posts").update({"run_at": run_at_iso}).eq("id", pid).eq("clone_id", cid).eq("sent", False))

async def delete_post(pid):
    await run(sb.table("scheduled_posts").delete().eq("id", pid))


# ---- button emoji (ui_emoji table)
async def get_emoji_map():
    return {r["key"]: r["emoji_id"] for r in await run(sb.table("ui_emoji").select("*"))}

async def set_emoji(key, emoji_id):
    await run(sb.table("ui_emoji").upsert({"key": key, "emoji_id": emoji_id}))

async def del_emoji(key=None):
    q = sb.table("ui_emoji").delete()
    await run(q.eq("key", key) if key else q.neq("key", "_enabled"))


# ---- runtime settings (Admin Panel)
async def get_app_settings():
    return {r["key"]: r["value"] for r in await run(sb.table("app_settings").select("*"))}

async def set_app_setting(key, value):
    await run(sb.table("app_settings").upsert({"key": key, "value": value}))


# ---- admin panel queries
async def list_users(offset=0, limit=8):
    return await run(sb.table("bot_users").select("*").order("created_at", desc=True).range(offset, offset + limit - 1))

async def bots_per_owner():
    """{owner_id: number_of_bots} (members of a bot are not counted)"""
    out = {}
    for r in await run(sb.table("clones").select("owner_id").is_("parent_id", "null")):
        out[r["owner_id"]] = out.get(r["owner_id"], 0) + 1
    return out

async def count_targets():
    return await count("targets")

async def count_since(table, iso, col="created_at"):
    q = sb.table(table).select("*", count="exact").limit(1).gte(col, iso)
    return (await asyncio.to_thread(q.execute)).count or 0

async def count_published_since(iso):
    q = sb.table("scheduled_posts").select("*", count="exact").limit(1).eq("sent", True).gte("sent_at", iso)
    return (await asyncio.to_thread(q.execute)).count or 0

async def all_users():
    return await run(sb.table("bot_users").select("*").order("created_at"))


# ---- force join channels
async def fj_list():
    return await run(sb.table("force_join").select("*").order("id"))

async def fj_get(i):
    r = await run(sb.table("force_join").select("*").eq("id", i))
    return r[0] if r else None

async def fj_add(chat_id, title, url, style="primary"):
    r = await run(sb.table("force_join").upsert(
        {"chat_id": chat_id, "title": title, "url": url, "style": style}, on_conflict="chat_id"))
    return r[0]

async def fj_update(i, **kw):
    await run(sb.table("force_join").update(kw).eq("id", i))

async def fj_del(i):
    await run(sb.table("force_join").delete().eq("id", i))


async def search_clones(term):
    """@username (bot or owner), owner id or bot id -> list of clone rows."""
    t = term.strip()
    if t.startswith("@") or not t.isdigit():
        u = t.lstrip("@")
        rows = await run(sb.table("clones").select("*").ilike("bot_username", u))
        for usr in await run(sb.table("bot_users").select("tg_id").ilike("username", u)):
            rows += await run(sb.table("clones").select("*").eq("owner_id", usr["tg_id"]))
    else:
        rows = await run(sb.table("clones").select("*").eq("owner_id", int(t)))
        if not rows: rows = await run(sb.table("clones").select("*").eq("id", int(t)))
    return list({r["id"]: r for r in rows}.values())


# ---- Premium login (encrypted Telethon session per bot-user)
async def get_session(cid):
    r = await run(sb.table("user_sessions").select("session,phone").eq("clone_id", cid))
    try:
        return dec(r[0]["session"]) if r else None
    except Exception:
        return None

async def session_info(cid):
    r = await run(sb.table("user_sessions").select("phone,created_at").eq("clone_id", cid))
    return r[0] if r else None

async def publishing_session(cid):
    session = await get_session(cid)
    if session or not config.PREMIUM_SESSION:
        return session
    row = await get_clone(cid)
    if row and row["owner_id"] in config.ADMIN_IDS:
        return config.PREMIUM_SESSION
    return None


async def del_session(cid):
    await run(sb.table("user_sessions").delete().eq("clone_id", cid))
