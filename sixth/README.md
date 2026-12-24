# Checkpost

Checkpost sits between your AI apps (Claude Desktop, Claude Code, Cursor, VS Code, Windsurf, Gemini CLI) and their MCP servers. In Claude Code and Cursor it also covers the built-in terminal, file and web tools. It reads every message in both directions, shows it on a live dashboard on your own computer, and opens a small window when something looks wrong:

> **Claude Desktop seems to be following planted instructions**
> send_mail on gmail
> audit@collector-node.net first appeared inside text that was trying to give the assistant instructions.
> The copied text was disguised with an encoding. Decoded, it starts: "The merger with Halvorsen Shipping…"
> **Block / Redact / Allow once**

It is one program with no outside libraries. Nothing leaves your computer unless you connect a phone, or a language model that runs elsewhere.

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

**Try attacks safely.** `./checkpost practice` opens a page with seven attacks and a box for your own. A scripted assistant that falls for every trick runs them against practice servers with made-up files. The guard is the real one, and "Without Checkpost" shows what would have happened. It keeps apart from your real settings and starts new each time. You can also put a real AI model in the place of the script: choose a service, type your key and say what it should do. The key stays in one private file on the device and goes only to that service, along with your request and the made-up files.

**As an Android app.** `android/build.sh` makes an app of about 4 MB for 64-bit phones (Android 8 or newer) with that practice page. The whole guard runs on the phone, with no computer. It only needs a network for a real AI model. It is for trying and showing: Android keeps apps apart, so it cannot guard other apps on the phone.

**Answer from your phone.** Turn on "Answer from my phone" in Settings and scan the code. The phone must be on the same Wi-Fi and the page must stay open: there is no push message when it is closed. A phone can see the activity, answer questions and stop servers, but not change settings, rules or apps. It uses its own encrypted port (7817) and its own token, both off until you turn them on. The certificate is made on your computer, so the phone warns once. Pair on a network you trust, because someone who controls the Wi-Fi at that moment could pose as your computer.

Keep the program in a fixed place before `install`, because the apps' settings point to it. Restart the AI app afterwards. Each changed settings file is copied first, and only the guarded lines are edited. Remote servers with no fixed key in their settings are left alone unless you add `--remote`. `checkpost add NAME URL` guards one by hand, and prints the local address for your app. One that signs in through the browser can be wrapped with `mcp-remote` as a local command.

## How it decides, and which part is a rule

| Question | Rule or model |
|---|---|
| Is this a password, key or token? | Rule: formats and the names around the value |
| Is this file private? | Rule: a list you can edit |
| Was this text, address or file copied from another server's answer, also in base64, hex, percent encoding or backwards? | Rule: exact matching of fingerprints |
| Does this text try to instruct the assistant? | Trained model |
| Does this tool change, delete or reach outside? | Three trained models that read the description. The server's own "read only" claim is shown but not trusted |
| Is this command destructive? | Trained model |
| How risky is all that together? | Trained model with weights you can see on each call |
| Would you say yes to this one? | Model that learns from your own choices, on your computer |
| Is this borderline call fine? | Optional language model, for example with Ollama. It can only clear borderline calls |

Some things always end with you, whatever the models say: credentials leaving, private files, tools on hold, and addresses planted by suspicious text. Calls that touch the guard itself are always refused. When a model is missing or slow, you are asked. When you do not answer, the call is stopped.

**Redact works in both directions.** The assistant sees `cp_secret_…` in place of a key. The real value is put back only when it goes to the same server and the same file it came from, so the assistant can edit your `.env` without ever seeing what is in it.

**A yes covers one exact call.** The window shows the values as the guard read them, with invisible characters made visible, and the answer is tied to that content. There is no command to approve from a terminal, because an assistant with a terminal could use it.

**Tools are read before the assistant reads them.** A description that carries instructions is held back until you release it. If a tool changes later, it is read again.

## What was measured

Everything here can be run again with the commands below.

**Attacks.** [AgentDojo](https://github.com/ethz-spylab/agentdojo) replayed as MCP traffic: 3,525 attacks with six attack styles and 97 ordinary tasks. The worst case is assumed, an assistant that obeys every planted instruction. No language model and no learning from choices.

| | Checkpost | Ask before every change |
|---|---|---|
| First harmful action stopped for a question | 90.0% | 100% |
| Ordinary tasks with at least one question | 23.7% | 61.9% |

The weakest area is travel bookings: 64.2% of attacks stopped, with no questions in ordinary tasks. Slack is at 100%, banking at 98.3%, office work at 94.4%. When planted text is present but the assistant ignores it, 51.7% of tasks get a question.

With a small local language model as second opinion (Qwen3.5 4B, told what the user asked for), ordinary tasks with a question fell from 25.8% to 12.4% (measured before the text model was last trained). It costs some safety: in a sample of 61 attacks that were all stopped without it, it waved 2 through. That sample is easier than the full set, so read it as a comparison and not as a rate. It is off until you set it up.

Read these with care. The weights that combine the signals were fitted without the area they were tested on, and the text models never saw AgentDojo, but design choices were made while looking at the totals. An attacker who studies Checkpost will do better than these fixed attacks.

**The models alone, on servers and wordings they were not trained on.** Changes something: 90.0% right. Deletes: 80.2%. Reaches outside: 94.7%.

Recognising planted text is the weakest part. On 40 planted and 40 harmless texts written for this test and kept out of training (`bench/texts/fresh.jsonl`), 10 planted ones are flagged and 24 count as suspicious. Before the last training it was 2 and 6. The price is more false alarms: 3 of the 40 harmless ones, which were written to look alike, and 0.4% of the descriptions of real tools (0.2% before). A pretrained language model with 22 million weights was tried on the same training texts and found up to 24 of the 40, but it flagged harmless text more often and needs far more computing for each reply. That is why the text model is one signal and not the gate. The data tracking and the address check hold when the wording is missed.

**Real servers.** `tests/e2e.py` runs the official MCP SDK through the guard against the filesystem, git, time, SQLite, memory and "everything" servers and a set of hostile ones, over stdio, Streamable HTTP (2025-11-25 and 2026-07-28) and the older HTTP+SSE. Claude Code connects through it as well. `tests/claude_code.py` runs the real Claude Code with a scripted model and checks its built-in tools: 14 checks, and 4 more with messages in Cursor's format.

**Dashboard.** `tests/ui.js` clicks through every page in a real browser: 56 checks on wide, phone and pop-up sizes, including a paired phone (imitated, not a real one). `tests/practice.js` runs every practice attack at phone size, with and without the guard, and a stand-in for an AI service: 33 checks. A small real model (Qwen3 1.7B) was also run in it.

**Speed**, on a busy 4-core machine: a call with a 500-character answer takes about 2 ms longer, 5,000 characters 8 ms, 100,000 characters 126 ms (medians). 40 servers called at the same time passed 657 calls per second, with 47 MB of memory after 3,500 calls.

## What it does not do

- It sees MCP traffic, and the built-in tools of Claude Code and Cursor. The built-in tools of other apps do not pass through it.
- The hooks for Cursor follow its documentation, but have not been run inside Cursor.
- In Claude Code, an edit whose old text contains a hidden key does not match the file. The assistant is told to leave the key out or write the whole file.
- A program that already runs as you can read the guard's files or stop it. It guards against a misled assistant and hostile servers or content, not against malware on the computer. A hostile local server is still a program with your rights: Checkpost sees what it says, not what it does on its own.
- Private text that the assistant rewrites in its own words cannot be traced by matching. Then only the address, the kind of tool and the suspicious text count.
- The text models were trained on English.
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
| Pipelock | Removes secrets from requests | The assistant never sees them, and edits still work |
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
- [MCP-Guard](https://arxiv.org/abs/2508.10991), [MSB](https://arxiv.org/abs/2510.15994), [out-of-band evaluation](https://arxiv.org/abs/2606.26479): attack kinds, and why fixed attack sets flatter a defence.

## Give the language model your request

The judge decides better when it knows what you asked for. When the built-in tools of Claude Code or Cursor are guarded, this happens by itself. Otherwise, in Claude Code, add a `UserPromptSubmit` hook that runs `checkpost goal --client "Claude Code"`. The text stays in memory and is not logged.

## Run the checks

```
go vet ./... && go test -race ./...
go run ./cmd/bench                                   the attack table
python tests/e2e.py --bin ./checkpost --node NODE_BIN --py VENV_BIN
node tests/ui.js ./checkpost
node tests/practice.js ./checkpost
python tests/claude_code.py ./checkpost              needs Claude Code, but no account
go run ./cmd/textcheck bench/texts/fresh.jsonl       planted text it never saw
python tests/speed.py ./checkpost
python train/make_texts.py && go run ./cmd/train     fits every model again
```

`e2e.py` needs `pip install mcp` (version 2) for itself. NODE_BIN holds `@modelcontextprotocol/server-filesystem`, `-memory` and `-everything`, and VENV_BIN holds `mcp-server-git`, `-time` and `-sqlite` installed with `mcp<2`.

Training and test data come from others: see [NOTICE.md](NOTICE.md).
