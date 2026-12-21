import asyncio
from playwright.async_api import async_playwright
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
        pg = await b.new_page(viewport={"width":1300,"height":1100}); errs=[]; pg.on("pageerror", lambda e: errs.append(str(e)))
        await pg.goto("http://127.0.0.1:8080/"); await pg.wait_for_timeout(400)
        await pg.fill("input[name=username]","admin"); await pg.fill("input[name=password]","Test12345678")
        await pg.click("button[type=submit]"); await pg.wait_for_timeout(800)
        await pg.goto("http://127.0.0.1:8080/#/targets"); await pg.wait_for_timeout(800)
        await pg.click("#addRS"); await pg.wait_for_timeout(300)
        await pg.fill("#rsf [name=name]","Offsite REST"); await pg.fill("#rsf [name=host]","10.0.0.2")
        await pg.click("#rsf button.primary"); await pg.wait_for_timeout(1000)
        await pg.locator(".modal-box").screenshot(path="/tmp/rs1.png")
        print("errors:", errs); await b.close()
asyncio.run(main())
