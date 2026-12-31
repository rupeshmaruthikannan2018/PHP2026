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


def saved(page, button, shots):
    """Download a file the way a person does, and keep it."""
    with page.expect_download() as got:
        page.click(f"button:has-text('{button}')")
    path = Path(shots) / got.value.suggested_filename
    got.value.save_as(path)
    return str(path)


def independent(*args):
    """The checker as a stranger runs it, on files that went through a browser."""
    tool = Path(__file__).resolve().parents[1] / "consenttrace" / "verify.py"
    done = subprocess.run([sys.executable, str(tool), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    assert done.returncode == 0, done.stdout + done.stderr


def personal(page, link, shot, errors):
    """What one person sees: their own page, in their language, and nothing else."""
    own = page.context.browser.new_page(viewport={"width": 390, "height": 800})
    own.set_default_timeout(90_000)
    own.on("pageerror", lambda e: errors.append(str(e)))
    own.goto(link)
    own.wait_for_selector("[aria-label=Language]")
    assert own.locator("nav a").count() == 0
    own.select_option("[aria-label=Language]", "ta")
    own.wait_for_selector("button:has-text('ஒப்புதலைத் திரும்பப் பெறு')")
    assert own.evaluate("document.documentElement.scrollWidth") <= 390
    shot("personal-ta", own)
    own.select_option("[aria-label=Language]", "hi")
    own.click("button:has-text('सहमति वापस लें')")
    own.wait_for_selector("li:has-text('जुड़ी प्रणालियाँ: 1')")
    shot("personal-preview", own)
    own.click("button:has-text('हाँ, वापस लें')")
    own.wait_for_selector(".tag:has-text('वापस ली गई')")
    shot("personal-hi", own)
    own.emulate_media(media="print")
    assert not own.locator("button:visible").count() and own.locator(".pair").first.is_visible()
    shot("print", own)
    own.close()


def colleague(page, url, shot, errors):
    """A colleague's link shows only what their job needs."""
    theirs = page.context.browser.new_page(viewport={"width": 390, "height": 800})
    theirs.on("pageerror", lambda e: errors.append(str(e)))
    theirs.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    theirs.goto(url)
    theirs.click("nav >> text=Duties")
    theirs.wait_for_selector("text=Requests from people")
    assert theirs.locator("nav a").count() == 4 and not theirs.locator("text=Report a breach").count()
    theirs.click("nav >> text=People")
    theirs.locator("table a").first.click()
    theirs.wait_for_selector("text=How the data was used")
    theirs.goto(url.split("#")[0] + "#/proof")
    theirs.wait_for_selector("text=Every training step")
    assert not theirs.locator("text=Try a withdrawal").count()
    shot("colleague", theirs)
    theirs.close()


def own_project(page, shot):
    """From files to a trained model without leaving the browser."""
    page.goto(page.url.split("#")[0] + "#/overview")
    page.select_option("#run", "+")
    page.click("text=No file at hand")
    page.click("button.act:text-is('diabetes')")
    page.wait_for_selector("text=people of 3,000 agreed")
    page.select_option("[aria-label='What bmi is for']", "leave")
    page.wait_for_selector("text=because you chose so")
    page.fill("[aria-label='Highest possible, age']", "110")
    page.press("[aria-label='Highest possible, age']", "Tab")
    for label, value in {"Name of the project": "Clinic check", "Who builds": "City Lab", "Where people": "help@example.com",
                         "What this makes": "Earlier checks. A doctor decides."}.items():
        page.fill(f"label:has-text('{label}') input", value)
    page.fill("label:has-text('The exact text') textarea", "May we use your data to train a model?")
    shot("setup")
    page.click("text=It is right, start training")
    page.wait_for_selector("text=Every batch has live consent")
    assert page.locator("#run").input_value().startswith("clinic-check")
    page.click("nav >> text=People")
    page.fill("[type=search]", "a-00007")
    page.click("button:has-text('Find')")
    page.wait_for_selector("table tr:nth-child(2):last-child")
    page.click(".tabs >> text=Add from a file")
    page.wait_for_selector("text=Add people from a file")


def other_models(page, shot):
    """Check a training file, watch the model, and see a withdrawal reach it."""
    page.click("nav >> text=Models")
    page.click("text=Try with made-up data")
    page.wait_for_selector("text=First tick the box")
    page.check(".tick input")
    page.click("text=Try with made-up data")
    page.wait_for_selector("text=rows may be used for training right now")
    page.wait_for_selector("text=No consent covers these columns")
    shot("models")
    page.fill("label:has-text('Name of the model') input", "Readmission model")
    page.click("text=Watch this model")
    page.wait_for_selector(".tag:has-text('In order')")
    page.click("text=Try with made-up data")
    page.wait_for_selector("text=First tick the box")


def walk(page, url, shots):
    page.set_default_timeout(90_000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    def shot(name, at=page):
        at.screenshot(path=f"{shots}/{name}.png", full_page=True)

    page.goto(url)
    page.locator(".cells button").nth(5).click()
    page.wait_for_selector("text=The auditor redid this step")
    shot("overview")
    page.click("text=Enter the details")
    page.fill("[data-name=age]", "84")
    for name in ("sex", "mgus"):
        page.select_option(f"[data-name={name}]", index=1)
    page.click("text=Get the estimate")
    page.wait_for_selector("text=A person has to decide")
    assert page.input_value("[data-name=age]") == "84"  # what was typed stays beside the answer
    shot("ask")

    page.click("nav >> text=People")
    page.click("text=Give consent")
    page.select_option("[aria-label=Language]", "hi")
    page.wait_for_selector("button:has-text('सहमति दें')")
    page.select_option("[aria-label=Language]", "ta")
    page.wait_for_selector("button:has-text('ஒப்புதல் அளிக்கிறேன்')")
    page.click("button:has-text('ஒப்புதல் அளிக்கிறேன்')")
    page.wait_for_selector("text=பெரியவர்களுக்கு மட்டுமே")
    assert not page.locator("text=The person's details").count() and not page.locator("[data-name] >> text=Choose").count()
    sizes = [b.bounding_box() for b in page.locator(".equal button").all()]
    assert len(sizes) == 2 and sizes[0]["width"] == sizes[1]["width"]  # yes and no look alike
    page.fill("label:has-text('பெயர்') input", "Meena Iyer")
    for name, value in {"age": "61", "kappa": "1.2", "lambda": "1.4"}.items():
        page.fill(f"[data-name={name}]", value)
    for name in ("sex", "mgus", "death"):
        page.select_option(f"[data-name={name}]", index=1)
    page.fill("label:has-text('குறிப்பு') textarea", "Meena Iyer, creatinine 1.1")
    for box in page.locator(".tick input").all():
        box.check()
    shot("give-consent")
    page.click("button:has-text('ஒப்புதல் அளிக்கிறேன்')")
    page.wait_for_selector("text=receipt checks out")
    page.click("nav >> text=Overview")
    page.wait_for_selector("text=1 person joined since")
    shot("joined")
    page.click("text=Train again with them")
    page.wait_for_selector("text=The new model is in use")
    assert page.locator("text=joined since").count() == 0
    page.go_back()
    page.wait_for_selector("text=receipt checks out")
    page.fill("textarea", "Please explain the model")
    page.click("text=Send grievance")
    page.wait_for_selector("text=Answer by")
    page.click("text=Correct a mistake")
    page.fill("details input[data-name=age]", "62")
    page.click("details button:has-text('Save')")
    page.wait_for_selector("dd:text-is('62')")
    page.click("text=Renew, or change what is allowed")
    page.select_option("details [aria-label='Use limit']", "2")
    page.click("details button:has-text('ஒப்புதல் அளிக்கிறேன்')")
    page.wait_for_selector("text=of at most 2")
    page.wait_for_selector("text=receipt checks out")
    shot("person")
    page.click("button:has-text('Withdraw consent')")
    page.click("text=Keep it")
    page.click("button:has-text('Withdraw consent')")
    page.click("text=Yes, withdraw")
    page.wait_for_selector("text=Sealed until")
    withdrawn = page.url.split("/")[-1]
    if page.locator("text=Rebuild it without this person").count():  # chance decides who was trained on
        page.click("text=Rebuild it without this person")
        page.click("text=Rebuild without them")
        page.wait_for_selector("text=rebuilt with fresh noise")
        page.go_back()
    page.click("text=Get proof of removal")
    page.wait_for_selector("text=✓ The auditor signed")
    page.wait_for_selector("text=receipt checks out")
    shot("proof-of-removal")
    independent(saved(page, "Download receipt", shots))

    other_models(page, shot)
    page.click("nav >> text=People")
    page.click(".tabs >> text=Links for everyone")
    with page.expect_download() as got:
        page.click("text=Make the list")
    assert "/#me-" in Path(got.value.path()).read_text(encoding="utf-8")
    page.click("nav >> text=Overview")
    page.click("text=Try a withdrawal")
    page.wait_for_selector("text=Someone withdrew their consent")
    page.wait_for_selector("text=A rebuild repeats")
    shot("withdrawn")
    page.click("text=Rebuild without them")
    page.wait_for_selector("text=rebuilt with fresh noise")

    page.wait_for_selector("text=Before the last rebuild")

    page.click("nav >> text=Duties")
    page.click(".tabs >> text=Staff and systems")
    page.click("text=Connect a system")
    page.fill("label:has-text('System name') input", "Hospital records")
    page.click("text=Create its key")
    page.wait_for_selector("text=Copy it now")
    assert page.input_value("[aria-label=Key]").startswith("sys-")
    page.wait_for_selector("text=/✓ Up to date|waiting since/")
    shot("connected")
    page.click("text=Add a colleague")
    page.fill("label:text-is('Name') input", "Asha")
    page.click("text=Create the link")
    page.wait_for_selector("text=Link for Asha")
    colleague(page, page.input_value("[aria-label=Link]"), shot, errors)
    page.click(".tabs >> text=Requests")
    page.click("button:has-text('See who')")
    page.locator("table a").first.click()
    page.wait_for_selector(".notice[lang]")
    shot("ending-soon")
    page.click("summary:has-text('Personal link')")
    page.click("button:has-text('Make a personal link')")
    personal(page, page.input_value("[aria-label='Personal link']"), shot, errors)
    page.click("nav >> text=Duties")
    page.click(".tabs >> text=Staff and systems")
    page.wait_for_selector("text=waiting since")
    page.click(".tabs >> text=Requests")
    page.fill("[aria-label=Answer]", "It estimates risk from blood tests.")
    page.click("button:has-text('Answer')")
    page.wait_for_selector("text=Answer saved")
    page.click(".tabs >> text=Data breach")
    page.click("text=Report a breach")
    for box in page.locator(".form textarea").all():
        box.fill("Laptop stolen from the records room")
    page.click("text=Prepare the notices")
    page.wait_for_selector("text=Breach at")
    page.click("summary:has-text('full report')")
    page.fill("label:has-text('Why it happened') textarea", "The room was not locked")
    page.click("text=Add to the report")
    page.wait_for_selector("pre:has-text('The room was not locked')")
    page.click(".tabs >> text=Requests")
    page.wait_for_selector("text=still has notices to send")
    page.click(".tabs >> text=Who looked at what")
    page.click("text=Open a sealed record")
    page.fill("label:has-text('Full consent ID') input", withdrawn)
    page.fill("label:has-text('Written order') input", "Order 12 of 2026")
    page.fill("label:has-text('Legal reason') input", "Section 36")
    page.click("text=Open and log it")
    page.wait_for_selector("dd:text-is('62')")
    page.wait_for_selector("td:text-is('Order 12 of 2026')")
    shot("duties")

    page.click("nav >> text=Overview")
    page.wait_for_selector(".hero")
    if page.locator("text=Rebuild without them").count():  # the person above may have been trained on
        page.click("text=Rebuild without them")
        page.wait_for_selector("text=Every batch has live consent")
    page.click("nav >> text=Proof")
    page.click("text=Check everything")
    page.wait_for_selector("text=All passed")
    page.click("text=Run tamper tests")
    page.wait_for_selector("text=✓ Caught")
    assert page.locator("text=✕ Missed").count() == 0
    page.click("text=Run the attack")
    page.wait_for_selector("text=Chance alone gives 50%")
    page.click("text=Files for an auditor")
    trust = saved(page, "Download public keys", shots)
    independent(saved(page, "Make a passport", shots), "--trust", trust, "--model", saved(page, "Download the model", shots))
    independent(saved(page, "Download evidence", shots), "--trust", trust, "--max-age", "1")
    shot("evidence")
    page.click(".tabs >> text=Privacy")
    page.wait_for_selector("text=People in more than one project")
    shot("privacy")
    page.click(".tabs >> text=Rules")
    page.wait_for_selector("text=CERT-In")
    shot("rules")
    page.click(".tabs >> text=History")
    page.wait_for_selector("text=Model released after inspection")

    page.emulate_media(color_scheme="dark")
    page.set_viewport_size({"width": 390, "height": 800})
    for path in ("overview", "people", "people/join", "people/links", "models", "duties", "duties/breach", "duties/team", "duties/records", "proof",
                 "proof/privacy", "proof/rules", "proof/log", "guide", "setup"):
        page.goto(url.split("#")[0] + "#/" + path)
        page.wait_for_selector("main:not(.busy)")
        page.wait_for_timeout(500)
        assert page.evaluate("document.documentElement.scrollWidth") <= 390, f"{path} is too wide"
        shot("phone-" + path.replace("/", "-"))
    own_project(page, shot)
    page.select_option("#run", "finance")
    page.goto(url.split("#")[0] + "#/overview")
    page.wait_for_selector("text=Every batch has live consent")
    page.reload()
    page.wait_for_selector("text=Every batch has live consent")
    assert page.locator("#run").input_value() == "finance"
    assert not errors, errors
    print("BROWSER CHECK PASSED")


if __name__ == "__main__":
    main()
