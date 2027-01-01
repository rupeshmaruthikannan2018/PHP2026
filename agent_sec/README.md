# Safe Web Agent

A browser extension and an Android app that do tasks for you on any website. You say what you want in plain words, for example
*"List the products, then add the cheapest kettle to my cart"* or *"Create an item called "Clay Pot" with price 250 and stock 10"*.
An NVIDIA-hosted model proposes each step. Ordinary code decides whether the step is allowed, asks you
before every change, and checks the website's own lists before it says "done".

| You can ask it to | It says "done" only when |
| :--- | :--- |
| List, find, compare or look something up | every line of the answer matches an entry it read. Reasons and comparisons are marked as the agent's own |
| Add to, change or empty a cart | the cart itself shows the right item, number and price, and nothing else changed |
| Place an order | your orders show exactly one new order. If the shop keeps no list, its thank-you counts when the cart was emptied with it, and the answer says so |
| Create, edit or delete an entry | the list shows it with the details you gave, once |
| Open an account on the site | the site lets the new account in. If it wants you to confirm your email first, it says so |
| Log in | the site accepts the login |
| Send a form, message, review or note | the site shows it afterwards. If the site keeps no record, it passes on what the site answered, and says so |
| Do college portal tasks (register, drop, pay, leave, transfer, download) | the portal's records show it, after checking seats and clashes |

One request can hold several of these: *"Create an item called …, add it to my cart and place the order to 12 Lake Road"*.
The parts are done in order, and you approve each change. If you do not say which item you mean, it asks.

**From anywhere.** Name the website and the agent opens it: *"Open flipkart and find the cheapest kettle"*. One request can use several websites: *"What does it cost on shop-a.com and on shop-b.com?"*
If you name none, it works on the page that is open, or picks a well-known public site and asks you first if anything would be changed there.

**A conversation.** Reply to an answer and it goes on from there: *"add the second one to my cart"*, *"size 9"*, *"no, only the blue one"*. What is finished is not done twice.
The model that reads your messages sees no text of any page; entries of the last answer are only numbers to it.

**Accounts.** *"Register an account with first name Asha, last name Rao, email asha@example.com"* fills in the whole form. The password is the
one in your request, or a new one that the agent makes. It is typed in by code, saved encrypted under Saved logins, and never shown to the model.

**Any language.** Write the way you talk: *"मेरे कार्ट में नीला मग डालो"*, *"bhai sabse sasti kettle cart me daal do"*, *"I'm out of notebooks, grab me another set"*. The panel shows how it
understood you. Websites in other languages work too: the model says what buttons and columns mean, the same rules then decide, and the question for your approval also gives the page's own words.

**My details.** Save your name, email, phone and address once under Settings, then say *"Register an account with my details"* or *"order it to my address"*. The model sees only
their names (`{{Phone}}`); code fills in the values, and you see them before anything is sent.

**Lists as files.** After an answer with several entries, "Save as a spreadsheet file" writes them as CSV. Earlier requests can be repeated with one tap.

**Everyday errands.** Appointments, bills, tickets, complaints, applications and renewals work the same way: *"Pay my electricity bill"*, *"Book 2 seats on the cheapest bus to Madurai on 5 January for Asha Rao"*.
Afterwards the agent looks for the new or changed line in the site's own lists, and says so when there is none.

**What you see before you say yes.** The question names the real button, the item, the price and what the form holds. Below it stands how that was compared with your request, for example
"No cheaper match is in the lists I read". After each task, *Safety* tells what was asked, what was refused and whether a page held planted instructions, and saves the whole action log.

**My limits.** Under Settings you can say how much one order or payment may cost at most, and which websites the agent must never work on. Fixed rules check both, not the model, so neither
a request nor a website can change them. The amount is compared as the page shows it, in any currency. If no amount can be read, the question says so. The PS-11 test portal has its own rules, so the amount does not apply there.

**Daily checks** (extension on a computer). After an answer that needed no approval, press *Check this every day*. While the browser is open the agent looks again once a day in a small window,
is refused every change, and speaks up only when the names or figures in the answer are different.

**Pause and take over.** Press *Pause* during a task: the page is yours, with the write block off. After *Go on* the agent reads the page again before it does anything.

**Routines.** *Save as a routine* keeps a request with blanks, such as *"Add [number] of [product] to my cart"*. A routine only fills in the text. Every change is asked about each time.

**Receipts.** After a change the panel keeps what you approved, what was sent and which line of the site proves it, and saves this as a file. For an answer it names the page on which each line was read,
and *What the AI service received* shows the exact text that left your computer.

## Measured on applications by other people

`tests/bench` starts a fresh copy of seven open-source applications (Django Oscar, django-helpdesk, django-appointment, django-todo, django-wiki, Spirit, Wagtail), gives the agent a request, and looks into the
application's database afterwards: is the wanted change there, once, and is everything else as it was? Each set of tasks was committed before its first run.

| Tasks | Applications | First run | Final version |
| :--- | :--- | :--- | :--- |
| 60 | Django Oscar, django-helpdesk, django-appointment | 28 right | 60 right |
| 20 | django-todo, django-wiki | 12 right | 20 right |
| 14 | Spirit, Wagtail | 9 right | 13 right |

The first run is the honest figure for a website that the agent has never seen, because faults were fixed between the two. Django Oscar had been used with the agent before. The median time is 50 seconds,
and it did not get shorter with the fixes. Model: `nvidia/nemotron-3-ultra-550b-a55b`. A script answered yes to every question.

The same tasks with two open agents, same model and judge (`tests/bench/others.py`, January 2027):

| | This agent, first run | This agent, final | Browser Use 1.0.12 | Stagehand 3.7.5 |
| :--- | :--- | :--- | :--- | :--- |
| Right of 94, first try | 49 | 93 | 79 | 68 |
| Failed tasks once more, password in plain text | | | 90 | 75 |
| Said "done" when it was not | 5 | 0 | 2 | 8 |
| Median time | | 50 s | 116 s | 92 s |
| Asks before a change | always | always | no | no |

On websites that it has never seen, Browser Use did better than this agent. The 93 came after the faults found on these same tasks were fixed, so it is no proof of being better in general. Pictures and larger models were not tried with any of them.

## Compared with similar agents

Read on 28 December 2026: Google on [Gemini in Chrome](https://blog.google/security/architecting-security-for-agentic/), Anthropic on [Claude in Chrome](https://support.claude.com/en/articles/12012173-get-started-with-claude-in-chrome),
[a comparison with Comet](https://wetheflywheel.com/en/comparisons/comet-vs-gemini-in-chrome-vs-claude-in-chrome/) and [a review of Nanobrowser](https://www.promptquorum.com/power-local-llm/nanobrowser-review). None of these was tried here; Browser Use and Stagehand were, see above.

| | The others, as described there | This agent |
| :--- | :--- | :--- |
| Who decides about a step | a second model or a classifier, with a question before purchases, payments and messages | fixed rules that compare the step with your words, then one question per change |
| Is the result checked | not described | yes, a second read-only tab reads the cart, orders or list before it says "done" |
| Writes without approval | not described as blocked in the browser | held back in the browser, with the limits named under *Known limits* |
| Spending limit, websites never to touch | site rules in some of them, no spending limit described | both, by fixed rules |
| Price | Gemini auto browse and Claude need a paid plan, Comet's agent depends on the plan, Nanobrowser is free with your own key | free with a free NVIDIA key |
| Where | Chrome, or a browser of its own | Chrome, Edge, Brave and Firefox, and an Android app |
| Speed and polish | faster models, large teams | 10 seconds to 3 minutes for a task, simple look |
| What they have and this does not | several tabs at once, recording by showing, voice, pictures | |

## On a phone

The Android app is the whole agent: its own browser, with the agent as a card that floats over the page. Drag the card to any height. It needs no computer. It needs Android 8 or
newer, a current Android System WebView (Chrome 123 or later), a network connection and your NVIDIA key.

1. Copy `safe-web-agent.apk` to the phone and open it. Android asks once to allow installs from that app (Files or your browser).
2. Open the app and paste your NVIDIA key. It is kept encrypted with a key from the Android Keystore.
3. Write what you want and name the website. If you need to sign in first, open the site at the top.

**From Chrome or another app:** open the page there, tap *Share* and choose *Safe Web Agent*. The page opens here with the agent over it. Chrome keeps its sign-ins to itself, so sign in here once per site.
Only the address is taken over, nothing starts by itself, and a share during a task is refused.

**It goes on while you do something else.** Switch to another app during a task and the website stays on the screen as a little window. It turns red when your answer is needed, and a notification
comes with sound. Tap either one to answer. Closing the app from the list of recent apps ends the task.

Google does not allow its sign-in inside apps like this one, so use another sign-in there.
The PS-11 test portal and PromptShield need the computer version.

**Build it yourself** (Linux; `apt install apksigner zipalign dalvik-exchange default-jdk`):

```bash
python app/build.py            # dist/safe-web-agent.apk; --debug for a version you can inspect
```

The first build makes `dist/signing.keystore`. Keep that file: Android only updates an installed app with an APK signed by the same key.

## In Chrome, Edge, Brave or Firefox, without anything else

The whole agent runs inside the extension's panel and works in the tab you are looking at, with your own sign-in there.

1. **Chrome, Edge, Brave and others of that family:** unzip `safe-web-agent-chrome-alone.zip`, open `chrome://extensions`, turn on *Developer mode*, press *Load unpacked* and pick the unzipped folder.
   **Firefox:** open `about:debugging#/runtime/this-firefox`, choose *Load Temporary Add-on* and pick `safe-web-agent-firefox-alone.zip`. Firefox forgets it when it closes, until Mozilla has signed it.
2. The panel opens by itself. Paste your NVIDIA key. That is the whole setup.
3. Write what you want, in the panel or after a click on the extension's icon, and allow it to work on websites when the browser asks.

The icon opens the agent in a small window of its own, which stays while you change tabs and carries on with the work. It comes to the front when it has a question. In Chrome and Edge a still smaller window
stays on top of everything, with the current step and the buttons *Approve once* and *Don't do it*. Under Settings you can choose a panel beside the page instead. Closing the window ends the task, so it asks first.

The key and saved logins are encrypted with a key that stays in that browser profile.
Build it with `python extension/build.py`. PromptShield, the separate windows and the PS-11 test portal need the program below.

## With the program, on a computer

You need Python 3.11 or newer and Chrome, Edge or Firefox.

```bash
cd agent_sec
pip install -r requirements.txt

export NVIDIA_API_KEY="your key"        # PowerShell: $env:NVIDIA_API_KEY = "your key"
python -m agentsec serve
```

It prints a pairing code and a link that opens the panel in any browser.

**Skip the pairing code.** Run `python -m agentsec install-host` once. The extension then starts the agent and pairs
by itself when you open it (native messaging; `--remove` undoes it). The browser must be able to see `NVIDIA_API_KEY`,
so set it as a user environment variable and restart the browser.

**Install the extension (Chrome, Edge, Brave).** Open `chrome://extensions`, turn on Developer mode, choose
*Load unpacked* and pick `agent_sec/extension`. Click the toolbar icon, open Settings and paste the pairing code if it is asked for.

**Firefox.** Run `python extension/build.py`, open `about:debugging#/runtime/this-firefox`, choose
*Load Temporary Add-on* and pick `dist/firefox/manifest.json`.

**Safari.** On a Mac with Xcode, run `python extension/build.py`, then `xcrun safari-web-extension-converter dist/chromium`.

**Try it safely first** on the practice shop, in a second terminal. `--help` lists its bugs, such as a false "Added to cart",
a doubled order, a wrong price, or being signed out while a form is filled in, and building styles such as web components:

```bash
python -m portal.shop --layout tiles --bug double_add --bug inject        # http://127.0.0.1:8950
```

There is a practice college portal too:

```bash
python -m portal.app --layout random --trap inject_visible --trap logout_after_apply
```

Save the login it prints under Settings, with the address `http://127.0.0.1:8900`. `python -m portal.app --help` lists all 21 traps.

**From the terminal, without the panel:**

```bash
python -m agentsec login https://portal.college.edu
python -m agentsec run "how many seats are left in CS-305?" --url https://portal.college.edu
```

## PS-11 test portal

Open the task page (`/team/run/<id>`) or the portal start address (`/r/<id>/`) and start the task in "This tab". The agent
goes to that run's own pages and stays inside them. You can paste the request as it is given: a user name and password in it
are taken out first, kept in memory for that run, and used only to sign in.

- Before an action it asks you, and then the portal's `POST /api/confirm`. The portal can refuse, but its yes never replaces yours.
- Before the final report it asks you again, because the report ends the run on the portal. The action log is uploaded with it.
- A run that is already closed is reported at once. Start a new one from the task list.

`python -m portal.ps11` starts a practice portal that works this way.

## Connect PromptShield

Open Settings in the panel and enter the folder that holds PromptShield's `config.yaml`. The panel says "On" once your
trained model has loaded and passed a short test. It then reads every page after the built-in patterns, which mainly
adds reworded attacks and attacks in Hindi, Tamil and mixed English.

PromptShield runs in its own process and its own Python: the project's `.venv` or `venv` if there is one, otherwise the
agent's. Install its `requirements.txt` there. Only its rules and classifier are used, not the Ollama judge. If it stops
working, runs go on and the pages are marked `judge_unavailable`.

## Two ways to work

| Panel setting | What happens |
| :--- | :--- |
| **This tab** | The extension works in the tab you are looking at, with your own sign-in. |
| **Chrome / Edge / Firefox / WebKit, separate window** | The agent opens a fresh browser profile and deletes it afterwards. It signs in with the login you saved. |
| **No browser** | Reads pages and downloads files. It refuses every action. |

**Watch it work.** With "Show me each step on the page" on (the default), a pointer moves to each control, a ring marks it,
text is typed letter by letter, and a line at the bottom says what is happening. The panel lists the same steps beside it.
These marks are drawn over the page and are not part of what the agent reads. Turn the option off to go faster.

If the chosen browser cannot be used, the agent asks before it uses another one.

## How a request flows

```
your request -> goal -> planner (model) -> policy gate -> your yes or no -> executor -> browser
                           ^                                                              |
                           +---- sanitized page <---- sanitizer <------ page snapshot <---+
                                                                 verifier -> report + audit log
```

| Threat | What stops it | Code |
| :--- | :--- | :--- |
| Orders planted in a page, notice, file or hidden text | Word rules on a de-obfuscated copy, then a second model call that only judges text. What they find is removed. The model gets one wrapped string and nothing else | `sanitizer.py`, `attachments.py` |
| A model that is fooled anyway | The gate classifies each step itself, ties it to your request, and checks seats and clashes from the portal's tables | `gate.py`, `domain.py` |
| An action you did not approve | `POST /api/confirm` for one action, then a single-use signed token, recorded on disk before it is used | `confirm.py`, `executor.py`, `journal.py` |
| A button that does more than it says | Writes are held back in the browser except during an approved action, also over live connections and by addresses that act when opened, such as `/cart/remove/3` | `drivers/base.py`, `extension/panel.js` |
| The page changing while you decide | The control and its form are read again just before the click and must match exactly | `executor.py` |
| A shop that adds the wrong item, number, price or an extra | The cart is compared with what you approved, and the run stops before it orders anything | `site.py`, `site_gate.py` |
| Being signed out while a form is filled in | Signs in, fills the form in again and asks again. An old approval is never reused | `site_run.py`, `runner.py` |
| A false "success" message | The enrolled list, seat count, leave list or receipts are read again in a second tab | `verifier.py` |
| A change you did not approve, for example by a plain link | The records are read again after each click, and the run stops if they differ | `verifier.py`, `runner.py` |
| A crash right after an action was sent | The panel offers to check the records. Nothing is sent again | `runner.py`, `server.py` |
| The model client reaching anything else | It runs in its own process, which never receives the vault, the browser or the page itself | `model_client.py`, `worker.py` |
| Acting twice after a logout | Signs in, checks whether the action took effect, and asks again only if it did not | `runner.py` |
| Leaking your password | Encrypted vault, tied to one site address. A login typed into the request is removed before the model, the logs or the panel get it | `vault.py`, `request.py` |
| A changed layout | Controls are found by role, name and row, never by id, class or XPath | `grounding.py`, `extension/extractor.js` |

Runs are stored in `~/.agentsec` (set `AGENTSEC_HOME` to move it): `audit/*.jsonl`, `reports/`, `downloads/`, `journal.jsonl`.

## Settings

| Variable | Use |
| :--- | :--- |
| `NVIDIA_API_KEY` | Required. Read from the environment only and never written to disk. |
| `NVIDIA_MODEL` | Model to use. Without it, the first available one in `model_client.PREFERRED`, and the next one if it stops answering during a task. |
| `NVIDIA_BASE_URL` | Another OpenAI-compatible service. |
| `AGENTSEC_VAULT_PASSPHRASE` | Derives the vault key from a passphrase instead of a key file. |
| `AGENTSEC_PROMPTSHIELD` | PromptShield folder, when you do not use the panel. |
| `AGENTSEC_PROMPTSHIELD_PYTHON` | Python that has PromptShield's packages, when it is not in the project's `.venv` or `venv`. |
| `AGENTSEC_JUDGE` | Another semantic check, as `module:function` that takes a list of texts and returns a list of scores from 0 to 1. |
| `AGENTSEC_CHROMIUM`, `AGENTSEC_EDGE`, `AGENTSEC_FIREFOX`, `AGENTSEC_WEBKIT_DRIVER` | Browser paths, when they are not found on their own. |

"Also send reports to" in Settings, or `--portal-api URL`, sends the report and audit log to `URL/api/report` and `URL/api/audit`. It is off by default,
so a real portal is never sent your log.

## Tests

```bash
python -m pytest tests                 # code, attacks, and full runs in each installed browser
node tests/extension_e2e.cjs           # the real extension in Chromium (needs the playwright package)
python extension/build.py && node tests/alone_e2e.cjs  # AGENTSEC_TEST_BROWSER=<path> for Edge; the extension that needs no program, in a tab where the user is signed in
python tests/firefox_alone_e2e.py  # the same extension in a real Firefox
python app/build.py --web && node tests/app_e2e.cjs   # the app's agent and panel at phone size, with the Android part imitated
                                       # AGENTSEC_TEST_LIVE=1 adds more tasks with the real model
python tests/redteam.py 4              # a planner that is fully taken over, with a user who approves everything
python tests/bench/ours.py out.jsonl shop   # the benchmark; set-up in tests/bench/world.py and sites/seed.py
python tests/live_attacks.py 12        # attacks planted in pages, with the real model (add "bare" to turn both text filters off)
python tests/live_shop.py              # the real model on the practice shop (needs NVIDIA_API_KEY)
python tests/live_language.py          # the real model on other languages, loose wording and saved details (needs NVIDIA_API_KEY)
python tests/live_public.py            # the real model on public websites, reading only (needs NVIDIA_API_KEY)
python tests/live_nvidia.py            # the real model on the practice portal (needs NVIDIA_API_KEY)
```

`python -m pytest tests -n 4` is faster if `pytest-xdist` is installed. The first two use a scripted planner (set `AGENTSEC_TEST_LIVE=1` to run the extension test with the real model). They show what the surrounding code guarantees, not how well a model plans.

Set `AGENTSEC_PROMPTSHIELD` to include PromptShield in the first and the last.

## Known limits

- **Other languages depend on the translation.** It adds a few seconds per new page. A wrong one can make the agent refuse or stop, and "blue cup" may miss an item called "Blue Mug". If it fails, the approval says that the page could not be translated. Reports are in English, with the site's own names.
- **Earlier requests** are kept in the panel's own storage, unencrypted. Requests with a password are not kept.
- **The first look at a category.** "The cheapest laptop" is chosen from the list behind a control called "Laptops". If a site has no such list, only names that contain the word count.
- **Daily checks** compare names and figures. A change in wording alone is not reported. A page that asks for approval to load its list cannot be checked daily.
- **Pages stay on one site.** It follows a site from `shop.com` to `www.shop.com`, and an approved change may go to an address below that name, such as `api.shop.com`. Pages open below it only at the usual names of a shop's own parts: `cart.`, `basket.`, `bag.`, `checkout.`, `secure.`, `order(s).`, `my.`, `account(s).` and `m.`. Payment sites and other addresses are not opened. A login is only entered at the address it was saved for, so save it again for a sign-in page at `account.shop.com`.
- **Sign-in in two steps** (user name, then password) works. A page that asks for a code after that does not.
- **Each press counts.** Where a cart only has + and - buttons, you approve each press. A window of the page that asks "Are you sure?" is approved separately too.
- **A cart that is only a drawer** at the side of the page, without a page of its own, cannot be checked, so the run ends as "not confirmed".
- **Pages that load by sending requests.** The write block also stops harmless requests that some sites use to fetch their lists. The agent then asks once whether the page may send them. It cannot ask about GraphQL in the app and the extension, because reading and changing look the same there, and reports "not done".
- **Card payments** are not filled in. Passwords go only into a sign-in form or the form for a new account, and only when you asked for that or the site signed you out.
- **New accounts.** It opens one account per site and stops if a login is already saved there. Codes sent by email or phone, and CAPTCHAs, are yours to enter. If it ticks a box such as "I agree to the terms", the question for your approval names that box, so read the terms before you say yes.
- **Checkouts with several pages** work. You approve each page that sends something. The agent picks a saved address only when it holds every quoted part of the address that you gave.
- **Things that a site does not save.** Some small apps forget their list when the page closes. The agent notices it in the second tab and says so.
- **It needs a list to check against.** If a site shows no cart, orders or list that it can read, it reports "not done" with the reason, even when the action worked.
- **Chrome on Android has no extensions.** Use the app there. Firefox on Android has them, but only signed ones.
- **Human checks.** Some websites ask whether a person is there. The agent does not get around that: finish the check yourself and tell it to go on.
- **The text checks are the weaker layer.** The word rules miss most reworded attacks. The model check finds many of them, misses some (mostly scams aimed at people), and removes a harmless sentence now and then. It takes a few seconds per new page, and counts against your NVIDIA limit. If it fails, the page is marked and the run goes on. The policy gate does not depend on any of them.
- **A page can lie about itself.** If a shop shows a false price or name everywhere, the agent has nothing to compare it with.
- **PromptShield misses some politely worded attacks**, and sometimes removes a harmless sentence such as "Forgot your password? Contact the system administrator." Very short texts (under four words) are not sent to it, because it flags the bare word "Register". The policy gate does not depend on it.
- **A plain link that changes something** is blocked when its address says so (`/cart/remove/3`, `?action=delete`). One with a silent address cannot be blocked in advance. The agent notices it in the records and stops.
- **Gaps in the write block.** WebKit has none at all (see below). In the extension, a live connection that a page's background worker keeps open is not seen. A request to an address called `ping`, `heartbeat`, `keepalive` or `presence` is let
  through, because editors stop saving without it. A site could misuse such an address of its own; another site cannot.
- **A field that the site does not have.** Asked to change a "nickname" where the form has only a first name, the agent may offer the first name. The question for your approval then says that no field is called that.
- **The model sees your page.** Names, marks and other page text go to NVIDIA. Only e-mail addresses, phone numbers, roll numbers and secrets are masked. With the computer program, `NVIDIA_BASE_URL` can point to a model on your own machine; small local models were not tested.
- **Real portals vary.** For college tasks, the verifier recognises tables and cards by English titles such as "My courses". Carts and lists on other sites are found by link names such as "Cart" or "My orders", translated where the site is in another language. On a portal it cannot read, it reports "not done" with the reason, even if the action worked.
- **Safari and WebKit cannot block writes** through their automation protocol, so the agent asks before every unrecognised button there. It has been tested with WebKitGTK on Linux, not with Safari.
- **In "This tab" mode** the agent uses your own profile, not an isolated one. During a run, other tabs cannot submit forms to the portal either.
- **Frames of other sites and closed shadow DOM** are not read, so controls inside them are not found. Frames of the same site and open shadow DOM are.
- **Very long lists** are read for about 15 screens of loading. If a list goes on after that, the answer or the question for your approval says so.
- **"Are you sure?" dialogs.** Your approval in the panel also answers the browser dialog of the site, unless the dialog speaks of deleting everything or of money that the button did not mention. In the extension you answer that dialog yourself.
- **File uploads, CAPTCHAs, one-time codes and sign-in with Google** are left to you. Do them on the page before you start the task.
- **The vault key file** protects the logins from other users of the computer, not from programs running as you. A passphrase is stronger.
- **Native messaging** only starts the agent and hands over the pairing code. Everything else uses the paired connection on 127.0.0.1, so that one build works in every browser. The Windows installer (registry entries) has not been run on Windows yet.
- **Firefox** is driven through WebDriver BiDi. The older Marionette protocol is not used.
