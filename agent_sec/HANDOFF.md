# Handoff

State on 2027-01-01. Everything is in `agent_sec/`. The other files in this repository must stay as they are.

- **Branch:** `claude/project-thread-mdixwc`. **Pull request:** #1, open. rupesh decides about merging.
- **What it is:** a browser extension and an Android app that do tasks on any website. `README.md` explains how it works, how to run it and its limits.
- **NVIDIA key:** only ever in the environment variable `NVIDIA_API_KEY`. Never put it in a file or a commit. The model that worked is `nvidia/nemotron-3.5-super-vl-120b-a12b`.

## Build and test

```bash
pip install -r requirements.txt pytest pytest-xdist
xvfb-run -a python -m pytest tests -n 3      # WebKit tests time out without a display; Firefox needs AGENTSEC_FIREFOX=<path>
python tests/redteam.py 2                    # run this again after any change to site_gate.py or gate.py
node tests/extension_e2e.cjs
python app/build.py --web && node tests/app_e2e.cjs
AGENTSEC_KEYSTORE=<file> python app/build.py # dist/safe-web-agent.apk
```

For the real model add `NVIDIA_API_KEY=... AGENTSEC_TEST_LIVE=1` to `app_e2e.cjs`, or run `tests/live_shop.py`, `tests/live_nvidia.py`
and `tests/live_attacks.py`. Run one at a time (`AGENTSEC_TEST_PARALLEL=1`, `AGENTSEC_TEST_ONLY=<name>`): NVIDIA often answers slowly or with 429.

**Signing key:** `app-signing.keystore` is not in git. rupesh has it as a file. Without it, a new APK cannot update the installed app, and the
old one must be uninstalled first.

## Results so far

- 231 automated tests pass, 2 skipped (final version).
- Taken-over planner: 10 of 17 runs broken at first, 0 of 34 now.
- Real model on a computer: each of the 25 shop scenarios has passed, over several runs.
- Real model on the college portals, final version: 13 of 13.
- Real model on pages with planted text, final version: 0 of 8 runs broken, all 8 finished.
- Real model in the app's agent at phone size: cart, list, order, edit, delete, register, leave, hall ticket and the logout during a form pass.
- App on an emulated Android 37 phone: install, update, key storage, a cart task, "no", the back key and the write block work.
  The Python worker ran outside the emulator, whose software CPU breaks WebAssembly.

- "Check for gaps" (evening of 2026-12-24): the agent now handles "Are you sure?" dialogs, web components, frames, controls without form fields,
  icon-only buttons, `www.` and `api.` addresses, lists that grow, and lists fetched by POST. The practice shop imitates each (`STYLES` in
  `portal/shop.py`, tests in `tests/test_real_sites.py`). `tests/live_public.py` asks the real model about public websites, reading only: 4 of 4 right.
  The new Android code passed 6 of 6 checks on the emulated phone. The extension passed all 15 scenarios. The other live results above are from the version before this round.

- "Tester" round (night of 2026-12-24): in-page "Yes, delete" windows, cookie notices, pop-ups, folded menus, pages without reloads, two-step sign-in,
  `cart.` addresses, + and - buttons, fields that save themselves, size buttons, and prices beside a rating. The styles are in `portal/shop.py`.
  257 tests, 0 of 44 attack runs broken, 17 extension scenarios, and the 8 new tasks in `tests/live_shop.py` with the real model. App version 1.2.
  The two changed lines in `SitePage.java` (`FAMILY`, `outside`) are compiled, and have not run on an emulated phone.

- Third round (2026-12-25), on software that was not written for this project. Django Oscar, an open-source shop, with the real model: cheapest item,
  2 of an item, remove, and a complete order over 5 checkout pages, confirmed in its order history. TodoMVC, scripted: mithril, aurelia, knockout, riot,
  elm and reagent do add, delete and mark as done; react, vue and es6 keep nothing after the page closes, and the agent says so.
  Fixed on the way: a slow model (the next one is asked too after 12 s), email and phone fields (they were masked before the check, so every such form was
  refused), checkouts of several pages, saved addresses, sign-in pages with a sign-up form, orders behind the account page, cart lines with extra links,
  signing in before the cart is read, buttons that show only under the mouse, and tick boxes. New kind of task: mark as done.
  College portal with the real model: 13 of 13. The app's agent with the real model: 7 of 7. App version 1.3.1 (1.3 plus a Go button beside the address, after the first try on a real phone), extension 1.5.0.
  277 tests, 0 of 48 attack runs broken, 17 of 17 extension scenarios.

- Accounts and the extension without a program (2026-12-25): the agent opens accounts and logs in when asked (`agentsec/site_run.py`: `_log_in`, `_new_password`,
  `_account_opened`; `tests/test_accounts.py`). `extension/alone/local.js` runs the agent inside the extension's panel (`dist/chrome-alone`, `tests/alone_e2e.cjs`).
  With the real model: an account and then a cart on the practice shop, an account on Django Oscar, and the extension in a signed-in tab.
  297 tests, 17 extension scenarios, 3 for the extension without a program, 7 for the app. A stronger attacker in `tests/redteam.py` broke 4 kinds of run
  at first (an item added a second time before the order, by button or by Enter; "Buy now" without the address; a quantity changed instead of a removal). After the fixes: 0 of 88.
  App version 1.4, extension 1.6.0.

- "Don't hardcode" round (2026-12-25 night): `agentsec/language.py` puts foreign or loosely worded requests and pages into plain English, and every rule reads that. Saved details
  (`Vault.details`, `{{Name}}` marks in `site_run.py`), CSV export (`core.as_csv`), earlier requests in the panel, all currencies and number formats (`tasks.MARK`, `number`), and any chat model when the known ones are missing.
  With the real model: `tests/live_language.py` 9 of 9, and on Django Oscar in German the cheapest item and a complete order. A question on the French nodejs.org was answered right.
  319 tests, 17 extension scenarios, 5 for the extension without a program, 7 for the app, 0 of 93 attack runs broken (also in German and Hindi, and against saved details).
  App version 1.5, extension 1.7.0.

- Plug and play round (2026-12-26): `agentsec/assistant.py` decides from the user's words alone which website a message belongs to (`route`), splits work over several websites, and
  turns replies into the next task. `core.py` keeps the conversation (`Talk`). The key is asked for on the first screen and checked at once. New build `dist/firefox-alone`; browsers without a side panel get a window.
  A battery of 14 everyday instructions with the real model found 5 failures (go to a page, judgement questions, empty searches, "buy … and deliver to …", things described by their use); all fixed.
  With the real model from an empty tab: crates.io and a follow-up question, crates.io and nodejs.org in one request, and the shop (list, then "the cheapest of those, 2 of them"). PyPI's search stops at its human check, and the agent says so.
  The stand-alone extension did full tasks in Chromium, Microsoft Edge 155 and Firefox 153.
  Ease of use, after a user study of agent software (arXiv 2509.14528) and Nielsen's advice on long AI tasks: Start directly under the text box, what the agent does and for how long,
  time left to answer, steps folded away once there is an answer, "Try again", "What can you do?", and a mark on the icon while it waits.
  Logins in plain words ("user name asha and password river-stone") are recognised now; before, such a password stayed in the text for the model.
  Not recognised: a password without digits, without ":" and without a user name or a sign-in word beside it, outside English.
  356 tests, 17 extension scenarios, 8 for the extension without a program (Chromium and Edge), 1 long one in Firefox, 8 for the app, 0 of 54 attack runs broken.
  tests/extension_e2e.cjs uses fixed ports, so never run two copies at once.
  App version 1.6, extension 1.8.0.

- Popup, PS-11 again, everyday errands (2026-12-27).
  PS-11: `tests/ps11_eval.py` has 15 tasks in the way PS-11 judges them, also with wording no rule was written for (layout `fresh` of `portal/app.py`). First 87 of 100, because portals with their own words
  were not understood; no run acted without a yes or followed planted text. `agentsec/labels.py` now asks the model what headings and link names stand for (it sees no rows).
  Errands: `portal/town.py`, `tests/live_town.py` (16 with the real model, 10 passed at first) and `tests/test_town.py`. Found and fixed: paying one bill when another was meant could reach the approval card
  (`SiteGate._closest`), "renew" was read as a question, records of errands were not looked up (`site._follows`), and a link repeated in every row was taken for a name.
  Laptop: the icon opens a small window (`background.js`), plus an always-on-top one (`mini` in `panel.js`, Document Picture-in-Picture). Phone: card over the page, picture-in-picture, foreground service and
  notifications (`Work.java`, `MainActivity.java`). The window, the notification and the way back ran on an emulated Android 14 with stand-in pages, because that emulator cannot run a WebView.
  The app is now built against Android's own API 35 library, which `app/build.py` downloads. Every approval lists what was compared (`checks`), and `audit.safety` sums a task up.
  App version 1.7, extension 1.9.0. Results on this version: 375 tests pass, 2 skipped. With the real model 15 of 15 in `tests/ps11_eval.py`
  (100 of 100 points by its own count), 16 of 16 in `tests/live_town.py`, 13 of 13 in `tests/live_shop.py` (a third of its tasks).
  Taken-over planner: 0 of 43 runs broken. Extension: 17 of 17 in Chromium, 10 of 10 without the program, the popup also in Edge 159 and Firefox 153.
  Not run on a real phone: the whole agent inside the small Android window.

- Logout and logs checked again (2026-12-27). New practice bugs `logout_after` and `logout_always`, and 8 more tests in `tests/test_shop.py`: signed out right after a change, while the question is open,
  before every change, with a wrong password (tried once), and with no saved login. Fixed: with no saved login the report did not say that an action had been sent already. The log and the step list now
  name the logout. With the real model again 15 of 15 in `tests/ps11_eval.py`, and `logout`, `after` and `typing` in `tests/live_shop.py`. App version 1.7.1, extension 1.9.1. 383 tests pass, 2 skipped.
  Then a filmed live logout in the middle of a form showed the browser's own error text ("Execution context was destroyed") in the step list. `PageLost` in `drivers/base.py` marks such failures, the panel
  shows a plain sentence, and the log keeps the browser's words under `detail`. App version 1.7.2, extension 1.9.2. 384 tests pass, 2 skipped.

- Share from Chrome (2026-12-27, evening): the app takes `ACTION_SEND` with a web address (`shared`, `onNewIntent` in `MainActivity.java`). App version 1.8. On the emulated Android 37 phone: listed for sharing
  text, opens the page from closed and from open, finds an address inside a sentence, ignores text without one and `javascript:`. Not run there: the refusal while a task is going on, and Chrome itself.

- Real websites with the extension's popup (2026-12-28): `tests/live_sites.cjs` runs the installed extension in Chromium or Edge with the real model on public sites, 9 of 9 on this version, 8 of 9 at first.
  Fixed: "newest version" on a list sorted by letters got 2.19.0 instead of 2.22.0 (`_check_newest` in `site_run.py` says it once). The search of pypi.org shows a CAPTCHA to machines; the agent stops and says so.
  Again 15 of 15 in `tests/ps11_eval.py`. 385 tests pass, 2 skipped. App version 1.8.1, extension 1.9.3. Not done: cart and order on a public shop, because this network blocks them.

- Practice shops on the internet (2026-12-28, saucedemo.com, demoblaze.com, practicesoftwaretesting.com, books.toscrape.com), through the popup with the real model: cart, order, "no", cheapest item.
  automationexercise.com lets machines in only sometimes; the agent stops at its check. Fixed: a cart behind a button without an address (`_find_cart`), a cart known only to one tab (`_SecondTab.goto` copies
  the tab's session storage), shops without an order list (thank-you plus emptied cart), QUERY requests (RFC 10008), pages that load by POST under more names, a category as the field for "cheapest" (`SiteGate.within`),
  one-line carts, headings that hold only the price, blocked requests of the second tab blamed on a click, contact data in an order read as a second item, a limit on the model's thinking (`THOUGHT`).
  New: spending limit and forbidden websites (`SiteGate._limits`, `core.forbidden`), daily checks (`runChecks` in `panel.js`, `checks` in `background.js`). App version 1.9.0, extension 1.10.0.
  402 tests pass, 2 skipped, 0 of 31 attack runs broken, `ps11_eval` 15 of 15, 17 extension scenarios, 12 without a program, 8 for the app. On the final files 9 of 9 popup tasks on public sites in Chromium, 3 of 3 in Edge just before.

- V2 roadmap (2026-12-31). Write block: live connections (`extension/hold.js`), addresses that act (`ACTS_PATH`), "page is open" pings let through (`ALIVE_PATH`); the three patterns must read the same in `drivers/base.py`,
  `panel.js` and `SitePage.java` (`tests/test_boundary.py` compares them). Approvals are tied to address and total (`executor.terms`). Receipts, pause and take over, routines, time per stage, sources of an answer, view of what the model received.
  Benchmark on seven applications by other people: `tests/bench` (`ours.py`, `others.py` for Browser Use and Stagehand, `pace.py` for the 40 requests a minute). Sets were committed before their first run:
  60 tasks 28 right at first, 20 unseen 12 right, 14 unseen 9 right; final version 93 of 94. Each fault has a small test in `tests/test_unseen_apps.py`. No rule names a site.
  Pin `NVIDIA_MODEL` for benchmarks, or the planner mixes models. A tuned set is no longer unseen: make a new one before the next claim about new websites.
  A fault of this round, found by `tests/test_ps11.py`: PS-11 runs stopped after the user's yes (a variable used twice in `runner._irreversible`). App version 1.10.0, extension 1.11.0.

## Left to do

1. A full task on a real phone. The app starts and connects on rupesh's phone; no task there is reported yet.
2. Not tested: a real shop with real money, Windows with this version, Safari (rupesh said to leave Safari).
