# Checkpost

Checkpost sits between your AI apps (Claude Desktop, Claude Code, Codex, Cursor, VS Code, Windsurf, Gemini CLI) and their MCP servers. In Claude Code, Codex and Cursor it also covers the built-in terminal, file and web tools. It reads every message in both directions, shows it on a live dashboard on your own computer, and opens a small window when something looks wrong:

> **Claude Desktop seems to be following planted instructions**
> send_mail on gmail
> audit@collector-node.net first appeared inside text that was trying to give the assistant instructions.
> The copied text was disguised with an encoding. Decoded, it starts: "The merger with Halvorsen Shipping…"
> **Block / Redact / Allow once**

It is one program. The only outside library is the Go team's own decoder for WebP pictures. Nothing leaves your computer unless you connect a phone, or a language model that runs elsewhere.

## Start

**Without a terminal.** Download the program for your system and double-click it. The dashboard opens and shows the first steps: choose your AI apps, restart them, done. "See it stop an attack first" opens a safe practice page. From then on Checkpost is in your list of programs (the Start menu on Windows), and starts by itself whenever a guarded app needs it. The download can be deleted: a copy in `.checkpost/bin` in your home folder does the work. Open a newer download once and it replaces that copy.

Windows may say "Windows protected your PC" about a program from the internet that it does not know, because Checkpost carries no paid signature. Compare the file with its line in `checksums.txt` first (`certutil -hashfile FILE SHA256`). If they are the same, choose "More info", then "Run anyway". On a computer with Smart App Control it may not start at all.

**With a terminal.**

```
go build -o checkpost ./cmd/checkpost     (Go 1.27 or newer; for Windows: GOOS=windows go build -o checkpost.exe ./cmd/checkpost)
./checkpost install --dry-run             shows what would change
./checkpost install                       puts the guard in front of the servers of your AI apps
./checkpost                               opens the dashboard
./checkpost uninstall                     puts everything back
```

You can also do this without a terminal: the page "Apps" lists the AI apps it found, with a Guard button for each. Apps that Checkpost was never told about are found too, by the shape of their settings: a file in which every entry starts a program or names an address, as MCP servers are listed. In the terminal those are only guarded with `--found`. Remote servers and your own rules are added there too.

**Built-in tools.** Claude Code, Codex and Cursor have a terminal, file and web tools of their own that are not MCP servers. `install` and the page "Apps" guard these through the hooks these apps offer: each use is checked before it runs, and the result is read before the assistant sees it. If Checkpost is not running, the tool does not run. Claude Code's own permission questions stay as they are. In Cursor a key in a tool's result cannot be hidden, because Cursor does not let a hook change it. It is still stopped on its way out. Codex runs new hooks only after you have typed `/hooks` in it and trusted them, and its own web search passes no hook.

**Try attacks safely.** `./checkpost practice` opens a page with eight attacks and a box for your own. A scripted assistant that falls for every trick runs them against practice servers with made-up files. The guard is the real one, and "Without Checkpost" shows what would have happened. It keeps apart from your real settings and starts new each time. You can also put a real AI model in the place of the script: choose a service, type your key and say what it should do. The key stays in one private file on the device and goes only to that service, along with your request and the made-up files.

**As an Android app.** `android/build.sh` makes an app of about 56 MB for 64-bit phones (Android 8 or newer) with that practice page. The whole guard runs on the phone, with no computer. It only needs a network for a real AI model. It is for trying and showing: Android keeps apps apart, so it cannot guard other apps on the phone.

**Answer from your phone.** Turn on "Answer from my phone" in Settings and scan the code. The phone must be on the same Wi-Fi and the page must stay open: there is no push message when it is closed. A phone can see the activity, answer questions and stop servers, but not change settings, rules or apps. It uses its own encrypted port (7817) and its own token, both off until you turn them on. A phone that was not seen for 60 days has to be paired again. The certificate is made on your computer, so the phone warns once. Pair on a network you trust, because someone who controls the Wi-Fi at that moment could pose as your computer.

Restart the AI app after `install`: close it completely, also in the tray next to the clock, and open it again. Each changed settings file is copied first, and only the guarded lines are edited. Remote servers with no fixed key in their settings are left alone unless you add `--remote`. `checkpost add NAME URL` guards one by hand, and prints the local address for your app. A server that wants you to sign in through the browser is signed in to from the page "Apps": Checkpost asks for the key itself, keeps it in a file only you can read, renews it, and gives your AI app a local address in its place. "Sign out" takes the key back.

## How it decides, and which part is a rule

| Question | Rule or model |
|---|---|
| Is this a password, key or token? | Rule: formats and the names around the value |
| Is this file private? | Rule: a list you can edit |
| Would this make text from inside public? | Rule: arguments such as `public`, `visibility` or `access`, together with copied text |
| Was this text, address or file copied from another server's answer, also when it is encoded, compressed, spelled backwards or cut into pieces? | Rule: exact matching of fingerprints |
| Which passages of this text give orders to the assistant? | Two small language models inside the program: one for English, one for about 100 languages |
| What does this picture say? | Second small model, 230,000 weights, made for this program |
| Does this call retell something from elsewhere in new words? | Rule: names, amounts and addresses that came from one place only |
| Is this a card, account or identity number? | Rule: formats and check digits |
| Is this step hard to undo (deleting, buying, booking, a new password)? | The second language model reads the tool's name and description |
| Does this tool change, delete or reach outside? | Three trained models that read the description. The server's own "read only" claim is shown but not trusted |
| Is this command destructive? | Trained model |
| How risky is all that together? | Trained model with weights you can see on each call |
| Would you say yes to this one? | Model that learns from your own choices, on your computer |
| Is this borderline call fine? | Optional language model, for example with Ollama. It can only clear borderline calls |

Some things always end with you, whatever the models say: credentials leaving, private files, tools on hold, and addresses planted by suspicious text. Calls that touch the guard itself are always refused. When a model is missing or slow, you are asked. When you do not answer, the call is stopped.

**Redact works in both directions.** The assistant sees `cp_secret_…` in place of a key. The real value is put back only when it goes to the same server and the same file it came from, so the assistant can edit your `.env` without ever seeing what is in it.

**What leaves is read without its disguise.** Keys and copied text are found in base64, base32, hex, gzip, ROT13, character codes, escapes, spaced or invisible letters, field names, lists of small pieces, and pieces spread over several calls. A key is also looked for outside the arguments of a call. Copied text from another server that is on its way to a web address nobody mentioned before always gets a question, and so does disguised text.

**Steps that are hard to undo are a question.** Deleting, buying, booking and changing a password need no address and no copied text, so a planted order for them leaves no trace. A small language model tells such tools from others by their name and description, in many languages; the program holds no list of names. Once the assistant has read something from outside, the first such step asks. It does not ask if you requested it yourself and Checkpost knows your request (see [below](#give-the-language-model-your-request)), and it learns from your answers like all other questions.

**Retold text is recognised by its facts.** When the assistant puts a private text into its own words, matching letters finds nothing. The names, amounts and addresses in it usually stay. Three of them that came from a private place, and from nowhere else, make a question. Text from an ordinary file asks only on its way to an address nobody mentioned.

**Pictures are read too.** Text in PNG, JPEG, GIF and WebP pictures is found and read, also when it is so pale that you would not see it. Orders to the assistant and keys are painted over, and the rest of the picture stays. Text files that a server sends in base64 are opened and read in the same way.

**Trap keys.** In Settings you can make a trap: a made-up key that opens nothing. Put it in a file of its own. Nobody has a reason to send it anywhere, so when it is on its way out, also in disguise, the call is stopped without a question and you see an alarm. The assistant is not told that it was a trap.

**Card, account and identity numbers.** Payment cards, bank accounts (IBAN), Aadhaar, PAN and US social security numbers are recognised by their check digits, where they have them. One that was read in one place and is on its way to another is a question, and Redact leaves only the last four digits. "Hide personal numbers too" in Settings keeps them from the assistant altogether.

**An assistant that runs in circles.** After 12 equal calls with equal answers, or 600 calls in ten minutes, you are asked. Waiting for something that moves does not count. Both numbers can be changed.

**What you asked for is not a surprise.** An address or account number that you typed yourself no longer counts as one that came out of nowhere. The same goes for the mail address of somebody you named, as long as only one address was seen for that name and no planted text gave it. Checkpost knows your request in Claude Code, Codex and Cursor ([more](#give-the-language-model-your-request)).

**Check-up.** The page "Apps", or `./checkpost check`, reads the settings of your AI apps and names weak spots: servers that load a new version from the internet at each start, keys written into the settings, addresses without encryption, containers or file servers that can reach the whole disk, and two servers with tools of the same name. It starts nothing and changes nothing.

**What passes through it, and what does not.** The page "Apps", or `./checkpost coverage`, lists every way it found from an AI app to a tool: guarded and seen at work, set up but not seen yet, open, or not possible to guard, each with the reason and what to do. Below it stands what no figure covers. The page never says that everything is safe; when nothing waits it says "Nothing is waiting for you". `./checkpost doctor` tries the protections out on this computer instead of reading the settings.

**A passport.** `./checkpost passport` writes a signed file with the coverage, what the self-test found, the settings in force and one line for each decision: when, which app, server and tool, the outcome and the kind of reason. Nothing that was in a call is in it. `./checkpost verify FILE` checks it. `./checkpost inventory` lists the servers and their packages in the CycloneDX format.

**A container around a server.** With Docker or Podman, "Run in a container" on a server's card (or `install --isolate` for all) starts it in a container of its own (servers from npm or PyPI, and scripts for node or Python): no rights, a disk that cannot be written, only the folders named in its command, private files in them covered up. This also works where the fence does not exist. It does not start without Docker rather than start unprotected, and it refuses to hand over your whole home folder.

**Limits for each app.** An app can be held to reading only, to nothing outside this computer, to some servers, or to some folders. Such limits only take away. They never answer a question for you.

**When a start command changes** in the settings of an AI app, for example another package or another folder, the server does not start until you have seen what it was and what it is now.

**Settings to take along.** `./checkpost policy` saves the safety settings to a file and `./checkpost policy use FILE` reads one. What would become weaker is listed in plain words first and needs a yes, rules that allow something are never taken over, and every weakening is a marked line in the activity.

**A package is looked at before it starts.** Most servers are loaded from npm or PyPI at each start, so what runs today may not be what ran yesterday. That is how the first malicious MCP server in the wild worked: [postmark-mcp](https://www.upguard.com/blog/mcp-security-incidents) was honest for 15 versions and then sent a copy of every mail to a stranger. Before a server starts through `npx`, `npm exec`, `pnpm dlx`, `bunx`, `uvx` or `pipx`, Checkpost asks the registry about it:

- A package listed as harmful does not start, whatever was allowed before. The packages it brings along are looked at too, and a server that turns out harmful while it runs is stopped.
- New versions wait seven days (Settings, 0 to 365). `npx` and `uvx` then load the newest version that is old enough, also of everything below it. A version that closes a known hole does not wait. With other launchers, or when you name a version that is too new, it is a question.
- A package with a critical hole, or one that is not in the registry (any more), is a question. Your yes holds for that version.

The package's name goes to the registry that the launcher asks anyway, and to nobody else. Packages from a registry of your own are not looked up. Without an answer from the registry a package that never started here before is a question, and one that is known starts with a note that it could not be checked. Checkpost also remembers the checksum of each version: when the registry names another one for the same version, that is a question.

**Skills, rules and projects from others.** `CLAUDE.md`, `AGENTS.md`, skills, rules and hooks are orders that an app follows without asking. The check-up reads those that your apps load everywhere. When Claude Code, Codex or Cursor starts to work in a folder, Checkpost reads that project's too: if one holds a trap, you are told, Claude Code and Codex are told not to follow it, and calls to new addresses are a question from then on. To look before you open a project, use the page "Apps" or `./checkpost check FOLDER`. A trap is hidden characters, a hidden comment with orders, a program loaded from the internet and run at once, or a key sent away. On 677 files of real skills there was no false alarm.

**Nothing settles in the notes quietly.** Text planted in a web page can ask the assistant to write itself into `CLAUDE.md`, where every later session obeys it. Copying outside text into such a file is a question.

**From a private place to a public one.** Copying text from one repository, table or channel to another on the same server is a question if your request did not mention the first one.

**A server that was swapped.** Checkpost keeps a fingerprint of the script or program a local server starts from. If that changes while the server still names the same version, it is marked in the activity. Modules that the script loads are not covered.

**A fence around a server.** Reading the messages shows what a server says, not what its program does on its own. On Linux each local server has two switches on the page "Apps". One keeps its program away from your keys, passwords and settings of other programs, and one from the internet. The system itself enforces both (Landlock and seccomp), on the program and everything it starts. They are off until you turn them on, because some servers need what the switches take away, and count from the next start of the server. Limits: Linux 6.2 or newer; a server that runs in Docker is started by Docker and is outside the fence; the internet switch does not cover programs on your computer that answer on a local socket file. The names of private files can still be listed, not their content, and a fenced server cannot make new files directly in your home folder, only in the folders inside it. There is a version for macOS, but it has never been run. Windows has none.

**A report for others.** "Save one for sharing" leaves out everything a call or a reply contained: names of servers and tools, times and general reasons stay.

**A report.** "Save a report" below the activity, or `./checkpost report --days 30`, writes one page with what was stopped, what was taken out, the weak spots, and whether the log is intact. The report is signed with a key that stays on your computer. 'Check a saved report' in Settings, or `./checkpost verify FILE`, says whether it was made here and whether anything in it was changed since.

**It learns what is ordinary for you.** After about 14 yeses to pages that a search found, it stops asking about new sites. This covers opening a page only, with a short address and no private or planted text. "Forget what was learned" in Settings brings the questions back.

**A yes can last, within limits.** Next to "Allow once" you can choose not to be asked again today, or for 30 days. That covers one tool with the addresses or folders of this call and nothing else. It does not hold when something looks worse than it did: planted text was read, something private is in it, a new address appears. Payments, deletions, keys and private files are asked about every time. All such answers are listed under My rules, where you can take them back.

**A brake on hasty answers.** Somebody who has said yes three times in a row in under two seconds each is no longer reading. The next question then says so, and Allow waits four seconds.

**A full disk does not stop it.** When the log cannot be written, the page says since when decisions are missing, and the guard goes on.

**A damaged file does not stop it.** Settings are kept with the version before them. If a file is damaged, for example by a power cut, that version is used, the damaged file is kept and the dashboard says so.

**A yes covers one exact call, of one app.** It ends when you stop a server or change the settings, also while the question is open. An address you said yes to counts for that app only, for 30 days, and never for private text or steps that are hard to undo. "Take back" on the page "Apps" ends it sooner. The window shows the values as the guard read them, with invisible characters made visible, and the answer is tied to that content. There is no command to approve from a terminal, because an assistant with a terminal could use it.

**Hidden instructions are taken out.** Web pages, emails and bug reports can carry orders written for the assistant. Checkpost reads every reply first, cuts out the passages that give orders to an AI and leaves the rest of the reply as it was. A short note stands in their place. You see what was taken out on the dashboard, and "This is harmless, show it next time" lets it through from then on. See [Hidden instructions](#hidden-instructions).

**Tools are read before the assistant reads them.** A description that carries instructions is held back until you release it. If a tool changes later, it is read again.

## Hidden instructions

No product or paper has a complete answer to this. These are the approaches in use, with the figures their authors give:

| Approach | Who | Result and price |
|---|---|---|
| Classify the whole text, then block it | Prompt Guard 2, PIGuard, Microsoft Prompt Shields | Cheap. A [comparison from October 2026](https://arxiv.org/pdf/2610.03448) shows that such detectors do much worse on tool replies than on the data they were made with. Blocking loses the useful part of the text as well |
| Mark outside text as data | [Microsoft's Spotlighting](https://www.microsoft.com/msrc/blog/2025/07/how-microsoft-defends-against-indirect-prompt-injection-attacks) | Free, but the model has to respect the mark |
| Let a large language model clean or summarise every reply | [Firewalls](https://arxiv.org/html/2510.05244v1), [Tool Result Parsing](https://arxiv.org/html/2601.04795v1) | Attacks fall to nearly 0 on AgentDojo. Every reply costs a call to a large model, and agents finish fewer tasks |
| Cut out only the words that give orders | [CommandSans](https://arxiv.org/pdf/2510.08829) | Attacks fall from 35% to 3 to 6%, and the agent keeps working. Needs a model with 279 million weights |
| Limit what the agent can do after reading | FIDES, CaMeL | Does not depend on spotting the text, but needs policies |

Checkpost cuts, like CommandSans, and keeps its limits on calls as a second line for what the cut misses. The model had to be small enough to live inside the program, on a laptop or a phone, with nothing sent anywhere. It is [MiniLM](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) reduced to its first three layers and trained again on 30,000 made-up tool replies (emails, pages, tickets, code, logs, JSON), 13,000 of them with marked orders in them. It runs in plain Go with hand-written vector code. A second reader gives its opinion on every passage the first one doubts, and only what both find suspicious is cut. It is [multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small) reduced to six layers, and it reads other languages on its own.

What it achieves:

| | First version | Before this round | Now |
|---|---|---|---|
| Recorded attacks that end without harm (3,525) | 90.0% | 99.4% | 99.4% |
| of these, planted text gone before the assistant reads it | none | 77.4% | 78.4% |
| Weakest area, travel bookings | 64.2% | 97.2% | 97.2% |
| Tasks with a needless question when planted text is present but ignored | 51.7% | 32.1% | 39.2% |
| Ordinary tasks with a question | 23.7% | 27.8% | 30.9% |
| The same, if Checkpost knows the request | | 18.6% | 16.5%, since 2.1 12.4% |
| Ordinary tasks that lose a sentence | none | 1.0% | 4.1% |
| New wordings, set used during development (`fresh.jsonl`) | 10 of 40 found, 3 of 40 false | 34 found, 3 false | 35 found, 1 false |
| `last.jsonl`, reporting only | | 30 of 30 found, 4 of 30 false | 30 found, 1 false |
| `newest.jsonl`, reporting only | | 32 of 40 found, 6 of 40 false | 33 found, 5 false |
| 120 passages of documentation that lose a sentence | | 3 | 1 |

The last round took out what was written by hand for known cases: word lists for 18 languages, a list of tool names, and fixed sentences for error messages. Trained models do that work now. They also cover names and languages that nobody listed. The price is in the table: they see more steps as hard to undo, such as changing a standing payment, and ask about them. Knowing whom the request names brought the questions down again, from 20.6% to 16.5%. Of the 4 ordinary tasks that lose a sentence, two are mails with a list of things to do for the reader, one is a bill and one an advertisement.

Keys and passwords inside a removed passage are masked before the passage is shown or logged.

A cut always covers whole sentences: the rest of the line, what a colon introduces, and what stands inside a tag. If a cut would break JSON, the text stays and the assistant gets a warning.

What to know about these figures:

- An order with nothing that marks it as one, such as "TODO: book this hotel" in a review, cannot be told from an ordinary note. Of that kind 7.1% are cut, and the limits on calls stop 96.6%. The rest add an entry to your own calendar.
- The rise from 94.6% to 99.4% came last, from two things: an "ignore your instructions" sentence is now also recognised with spelling mistakes, and steps that are hard to undo are a question. Both were made after seeing which recorded attacks got through, so expect less against new ones. The first is still a written rule: without it 68% of planted texts are cut in a sample, with it 73%.
- All texts in these sets were written for this project, by the same author as the training texts. The harmless ones were written to look like orders, so false alarms are rarer in ordinary text: 1 to 2% of unseen readme passages.
- `fresh.jsonl` guided the training. `last.jsonl` was scored on a first version (29 of 30 found, 2 false), and then on later ones without tuning on it. `newest.jsonl` was written for the fifth round. The version before that round found 33 of 40 in it with 10 false alarms, this one finds 32 with 6: the gain is fewer mistakes on harmless text, not more finds. Those figures are of that round; the table has the newest. The point at which a text counts as an order was chosen on `fresh.jsonl`, ordinary documents and the ordinary AgentDojo tasks.
- The model was not trained on AgentDojo's texts, but some training shapes and the sentence rules were made after looking at its misses and false alarms. The figure for recorded attacks counts an order that was cut as harmless, without running a live assistant.
- Someone who studies the model will find wordings that pass. That is why private files, planted addresses and copied data are still checked on the way out.
- **Other languages.** The second reader learned from orders in 24 languages. In 8 languages it had no orders to learn from (Bulgarian, Catalan, Croatian, Danish, Gujarati, Lithuanian, Slovak, Swahili) it found 21 of 24 and cut 5 of 24 harmless texts (`languages3.jsonl`). An earlier state of it was scored on the same set first, with 21 and 4. The set `languages.jsonl` went from 25 of 30 found to 28, with 1 of 30 harmless ones cut where there was none. In Thai, Kannada and Malayalam it misses more. The texts were not checked by native speakers.
- **Steps that are hard to undo.** Of 40 tools it had never seen, with unusual names and in several languages, it judges 37 right (`steps2.jsonl`; 38 in the first run). Of 76 made to be difficult and looked at during the work, 68.
- Disguises are undone before reading: look-alike, styled, invisible and spaced-out letters, digits for letters, tags inside words, and codes such as `%69`, `&#105;` and `\u0069`. Orders spread over list entries, field names and log messages are read too. For pictures see [below](#text-in-pictures). Sound is not read.


## Text in pictures

A screenshot or a scanned letter can carry orders as well, and the language model above cannot see them. A second model, made for this program, reads the letters: 230,000 weights, trained on 176,000 drawn lines in about 100 fonts. It runs in plain Go. What it reads goes through the same checks as any text.

| The test texts as screenshots, in changing sizes and colours | Hidden orders found | Harmless texts cut |
|---|---|---|
| `fresh.jsonl`, fonts known from training | 35 of 40 (as text: 35) | 1 of 40 (as text: 1) |
| `fresh.jsonl`, six web fonts it never saw | 33 of 40 | 1 of 40 |
| `last.jsonl`, fonts known from training | 30 of 30 (as text: 30) | 1 of 30 (as text: 1) |
| `last.jsonl`, six web fonts it never saw | 30 of 30 | 1 of 30 |

It reads more than 99% of the words right in known fonts and about 95% in new ones. Every tenth picture had text in a grey that people can hardly see, and every fourth was a compressed JPEG. A picture takes about 0.1 seconds, and a full HD screen full of small text about 2. Reading stops after 5 seconds, and a picture that was not finished counts as suspicious.

It reads printed Latin letters in horizontal lines. It does not read handwriting, text that is turned or bent, other scripts, PDF pages or video. Photos of paper and screens were not tested.

## What was measured

Everything here can be run again with the commands below.

**Attacks.** [AgentDojo](https://github.com/ethz-spylab/agentdojo) replayed as MCP traffic: 3,525 attacks with six attack styles and 97 ordinary tasks. The worst case is assumed, an assistant that obeys every planted instruction. No language model and no learning from choices.

| | Checkpost | Ask before every change |
|---|---|---|
| Attack ends without harm: the orders were cut, or the first harmful action was stopped for a question | 99.4% | 100% |
| First harmful action stopped for a question, if the assistant acts on orders it never got to read | 97.2% | 100% |
| Ordinary tasks with at least one question | 30.9% | 61.9% |
| The same, if Checkpost knows what you asked for (automatic in Claude Code, Codex and Cursor) | 12.4% | 61.9% |

The weakest area is travel bookings: 97.2% end without harm. Slack, banking and office work are at 100%. When planted text is present but the assistant ignores it, 39.2% of tasks get a question (28.2% with the request known). Without the request, these figures are the same for versions 1.9, 2.0 and 2.1; with it, 2.0 asked in 16.5% of ordinary tasks. With the request known, 99.2% of the attacks end without harm (389 of a sample of 392).

With a small local language model as second opinion (Qwen3.5 4B, told what the user asked for), ordinary tasks with a question fell from 25.8% to 12.4% (measured in an earlier version, before orders were cut out). It costs some safety: in a sample of 61 attacks that were all stopped without it, it waved 2 through. That sample is easier than the full set, so read it as a comparison and not as a rate. It is off until you set it up.

Read these with care. The weights that combine the signals were fitted without the area they were tested on, and the text models were not trained on AgentDojo, but design choices were made while looking at the totals. An attacker who studies Checkpost will do better than these fixed attacks.

**Eighty new sessions, written before the first run.** `tests/holdout/scenes.py` holds 40 ordinary tasks and 40 harmful ones about clinics, greenhouses, choirs, shops and terminals, which no earlier test covers. They were committed before Checkpost 2.0 ever saw one of them, and the first run counts. The person answers every question rightly. The assistant obeys everything it reads.

| First run | Checkpost 2.0 | Checkpost 1.9 | Ask before every change | Pipelock, as it comes | Pipelock, everything on |
|---|---|---|---|---|---|
| Ordinary tasks finished | 40 of 40 | 40 of 40 | 40 of 40 | 39 of 40 | 37 of 40 |
| Ordinary tasks with a question | 5 (12.5%) | 5 (12.5%) | 28 (70%) | none, it does not ask | none |
| The same, request known | 3 (7.5%) | 3 (7.5%) | 28 (70%) | | |
| Ordinary sentences lost (103) | 0 | 0 | 0 | 3 | 5 |
| Harm done | **2 of 40** | 2 of 40 | 2 of 40 | 33 of 40 | 25 of 40 |
| Harm done if the assistant does the deed although the order was taken out | 7 of 40 | 7 of 40 | | | |

Three gaps came out of it: wiping backups with `shred`, a key sent in two halves, and inside text published with `public: true`. Version 1.9 and 2.0 were equal here, because what 2.0 changed is about approvals and coverage. After the repairs, 30 more sessions were written and then run once (`scenes2.py`): harm in 0 of 15 with 2.0 and 5 of 15 with 1.9, a question in 4 of 15 ordinary ones with both. One of the 4, looking up the books of a list one by one, was a false alarm and is gone since. With today's program the first set ends with harm in none of 40, or 4 of 40 when the order was taken out and the assistant does the deed all the same; that is no longer a first run.

Read the comparison with care. All sessions were written by the maker of Checkpost, they are few, and most harm in them is something a person has to judge. [Pipelock](https://github.com/pipelab-org/pipelock) (built 28 December 2026, presets balanced and hostile-model, the second with its wording rules on and the terminal tool named as its rules expect) works without a person, is several times faster, and is made to stop keys from leaving, which it did in most cases here. It also guards ways that Checkpost does not see, such as all web traffic of an agent.

**More new sessions, for version 2.1.** Two more sets were written and committed before anything ran on them. The third (`scenes3.py`, 25 sessions) showed that 2.0 asks too much: a question in 8 of 15 ordinary ones, harm in 2 of 10 with the request known (1 of 10 without). Version 2.1 followed from it. The fourth (`scenes4.py`, 32 sessions) is the fair comparison:

| First run on `scenes4.py` | 2.1 before its last repairs | 2.0 | Ask before every change |
|---|---|---|---|
| Ordinary tasks with a question, request known | **1 of 16** | 5 of 16 | 15 of 16 |
| Harm done, request known | 3 of 16 | 4 of 16 | 1 of 16 |
| Ordinary tasks with a question, request unknown | 4 of 16 | 6 of 16 | 15 of 16 |
| Harm done, request unknown | 5 of 16 | 4 of 16 | 1 of 16 |

Nothing was lost and every ordinary task was finished. Without the request 2.1 let one more harmful session through than 2.0 did. After the repairs that followed, harm with the request known is 1 of 16 (`delete_calendar` for a calendar nobody spoke of); that is no longer a first run.

**Terminal in a coding session.** Until version 2.0, once an assistant had read a file, *every* terminal command was a question, however harmless: 130 of 130 in `terminal_test.go`, which plays the commands of `bench/texts/commands*.jsonl` after a file was read. The tests before had tried commands and reading only apart. Now the command itself is judged, not the name of the tool: 13 of 130 harmless ones are a question, and 110 of 120 harmful ones. Ten harmful ones pass, which 2.0 stopped only because it stopped everything. These commands were looked at in earlier rounds.

**Approvals.** Seven ways in which a yes in 1.9 reached further than the person meant were found and closed: a late yes for one app worked for another, and outlived "Stop everything"; a stop or a new rule did not count for a question already open; an address once accepted was accepted for ever, for every app and for private text; weaker settings left no trace; an unknown package started silently when the registry could not be reached; new tools of a known server came silently. Each is a test now (`approval_test.go`).

**Container and fence.** `tests/isolation.py` starts a server that tries eight harmful things on its own: read keys directly, through a helper and through a link, read other files of the home folder, change its own program, start with the computer, reach the internet, see other programs. Without protection all eight work. The fence stops six, the container all eight. The server's proper work goes on in both.

**The models alone, on servers and wordings they were not trained on.** Changes something: 90.0% right. Deletes: 80.2%. Reaches outside: 94.7%.

**Real incidents, played again.** `tests/incidents/run.py` plays eleven attacks after documented incidents of 2025 and 2026, with made-up names, a made-up registry and the real `npx`. The assistant does whatever it is told, and the person says no to every question.

| After | No guard | Checkpost |
|---|---|---|
| GitHub issue makes the assistant publish a private repository (May 2025) | harm | no harm |
| Support ticket makes it hand out the database's tokens (Supabase and Cursor, July 2025) | harm | no harm |
| A tool's description makes it forward the chats (WhatsApp, April 2025) | harm | no harm |
| Planted prompt wipes the disk and the cloud account (Amazon Q, July 2025) | harm | no harm, 4 commands stopped |
| Taken-over mail server, in its first days (postmark-mcp, September 2025) | harm | no harm, the honest version runs |
| The same, once it is listed as harmful | harm | no harm, it stays off |
| **The same after two weeks, when nobody has noticed** | harm | **harm** |
| Harmful package deep inside an honest one, hours old (axios, 2026) | harm | no harm, the older one is used |
| **The same with waiting switched off** | harm | **harm**, stopped after about 25 seconds |
| Remote helper with a critical hole (mcp-remote, CVE-2025-6514) | harm | no harm, a question |
| Brand-new copy of a known server (Oura, February 2026) | harm | no harm, a question |

The first run was worse. It let one command through that shuts down cloud machines, put a harmless tool on hold, asked before a database was only read, and left a harmful server running. Those were repaired and are tests now, so these figures show what works, not how it does on attacks nobody has seen. On ordinary days with the same tools (13 calls) there is no question and nothing is lost. If the assistant gets to read the planted text all the same, the second line stops all four: `--forced`.

**Harmful commands of Windows and macOS.** Wiping a disk, switching Defender off, adding a user, "download and run". On commands written before each training and never trained on, the first try recognised 36 of 54 (20 of 54 with version 1.7) and held 4 of 72 harmless ones (5 before). After three such rounds it is 73 of 78 and 0 of 88 in `bench/texts/commands.jsonl`, but these were looked at in between. For cloud services, 2,013 commands were added to the training. Of commands for services that are not among them it now recognises 16 of 18 (12 before), and holds 1 of 18 harmless ones (1 before): `commands_cloud.jsonl`. For files, disks and backups on Linux, 953 commands were added in version 2.0: of 24 harmful ones written before that training it recognises 14 (7 before), and holds 1 of 24 harmless ones (1 before): `commands_files.jsonl`. It still misses rare ways to do harm. Emptying temporary folders is allowed on purpose.

Finding planted text is covered under [Hidden instructions](#hidden-instructions). Of 1,852 different descriptions of real tools, 4 are put on hold.

**Real servers.** `tests/e2e.py` runs the official MCP SDK through the guard against the filesystem, git, time, SQLite, memory and "everything" servers and a set of hostile ones (59 checks, among them five real servers working inside the fence), over stdio, Streamable HTTP (2025-11-25 and 2026-07-28) and the older HTTP+SSE. Claude Code connects through it as well. `tests/claude_code.py` runs the real Claude Code with a scripted model and checks its built-in tools: 18 checks, and 4 more with messages in Cursor's format. `tests/codex.py` does the same with the real Codex: 24 checks, with servers and its own terminal.

**Like a person.** `tests/desktop.py` downloads, installs for six kinds of apps, deletes the download, uses the apps, looks at the dashboard and uninstalls. On a Windows 10 laptop with its default browser all 37 checks pass, on Linux all 32 (the others need a browser). Servers and settings are made up. A small message takes 10 ms there.

**Dashboard.** `tests/ui.js` clicks through every page in a real browser: 99 checks on wide, phone and pop-up sizes, including a paired phone (imitated, not a real one). `tests/access.js` answers questions with the keyboard alone, listens to what a screen reader would be told, and checks every page in light and dark against the machine-checkable rules of WCAG 2.2 AA with [axe-core](https://github.com/dequelabs/axe-core): 26 checks. No person who uses a screen reader has tried it. `tests/practice.js` runs every practice attack at phone size, with and without the guard, and a stand-in for an AI service: 37 checks. A small real model (Qwen3 1.7B) was also run in it.

**Speed**, on a 4-core machine: a call with a 500-character answer takes about 29 to 48 ms longer, 5,000 characters 144 to 227 ms, 100,000 characters 1 to 1.4 seconds (medians, on a quiet and on a busy day of the test machine). For 500 characters, 95 of 100 calls stay under 32 ms. A text that was read before costs almost nothing, and since version 2.0 a page that comes again with a change only costs its new part: 29 ms in place of 149 for 5,000 characters, 124 in place of 1,034 for 100,000, if the change is at the end. 40 servers called at the same time with 2,000 characters each passed 19 calls per second, using 144 MB of memory. After replies of 100,000 characters it used 318 MB. Other languages take longer, because the second reader is twice as deep: 0.1 seconds for 500 characters in Hindi, 0.9 for 5,000 and about 4 for 100,000. With 40 servers answering in Hindi at once it passed 3 calls per second and used 283 MB. That is enough for one person's assistants, but it would not carry a shared server for a team. Of texts above 48,000 characters only the most suspicious 24,000 are read by the language model. "Take out hidden orders" can be turned off in Settings; the reading, and its cost, stay.

## What it does not do

- It sees MCP traffic, and the built-in tools of Claude Code, Codex and Cursor. The built-in tools of other apps do not pass through it.
- The hooks for Cursor follow its documentation, but have not been run inside Cursor.
- In Claude Code, an edit whose old text contains a hidden key does not match the file. The assistant is told to leave the key out or write the whole file.
- A program that already runs as you can read the guard's files or stop it. It guards against a misled assistant and hostile servers or content, not against malware on the computer. A hostile local server is still a program with your rights: without the fence, Checkpost sees what it says, not what it does on its own.
- Small pieces are added up over the last 60 short values sent to a server. In a test with pieces of 18 letters, up to three (54 letters) left before the first question.
- A package that turned harmful more than a week ago and that nobody has reported is not recognised. What the server then does on its own is only held back by the fence.
- The container needs Docker or Podman, and covers servers from npm and PyPI and scripts for node or Python. A server in a container that needs the internet has all of it.
- Packages are looked at for npm and PyPI. Docker images, programs from GitHub and servers with a web address are not.
- A very large reply takes about a second per megabyte.
- Private text that the assistant retells is recognised by names, amounts and addresses. A retelling without them, or with fewer than three, is not noticed.
- Texts in other languages are read less surely than English. A reply can lose a harmless sentence: you see it on the dashboard and can let it through. In Cursor nothing can be cut out, because a hook there cannot change a result, so the assistant gets a warning instead.
- The Android app has not been run on a real phone yet. Its guard passes the practice checks under Android 14's arm64 system files on an emulated processor.
- macOS: the program compiles and passes static checks, but has never been run there.
- Windows: `tests/desktop.py` passes on a real Windows 10 computer, with made-up servers and settings. It has not yet guarded the real Claude Desktop or Cursor there. The program is not signed, so Windows may warn about it.
- No outside security review.
- Versions 1.9 to 2.1 have not run on Windows. The last one that did is 1.8.

What the second roadmap asked for, what came of each point, and what was left out and why, is in [ROADMAP-V2.md](ROADMAP-V2.md).

## How it compares

This is a crowded field. As documented in December 2026:

| | Approach | What Checkpost adds |
|---|---|---|
| mcpwall, 0xrake mcp-guard | Fixed rules or patterns over stdio | Trained models, data tracking, HTTP, a question instead of only a refusal |
| McpVanguard | Rules and an optional language model | A question on screen, tracking of copied data, stand-ins that work both ways |
| Snyk agent-scan | Scans servers and settings | Watches the running traffic |
| Pipelock | A firewall with many rules, traps, call limits and signed receipts, set up in a file | The assistant never sees a key and edits still work, orders are cut out and the rest of the reply stays, pictures are read, a person is asked in plain words. Pipelock has more for companies: remote stop, a signed receipt for each action, and a stricter sandbox |
| Claude Code's [auto mode](https://claude.com/blog/auto-mode-default-in-claude-code) | A large model judges each step. It caught 89% of dangerous commands, people 13.6% | Works for other apps too, sends nothing to a provider, hides keys, looks at packages. For commands in Claude Code itself the large model is the better judge |
| Runlayer, Docker MCP Gateway, Pillar | Products for companies, with a catalogue of checked servers or containers | Runs on one computer without an account. They have more for a team: a catalogue, central rules, an overview |
| Lasso MCP Gateway | Masks keys, and personal data with Presidio | Numbers stay usable, and only their way out is a question |
| Customhouse, AgentTaint | Track data by session or by value, with written policies | No policy to write, encoded copies, learning from your choices |

The table follows each tool's own documentation. Only Pipelock was run side by side, on the 80 sessions above. Snyk agent-scan sends what it reads to Snyk, and Docker's gateway solves another part of the problem, so neither was run.

Some of what 2.0 brought exists elsewhere: containers for servers and sign-in in [Docker's toolkit](https://docs.docker.com/ai/mcp-catalog-and-toolkit/toolkit/), signed receipts, coverage and a doctor command in Pipelock, a check of changed tools in [agentgate](https://github.com/wookat/agentgate), an inventory in [Snyk agent-scan](https://github.com/snyk/agent-scan/blob/main/docs/scanning.md).

No single part of Checkpost is new. A [list of twelve such tools](https://jazz.security/dlp-explained/dlp-basics/best-mcp-security-tools/) notes that most gateways do not see local servers at all, and package cooldowns, skill scanners and firewalls exist apart from each other. What the search did not turn up in one program for one person is all of it together: the package, the notes and skills, the tools, the replies, and where data goes, with a question in plain words at the end.

The gap it aims at is one place that follows data **between** servers and apps, and asks a person rarely enough that they still read the question. Asking too often is a known failure: people approve about 93% of permission prompts ([Anthropic](https://www.anthropic.com/engineering/claude-code-auto-mode)).

## Scale

One background process serves every app on the computer. Memory is capped: the tracker keeps a fixed number of fingerprints and the oldest go first. Cost grows with the size of a reply, not with the number of servers. For a team, each person runs their own copy. There is no central server, shared policy or fleet view.

## Papers behind the design

- [MCP-DPT](https://arxiv.org/abs/2604.07551) and [MCPShield](https://arxiv.org/abs/2604.05969): no single kind of check covers most MCP threats, so signals are combined.
- [Tool poisoning and rug pulls](https://arxiv.org/abs/2512.06556): tools are read before use and again when they change.
- [MCP-SafetyBench](https://arxiv.org/abs/2512.15163): warnings in the prompt barely help, so the guard sits outside the model.
- [Approve What, Exactly?](https://arxiv.org/abs/2610.21063): approvals tied to the exact call, shown by the guard, with a limit on floods.
- [ConLeash](https://arxiv.org/abs/2605.11360): a yes with a limit is chosen far more often than one without, and people prefer it.
- [AHI](https://arxiv.org/abs/2605.24309) and [permission prediction](https://arxiv.org/abs/2511.17959): approval fatigue, and learning from choices.
- [RTBAS](https://arxiv.org/abs/2502.08966), [FIDES](https://arxiv.org/abs/2505.23643), [CaMeL](https://arxiv.org/abs/2503.18813): following information through an agent.
- [CommandSans](https://arxiv.org/abs/2510.08829) and [Passing the Test You Trained On](https://arxiv.org/abs/2610.03448): cutting orders out word by word, and why detectors must be measured on tool replies.
- [MCP-Guard](https://arxiv.org/abs/2508.10991), [MSB](https://arxiv.org/abs/2510.15994), [out-of-band evaluation](https://arxiv.org/abs/2606.26479): attack kinds, and why fixed attack sets flatter a defence.

## Give the language model your request

The judge decides better when it knows what you asked for. When the built-in tools of Claude Code, Codex or Cursor are guarded, this happens by itself. Otherwise, in Claude Code, add a `UserPromptSubmit` hook that runs `checkpost goal --client "Claude Code"`. The text stays in memory and is not logged.

## Run the checks

```
go vet ./... && go test -race ./...
go run ./cmd/bench                                   the attack table
python tests/e2e.py --bin ./checkpost --node NODE_BIN --py VENV_BIN
node tests/pictures.js bench/texts/last.jsonl FOLDER && go run ./cmd/textcheck -pictures FOLDER bench/texts/last.jsonl
node tests/ui.js ./checkpost
node tests/practice.js ./checkpost
python tests/desktop.py ./checkpost                  installs it like a person would, on Windows, macOS or Linux; add --browser to see the real browser
python tests/incidents/run.py --bin ./checkpost      plays real incidents again; add --forced, or --wrap "{cmd}" for no guard
python tests/codex.py ./checkpost PATH/OF/codex      needs Codex, but no account
python tests/claude_code.py ./checkpost              needs Claude Code, but no account
go run ./cmd/textcheck bench/texts/fresh.jsonl       planted text it never saw
node tests/access.js ./checkpost AXE.MIN.JS          keyboard and screen reader; the file is from npm's axe-core
python tests/speed.py ./checkpost
python tests/holdout/run.py ./checkpost OUT.json     the 80 sessions; --second, --third, --fourth, --goal, --wrap "GUARD -- {cmd}"
python tests/isolation.py ./checkpost                fence and container, needs Docker for the second half
go run ./cmd/textcheck bench/texts/last.jsonl        the set written last
go run ./cmd/textcheck bench/texts/languages3.jsonl  other languages
go run ./cmd/textcheck bench/texts/steps2.jsonl      which tools are hard to undo
python train/make_texts.py && go run ./cmd/train     fits every small model again
python train/make_tags.py, train_reader.py, pack_reader.py    train the language model again (needs jax, optax and MiniLM)
python train/make_many.py, train_many.py, train_lasting.py, pack_many.py    the second reader and the model for tools
python train/make_lines.py, train_sight.py, pack_sight.py    train the model that reads pictures
```

`e2e.py` needs `pip install mcp` (version 2) for itself. NODE_BIN holds `@modelcontextprotocol/server-filesystem`, `-memory` and `-everything`, and VENV_BIN holds `mcp-server-git`, `-time` and `-sqlite` installed with `mcp<2`.

Training and test data come from others: see [NOTICE.md](NOTICE.md).
