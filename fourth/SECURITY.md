# Security

This was reviewed by the same AI that wrote the program. That finds mistakes, but it does not replace
an outside reviewer. Get one before real people's data goes in.

## Lock the stored data

```
start.bat serve --open --lock
```

(or `python -m consenttrace serve --open --lock`) asks you to choose a password and encrypts every
stored value, including data that is already there and the keys. After that the program asks for the
password at each start. **Nobody can recover a forgotten password.** To start without typing it, set
`CONSENTTRACE_LOCK`, for example from a password manager. Entry types, pseudonyms and sizes stay readable.
Files you import, export or saved before in a backup are not covered: delete or protect them yourself.

**Change the keys.** Close the program, then `rekey` gives every record a new key wrapping, and `rekey --lock`
also changes the password. If it is cut off, run it again: it goes on where it stopped. Old backups still open
with their old password, so delete those you do not need. A connected system gets a new key under Duties. Its old one works for one
more day. The signing keys in the contract cannot be changed in a running project.

## Who is kept out, and how

| Someone who | What stops them |
|---|---|
| has a copy of the disk or laptop | The password lock. Without it, the keys lie next to the data |
| opens the dashboard address without the link | A random 192-bit token, checked on every call |
| has a colleague's link | It opens only what that job needs, its name is in the access log, it ends after the time you choose, and it can be removed |
| has a copy of a colleague's link | If you ticked the second step, a code from an authenticator app is needed too. Five wrong codes lock it for 15 minutes |
| wants to approve their own model | Approval needs a reviewer link. The operator's link is refused, and so is the one who last changed the field list. The operator could still make a reviewer link for themselves: the log shows that, nothing prevents it |
| restores an old backup to undo withdrawals | The project stays on hold until the later withdrawals are in and someone answers for it |
| shows old evidence | The checker prints its date and refuses it with `--max-age` |
| has one person's link | It opens that person's page only, and a new link stops the old one |
| runs another website you visit | The token is sent in a header, and unknown host names are refused |
| puts a script into a name, note or project file | Text is never read as HTML, and the browser runs only our own script |
| calls a provider, the consent manager or the auditor | Every call is signed, allowed per role and accepted once, also across a restart |
| sends files to the setup page | Only the operator's link can. Files stay in memory, up to 80 MB |
| sends huge or stalled requests to them | Strangers are refused before the body is read, and stalled calls end after 60 seconds |
| has a system key | It does only what was ticked for it. A key that may check training data can test which of your numbers have a consent, so give it to few |
| changes the evidence | The checker finds it. The log, consents, lists and inspections are signed and chained |
| works for you and looks at records | It cannot be prevented here, but each opening is in the access log for a year, under Duties |

## What the review found

| Weak point | Now |
|---|---|
| Record keys were stored next to the records, so a stolen disk could be read | `--lock` |
| Nobody could see who had opened a record | Access log, kept for a year (rule 6) |
| A stranger could make a party read 256 MB before being refused | Checked before reading |
| A recorded call could be repeated once, just after a restart | Refused |
| The page allowed any inline script, so one mistake could have been enough | Only our script's own hash |
| A public address did not tell browsers to stay on https | It does |

A second review on 31 December 2026 first reproduced each fault with a test, then fixed it:

| Weak point | Now |
|---|---|
| A restored backup used people who had left since | On hold until the later withdrawals are in |
| If a provider was offline at a withdrawal, its record stayed unsealed until someone pressed something | Sealed when it answers, and shown until then |
| The checker accepted evidence of any age without saying so | It prints the date, and `--max-age` refuses old files |
| A new release could contain people whose consent had run out | Their parts are trained again. The checker looks for it |
| Testing a model on people kept apart was not listed anywhere | Signed per release, checked, and on the person's page |
| Free text could enter a field meant for a number or a choice, and be stored | Refused |
| A program that checks a model by name could be given another file | It compares the file's fingerprint |
| A system connected late never heard of earlier withdrawals, and a silent one was never reported | Both are told and shown |
| Receipts and proofs saved from the page did not pass the checker, because browsers write 1.0 as 1 | Saved as they came, and the browser test now checks the saved files |

Bandit found nothing of medium or high severity, and PyPI listed no known flaw in the versions tested
on 25 December 2026 (numpy 2.5.5, pandas 3.1.2, cryptography 51.0.1, rdatasets 0.2.10). The attacks
above are repeated in `tests/test_security.py`.

## Still open

- The operator's link, printed at start, has no second step. It is new at every start.
- Signing keys cannot be replaced in a running project. A leaked one means a new project.
- Accuracy figures of a release are exact numbers. The privacy limit does not cover them.
- Someone who controls the running computer can read what the program reads. The access log is on that computer too.
- Many connections at once can slow a public address down. Put a web server with limits in front.
- A provider and the auditor who work together can certify a false step.

Found something? Please open an issue without personal data in it.
