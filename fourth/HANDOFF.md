# Handoff

State on 31 December 2026, for anyone (or any new Claude session) continuing this work.

- **Repository:** `rupeshmaruthikannan2018/PHP2026`, folder `fourth/`
- **Branch:** `claude/project-thread-1m9f4h`
- **Pull request:** https://github.com/rupeshmaruthikannan2018/PHP2026/pull/3 (open, not merged; merging is the owner's decision)
- **Rule for this repository:** leave existing files outside `fourth/` alone. The only file outside it is the new `.github/workflows/fourth.yml`.

## Run

- Windows: double-click `start.bat`
- Linux: `pip install -r requirements.txt`, then `python -m consenttrace serve --open`

## Test

- `pip install -r requirements-dev.txt`, then `python -m pytest tests` (about 2 minutes)
- Browser: `pip install playwright`, then `python tests/browser_check.py --channel msedge -- cmd /c start.bat serve`
- Every push runs both on Windows, and the tests on Linux. The last code change passed.

## Where things are

`README.md` explains the system. `docs/RELATED_WORK.md` has the rules and the comparison with other
projects. `docs/RESULTS.md` has the measurements. The dashboard is `consenttrace/static/index.html`:
keep its five main pages, and check it at 360 px width and in dark mode.

## Done

Consent tracing for every batch, an independent auditor, rebuilds after withdrawal, use limits,
renewal, proof of removal, rebuild plan, personal links in three languages, timed duties, lawful
demands, rights and breach duties, and the four-page dashboard. Then, after comparing with more
products: your own data files (`project.py`, `docs/OWN_DATA.md`), connected systems (`systems.py`,
`docs/CONNECT.md`), a preview before withdrawing, a printable page, and language files (`languages.py`).
Then, after another search for gaps (`tests/test_gaps.py`): one window per data folder, a free port
when the usual one is busy, repeated people refused, adding people later, training everyone again,
locked backups (`backup.py`), a public https address, signed
statements in each person's receipt, and stricter checks of the log's end and the synthetic totals. After a second round: writes that belong
together are saved as one and finished after a sudden stop (`Store.together`, `Run.recover`,
`tests/test_stops.py`), and the page keeps the keyboard focus. Then our own security review (`SECURITY.md`,
`tests/test_security.py`): password lock (`--lock`), access log, stricter calls between parties. Then less hardcoding
(`tests/test_general.py`): examples and languages are data files (`consenttrace/examples`, `texts`),
project `settings`, own column names and masks, `new` to work out a project from CSV files (`guess.py`),
links for colleagues (`staff.py`), signed model answers (`verify.py --answer`), and more messages to
connected systems. Then ease of use (`setup.py`, `tests/test_setup.py`): projects set up in the
browser, progress during the first start, a Guide page, Duties in four tabs, search by the
organisation's own number, adding people from a file, and a consent form checked against a list of
unfair designs. Then use beyond our own model (`elsewhere.py`, `client.py`, `tests/test_elsewhere.py`):
training files checked against consents, models from other tools watched, an attack on our own model,
and links for everyone at once.

Then the V2 roadmap, in five phases. Eight faults closed (`tests/test_withdrawals.py`). Field rules, approval by a
second person, links that end, codes from a phone, new keys (`policy.py`, `tests/test_oversight.py`). Release
passport, privacy ledger, MLflow and OpenLineage (`ledger.py`, `lineage.py`, `mlflow_link.py`,
`tests/test_passport.py`). Measurements with marks set beforehand (`experiments/PLAN.md`, `docs/RESULTS.md`).

Left out of the roadmap on purpose:

- Flower: a heavy dependency, and its own training loop would bypass the auditor's checks.
- CycloneDX export: the passport and OpenLineage already carry the same facts.
- Several purposes in one project: needs a new contract and new consents, so it is a second project.
- New signing keys inside a running project: the contract names the keys, so it needs a new contract.
- Noise on the accuracy scores: it would make small groups unreadable. It is stated as not covered instead.

## Left

- A run between real, separate computers and organisations, also over slow lines.
- The owner's review and merge of the pull request.
- A native speaker's check of the Hindi and Tamil text, and a lawyer's view on rule 8(3). `docs/REVIEW.md` is ready to send.
- Reading what could not be opened: GitHub `consent-managed-ai` and openmed pull request 5863, and the
  claims of US patent 12,339,995. An outside security review. Make no "first" claim before that.
- Optional: password logins, and secure hardware for providers.

No API key or password is needed or stored.
