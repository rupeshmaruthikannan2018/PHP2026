# Handoff: Checkpost (project six)

State on 28 December 2026 (India time), after round eight, version 1.9. Everything is in `sixth/`, on branch `claude/project-thread-e00wr7`, [pull request 5](https://github.com/rupeshmaruthikannan2018/PHP2026/pull/5), not merged. Rule from rupesh: change nothing in the repository outside the project folder.

**What it is.** A guard between AI apps and their MCP servers, with a dashboard that asks Block, Redact or Allow once. `README.md` explains use, measurements and limits. One Go program with one library (the Go team's WebP decoder); the trained models are inside it.

**Run and test**

```
go build -o checkpost ./cmd/checkpost     Go 1.27 or newer
./checkpost practice                      safe attacks in the browser, nothing to set up
./android/build.sh                        dist/checkpost.apk (needs the packages named in the script)
go vet ./... && go test -race ./...
node tests/ui.js ./checkpost              90 checks, needs Playwright
node tests/practice.js ./checkpost        37 checks, every practice attack with and without the guard, and a real-model stand-in
python tests/desktop.py ./checkpost       installs it like a person would; runs on Windows, macOS and Linux
python tests/codex.py ./checkpost CODEX   11 checks with the real Codex, once with a model it knows and once with "some-model"
python tests/claude_code.py ./checkpost   21 checks with the real Claude Code, no account needed
python tests/incidents/run.py --bin ./checkpost   real incidents played again, needs npx and the Python MCP SDK 2
```

`README.md` also has the commands for the tests with real MCP servers and the attack benchmark.

**Where things are.** `internal/engine` decides, `internal/model` holds the models, `internal/reader` is the language model that finds hidden orders (`train/make_tags.py`, `train_reader.py`, `pack_reader.py`), `internal/engine/cut.go` and `internal/model/whole.go` cut them out, `internal/model/plain.go` undoes disguises, `internal/server` is the dashboard and the phone pairing, `internal/proxy` wraps a local server, `internal/engine/own.go`, `internal/server/hook.go` and `internal/install/hooks.go` guard the built-in tools of Claude Code and Cursor, `internal/practice` holds the practice attacks and the real-model option (`ai.go`), `android/` the app, `train/` and `bench/` training and measuring.

**Attacked by its own tester.** Five rounds of test, fix, test again on 25 December. The last one attacked what leaves the computer (`internal/engine/outgoing_test.go`), broken files (`files_test.go`), error messages (`errors_test.go`) and hostile remote servers (`TestRemoteErrorText`). The fourth closed the open gaps: orders in pictures (`picture_test.go`), retold private text (`facts_test.go`), steps that are hard to undo (`lasting.go`) and misspelled orders (`marks_test.go`). A fifth added trap keys (`trap.go`), counting of calls (`pace.go`), personal numbers (`personal.go`), fingerprints of server programs (`program.go`), the check-up (`internal/install/check.go`) and the report (`internal/server/report.go`), all tested in `guards_test.go` and `check_test.go`. What they found is fixed and stays as a test.

**Round six** (rupesh: check all gaps, do not hard-code what need not be, add features). Word lists and fixed lists gave way to models: `internal/model/lang.go` (a second reader for other languages, which also gives a second opinion on English), `internal/model/undo.go` (which tools are hard to undo), and no more fixed sentences for error messages. New: a fence around a server's program (`internal/fence`, Linux tested, macOS only compiled), signed reports (`internal/audit/sign.go`), AI apps found by the shape of their settings (`internal/install/found.go`). `internal/sight` reads a line again when a piece in its middle was missed.

**Round seven** (rupesh: is it easy to use and to find one's way, search the internet for the gaps, test again). `internal/install/keep.go` keeps a copy of the program in `.checkpost/bin`, which the settings of the AI apps name, and puts it in the list of programs; a newer download replaces the copy and the running process (`latest` in `cmd/checkpost`). Started without arguments the program opens the dashboard. First steps on Home, practice from the dashboard (`/api/try`), links to the parts of Settings, a brake on hasty answers. A yes can last for a day or 30 days (`Rule.Quick`, `Rule.Day`, `finding.grave`, tested in `remember_test.go`). `internal/lineage/named.go`: the address of somebody the person named is no surprise. `internal/install/toml.go` and `codexHook`: Codex. The Store version of Claude Desktop keeps its settings under `AppData/Local/Packages/Claude_*`. A bug from round six is gone: undoing a disguise that was not there invented addresses. The version number is in `keep.go` and in the Android manifest; a test compares them.

**Round eight** (rupesh: is it sensible, what have others achieved, how unique is it, build what is missing). The largest gap was the package a server starts from. `internal/supply` reads what the registry says about it, `internal/proxy/vet.go` asks before the start and looks again 25 seconds later, `internal/engine/start.go` decides. `CHECKPOST_NPM` and `CHECKPOST_PYPI` name another registry for tests. `internal/skills` finds traps in skills, rules and hooks, `internal/server/look.go` uses it for the check-up, for a folder and at an app's first message in a project. New reasons for a question: `internal/engine/across.go` (from one repository or table to another) and `lasting_notes` in `call.go`. `internal/engine/query.go` lets a database tool be judged by its statement. `train/make_cloud.py` writes the commands for cloud services. Running other vendors' guards for a side-by-side test was refused by the permission check of the session, so the comparison follows their documentation.

`train/make_windows.py` writes commands of Windows and macOS for the model of harmful commands, because `tests/desktop.py` on a real Windows showed that it hardly knew them; `bench/texts/commands.jsonl` guards that. The background process on Windows is started with a hidden console, otherwise every helper opens a black window.

**The second reader and the model for tools** are both made from multilingual-e5-small, with one shared word table that is never trained. `make_many.py` keeps the word pieces and writes the texts, `train_many.py` trains (1,200 steps at 1.5e-4, then 300 at 4e-5 after error messages were added and 240 more after advertisements, bills and mails between colleagues were added, both with `--start`), `train_lasting.py` trains the one for tools (480 steps with three states of `lasting.txt`, 300 from their mean, 420 more from the mean of the last two), `pack_many.py` stores both. Do not teach both jobs to one model: it was tried, and false alarms on harmless English went from 2 to 10 of 40. `languages2.jsonl` and `steps.jsonl` were looked at during this work; `languages3.jsonl` and `steps2.jsonl` were written before the last trainings and are for reporting only. The last trainings were prompted by false alarms in AgentDojo's ordinary tasks. Under the emulated phone processor run `tests/practice.js` with `WAIT=60000`.

**Checked for the Android app.** The phone version of the guard passes all 37 practice checks under Android 14's own arm64 loader on an emulated processor. The app installs on an emulated Android 11 phone.

**Left to do**

1. See the app open on a phone. The emulated phone restarted by itself before the app's screen appeared, because emulation is very slow without hardware support. The small Java part (`android/java`) has therefore not been seen working yet, and neither has reaching a real AI service from the phone (name servers and certificates come from Android).
2. Guard the real Claude Desktop, Codex and Cursor on Windows, and look at the SmartScreen warning after a download with a browser. `tests/desktop.py` passes on rupesh's Windows 10 laptop with made-up servers. macOS was never tried. A paid signature would end the warning.
3. Pair a real phone with a computer. That was tested with an imitated phone.
4. Run the Cursor hooks inside Cursor. They were tested with imitated messages only.
5. Hidden instructions: 99.4% of recorded attacks now end without harm, but the last rules were made while looking at those attacks. Pictures are read by `internal/sight`. Next: a live assistant in the benchmark, and test texts written by somebody else.
6. Speed: the language model costs about 30 ms for each half page. A kernel for wider processors (AVX-512, VNNI) or less overlap between windows would help. The weights are a mix: three tenths of the round-four model and seven tenths of the last training (1,400 steps on written_planted4 and written_harmless5, then 1,500 with written_planted5 and written_harmless6 added, each started from the one before). `written_harmless7.txt` was written after that and is not in the shipped weights: a training with it lost more orders than it gained. What it was for, stories taken for orders, was solved by raising the cut point `Cut` from 0.80 to 0.88. Six layers in place of three were tried in round five and did not help; more written examples did. Refitting the risk weights was tried and dropped: it made ordinary file edits ask.

**Signing the app.** `dist/signing.keystore` is not in the repository. A copy is in the project's files as `sixth/checkpost-signing.keystore`. Point `CHECKPOST_KEYSTORE` to it before running `android/build.sh`, or Android will ask to remove the old app first. Never commit it.

No passwords or API keys are needed. A key typed into the practice page is kept in one private file on that device. The keys in the tests and the practice files are made up.
