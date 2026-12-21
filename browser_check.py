from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox", "--no-proxy-server"])
    for w, h in [(1280, 800), (390, 844)]:
        page = b.new_page(viewport={"width": w, "height": h})
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: print(e))
        page.goto("http://127.0.0.1:8021/")
        page.screenshot(path=f"/tmp/home{w}.png")
        page.click("#chips button")
        page.click("#guest")
        page.wait_for_selector("#quick button")
        page.screenshot(path=f"/tmp/cart{w}.png")
        page.click("#quick button")
        page.wait_for_selector(".track")
        page.wait_for_timeout(250)
        assert "PLACED" in page.inner_text("#feed")
        assert page.evaluate("document.body.scrollWidth<=innerWidth")
    b.close()
