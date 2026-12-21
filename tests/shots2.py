import asyncio, subprocess
from playwright.async_api import async_playwright
async def main():
    agent=subprocess.Popen([__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "..", "server", "downloads", "bbs-agent-linux-amd64"),"run","-config","/tmp/agenttest/agent.json"],stdout=open("/tmp/agent.log","a"),stderr=subprocess.STDOUT)
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = await b.new_page(viewport={"width":1440,"height":1000})
        errs=[]; pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto("http://127.0.0.1:8080/"); await pg.wait_for_timeout(400)
        await pg.fill("input[name=username]","admin"); await pg.fill("input[name=password]","Test12345678")
        await pg.click("button[type=submit]"); await pg.wait_for_timeout(1000)
        await pg.goto("http://127.0.0.1:8080/#/restore"); await pg.wait_for_timeout(800)
        await pg.select_option("#rj", index=2); await pg.wait_for_selector("tr[data-i]", timeout=30000)
        await pg.screenshot(path="/tmp/r1.png", full_page=True)
        await pg.click("tr[data-i]"); await pg.wait_for_selector("[data-d]", timeout=30000)
        await pg.click("[data-d]"); await pg.wait_for_timeout(300); await pg.wait_for_selector("[data-d]", timeout=30000)
        await pg.click("[data-c='0']"); await pg.wait_for_timeout(300)
        await pg.screenshot(path="/tmp/r2.png", full_page=True)
        await pg.goto("http://127.0.0.1:8080/#/targets"); await pg.wait_for_timeout(800)
        await pg.click("#addT"); await pg.wait_for_timeout(400); await pg.screenshot(path="/tmp/r3.png", clip={"x":170,"y":40,"width":1100,"height":330})
        print("errors:", errs)
        await b.close()
    agent.terminate()
asyncio.run(main())
