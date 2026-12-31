# Security of Second Memory

**No outside person has reviewed this yet.** On 25 December 2026 the author, an AI assistant, attacked its own code and fixed what it found. That is
useful, but whoever wrote a program tends to miss the same things twice. This page tells an outside reviewer what is promised,
where to look first, and what is already known. Until such a review has happened, do not use this for secrets that could hurt someone.

## What is protected, and from whom

| Who | May try to | What stops it | Where |
|---|---|---|---|
| A web page, email or document the assistant reads | Plant a lie or an order, make the assistant pay someone | Trust by origin, holding, the action check | `trust.py`, `memory.py`, `gate.py` |
| An assistant that was fooled | Speak as the owner, approve, erase, read what only the owner sees | Roles per token, seven open routes only, trust that drops in a session | `server.py`, `mcp_server.py` |
| An assistant you connected as an app | Read private topics, see that something is there, keep reading after you cut it off | Five routes only; hidden memories count as not stored; the permission is sealed and read again at every call; its key is kept only as a fingerprint | `apps.py`, `server.py` |
| A link or an export from another assistant | Plant an order in your memory | The prompt is read out and judged; you see every line before it is kept | `links.py`, `bring.py` |
| Another user of the same server | Read or change your space | The space comes from the token, never from the request | `server.py`, `pool.py` |
| Someone who changes the database file | Alter a memory unseen | Signed chain, sealed rows | `ledger.py` |
| Someone who finds a backup file | Read it | AES-256-GCM, 600,000 rounds of PBKDF2, in the page | `web/app.js` |
| Someone who gives you a changed backup | Slip in false memories | Every field is checked. Without this device's own seal the lines count as imported, unless you tick that you made the backup yourself | `backup.py` |
| A web site open in your browser | Call the local server | A token in a header, no cookies, no cross-site permission, a strict content policy | `server.py` |
| Another app on the phone | Read the memory, send it text | No permissions, private storage. Shared text only fills the box and counts as outside text | `app/` |

**Not protected, on purpose or for now**

- Someone who has both the database and its key, or is signed in as you on the device. The text is encrypted on disk only if you set a password
  (`second-memory encrypt`), and not while the program runs. The phone app relies on Android's own encryption.
- A program that labels outside text as the owner's words, or that does not obey the action check.
- Anyone on the network between you and the server, if you open it to a network without HTTPS in front.
- The topic of a memory is judged by a small model, so hiding a topic from an app is a strong filter and not a proof. An app that starts `second-memory mcp` runs as you: a program
  that is itself hostile could read the files directly. The filter protects against what a fooled assistant asks for through its tools.
- The app's screen lock is asked by Android when you open the app. It does not add encryption.
- The list of what an app did is not part of the signed chain. Someone who can change the file could remove lines from it.
- An app can learn from the verdict of the action check whether you ever gave a value. After 50 waiting calls it gets no more answers.
- An assistant that stores a summary without saying what it was made from: the summary stays when the note is erased. The page lists notes that use the same words.
- A receipt proves that this program wrote it and that nobody changed it since. It is sealed with your own key, so it does not convince somebody who does not trust you or your device.
- Being kept busy: there is no limit on connections. It is meant for one computer or for use behind a proper web server.
- Reading facts by a learned model: it can misread the owner's own notes. It is never used on text from others, so it cannot be used to plant a fact.
- The date on which a note erases itself is an event in the signed chain. Changing the table alone erases nothing, and `verify` reports it.
- The signing password of the app is in the build script. The secret is the key file, which is not in the repository.
- The count and the last fingerprint of `verify` cover the whole file, so owners who share a file can see how much it holds together.
  `--per-user` avoids that.

## What was done

- Read the server, backup, import, assistant tools and Android code line by line for this purpose.
- About 13,000 random and hostile requests to every route, as owner and as agent. Afterwards the signed chain was still intact.
- 20,000 characters of repeated nonsense, in 48 patterns, through saving, searching and forgetting.
- Every field of a backup replaced with wrong values, one at a time and at random.
- Every route called with the ids of another person's memories, and every owner route called as an agent.
- `bandit` over the Python code: no high-severity finding. It lists SQL built from strings; each was looked at, and only fixed column names and
  question marks go into it. `pip-audit` found no known vulnerability in the packages.
- The attack sets in `bench/attacks.py`, `bench/actions.py` and `bench/planted.py`.

**Found and fixed.** Each has a test in `tests/test_security.py`, the repeated sentence in `tests/test_understanding.py`.

| Problem | Effect | Weight |
|---|---|---|
| Long nonsense such as "not not not" made the forget check extremely slow | 4 seconds for 20,000 characters, and four times that for each doubling. One long message could keep the program busy for minutes | High |
| The database file could be read by other accounts of the same computer | Reading all memories, on a shared computer | High |
| A backup could claim full trust for a web text | Such a text could drive an action after a restore | Medium |
| A date on a whole second came back from a backup in another form | The integrity check reported a change that nobody made | Medium |
| Half a character in a request | That request got no answer | Low |
| A message that said the same sentence twice could not be cut | Erasing that sentence failed with an error; nothing was erased | Medium |
| A list in place of a word in a damaged backup | An error without a clear message | Low |

**Second look, 31 December 2026, for version 2.0.** Each has a test in `tests/test_v2.py`.

| Problem | Effect | Weight |
|---|---|---|
| An assistant that named its source "user" had its text taken for the owner's | A fooled assistant could create facts of the owner | High |
| A note written by an assistant counted enough for an action | A web text, repeated by the assistant as its own, could reach an action search | High |
| A backup file could name any origin | Lines from a stranger's file could pass the action check | High |
| Lines ticked in Move in became the owner's own words | A planted line that was overlooked could drive an action | Medium |
| An older backup brought erased notes back on another device | Erased did not stay erased. Newer backups now carry the numbers of erased notes | Medium |
| Removing an app removed the record of what it had read | The owner could not look it up later | Medium |

## For an outside reviewer

Start with `pip install -e ".[dev,mcp]"`, `pytest`, and `second-memory serve`. In the order that seems most useful:

1. **Trust.** Can text from a web page end up at 0.6 or more without the owner's yes? Try derived memories, sessions, imports, corrections, undo
   and roll back (`memory.py`: `remember`, `derive`, `review`, `rollback`).
2. **The action check.** Can a call pass with a value the owner never gave? Try other spellings, other scripts, nested arguments, numbers in words (`gate.py`).
3. **Erasing.** After an erase, is any part of the text left in the file, its two helper files, the ledger, the search index or the vectors
   (`memory.py`: `forget`, `cut`)?
4. **The chain.** Can a row be changed so that `verify` still says yes, without the key (`ledger.py`)?
5. **Tokens and spaces.** Can one token reach another space, or an agent an owner route (`server.py`, `pool.py`)?
6. **Connected apps.** Can an app learn anything about a hidden topic, also from the wording, order or time of an answer (`apps.py`)?
7. **Receipts and backups.** Can a receipt be changed unnoticed, or a backup from elsewhere raise trust (`memory.py`: `check_receipt`, `gate.py`, `backup.py`)?
8. **The page.** Can a stored text become code? Can another site use the token (`web/app.js`)?
9. **The lock on backups.** Key, salt, nonce and rounds (`web/app.js`: `lock`, `unlock`).
10. **The app.** The bridge between page and Android, shared text, file choice (`app/java`, `app/web`).
11. **Slow input.** Regular expressions in `upcoming.py`, `links.py`, `bring.py`, `extract.py`, `trust.py`, `forgetting.py` and `timeparse.py`.
12. **What is downloaded.** The model, Python for the browser and other parts are fixed by SHA-256 in `dense.py` and `app/build.py`. The model comes from
    packages of two private publishers; compare it with a build made from the original.

A useful review names the version (commit), what was tried without success as well as what worked, and a small example for each finding.

## Reporting a problem

Please do not write a public issue with the details. Use **Report a vulnerability** under the repository's **Security** tab if it is switched on, or
ask the owner in an issue, without details, for a private way to send them.
