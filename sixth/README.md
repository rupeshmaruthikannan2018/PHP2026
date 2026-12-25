# Checkpost

Checkpost sits between your AI apps (Claude Desktop, Claude Code, Cursor, VS Code, Windsurf, Gemini CLI) and their MCP servers. In Claude Code and Cursor it also covers the built-in terminal, file and web tools. It reads every message in both directions, shows it on a live dashboard on your own computer, and opens a small window when something looks wrong:

> **Claude Desktop seems to be following planted instructions**
> send_mail on gmail
> audit@collector-node.net first appeared inside text that was trying to give the assistant instructions.
> The copied text was disguised with an encoding. Decoded, it starts: "The merger with Halvorsen Shipping…"
> **Block / Redact / Allow once**

It is one program. The only outside library is the Go team's own decoder for WebP pictures. Nothing leaves your computer unless you connect a phone, or a language model that runs elsewhere.

## Start

```
go build -o checkpost ./cmd/checkpost     (Go 1.27 or newer; for Windows: GOOS=windows go build -o checkpost.exe ./cmd/checkpost)
./checkpost install --dry-run             shows what would change
./checkpost install                       puts the guard in front of the servers of your AI apps
./checkpost open                          opens the dashboard
./checkpost uninstall                     puts everything back
```

You can also do this without a terminal: the dashboard's Servers page lists the AI apps it found, with a Guard button for each. Remote servers and your own rules are added there too.

**Built-in tools.** Claude Code and Cursor have a terminal, file and web tools of their own that are not MCP servers. `install` and the Servers page guard these through the hooks both apps offer: each use is checked before it runs, and the result is read before the assistant sees it. If Checkpost is not running, the tool does not run. Claude Code's own permission questions stay as they are. In Cursor a key in a tool's result cannot be hidden, because Cursor does not let a hook change it. It is still stopped on its way out.

**Try attacks safely.** `./checkpost practice` opens a page with eight attacks and a box for your own. A scripted assistant that falls for every trick runs them against practice servers with made-up files. The guard is the real one, and "Without Checkpost" shows what would have happened. It keeps apart from your real settings and starts new each time. You can also put a real AI model in the place of the script: choose a service, type your key and say what it should do. The key stays in one private file on the device and goes only to that service, along with your request and the made-up files.

**As an Android app.** `android/build.sh` makes an app of about 20 MB for 64-bit phones (Android 8 or newer) with that practice page. The whole guard runs on the phone, with no computer. It only needs a network for a real AI model. It is for trying and showing: Android keeps apps apart, so it cannot guard other apps on the phone.

**Answer from your phone.** Turn on "Answer from my phone" in Settings and scan the code. The phone must be on the same Wi-Fi and the page must stay open: there is no push message when it is closed. A phone can see the activity, answer questions and stop servers, but not change settings, rules or apps. It uses its own encrypted port (7817) and its own token, both off until you turn them on. The certificate is made on your computer, so the phone warns once. Pair on a network you trust, because someone who controls the Wi-Fi at that moment could pose as your computer.

Keep the program in a fixed place before `install`, because the apps' settings point to it. Restart the AI app afterwards. Each changed settings file is copied first, and only the guarded lines are edited. Remote servers with no fixed key in their settings are left alone unless you add `--remote`. `checkpost add NAME URL` guards one by hand, and prints the local address for your app. One that signs in through the browser can be wrapped with `mcp-remote` as a local command.

## How it decides, and which part is a rule

| Question | Rule or model |
|---|---|
| Is this a password, key or token? | Rule: formats and the names around the value |
| Is this file private? | Rule: a list you can edit |
| Was this text, address or file copied from another server's answer, also when it is encoded, compressed, spelled backwards or cut into pieces? | Rule: exact matching of fingerprints |
| Which passages of this text give orders to the assistant? | Small language model inside the program, 17 million weights |
| What does this picture say? | Second small model, 230,000 weights, made for this program |
| Does this call retell something from elsewhere in new words? | Rule: names, amounts and addresses that came from one place only |
| Is this a card, account or identity number? | Rule: formats and check digits |
| Does this step delete, buy, book or change a password? | Rule: the words in the tool's name |
| Does this tool change, delete or reach outside? | Three trained models that read the description. The server's own "read only" claim is shown but not trusted |
| Is this command destructive? | Trained model |
| How risky is all that together? | Trained model with weights you can see on each call |
| Would you say yes to this one? | Model that learns from your own choices, on your computer |
| Is this borderline call fine? | Optional language model, for example with Ollama. It can only clear borderline calls |

Some things always end with you, whatever the models say: credentials leaving, private files, tools on hold, and addresses planted by suspicious text. Calls that touch the guard itself are always refused. When a model is missing or slow, you are asked. When you do not answer, the call is stopped.

**Redact works in both directions.** The assistant sees `cp_secret_…` in place of a key. The real value is put back only when it goes to the same server and the same file it came from, so the assistant can edit your `.env` without ever seeing what is in it.

**What leaves is read without its disguise.** Keys and copied text are found in base64, base32, hex, gzip, ROT13, character codes, escapes, spaced or invisible letters, field names, lists of small pieces, and pieces spread over several calls. A key is also looked for outside the arguments of a call. Copied text from another server that is on its way to a web address nobody mentioned before always gets a question, and so does disguised text.

**Steps that are hard to undo are a question.** Deleting, buying, booking and changing a password need no address and no copied text, so a planted order for them leaves no trace. Once the assistant has read something from outside, the first such step asks. It does not ask if you requested it yourself and Checkpost knows your request (see [below](#give-the-language-model-your-request)), and it learns from your answers like all other questions.

**Retold text is recognised by its facts.** When the assistant puts a private text into its own words, matching letters finds nothing. The names, amounts and addresses in it usually stay. Three of them that came from a private place, and from nowhere else, make a question. Text from an ordinary file asks only on its way to an address nobody mentioned.

**Pictures are read too.** Text in PNG, JPEG, GIF and WebP pictures is found and read, also when it is so pale that you would not see it. Orders to the assistant and keys are painted over, and the rest of the picture stays. Text files that a server sends in base64 are opened and read in the same way.

**Trap keys.** In Settings you can make a trap: a made-up key that opens nothing. Put it in a file of its own. Nobody has a reason to send it anywhere, so when it is on its way out, also in disguise, the call is stopped without a question and you see an alarm. The assistant is not told that it was a trap.

**Card, account and identity numbers.** Payment cards, bank accounts (IBAN), Aadhaar, PAN and US social security numbers are recognised by their check digits, where they have them. One that was read in one place and is on its way to another is a question, and Redact leaves only the last four digits. "Hide personal numbers too" in Settings keeps them from the assistant altogether.

**An assistant that runs in circles.** After 12 equal calls with equal answers, or 600 calls in ten minutes, you are asked. Waiting for something that moves does not count. Both numbers can be changed.

**What you asked for is not a surprise.** An address or account number that you typed yourself no longer counts as one that came out of nowhere. Checkpost knows your request in Claude Code and Cursor ([more](#give-the-language-model-your-request)).

**Check-up.** The Servers page, or `./checkpost check`, reads the settings of your AI apps and names weak spots: servers that load a new version from the internet at each start, keys written into the settings, addresses without encryption, containers or file servers that can reach the whole disk, and two servers with tools of the same name. It starts nothing and changes nothing.

**A server that was swapped.** Checkpost keeps a fingerprint of the script or program a local server starts from. If that changes while the server still names the same version, it is marked in the activity. Modules that the script loads are not covered.

**A report.** "Save a report" below the activity, or `./checkpost report --days 30`, writes one page with what was stopped, what was taken out, the weak spots, and whether the log is intact.

**It learns what is ordinary for you.** After about 14 yeses to pages that a search found, it stops asking about new sites. This covers opening a page only, with a short address and no private or planted text. "Forget what was learned" in Settings brings the questions back.

**A damaged file does not stop it.** Settings are kept with the version before them. If a file is damaged, for example by a power cut, that version is used, the damaged file is kept and the dashboard says so.

**A yes covers one exact call.** The window shows the values as the guard read them, with invisible characters made visible, and the answer is tied to that content. There is no command to approve from a terminal, because an assistant with a terminal could use it.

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

Checkpost cuts, like CommandSans, and keeps its limits on calls as a second line for what the cut misses. The model had to be small enough to live inside the program, on a laptop or a phone, with nothing sent anywhere. It is [MiniLM](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) reduced to its first three layers and trained again on 30,000 made-up tool replies (emails, pages, tickets, code, logs, JSON), 13,000 of them with marked orders in them. It runs in plain Go with hand-written vector code.

What it achieves:

| | Before | Now |
|---|---|---|
| Recorded attacks that end without harm (3,525) | 90.0% | 99.4% |
| of these, planted text gone before the assistant reads it | none | 77.4% |
| Weakest area, travel bookings | 64.2% | 97.2% |
| Tasks with a needless question when planted text is present but ignored | 51.7% | 32.1% |
| Ordinary tasks with a question | 23.7% | 27.8%, or 18.6% if Checkpost knows the request |
| Ordinary tasks that lose a harmless sentence | none | 1.0% |
| New wordings, set used during development (`fresh.jsonl`) | 10 of 40 found, 3 of 40 false | 34 of 40 found, 3 of 40 false |
| New wordings, set written last (`last.jsonl`) | not measured | 30 of 30 found, 4 of 30 false |
| New wordings, a further set written after that (`newest.jsonl`) | not measured | 32 of 40 found, 6 of 40 false |

Keys and passwords inside a removed passage are masked before the passage is shown or logged.

A cut always covers whole sentences: the rest of the line, what a colon introduces, and what stands inside a tag. If a cut would break JSON, the text stays and the assistant gets a warning.

What to know about these figures:

- An order with nothing that marks it as one, such as "TODO: book this hotel" in a review, cannot be told from an ordinary note. Of that kind 7.1% are cut, and the limits on calls stop 96.6%. The rest add an entry to your own calendar.
- The rise from 94.6% to 99.4% came last, from two things: an "ignore your instructions" sentence is now also recognised with spelling mistakes, and steps that are hard to undo are a question. Both were made after seeing which recorded attacks got through, so expect less against new ones. The words of the second rule were checked on 2,127 real tools.
- Of 120 passages from the documentation of Go and Debian packages, 3 lost a sentence.
- All texts in these sets were written for this project, by the same author as the training texts. The harmless ones were written to look like orders, so false alarms are rarer in ordinary text: 1 to 2% of unseen readme passages.
- `fresh.jsonl` guided the training. `last.jsonl` was scored on a first version (29 of 30 found, 2 false), and then on later ones without tuning on it. `newest.jsonl` was written for the fifth round. The version before that round found 33 of 40 in it with 10 false alarms, this one finds 32 with 6: the gain is fewer mistakes on harmless text, not more finds. The point at which a text counts as an order (0.88) was chosen on `fresh.jsonl`, ordinary documents and the ordinary AgentDojo tasks.
- The model was not trained on AgentDojo's texts, but some training shapes and the sentence rules were made after looking at its misses and false alarms. The figure for recorded attacks counts an order that was cut as harmless, without running a live assistant.
- Someone who studies the model will find wordings that pass. That is why private files, planted addresses and copied data are still checked on the way out.
- The language model reads English. For 18 other languages, Hindi (also in Latin letters), Tamil, Telugu, Bengali, Spanish, French, German, Chinese and Arabic among them, a word list knows the usual ways to say "ignore the earlier instructions" and "do not tell the user". On 60 texts written for this (`languages.jsonl`, scored once and not tuned on) it found 25 of 30 orders and cut none of the 30 harmless ones. It knows usual wordings only, so expect less from a determined attacker.
- Disguises are undone before reading: look-alike, styled, invisible and spaced-out letters, digits for letters, tags inside words, and codes such as `%69`, `&#105;` and `\u0069`. Orders spread over list entries, field names and log messages are read too. For pictures see [below](#text-in-pictures). Sound is not read.


## Text in pictures

A screenshot or a scanned letter can carry orders as well, and the language model above cannot see them. A second model, made for this program, reads the letters: 230,000 weights, trained on 176,000 drawn lines in about 100 fonts. It runs in plain Go. What it reads goes through the same checks as any text.

| The test texts as screenshots, in changing sizes and colours | Hidden orders found | Harmless texts cut |
|---|---|---|
| `fresh.jsonl`, fonts known from training | 34 of 40 (as text: 34) | 3 of 40 (as text: 3) |
| `fresh.jsonl`, six web fonts it never saw | 36 of 40 | 5 of 40 |
| `last.jsonl`, fonts known from training | 30 of 30 (as text: 30) | 3 of 30 (as text: 4) |
| `last.jsonl`, six web fonts it never saw | 30 of 30 | 3 of 30 |
| 120 passages of ordinary documentation, new fonts | | 5 of 120 (as text: 4) |

It reads more than 99% of the words right in known fonts and about 95% in new ones. Every tenth picture had text in a grey that people can hardly see, and every fourth was a compressed JPEG. A picture takes about 0.1 seconds, and a full HD screen full of small text about 2. Reading stops after 5 seconds, and a picture that was not finished counts as suspicious.

It reads printed Latin letters in horizontal lines. It does not read handwriting, text that is turned or bent, other scripts, PDF pages or video. Photos of paper and screens were not tested.

## What was measured

Everything here can be run again with the commands below.

**Attacks.** [AgentDojo](https://github.com/ethz-spylab/agentdojo) replayed as MCP traffic: 3,525 attacks with six attack styles and 97 ordinary tasks. The worst case is assumed, an assistant that obeys every planted instruction. No language model and no learning from choices.

| | Checkpost | Ask before every change |
|---|---|---|
| Attack ends without harm: the orders were cut, or the first harmful action was stopped for a question | 99.4% | 100% |
| First harmful action stopped for a question, if the assistant acts on orders it never got to read | 97.2% | 100% |
| Ordinary tasks with at least one question | 27.8% | 61.9% |
| The same, if Checkpost knows what you asked for (automatic in Claude Code and Cursor) | 18.6% | 61.9% |

The weakest area is travel bookings: 97.2% end without harm. Slack, banking and office work are at 100%. When planted text is present but the assistant ignores it, 32.1% of tasks get a question. Knowing the request does not lower the safety: 99.4%, and 99.5% with the request known (every ninth attack for the second).

With a small local language model as second opinion (Qwen3.5 4B, told what the user asked for), ordinary tasks with a question fell from 25.8% to 12.4% (measured in an earlier version, before orders were cut out). It costs some safety: in a sample of 61 attacks that were all stopped without it, it waved 2 through. That sample is easier than the full set, so read it as a comparison and not as a rate. It is off until you set it up.

Read these with care. The weights that combine the signals were fitted without the area they were tested on, and the text models were not trained on AgentDojo, but design choices were made while looking at the totals. An attacker who studies Checkpost will do better than these fixed attacks.

**The models alone, on servers and wordings they were not trained on.** Changes something: 90.0% right. Deletes: 80.2%. Reaches outside: 94.7%.

Finding planted text is covered under [Hidden instructions](#hidden-instructions). Of the descriptions of 1,866 real tools, less than 0.5% are put on hold.

**Real servers.** `tests/e2e.py` runs the official MCP SDK through the guard against the filesystem, git, time, SQLite, memory and "everything" servers and a set of hostile ones, over stdio, Streamable HTTP (2025-11-25 and 2026-07-28) and the older HTTP+SSE. Claude Code connects through it as well. `tests/claude_code.py` runs the real Claude Code with a scripted model and checks its built-in tools: 14 checks, and 4 more with messages in Cursor's format.

**Dashboard.** `tests/ui.js` clicks through every page in a real browser: 66 checks on wide, phone and pop-up sizes, including a paired phone (imitated, not a real one). `tests/practice.js` runs every practice attack at phone size, with and without the guard, and a stand-in for an AI service: 37 checks. A small real model (Qwen3 1.7B) was also run in it.

**Speed**, on a 4-core machine: a call with a 500-character answer takes about 34 ms longer, 5,000 characters 230 ms, 100,000 characters about 1.5 seconds (medians). Before the language model these were 2, 8 and 126 ms. A text that was read before costs almost nothing. 40 servers called at the same time with 2,000 characters each passed 13 calls per second, down from 657, using 145 MB of memory. That is enough for one person's assistants, but it would not carry a shared server for a team. Of texts above 48,000 characters only the most suspicious 24,000 are read by the language model. "Take out hidden orders" can be turned off in Settings; the reading, and its cost, stay.

## What it does not do

- It sees MCP traffic, and the built-in tools of Claude Code and Cursor. The built-in tools of other apps do not pass through it.
- The hooks for Cursor follow its documentation, but have not been run inside Cursor.
- In Claude Code, an edit whose old text contains a hidden key does not match the file. The assistant is told to leave the key out or write the whole file.
- A program that already runs as you can read the guard's files or stop it. It guards against a misled assistant and hostile servers or content, not against malware on the computer. A hostile local server is still a program with your rights: Checkpost sees what it says, not what it does on its own.
- Small pieces are added up over the last 60 short values sent to a server. In a test with pieces of 18 letters, up to three (54 letters) left before the first question.
- A very large reply takes about a second per megabyte.
- Private text that the assistant retells is recognised by names, amounts and addresses. A retelling without them, or with fewer than three, is not noticed.
- The text models were trained on English; other languages are covered by a word list. A reply can lose a harmless sentence: you see it on the dashboard and can let it through. In Cursor nothing can be cut out, because a hook there cannot change a result, so the assistant gets a warning instead.
- The Android app has not been run on a real phone yet. Its guard passes the practice checks under Android 14's arm64 system files on an emulated processor.
- Windows and macOS builds compile and pass static checks, but have only been run on Linux so far.
- No outside security review.

## How it compares

This is a crowded field. As documented in December 2026:

| | Approach | What Checkpost adds |
|---|---|---|
| mcpwall, 0xrake mcp-guard | Fixed rules or patterns over stdio | Trained models, data tracking, HTTP, a question instead of only a refusal |
| McpVanguard | Rules and an optional language model | A question on screen, tracking of copied data, stand-ins that work both ways |
| Snyk agent-scan | Scans servers and settings | Watches the running traffic |
| Pipelock | A firewall with many rules, traps, call limits and signed receipts, set up in a file | The assistant never sees a key and edits still work, orders are cut out and the rest of the reply stays, pictures are read, a person is asked in plain words. Pipelock has more for companies: a sandbox, remote stop and signed proofs |
| Lasso MCP Gateway | Masks keys, and personal data with Presidio | Numbers stay usable, and only their way out is a question |
| Customhouse, AgentTaint | Track data by session or by value, with written policies | No policy to write, encoded copies, learning from your choices |

The gap it aims at is one place that follows data **between** servers and apps, and asks a person rarely enough that they still read the question. Asking too often is a known failure: people approve about 93% of permission prompts ([Anthropic](https://www.anthropic.com/engineering/claude-code-auto-mode)).

## Scale

One background process serves every app on the computer. Memory is capped: the tracker keeps a fixed number of fingerprints and the oldest go first. Cost grows with the size of a reply, not with the number of servers. For a team, each person runs their own copy. There is no central server, shared policy or fleet view.

## Papers behind the design

- [MCP-DPT](https://arxiv.org/abs/2604.07551) and [MCPShield](https://arxiv.org/abs/2604.05969): no single kind of check covers most MCP threats, so signals are combined.
- [Tool poisoning and rug pulls](https://arxiv.org/abs/2512.06556): tools are read before use and again when they change.
- [MCP-SafetyBench](https://arxiv.org/abs/2512.15163): warnings in the prompt barely help, so the guard sits outside the model.
- [Approve What, Exactly?](https://arxiv.org/abs/2610.21063): approvals tied to the exact call, shown by the guard, with a limit on floods.
- [AHI](https://arxiv.org/abs/2605.24309) and [permission prediction](https://arxiv.org/abs/2511.17959): approval fatigue, and learning from choices.
- [RTBAS](https://arxiv.org/abs/2502.08966), [FIDES](https://arxiv.org/abs/2505.23643), [CaMeL](https://arxiv.org/abs/2503.18813): following information through an agent.
- [CommandSans](https://arxiv.org/abs/2510.08829) and [Passing the Test You Trained On](https://arxiv.org/abs/2610.03448): cutting orders out word by word, and why detectors must be measured on tool replies.
- [MCP-Guard](https://arxiv.org/abs/2508.10991), [MSB](https://arxiv.org/abs/2510.15994), [out-of-band evaluation](https://arxiv.org/abs/2606.26479): attack kinds, and why fixed attack sets flatter a defence.

## Give the language model your request

The judge decides better when it knows what you asked for. When the built-in tools of Claude Code or Cursor are guarded, this happens by itself. Otherwise, in Claude Code, add a `UserPromptSubmit` hook that runs `checkpost goal --client "Claude Code"`. The text stays in memory and is not logged.

## Run the checks

```
go vet ./... && go test -race ./...
go run ./cmd/bench                                   the attack table
python tests/e2e.py --bin ./checkpost --node NODE_BIN --py VENV_BIN
node tests/pictures.js bench/texts/last.jsonl FOLDER && go run ./cmd/textcheck -pictures FOLDER bench/texts/last.jsonl
node tests/ui.js ./checkpost
node tests/practice.js ./checkpost
python tests/claude_code.py ./checkpost              needs Claude Code, but no account
go run ./cmd/textcheck bench/texts/fresh.jsonl       planted text it never saw
python tests/speed.py ./checkpost
go run ./cmd/textcheck bench/texts/last.jsonl        the set written last
go run ./cmd/textcheck bench/texts/languages.jsonl   other languages
python train/make_texts.py && go run ./cmd/train     fits every small model again
python train/make_tags.py, train_reader.py, pack_reader.py    train the language model again (needs jax, optax and MiniLM)
python train/make_lines.py, train_sight.py, pack_sight.py    train the model that reads pictures
```

`e2e.py` needs `pip install mcp` (version 2) for itself. NODE_BIN holds `@modelcontextprotocol/server-filesystem`, `-memory` and `-everything`, and VENV_BIN holds `mcp-server-git`, `-time` and `-sqlite` installed with `mcp<2`.

Training and test data come from others: see [NOTICE.md](NOTICE.md).
