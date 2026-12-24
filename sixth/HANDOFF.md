# Handoff: Checkpost (project six)

State on 24 December 2026. Everything is in `sixth/`, on branch `claude/project-thread-e00wr7`, [pull request 5](https://github.com/rupeshmaruthikannan2018/PHP2026/pull/5), not merged. Rule from rupesh: change nothing in the repository outside the project folder.

**What it is.** A guard between AI apps and their MCP servers, with a dashboard that asks Block, Redact or Allow once. `README.md` explains use, measurements and limits. One Go program with no libraries; the trained models are inside it.

**Run and test**

```
go build -o checkpost ./cmd/checkpost     Go 1.27 or newer
./checkpost practice                      safe attacks in the browser, nothing to set up
./android/build.sh                        dist/checkpost.apk (needs the packages named in the script)
go vet ./... && go test -race ./...
node tests/ui.js ./checkpost              54 checks, needs Playwright
node tests/practice.js ./checkpost        25 checks, every practice attack with and without the guard
```

`README.md` also has the commands for the tests with real MCP servers and the attack benchmark.

**Where things are.** `internal/engine` decides, `internal/model` holds the models, `internal/server` is the dashboard and the phone pairing, `internal/proxy` wraps a local server, `internal/practice` holds the practice attacks, `android/` the app, `train/` and `bench/` training and measuring.

**Checked for the Android app.** The phone version of the guard passes all 25 practice checks under Android 14's own arm64 loader on an emulated processor. The app installs on an emulated Android 11 phone.

**Left to do**

1. See the app open on a phone. The emulated phone restarted by itself before the app's screen appeared, because emulation is very slow without hardware support. The small Java part (`android/java`) has therefore not been seen working yet.
2. Run Checkpost on Windows and macOS. It is only compiled for them.
3. Pair a real phone with a computer. That was tested with an imitated phone.
4. Optional: a real language model as the assistant in the practice page. Now it is a script.

**Signing the app.** `dist/signing.keystore` is not in the repository. Without the same key, Android asks to remove the old app before a new build can be installed. Nothing of value is lost by that.

No passwords or API keys are needed or stored. The keys in the tests and the practice files are made up.
