"""Optional local Chromium + Playwright check. All network routes except loopback are mocked."""
import asyncio, os, shutil
from urllib.parse import urlencode
from unittest.mock import AsyncMock, patch
from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright
from test_scheduler import signed, ROOT, MEMBER, webapp, db

async def main():
    app = web.Application()
    webapp.setup(app,None)
    token, _ = webapp.create(2,[dict(kind="text",html="Test")])
    rep,_ = webapp.create_rep(2,(22,4))
    rows = []
    async def save(new):
        rows.append(dict(new[0],id=5))
        return rows
    db.get_clone = AsyncMock(side_effect={1:ROOT,2:MEMBER}.get)
    db.add_scheduled_many = AsyncMock(side_effect=save)
    db.pending_posts = AsyncMock(return_value=rows)
    async with TestServer(app) as server, async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH") or shutil.which("chromium"),args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width":349,"height":720}, is_mobile=True,has_touch=True)
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror",lambda err:errors.append(str(err)))
        mode = "blocked"
        async def route(r):
            if r.request.url.startswith(str(server.make_url("/"))):
                return await r.continue_()
            if mode == "slow" and "telegram-web-app" in r.request.url:
                await asyncio.sleep(.6)
                return await r.fulfill(content_type="application/javascript",
                    body="window.Telegram={WebApp:{ready(){},expand(){},initData:"+repr(signed())+"}};")
            return await r.abort()
        await page.route("**/*",route)
        url=str(server.make_url(f"/schedule?c=2&t={token}"))
        signed_hash="#"+urlencode({"tgWebAppData":signed(),"tgWebAppVersion":"8.0"})
        async def check(sel,name):
            await page.locator(sel).wait_for(state="visible")
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"),name
            if os.getenv("CHECK_DIR"):
                await page.screenshot(path=os.path.join(os.environ["CHECK_DIR"],name+".png"),full_page=True)
            print("OK",name)
        await page.goto(url+signed_hash)
        await check("#newBox","blocked_sdk")
        await page.locator('[data-after="30"]').click()
        await page.locator("#go").click()
        await check(".item","schedule")
        assert len(rows)==1
        await page.goto(url)
        await check("#retry","missing_session")
        assert await page.is_hidden("#content")
        await page.evaluate("data=>window.Telegram={WebApp:{initData:data}}",signed())
        await page.click("#retry")
        await check(".item","retry")
        await page.goto(url+"#"+urlencode({"tgWebAppData":signed(11)}))
        await check("#retry","wrong_account")
        assert "account" in await page.inner_text("#status")
        mode="slow"
        await page.goto(str(server.make_url(f"/repeat?c=2&t={rep}")), wait_until="domcontentloaded")
        await check("#go","delayed_sdk")
        await page.fill("#m","99")
        assert await page.is_disabled("#go")
        assert not errors,errors
        await browser.close()

if __name__=="__main__":
    asyncio.run(main())
