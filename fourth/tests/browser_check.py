"""Clicks through the real dashboard. Not run by pytest, because it needs a browser.

    pip install playwright
    python tests/browser_check.py [--channel msedge] [--shots folder] -- <start command>
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel")
    parser.add_argument("--shots", default="shots")
    parser.add_argument("command", nargs="+")
    args = parser.parse_args()
    Path(args.shots).mkdir(exist_ok=True)
    server = subprocess.Popen(args.command, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        for line in server.stdout:
            print(line, end="")
            found = re.search(r"http://127\S+", line)
            if found:
                break
        else:
            sys.exit("the dashboard did not start")
        with sync_playwright() as p:
            browser = p.chromium.launch(channel=args.channel)
            walk(browser.new_page(viewport={"width": 1200, "height": 850}), found.group(), args.shots)
            browser.close()
    finally:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(server.pid)], check=False)
        else:
            server.terminate()


def walk(page, url, shots):
    page.set_default_timeout(90_000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    def shot(name):
        page.screenshot(path=f"{shots}/{name}.png", full_page=True)

    page.goto(url)
    page.locator(".cells button").nth(5).click()
    page.wait_for_selector("text=auditor redid this step")
    shot("overview")
    page.click("nav >> text=Take part")
    page.select_option("section select >> nth=0", "hi")
    page.wait_for_selector("text=सहमति")
    page.select_option("section select >> nth=0", "ta")
    page.wait_for_selector("text=ஒப்புதல்")
    page.fill(".form input >> nth=0", "Meena Iyer")
    for name, value in {"age": "61", "kappa": "1.2", "lambda": "1.4"}.items():
        page.fill(f"[data-name={name}]", value)
    page.fill(".form textarea", "Meena Iyer, creatinine 1.1")
    for box in page.locator(".tick input").all():
        box.check()
    shot("take-part")
    page.click("text=Give consent")
    page.wait_for_selector("text=receipt checks out")
    page.fill("textarea", "Please explain the model")
    page.click("text=Send grievance")
    page.wait_for_selector("td:has-text('Grievance')")
    shot("person")
    page.click("text=Withdraw consent")
    page.wait_for_selector("text=A sealed copy is kept")
    page.click("nav >> text=Overview")
    page.click("text=someone in a batch withdraws")
    page.click("text=Rebuild without them")
    page.wait_for_selector("text=rebuilt with fresh noise")
    page.click("nav >> text=Duties")
    page.wait_for_selector("text=Please explain the model")
    for box in page.locator(".form textarea").all():
        box.fill("Laptop stolen from the records room")
    page.click("text=Prepare the notices")
    page.wait_for_selector("text=Breach at")
    page.locator("summary").nth(2).click()
    shot("duties")
    page.click("nav >> text=Evidence")
    page.click("text=Check everything")
    page.wait_for_selector("text=All passed")
    page.click("text=Run tamper tests")
    page.wait_for_selector("text=✓ Caught")
    assert page.locator("text=✕ Missed").count() == 0
    shot("evidence")
    page.click("nav >> text=Rules")
    page.wait_for_selector("text=CERT-In")
    shot("rules")
    page.set_viewport_size({"width": 390, "height": 800})
    for tab in ("Overview", "Take part", "Duties", "Rules"):
        page.click(f"nav >> text={tab}")
        page.wait_for_timeout(700)
        assert page.evaluate("document.documentElement.scrollWidth") <= 390, f"{tab} is too wide"
    shot("phone-rules")
    page.select_option("#run", "finance")
    page.click("nav >> text=Overview")
    page.wait_for_selector("text=Every batch in use")
    assert not errors, errors
    print("BROWSER CHECK PASSED")


if __name__ == "__main__":
    main()
