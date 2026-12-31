# Handoff: Second Memory

For whoever continues this work without the earlier chat. State on 26 December 2026.

**Where it is.** Folder `second/` of `rupeshmaruthikannan2018/php2026`, branch `claude/project-thread-gt71ci`, pull request 2 (open).
Merging is the owner's decision. Everything is committed; nothing needed is left elsewhere.

**Ground rules from the owner.** Do not change anything in the repository outside this folder. Never write an API key into a file or
commit. Research related papers and apps, test hard, and report only what is measured. Keep the page simple, with a good colour palette.
Keep fixed rules only where the result must always be the same; let the rest be learned or judged by a model.

**Run it**

```sh
cd second
pip install -e ".[dev,mcp]"
second-memory serve        # prints a link; the first start fetches an 82 MB model
```

**Test it**

```sh
pytest && ruff check . && mypy second_memory      # 310 tests; those for the real model are skipped unless you add:
SECOND_TEST_MODEL=~/.second_memory/model pytest
```

The benchmark commands are at the end of `README.md`. LoCoMo and BEMULA must be downloaded and must never be committed (licences).
`second_memory/asking.f16` is learned from `bench/pairs.txt` by `bench/asking.py`; run it again after changing the pairs.
`second_memory/reading.f16` is learned from `bench/reading.txt` by `bench/reading.py` in the same way (under a minute). The result is a little moody: run
`pytest tests/test_round18.py tests/test_shorthand.py` and `bench/tester.py` after every new training.
LoCoMo conversations 1 to 3 and the even-numbered BEMULA dialogues were used for settings. The rest, and the second set in
`bench/unseen.json`, `bench/everyday.py` and `bench/languages.json` are for reporting only: do not tune on them.
Other tools can replace the `mcp` package with an old one (semgrep does); if the test of the assistant tools fails, install `.[mcp]` again.

**Where to look.** `memory.py` is the store, `understand.py` the learned judgement (examples in `examples.json`), `locked.py` the encrypted file (`sqlcipher3`), `reading.py` the learned reader of facts and what the owner taught, `extract.py` and `shorthand.py` the phrases tried before it, `everyday.txt` the small word list for three languages, `gate.py` the action
check, `forgetting.py` forget requests, `server.py` and `web/` the page. `README.md` has the design, results, comparison and limits.

**Phone app.** `python app/build.py` (needs the packages named at its top). The signing key is not in the repository: it is
`app-signing.keystore` in the project's shared files, folder `second/`. Always set `SECOND_KEYSTORE` to it, or phones refuse the update. Raise
`versionCode` in `app/AndroidManifest.xml` for every release. Python is `second_memory/phone.py`, the page side is `app/web/`.

**Done.** All requests so far: the project, fixing its limits, the new page, less hardcoding with a check for similar apps, a round of
gaps (everyday wording, undo, locked backups, the phone app), and a round on open points: forget requests in many languages, a second list of
unsure matches, and the author's own security check (`SECURITY.md`). Then 22 tester rounds: play new people, fix, write a new round
(`bench/tester.py`, first runs kept in `bench/results/tester.json`; only the first run of a new round is a fair score). Always play one round in the app too.

The newest change is about ease of use: one Send button (`is_question` in `forgetting.py` tells notes from questions), a large answer, **More** on each card,
and the fourth part is called Settings.

**Round twelve** (28 December 2026) asked whether this is sensible and unique, and added four jobs: Coming up (`upcoming.py`), Check a link (`links.py`), Move in
(`bring.py`) and Connected apps (`apps.py`). Their sets are `bench/coming.json`, `links.json`, `moving.json` and `topics.json`; first runs are in
`bench/results/everyday_jobs.json`. A new set must be written before it is run to be a fair score.

**Version 2.0** (31 December 2026) follows the owner's V2 roadmap. New: `upkeep.py`, `web/lang.js`, `examples/`, `bench/compare.py`, `tests/test_v2.py`, receipts in `memory.py` and `gate.py`.
Left out on purpose: sync between devices (the roadmap itself puts it after everything else holds), exchangeable storage (the proof of an erase depends on knowing the file), reminders
inside the app (the calendar does it without a permission), encryption by default (the key would lie beside the file), a graph database, separate named memory blocks (pins and `brief` do it).
Targets of the roadmap not reached: 90% of a whole topic ticked at once (75%, 83% with one more tap), 80% of facts found (65%) and 90% right (88%) on new people.

**Version 2.1** (31 December 2026): `Memory._still_tells` offers texts that may still tell what was erased (`bench/tells.py`, `tells.json`), composed page messages are translated
(`F` and `inWords` in `app.js`), the reader and the areas learned more examples, and `extract._of_whom` keeps facts with the person a sentence starts with.
Held-out results: a whole topic ticked 76%, 84% with one more tap, 91% listed; facts of new people 55%, 65% after answers. More examples helped the practice half (81% to 85%) far more
than the held-out half (75% to 76%), so more of the same will not reach 90%. Tester round 25 is used; write round 26 before the next fair score.

Comparing needs a second Python with `mem0ai`, `aegis-memory`, `langchain-core`, `fastembed`, `spacy` and its `en_core_web_sm`.

**Left**

- The owner's opinion on the page and the last change, then the merge.
- "Forget everything about my health" in long chats: everything is on the lists in 90% of 220 requests (`bench/forgetting.py --kinds`) and ticked in 75%;
  with BEMULA's own 13 requests 9 and 7. The list of unsure ones is long there.
- New wordings: on the first try of a new tester round 6 to 8 of 10 facts are right, and the right note is first for 6 to 9 of 10 questions. Real notes from the owner would show more
  than another made-up round.
- Tamil, Hindi and other sentences in `bench/languages.json` and `examples.json` need a native speaker's look.
- 5 of 16 ordinary texts in the fresh test were held by mistake.
- The learned reader knows English, Tamil and Hindi. What it is less than 95% sure of (`SURE` in `extract.py`) is asked, not believed. Of what it shows for
  loosely written notes of new people, about one in five was still wrong on the first try (one in twelve in the newest round).
- Many English phrases in `extract.py` and `shorthand.py` could still go: they are kept because they also work without the model.
- A question in one language about a note in another sometimes gets "Not sure about this", with the right note below it.
- An outside security review (guide in `SECURITY.md`), no answer-quality score, the phone app not tried on a real phone.
- The page of one similar project, MnemoCore, could not be opened and should be compared.
