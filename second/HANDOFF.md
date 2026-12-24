# Handoff: Second Memory

For whoever continues this work without the earlier chat. State on 24 December 2026.

**Where it is.** Folder `second/` of `rupeshmaruthikannan2018/php2026`, branch `claude/project-thread-gt71ci`, pull request 2 (open).
Merging is the owner's decision. Everything is committed; nothing needed is left elsewhere.

**Ground rules from the owner.** Do not change anything in the repository outside this folder. Never write an API key into a file or
commit. Research related papers and apps, test hard, and report only what is measured. Keep the page simple, with a good colour palette.
Keep fixed rules only where the result must always be the same; let the rest be learned or judged by a model.

**Run it**

```sh
cd second
pip install -e ".[dev,mcp]"
second-memory serve        # prints a link; the first start fetches an 80 MB model
```

**Test it**

```sh
pytest && ruff check . && mypy second_memory      # 151 tests; the two for the real model are skipped unless you add:
SECOND_TEST_MODEL=~/.second_memory/model pytest
```

The benchmark commands are at the end of `README.md`. LoCoMo and BEMULA must be downloaded and must never be committed (licences).
LoCoMo conversations 1 to 3 and the even-numbered BEMULA dialogues were used for settings. The rest, and the second set in
`bench/unseen.json`, are for reporting only: do not tune on them.

**Where to look.** `memory.py` is the store, `understand.py` the learned judgement (examples in `examples.json`), `gate.py` the action
check, `forgetting.py` forget requests, `server.py` and `web/` the page. `README.md` has the design, results, comparison and limits.

**Phone app.** `python app/build.py` (needs the packages named at its top). The signing key is not in the repository: it is
`app-signing.keystore` in the project's shared files, folder `second/`. Always set `SECOND_KEYSTORE` to it, or phones refuse the update. Raise
`versionCode` in `app/AndroidManifest.xml` for every release. Python is `second_memory/phone.py`, the page side is `app/web/`.

**Done.** All five requests so far: the project, fixing its limits, the new page, less hardcoding with a check for similar apps, and a round of
gaps: everyday wording, undo, locked backups, and the phone app.

**Left, none of it started**

- The owner's opinion on the page and the last change, then the merge.
- "Forget everything about my health" is fully met in only 5 of 13 test requests.
- 4 of 16 ordinary texts in the fresh test were held by mistake.
- Forget requests and most facts are understood in English only unless a language model is connected.
- No encryption on disk, no outside security review, no answer-quality score, the phone app not tried on a real phone.
- The page of one similar project, MnemoCore, could not be opened and should be compared.
