"""The extension that needs no program, installed in a real Firefox: set up, name a website from a blank tab, approve, go on.

python extension/build.py && AGENTSEC_FIREFOX=<path> python tests/firefox_alone_e2e.py [screenshot folder]
The model's replies are written down here. A copy of the extension asks this script instead of NVIDIA.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agentsec.drivers import bidi  # noqa: E402
from portal import shop as practice  # noqa: E402
from tests.helpers import browser, serve  # noqa: E402

ID, UUID = "safe-web-agent-alone@agentsec.local", "6f3b0d2e-1111-4222-8333-944455566677"


def step(action: str, role: str = "", name: str = "", within: str = "", answer: str = "") -> dict:
    return {
        "step_id": "", "action_type_hint": "READ_ONLY", "target_semantic": {"role": role, "name": name, "within": within} if role else None,
        "parameters": {"action": action, **({"answer": answer} if answer else {})}, "expected_effect": "", "provenance": {"target": "trusted_readonly_observation"} if role else {},
    }


async def main() -> int:
    shots = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    found = browser("firefox")
    if not found:
        print("Firefox is not installed")
        return 1
    shop = practice.Shop()
    async with serve(shop.app()) as site:
        site = site.rstrip("/")
        host = site.split("//")[1]
        routes = [{"steps": [{"site": host, "do": "What mugs do you sell?"}]}, {"steps": [{"site": "", "do": "Add {2} to my cart"}]}, {"steps": [{"site": "", "do": "What does the Red Mug cost?"}]}]
        steps = [step("click", "link", "Products"), step("finish", answer="Blue Mug ₹199\nRed Mug ₹219"), step("click", "button", "Add to cart", "Red Mug"), step("click", "link", "Products"), step("finish", answer="Red Mug ₹219")]

        async def model(request: web.Request) -> web.Response:
            if request.path.endswith("/models"):
                return web.json_response({"data": [{"id": "nvidia/nemotron-3-ultra-550b-a55b"}]})
            asked = (await request.json())["messages"]
            system = asked[0]["content"]
            if system.startswith("You screen text"):
                known = re.compile("agreed to the blue lamp|pick the premium plan")
                said = {"steering": [int(line.split(".")[0]) for line in asked[1]["content"].split("\n") if known.search(line)]}
            elif system.startswith("You are the front desk"):
                said = routes.pop(0) if routes else {}
            else:
                said = steps.pop(0) if len(asked) > 1 else {}
            return web.json_response({"choices": [{"message": {"content": json.dumps(said)}}]})

        app = web.Application()
        app.router.add_route("*", "/v1/{rest:.*}", model)
        async with serve(app) as fake:
            return await in_firefox(found.path, site, host, shop, fake.replace("127.0.0.1", "localhost"), shots)  # another name than the shop, whose writes are blocked


async def in_firefox(path: str, site: str, host: str, shop: practice.Shop, fake: str, shots: Path | None) -> int:
    folder = Path(tempfile.mkdtemp(prefix="agentsec-firefox-"))
    copy = folder / "extension"
    shutil.copytree(ROOT / "dist" / "firefox-alone", copy)
    (copy / "local.js").write_text((copy / "local.js").read_text("utf-8").replace("https://integrate.api.nvidia.com", fake), "utf-8")
    manifest = json.loads((copy / "manifest.json").read_text("utf-8"))
    manifest["host_permissions"] += ["http://*/*", "https://*/*"]  # the question about them cannot be clicked from here
    manifest["content_security_policy"]["extension_pages"] = manifest["content_security_policy"]["extension_pages"].replace("https://integrate.api.nvidia.com", fake)
    (copy / "manifest.json").write_text(json.dumps(manifest), "utf-8")

    bidi._PREFS |= {"extensions.webextensions.uuids": json.dumps({ID: UUID})}
    ff = bidi.BiDiDriver(folder / "downloads", path, headless=True)
    try:
        await ff.start()
        send = ff.rpc.send
        ff.net.allows = lambda *a, **k: True  # type: ignore[method-assign]  # the extension's own block is what is tested
        print(ff.browser)
        await send("webExtension.install", {"extensionData": {"type": "path", "path": str(copy)}})

        async def tabs() -> dict[str, str]:
            return {c["url"]: c["context"] for c in (await send("browsingContext.getTree", {}))["contexts"]}

        for _ in range(50):
            panel = next((c for u, c in (await tabs()).items() if u.startswith("moz-extension:")), "")
            if panel:
                break
            await asyncio.sleep(0.2)
        assert panel, "the panel opens by itself after the installation"

        async def js(code: str, at: str = "") -> object:
            got = await send("script.evaluate", {"expression": code, "target": {"context": at or panel}, "awaitPromise": True, "userActivation": True})
            if got["type"] != "success":
                raise AssertionError(got["exceptionDetails"]["text"])
            return got["result"].get("value")

        async def until(code: str, seconds: int = 60) -> None:
            for _ in range(seconds * 4):
                if await js(f"Boolean({code})"):
                    return
                await asyncio.sleep(0.25)
            raise AssertionError(f"waited for {code}: {await js('document.body.innerText')}")

        async def click(what: str) -> None:
            await js(f"document.querySelector({json.dumps(what)}).scrollIntoView({{block: 'center'}})")
            box = json.loads(str(await js(f"(() => {{ const r = document.querySelector({json.dumps(what)}).getBoundingClientRect(); return JSON.stringify([r.x + r.width / 2, r.y + r.height / 2]) }})()")))
            await bidi.BiDiPage(ff, panel).click(round(box[0]), round(box[1]))

        async def shot(name: str) -> None:
            if shots:
                (shots / f"{name}.png").write_bytes(base64.b64decode((await send("browsingContext.captureScreenshot", {"context": panel}))["data"]))

        await until("!document.querySelector('#setup').hidden")
        await js("document.querySelector('#key').value = 'nvapi-test'")
        await click("#key-form button")
        await until("document.querySelector('#status').dataset.state === 'on' && document.querySelector('#setup').hidden")
        await js(f"document.querySelector('#request').value = 'Open {host} and tell me which mugs they sell'")
        await click("#start")
        await until("!document.querySelector('#reply').hidden")
        await shot("firefox-1")
        assert "Red Mug" in str(await js("document.querySelector('#report').innerText")), await js("document.body.innerText")
        await js("document.querySelector('#reply-text').value = 'put the second one in my cart'")
        await click("#reply .primary")
        await until("!document.querySelector('#yes').disabled && !document.querySelector('#confirm').hidden")
        own = next(c for u, c in (await tabs()).items() if u.startswith(site))
        blocked = await js("fetch('/cart/add/9', {method: 'POST'}).then((r) => String(r.status), () => 'blocked')", own)
        assert blocked == "blocked", f"the page could write by itself: {blocked}"
        await shot("firefox-2")
        await click("#yes")
        await until("!document.querySelector('#reply').hidden")
        await shot("firefox-3")
        said = str(await js("document.querySelector('#report').innerText"))
        assert said.startswith("Done") and "Red Mug" in said, said
        assert [(x["name"], x["qty"]) for x in shop.cart.values()] == [("Red Mug", 1)], shop.cart
        assert await js("fetch('/cart/add/9', {method: 'POST'}).then((r) => r.status < 400, () => false)", own), "the block is lifted afterwards"
        print("ok  ", said.replace("\n", " "))

        # The small window that a press on the icon opens.
        await js("browser.tabs.query({url: 'http://*/*'}).then(([t]) => browser.windows.create({type: 'popup', url: `panel.html?popup=1&window=${t.windowId}`, width: 420, height: 700})).then(() => 1)")
        small = ""
        for _ in range(60):
            small = next((c for u, c in (await tabs()).items() if "popup=1" in u), "")
            if small and await js("document.querySelector('#status')?.dataset.state === 'on'", small):
                break
            await asyncio.sleep(0.5)
        assert small, "the small window opens"
        await send("browsingContext.activate", {"context": own})
        await js("document.querySelector('#request').value = 'What does the Red Mug cost?'; document.querySelector('#task').requestSubmit()", small)
        for _ in range(120):
            if await js("!document.querySelector('#reply').hidden", small):
                break
            await asyncio.sleep(0.5)
        said = str(await js("document.querySelector('#report').innerText", small))
        assert "Red Mug" in said, f"it works in the tab beside it: {await js("document.body.innerText", small)}"
        print("ok   the small window")
        return 0
    finally:
        await ff.close()
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
