import asyncio
from playwright.async_api import async_playwright
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = await b.new_page(viewport={"width":1440,"height":900})
        errs=[]; pg.on("pageerror", lambda e: errs.append(str(e))); pg.on("console", lambda m: errs.append(m.text) if m.type=="error" else None)
        await pg.goto("http://127.0.0.1:8080/")
        await pg.wait_for_timeout(500)
        await pg.screenshot(path="/tmp/s_login.png")
        await pg.fill("input[name=username]","admin"); await pg.fill("input[name=password]","Test12345678")
        await pg.click("button[type=submit]"); await pg.wait_for_timeout(1500)
        for name in ["dashboard","jobs","agents","targets","runs","settings","restore"]:
            await pg.goto(f"http://127.0.0.1:8080/#/{name}"); await pg.wait_for_timeout(1200)
            await pg.screenshot(path=f"/tmp/s_{name}.png", full_page=True)
        # Job-Dialog
        await pg.goto("http://127.0.0.1:8080/#/jobs"); await pg.wait_for_timeout(1000)
        await pg.click("[data-edit]"); await pg.wait_for_timeout(800); await pg.screenshot(path="/tmp/s_jobedit.png", full_page=True)
        await pg.keyboard.press("Escape")
        await pg.goto("http://127.0.0.1:8080/#/targets"); await pg.wait_for_timeout(1000)
        await pg.click("#addT"); await pg.wait_for_timeout(500); await pg.click(".types .t[data-type=sftp]"); await pg.wait_for_timeout(300); await pg.screenshot(path="/tmp/s_target.png", full_page=True)
        await pg.keyboard.press("Escape")
        await pg.goto("http://127.0.0.1:8080/#/agents"); await pg.wait_for_timeout(800)
        await pg.click("#addAgent"); await pg.wait_for_timeout(800); await pg.screenshot(path="/tmp/s_addagent.png")
        await pg.keyboard.press("Escape")
        await pg.goto("http://127.0.0.1:8080/#/runs"); await pg.wait_for_timeout(1000)
        await pg.click("tr.click"); await pg.wait_for_timeout(1000); await pg.screenshot(path="/tmp/s_run.png")
        print("errors:", errs)
        await b.close()
asyncio.run(main())
