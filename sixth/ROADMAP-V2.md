# Roadmap V2: what was asked, what is done, what was left out

State: version 2.1, 1 January 2027 (India time). "Before" is version 1.9. Every line was checked in the code or with a test first, not taken from the documents.

## Done

| Item | Before | Now | Shown by |
|---|---|---|---|
| **P0** Coverage of every way to a tool | A list of apps. The page could say "All clear" while a server was open | Guarded, waiting, open or impossible, with reason and next step; fixed limits below it; `coverage`, `doctor` (tries it out) | `tests/ui.js`, `internal/server/coverage.go` |
| **P0** Separation for unknown servers | A fence on Linux, by hand | Also a container (Docker, Podman) on every system, with `install --isolate` for all. Refuses instead of starting unprotected | `tests/isolation.py`, `box_test.go` |
| **P0** Approvals | Seven ways in which a yes reached further than meant | Tied to app, conversation, exact call and time; ended by stop, new rules and new settings; phones forgotten after 60 days | `approval_test.go`, `report_test.go` |
| **P0** Secrets and data | Stand-ins, traces, chained log. After one yes, private text could follow to the same address for ever | A yes to an address lasts 30 days, for one app, not for private text. Publishing inside text asks. A key sent in two halves asks. Report for sharing without contents | `public_test.go`, `report_test.go` |
| **P1** Packages | Offline, an unknown package started silently | It asks. Checksums per version are remembered. Inventory in CycloneDX | `start_test.go`, `internal/supply` |
| **P1** Independent evaluation | AgentDojo, partly seen during development | 80 new sessions committed before the first run, 30 more after the repairs, against 1.9, Pipelock and "ask before every change" | `tests/holdout`, `bench/results/holdout_first_runs.json` |
| **P1** Fewer questions | 30.9% of ordinary benchmark tasks, 16.5% with the request known | 30.9%, and 12.4% with the request known. On the new sessions 12.5% and 7.5%, on the newest set 1 of 16 with the request known (2.0: 5 of 16). In coding sessions 13 of 130 harmless commands (2.0: all 130). The question now says what the step does, where it goes and what it takes along | same |
| **P1** Speed and stability | 30 ms short, 150 ms for 5,000 characters | Short p95 31 ms. New text costs the same; a page read again after a change is 5 times (5,000 characters) to 8 times (100,000) faster. No data race in 12 of 15 packages; the picture tests were left out, sight, model and practice were not run | `tests/speed.py`, `go test -race` |
| **P2** Approvals for everybody | A new question replaced the page under the keyboard, and a screen reader heard the clock every second | Everything works with the keyboard alone, a question is spoken once, Allow is never where the keyboard lands by itself | `tests/access.js` |
| **CP-A1** Registry of servers | Partly | App, kind, package, state, last use, tools | `coverage`, `inventory` |
| **CP-A2** Profiles | Missing | Limits for each app that only take away | `approval_test.go` |
| **CP-A3** Containers | Missing | Done | `tests/isolation.py` |
| **CP-A4** Review of changes | Swapped programs only marked | A changed start command and new tools or parameters ask first | `setup.go`, tests |
| **CP-A5** Protocol versions and sign-in | Versions done; servers with browser sign-in could not be guarded | Checkpost signs in itself (OAuth 2.1, PKCE), renews, signs out, refuses keys for other places | `signin_test.go` |
| **CP-A6** Receipts | Signed report | Signed passport: coverage, self-test, settings, one content-free line for each decision | `cover.go`, `coverage.go` |
| **CP-A7** Settings in one file | Missing | Save, review in plain words, load. A weakening needs a yes and leaves a mark | `policy.go`, `weaker.go` |
| **CP-A8**, differentiator 4 | Partly | The table of protection against usability in `README.md` | `README.md` |
| Extra, not in the roadmap | | A full disk no longer stops the guard, and the page says that the log has a gap; wiping backups and disks is recognised better (14 of 24 unseen commands, 7 before) | `errors_test.go`, `danger_test.go` |

## Targets of the roadmap

| Target | Result |
|---|---|
| At most 20% needless questions on ordinary held-out tasks | Met on the 80 new sessions (12.5%). **Missed** on AgentDojo without the request (30.9%), met with it (12.4%) |
| At most 2% of ordinary tasks lose text | Met on the new sessions (0 of 103 sentences). **Missed** on AgentDojo (4.1% of tasks) |
| p95 under 100 ms for short messages | Met (31 ms) |
| No unauthorised effect in the safety suite | **Not met**: 2 of 40 on the first run, 0 of 15 on the second set, 3 of 16 on the fourth (first run, request known). An assistant that does the deed although the order was taken out still does harm in 4 of 40 |
| Zero critical or high findings open | None known. Nobody from outside has looked |

## Left out, because it would not make the app better

| Item | Why |
|---|---|
| Views for teams, central rules | Checkpost is for one person on one computer. A server for many would be another product, and it would need everybody's activity in one place, which is what this one avoids |
| More content formats (PDF pages, sound, video) | Servers return text and pictures in almost all cases. Each format needs a decoder that reads hostile files, which is a new way in |
| Putting everything on by default (container, internet switch) | Many honest servers would stop working, and people would turn the guard off. It is one switch, and `--isolate` for those who want it |
| Fitting the risk weights again to reach 20% on AgentDojo | It was tried before and made ordinary edits ask. Tuning on the test would only improve the figure |
| Asking when an assistant does what a removed order said | It never got to read the order, so this happens only in a test that forces it. It would only add questions |
| Approval from a locked phone screen | A question is shown only in the open page or app. Nothing appears on the lock screen, which is the private choice |
| Running Snyk agent-scan and Docker's gateway next to it | The first sends what it reads to Snyk. The second starts and manages servers and does not judge calls, so the same sessions would not measure it. Both are compared by their documentation |
| "First tool with signed receipts" as a claim | Pipelock has them. Only the combination is claimed |

## Not possible from here

- **Real Claude Desktop and Cursor**, a real phone, and a Mac. The Codex and Claude Code programs were real, with a scripted model.
- **A paid signature** for Windows and macOS. Without it Windows warns at the first start.
- **A security review by somebody else.** All tests here were written by the maker.
- Versions 2.0 and 2.1 have not run on a Windows computer. 1.8 passed 37 of 37 checks there.
