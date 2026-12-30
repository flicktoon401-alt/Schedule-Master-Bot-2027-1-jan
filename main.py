import asyncio, contextlib, logging, os
from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
import appcfg, config, db, forcejoin, master, ui, webapp
from manager import CloneManager


async def start_web(mgr, ready=None):
    """Serve webhooks, Mini Apps and deployment checks on the port provided by the host."""
    async def health(_):
        return web.Response(text="ok")
    async def readiness(_):
        if ready is not None and not ready.is_set():
            return web.Response(status=503, text="starting", headers={"Cache-Control": "no-store"})
        return web.Response(text="ready", headers={"Cache-Control": "no-store"})

    async def version(_):
        return web.Response(text="scheduler-v3.1", headers={"Cache-Control": "no-store"})
    app = web.Application()
    webapp.setup(app, mgr)
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.router.add_get("/health/version", version)
    app.router.add_get("/ready", readiness)
    # One shared webhook endpoint handles every clone bot. The clone id is the only path variable.
    app.router.add_post("/telegram/webhook/{cid}", mgr.webhook_handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "10000"))).start()
    return runner


async def main():
    logging.basicConfig(level=logging.INFO)
    mgr = CloneManager()
    ready = asyncio.Event()
    runner = await start_web(mgr, ready)
    workers = []
    bot = None
    try:
        master.mgr = mgr
        master.banned.update(await db.banned_ids())
        await forcejoin.load()                   # Force Join channels
        await appcfg.load()                      # admin settings (max bots, alerts)

        try:
            await ui.load()                      # premium emoji settings (needs the ui_emoji table)
        except Exception as e:
            logging.warning("ui.load skipped (run the SQL for ui_emoji): %s", e)
        bot = Bot(config.MASTER_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        bot.session.middleware(ui.IconMiddleware())
        mgr.master_bot = bot
        dp = Dispatcher(storage=MemoryStorage())
        dp.include_router(master.router)

        roots = await db.list_clones(status="active", roots_only=True)
        for offset in range(0, len(roots), 8):
            await asyncio.gather(*(mgr.start_clone(row) for row in roots[offset:offset+8]))
        workers = [asyncio.create_task(mgr.scheduler()), asyncio.create_task(mgr.ticker())]
        ready.set()
        logging.info("Schedule Master v3.1 ready. Loaded %d root bots.", len(roots))
        await dp.start_polling(bot)
    finally:
        ready.clear()
        await runner.cleanup()
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        await mgr.close()
        if bot is not None:
            with contextlib.suppress(Exception):
                await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
