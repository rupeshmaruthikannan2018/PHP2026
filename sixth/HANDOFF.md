# Handoff: Checkpost (project six)

State on 24 December 2026. Everything is in `sixth/`, on branch `claude/project-thread-e00wr7`, [pull request 5](https://github.com/rupeshmaruthikannan2018/PHP2026/pull/5), not merged. Rule from rupesh: change nothing in the repository outside the project folder.

**What it is.** A guard between AI apps and their MCP servers, with a dashboard that asks Block, Redact or Allow once. `README.md` explains use, measurements and limits. One Go program with no libraries; the trained models are inside it.

**Run and test**

```
go build -o checkpost ./cmd/checkpost     Go 1.27 or newer
./checkpost practice                      safe attacks in the browser, nothing to set up
./android/build.sh                        dist/checkpost.apk (needs the packages named in the script)
go vet ./... && go test -race ./...
node tests/ui.js ./checkpost              56 checks, needs Playwright
node tests/practice.js ./checkpost        33 checks, every practice attack with and without the guard, and a real-model stand-in
python tests/claude_code.py ./checkpost   18 checks with the real Claude Code, no account needed
```

`README.md` also has the commands for the tests with real MCP servers and the attack benchmark.

**Where things are.** `internal/engine` decides, `internal/model` holds the models, `internal/server` is the dashboard and the phone pairing, `internal/proxy` wraps a local server, `internal/engine/own.go`, `internal/server/hook.go` and `internal/install/hooks.go` guard the built-in tools of Claude Code and Cursor, `internal/practice` holds the practice attacks and the real-model option (`ai.go`), `android/` the app, `train/` and `bench/` training and measuring.

**Checked for the Android app.** The phone version of the guard passes all 33 practice checks under Android 14's own arm64 loader on an emulated processor. The app installs on an emulated Android 11 phone.

**Left to do**

1. See the app open on a phone. The emulated phone restarted by itself before the app's screen appeared, because emulation is very slow without hardware support. The small Java part (`android/java`) has therefore not been seen working yet, and neither has reaching a real AI service from the phone (name servers and certificates come from Android).
2. Run Checkpost on Windows and macOS. It is only compiled for them.
3. Pair a real phone with a computer. That was tested with an imitated phone.
4. Run the Cursor hooks inside Cursor. They were tested with imitated messages only.
5. Recognise planted text in new wordings better. 10 of 40 unseen texts are flagged now. More varied real examples would help most.

**Signing the app.** `dist/signing.keystore` is not in the repository. A copy is in the project's files as `sixth/checkpost-signing.keystore`. Point `CHECKPOST_KEYSTORE` to it before running `android/build.sh`, or Android will ask to remove the old app first. Never commit it.

No passwords or API keys are needed. A key typed into the practice page is kept in one private file on that device. The keys in the tests and the practice files are made up.
