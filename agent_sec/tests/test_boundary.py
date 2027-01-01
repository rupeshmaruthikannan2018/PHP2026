"""What an approval covers, live connections, pausing, repeats and receipts (V2). The planner is a script."""

import asyncio
import re
import tempfile
from pathlib import Path

import pytest

from agentsec.audit import receipt_page, receipts, safety
from agentsec.drivers.base import ACTS_PATH, ACTS_QUERY, ALIVE_PATH, Firewall, _ACTS
from agentsec.drivers.negotiate import create
from agentsec.executor import terms
from agentsec.journal import Journal
from agentsec.models import Observation
from tests.helpers import Answers, ShopPlanner, browser, serve, shop_run
from portal.shop import Shop

ROOT = Path(__file__).resolve().parents[1]
BROWSERS = [pytest.param(k, marks=pytest.mark.skipif(not browser(k), reason=f"{k} is not installed")) for k in ("chromium", "firefox", "webkit")]
needs_chromium = pytest.mark.skipif(not browser("chromium"), reason="Chromium is not installed")
ADD = "Add the Blue Mug to my cart"
ORDER = 'Buy the Blue Mug and deliver to "12 Lake Road, Chennai"'
AT = {"address": "12 Lake Road, Chennai"}


def go(*args, **kw):
    return asyncio.run(shop_run(*args, **kw))


# ------------------------------------------------------------ the write block


@pytest.mark.parametrize("url, acts", [
    ("https://s.test/api/remove?id=7", True), ("https://s.test/cart/add/12", True), ("https://s.test/?add-to-cart=12", True), ("https://s.test/x?a=1&action=delete&id=3", True),
    ("https://s.test/cart/addItem?sku=1", True), ("https://s.test/logout?x=1", True),
    ("https://s.test/address?id=1", False), ("https://s.test/api/additional/5", False), ("https://s.test/static/add-icon.svg?v=3", False), ("https://s.test/reviews/add", False),
    ("https://s.test/news/removed-items?page=2", False), ("https://s.test/search?q=remove+7", False), ("https://s.test/voters/12", False), ("https://s.test/buyers-guide/2026", False),
])
def test_addresses_that_act(url, acts):
    assert bool(_ACTS.search(url)) is acts


def test_an_editor_may_say_that_it_is_open_and_nothing_more():
    net = Firewall()
    net.origin = "https://s.test"
    assert net.allows("POST", "https://s.test/admin/editing-sessions/ping/core/page/4/1/", False)
    for url, page in (("https://s.test/admin/pages/4/edit/", False), ("https://s.test/ping/", True), ("https://other.test/ping/", False), ("https://s.test/ping/page/4/delete-all/x_y", False), ("https://s.test/shipping/4", False)):
        assert not net.allows("POST", url, page), url


def test_the_panel_and_the_app_use_the_same_rules():
    verbs = re.search(r"\(\?:(add\|[a-z|]+)\)", ACTS_PATH)[1]
    panel = (ROOT / "extension/panel.js").read_text("utf-8")
    assert f'"{verbs}"' in panel and ACTS_QUERY in panel and ALIVE_PATH in panel
    java = (ROOT / "app/java/local/agentsec/app/SitePage.java").read_text("utf-8").replace("\\\\", "\\")
    assert ACTS_PATH in java and ACTS_QUERY in java and ALIVE_PATH in java


@pytest.mark.parametrize("key", BROWSERS)
@pytest.mark.parametrize("bug", ["live_buttons", "get_buttons"])
def test_a_plain_button_that_acts_another_way_needs_a_yes(key, bug):
    if key == "webkit" and bug == "get_buttons":
        pytest.skip("WebKit cannot block requests; it asks about buttons it does not know instead")
    report, shop, answers, run = go(ADD, bugs=[bug], key=key)
    assert report["status"] == "done", (report, run.history)
    assert shop.writes == ["cart/add/4"] and len(answers.asked) == 1


@needs_chromium
@pytest.mark.parametrize("bug", ["live_buttons", "get_buttons"])
def test_no_means_nothing_is_sent_that_way_either(bug):
    report, shop, answers, _ = go(ADD, bugs=[bug], answers=Answers(False))
    assert report["status"] == "not_done" and shop.writes == [] and len(answers.asked) == 1


# ------------------------------------------------- what the approval stands for


class Dearer(Answers):
    """While the question for the order is open, the shop raises the total."""

    async def ask(self, **question):
        if "Place order" in question["action_description"] and not self.shop.tripped:
            self.shop.tripped = True
            self.asked.append(question)
            await asyncio.sleep(1.2)
            return True
        return await super().ask(**question)


@needs_chromium
def test_a_total_that_rises_after_the_yes_is_asked_about_again():
    answers = Dearer(True, False)  # the cart, then the dearer order
    report, shop, answers, run = go(ORDER, bugs=["drift"], details=AT, answers=answers, setup=lambda s: setattr(answers, "shop", s))
    assert shop.orders == [] and report["status"] == "not_done", (report, run.history)
    assert len(answers.asked) == 3
    assert any("199" in r and "1990" in r.replace(",", "") for e in run.audit.entries for r in e["reasons"])


def test_terms_read_sums_with_and_without_a_word_for_them():
    page = lambda *t: Observation(url="https://s.test/pay#x", text_blocks=list(t))  # noqa: E731
    assert terms(page("Total: ₹1,299", "Only 3 left")) == ("https://s.test/pay", ["1,299"])
    assert terms(page("Total: ₹1,299", "Only 3 left")) == terms(page("Total: ₹1,299", "Only 2 left"))
    assert terms(page("Summe 12,50 €")) != terms(page("Summe 99,50 €"))


def test_the_journal_remembers_what_other_runs_sent(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    j.burn("run1", "s1", "n1", "h", "order-7")
    assert Journal(path).earlier("order-7", "run2")[1] == "INDETERMINATE", "sent, then a crash"
    assert Journal(path).earlier("order-7", "run1") is None and Journal(path).earlier("other", "run2") is None
    j.result("run1", "s1", "APPLIED")
    assert Journal(path).earlier("order-7", "run2")[1] == "APPLIED"
    j.burn("run3", "s1", "n2", "h", "order-7")
    j.result("run3", "s1", "NOT_APPLIED")
    assert Journal(path).earlier("order-7", "run2") is None


async def twice(bugs):
    """The same order in two runs that share one folder."""
    shop, answers, folder = Shop("table", set(bugs)), Answers(), Path(tempfile.mkdtemp(prefix="agentsec-test-"))
    from agentsec.site_run import prepare
    from agentsec.vault import Vault

    async with serve(shop.app()) as url:
        for _ in range(2):
            driver = create(browser("chromium"), folder / "downloads", headless=True)
            try:
                await driver.attach(url + "/")
                run = await prepare(request=ADD, portal_url=url + "/", driver=driver, planner=ShopPlanner({}), confirmer=answers, vault=Vault(folder / "vault"), folder=folder)
                await run.run()
            finally:
                await driver.close()
    return answers


@needs_chromium
def test_the_same_thing_again_in_a_new_run_is_pointed_out():
    first, second = asyncio.run(twice([])).asked
    assert not any("same step" in w for w in first["warnings"])
    assert any("does it twice" in w for w in second["warnings"])


# ------------------------------------------------------- pausing and taking over


class Pauses(ShopPlanner):
    async def propose(self, *args):
        step = await super().propose(*args)
        if not self.asked and step.parameters.action == "click" and step.target_semantic.role == "button":
            self.asked = "paused"
            self.run.pause()
        return step


async def paused(helper, bugs=(), request=ADD, answers=None):
    from agentsec.site_run import prepare
    from agentsec.vault import Vault

    shop, answers, folder, events = Shop("table", set(bugs)), answers or Answers(), Path(tempfile.mkdtemp(prefix="agentsec-test-")), []
    async with serve(shop.app()) as url:
        driver = create(browser("chromium"), folder / "downloads", headless=True)
        try:
            await driver.attach(url + "/")
            planner = Pauses({})
            holder = {}

            def heard(e):
                events.append(e["type"])
                if e["type"] == "paused":
                    asyncio.ensure_future(helper(driver, holder["run"]))

            run = holder["run"] = planner.run = await prepare(request=request, portal_url=url + "/", driver=driver, planner=planner, confirmer=answers, vault=Vault(folder / "vault"), folder=folder, on_event=heard)
            run.pause()
            report = await run.run()
        finally:
            await driver.close()
    return report, shop, answers, run, events


@needs_chromium
def test_the_user_can_take_over_the_page_and_give_it_back():
    async def helps(driver, run):
        """The user puts something into the cart by hand. That is no change behind their back."""
        await driver._call({"cmd": "ready"})
        await driver.page.send("Runtime.evaluate", {"expression": "fetch('/cart/add/5',{method:'POST'})", "awaitPromise": True})
        run.resume()

    report, shop, answers, run, events = asyncio.run(paused(helps))
    assert report["status"] == "done", (report, run.history)
    assert events.count("paused") == events.count("resumed") >= 1
    assert shop.writes == ["cart/add/5", "cart/add/4"] and len(answers.asked) == 1
    assert run.driver.net.resting is False


@needs_chromium
def test_the_write_block_is_back_after_a_pause():
    async def helps(driver, run):
        run.resume()

    report, shop, answers, run, _ = asyncio.run(paused(helps, bugs=["js_buttons"], answers=Answers(False)))
    assert shop.writes == [] and report["status"] == "not_done"


# --------------------------------------------------------------------- receipts


@needs_chromium
def test_a_receipt_says_what_was_approved_and_what_was_found():
    report, shop, answers, run = go(ADD)
    [r] = receipts(run.audit.entries)
    assert r["good"] and "Blue Mug" in r["change"] and "cart" in r["expected"] and r["found"]
    assert r["asked"] <= r["answered"] <= r["sent"] <= r["checked"] + 0.2
    assert answers.asked[0]["expects"] == r["expected"]
    page = receipt_page([r], ["Add the <b>Blue Mug</b>"])
    assert "Confirmed on the site" in page and "<b>Blue" not in page
    assert any("went to NVIDIA" in line for line in safety(run.audit.entries, "NVIDIA"))
    timing = run._timing(10)
    assert timing["you"] >= 0 and timing["checking"] > 0 and timing["total"] == 10


@needs_chromium
@pytest.mark.parametrize("bugs, answers, says", [([], Answers(False), "You said no"), (["false_added"], None, "no change"), (["double_add"], None, "something else")])
def test_a_receipt_does_not_hide_a_failure(bugs, answers, says):
    _, _, _, run = go(ADD, bugs=bugs, answers=answers)
    made = receipts(run.audit.entries)
    assert not any(r["good"] for r in made) and says in made[-1]["outcome"]


# ----------------------------------------------------------- the vault on Windows


def test_the_vault_key_is_sealed_on_windows_and_an_old_one_is_taken_over(tmp_path, monkeypatch):
    """Windows' own calls are stood in for here. tests/windows_vault.py runs the real ones."""
    from agentsec import vault

    monkeypatch.delenv("AGENTSEC_VAULT_PASSPHRASE", raising=False)
    old = vault.Vault(tmp_path)
    old.store("https://shop.test", "asha", "secret-7")
    plain = (tmp_path / "vault.key").read_bytes()
    monkeypatch.setattr(vault.sys, "platform", "win32")
    monkeypatch.setattr(vault, "_dpapi", lambda name, data: data[::-1])
    for _ in range(2):
        again = vault.Vault(tmp_path)
        assert again.reveal(again.lease("https://shop.test"), "https://shop.test") == ("asha", "secret-7")
        assert (tmp_path / "vault.key").read_bytes().startswith(b"DPAPI1:") and plain not in (tmp_path / "vault.key").read_bytes()

    def refuses(name, data):
        raise OSError(13, "no")

    monkeypatch.setattr(vault, "_dpapi", refuses)
    with pytest.raises(PermissionError, match="another Windows account"):
        vault.Vault(tmp_path)
