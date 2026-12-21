import asyncio, subprocess
from playwright.async_api import async_playwright
async def main():
    a2=subprocess.Popen([__import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "..", "server", "downloads", "bbs-agent-linux-amd64"),"run","-config","/tmp/agent2/agent.json"],stdout=open("/tmp/agent2.log","a"),stderr=subprocess.STDOUT)
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = await b.new_page(viewport={"width":1440,"height":900}); errs=[]; pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto("http://127.0.0.1:8080/"); await pg.wait_for_timeout(400)
        await pg.fill("input[name=username]","admin"); await pg.fill("input[name=password]","Test12345678")
        await pg.click("button[type=submit]"); await pg.wait_for_timeout(2500)
        await pg.goto("http://127.0.0.1:8080/#/restore"); await pg.wait_for_timeout(800)
        await pg.select_option("#rj", index=1); await pg.wait_for_selector("tr[data-i]", timeout=30000)
        await pg.screenshot(path="/tmp/l1.png", clip={"x":230,"y":0,"width":1210,"height":520})
        print("errors:", errs); await b.close()
    a2.terminate()
asyncio.run(main())
