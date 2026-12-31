# ConsentTrace

Train a model on hospital or bank data only where each person has a live consent, and give an
auditor a file that proves it for every training batch.

When someone withdraws, their record leaves training at once and the part of the model that used it
stops answering. That part is then retrained without them. Before any release, an independent
auditor redoes every training step. A separate checker, which shares no code with the pipeline, can
confirm the result offline.

It follows India's DPDP Act and Rules and the DEPA design. It is a working prototype, not a
certified product. See [what remains](#what-remains).

## Run it on Windows

Install Python 3.11 or newer from [python.org](https://www.python.org/downloads/), and tick "Add
python.exe to PATH". Then double-click `start.bat` in this folder.

The first start gets three packages from the internet, which can take a few minutes. Then your browser
opens and shows how far the two example models are: mortality risk across three hospitals, and loan
default across three lenders. Training them takes a minute or two, and happens once. Close the black
window to stop everything.

New here? The Overview starts with three things to try, and the **Guide** page explains the other pages
and the words in plain language.

## Run it on Linux or a Mac

```
cd fourth
pip install -r requirements.txt
python -m consenttrace serve --open
```

Tested on Windows Server (Python 3.11 and 3.13, with Microsoft Edge) and Linux (3.13) by the
[workflow](../.github/workflows/fourth.yml). Macs are untested.

## Use your own data

Choose **Use your own data** in the list at the top of the dashboard, or drop your CSV files on
`start.bat`. The page shows what it understood: which columns say who agreed, which identify people,
what to predict and what to learn from. Correct anything that is wrong, fill in a few words, and press
one button. Mistakes in a file are listed with their line. There is a made-up example to try it with.

Existing consents come in with their dates, languages and limits, and rows without one are refused.
Projects can also be written as files. See [docs/OWN_DATA.md](docs/OWN_DATA.md).

## Other ways to use it

| | On Windows | Elsewhere |
|---|---|---|
| Whole story in the terminal | `start.bat demo` | `python -m consenttrace demo` |
| Train a neural network | add `--network` | add `--network` |
| Save a locked backup | `start.bat backup` | `python -m consenttrace backup` |
| Bring a backup back | `start.bat restore FILE --data new-folder` | `python -m consenttrace restore FILE --data new-folder` |
| New keys for the stored data | `start.bat rekey`, and `--lock` for a new password | `python -m consenttrace rekey` |
| Save evidence files | `start.bat export --out evidence` | `python -m consenttrace export --out evidence` |

Only one window can use the same data at a time. Close the dashboard before you make a backup.

**A backup is a copy from one moment.** Withdrawals made after it are not in it, so a restored project is
on hold: no model, release or training check until its later withdrawals are in and someone says how
they know that none is missing. The program keeps the newest signed list next to the project, as
`NAME.withdrawals.json`. Copy that file to another place too. `restore FILE --withdrawals LIST` brings it in,
and so does the overview. Without the password nobody can open a backup.

An auditor needs only one file and the `cryptography` package to check the evidence:

```
python consenttrace/verify.py evidence/audit.json.gz --trust evidence/trust.json --max-age 7
```

Evidence shows one moment. The checker prints that date, refuses files older than `--max-age` days, and
lists what no file can show.

## How it works

1. **Contract.** The providers, the model builder and the auditor sign machine-readable terms:
   purpose, fields, privacy budget and training settings.
2. **Notice and consent.** Each person sees a notice in English, Hindi or Tamil. The consent manager
   signs one consent per person and provider, tied to the exact notice shown. It also publishes one
   signed list of withdrawals for everyone, so it does not learn whose data is being used.
3. **Intake.** A record without a matching consent is refused and not stored. Notes are masked for
   Aadhaar, PAN, ABHA, UPI, phone, name, address and other identifiers. If something still looks
   like an identifier, the whole record is held back. Only the contract's fields are kept, encrypted
   with one key per person. The note is discarded.
4. **Training.** Data stays with each provider. For every batch the provider checks consent again,
   adds noise (differential privacy), masks its update so that only the sum can be read, and signs a
   receipt that commits to the exact consents used.
5. **Inspection.** The auditor visits each provider, redoes every step from the records, and signs a
   report. Nothing is released without it. Scores are also compared between groups of people.
6. **Withdrawal.** The model is an average of four parts, and each person is in only one. A
   withdrawal pauses that part, rolls it back to before the person's first batch, and retrains it
   with fresh noise. If the privacy budget cannot pay for that, the part is dropped.
7. **Evidence.** The checker recomputes the model from the signed updates, ties every batch to its
   consents, and checks each against the withdrawal list in force at that moment.

## What a person can do

Each person can get a personal link. It opens only their own page, in English, Hindi or Tamil, and
nothing about anyone else. To make one, open the person under People and choose "Personal link". People,
Links for everyone, makes a list of all links at once for your own SMS or e-mail system. A link works only on this computer until you
[give the program a public address](#open-it-from-a-phone-or-another-computer).

On that page a person can:

- **Set a limit**, such as at most 2 or 5 training steps. It counts every rebuild too.
- **Say no to synthetic data** while still allowing training.
- **Renew or change the consent.** The notice is shown again, and a reminder appears for the last 30 days.
- **Withdraw**, after seeing what that will change, and then **get a proof of removal** that the auditor signs once the model is rebuilt.
- **Download a receipt** that `verify.py` checks offline. Each party signs that no step is
  left out. Or download a record in a standard format.
- **Print the page** or save it as a PDF.
- See the record, correct it, and send a grievance with a reference number.
- Read a breach notice, once the organisation has released it.

## What happens on its own

While the dashboard runs, it checks every minute. Records whose consent has ended leave training.
Sealed copies are deleted when their year is over. A renewal that was interrupted is finished. If
nobody rebuilds a paused part before its 30-day deadline, the rebuild starts by itself. A record that could
not be sealed, because its organisation was offline, is sealed as soon as it answers.

A model that was trained while a consent was live stays in use after that consent simply runs out. But no
**new** release contains it: the next rebuild trains those people's parts again without them. Set
[`afterExpiry`](docs/OWN_DATA.md#settings) to `stay` if your lawyer says they may stay.

If the computer stops suddenly, nothing is left half done: what was cut off is finished or undone at
the next start, and a withdrawal is never lost.

The consent manager, the auditor and each provider run as separate programs with their own keys and
storage, and calls between them are signed.
If one provider goes offline, a first training continues with the rest. Once its records are in a model, that
model needs its answer: while nobody can ask it, the model pauses and nothing new is released.

Each withdrawn person's page shows how far it has come: use stopped, taken out of the model, record sealed,
and what each connected system answered. The overview lists what is still owed.

## When more people join

People can join through the form, or [by file](docs/OWN_DATA.md#more-people-later). The model was
trained without them, so the overview offers "Train again with them". That starts every part from
zero, uses more of the privacy limit, and is refused if the limit does not allow it.

## Open it from a phone or another computer

The dashboard answers only on its own computer, unless you give it a public https address:

```
python -m consenttrace serve --public https://consent.example.org --host 0.0.0.0 --port 443 --cert cert.pem --key key.pem
```

If a web server or tunnel in front already handles https, leave out `--host`, `--cert` and `--key`.
Personal links and connected systems then work from anywhere. The link printed at start opens
everything, so keep it to yourself. Give colleagues their own link under Duties: one
job helps people, the other checks the evidence. A link ends after the time you choose, and can also ask
for a code from an authenticator app. There is no login with a name and password, and no outside
security review, so do not put real people's data on the internet with it yet.

## A second person's approval

Tick "A colleague must approve each model" when you set up a project, or set `releaseApproval`. A new
model then answers nobody until someone with a reviewer link approves exactly that model and says what they
checked. First they approve what each field is (Proof, Rules): health, money, and so on, with any open
question. Any change needs a new approval, and the operator cannot approve. The approval is in the
signed log. It shows that a second link was used. It cannot show that a second person held it.

## Take the model elsewhere

Under Proof, a **release passport** is a small signed file for the model. It names nobody. Anyone can check
offline that the auditor redid every step, that nobody in the model had left, and that the file is the
right one. It ends after 7 days, because people may withdraw later:

```
python consenttrace/verify.py passport.json --trust trust.json --model model.json
```

A model registry in MLflow can follow the withdrawals, and a data catalogue can read an OpenLineage file. See
[docs/CONNECT.md](docs/CONNECT.md#model-registries-and-data-catalogues).

## Where the privacy limit went

Proof, Privacy, shows what each part and release used, including steps that were thrown away. It names what the
limit does **not** cover, such as the accuracy figures. It also finds people who are in several of your
projects by your own numbers, because what several models reveal about one person adds up.

## Ask the model

The overview has "Ask the model". The answer is signed and names the release behind it, so an auditor can
trace it to the consents. While every part is paused by a withdrawal, there is no answer. An
estimate is not a decision, and noise makes it rough.

## Your other software

Give another system a key under Duties, Connected systems. It can ask if a consent is live, and it is
told of each withdrawal, change and end until it confirms. See [docs/CONNECT.md](docs/CONNECT.md).

## Models made in other tools

Most models are not trained here. Under Models, choose the CSV file you want to train on, with your
number for each person. You see how many rows have a usable consent right now, why the others do not,
and which columns nobody agreed to. Download the clean file, train where you like, and
register the model. When someone in it withdraws, it shows on the overview with the day by which
to train it again. A model that already exists can be registered on its whole old file, which
shows how many people in it never agreed.

Training code can do the same in four lines, and refuse to serve a model that is out of date. See
[docs/CONNECT.md](docs/CONNECT.md#check-training-data-from-your-own-code). For these models the program knows only
what you tell it: it cannot see whether the clean file was really the one used. The full proof, batch by batch, exists only for
models trained here.

## Attack the model

Under Proof, "Run the attack" tries a simple known way to find out who was in the training data. It
shows the result next to pure chance. Passing it is a good sign, not a proof: the guarantee
comes from the privacy limit.

## Legal duties it covers

The dashboard has five main pages: Overview, People, Models, Duties and Proof. Under Proof, Rules shows each rule,
what the program does, and what is left to you. It downloads as a report with a draft impact
assessment. Duties handles requests, breaches and lawful demands for sealed records: it finds who is
affected, drafts the notices and tracks the 6-hour, 72-hour and 90-day deadlines. It sends
nothing outside the program.

Two choices to know about:

- **One year of sealed storage.** Rule 8(3) asks for personal data and logs to be kept for a year.
  So a withdrawn record is sealed for 365 days, readable only by a named retention officer, and then
  deleted. The rule does not plainly say how it applies after a withdrawal. Set `sealDays` to 0
  to erase at once, and ask a lawyer which is right for you.
- **Children are refused** unless the contract allows them. Then a parent must be verified by one of
  the checks in rule 10.

## Against the original request

| Asked for | What there is | Where it stops |
|---|---|---|
| Consent-driven intake in line with DEPA and the DPDP Act | A signed contract, notice and consent. A record without a matching live consent is not stored | A lawyer has to confirm the legal side |
| Cryptographic consent artifacts | Signed consents tied to the exact notice, and one signed withdrawal list | No link to a national ID or e-signature |
| Automated redaction of personal details | Names, phone, Aadhaar, PAN and other identifiers are masked in notes, then the note is deleted | Some names can be missed, so notes never reach training |
| Federated or synthetic data before training | Both: records stay with each organisation, and synthetic rows with privacy noise | Small models only |
| A dashboard that traces every batch to a live, revocable consent | Select any training step to see its consents. Proof redoes the check with separate code | It proves what was recorded, not that the source told the truth |

## What remains

Software alone cannot close these:

- **A provider and the auditor working together** could still certify a false step. The auditor must
  be independent. A provider that
  never declares a record can also leave that person out. A provider's own staff can also read its
  data, which only secure hardware prevents.
- **Truth at the source.** The program proves what was recorded. It cannot tell whether the person
  who ticked the box was really that person, or whether a hospital entered the right value. A real
  service needs a login or e-signature. In the demo all people and consents are invented.
- **Copies outside the system,** such as backups or the provider's own patient records. Connected
  systems are told to stop, but the program cannot see whether they do.
- **Legal compliance itself.** Registration, appointing officers, sending notices and a lawyer's
  opinion are yours. The Hindi and Tamil wording needs a native reviewer.

And these are limits of this version:

- The program holds no phone numbers, so it sends no SMS or email. It tells
  [your own system](docs/CONNECT.md) when to send one.
- A personal link works like a key: whoever has it can open that page. Send it safely, or make a new
  one, which stops the old one. A public service would add a login.
- Timed duties run only while the program is running. They catch up when it starts again.
- A proof of removal covers the model released here, not copies someone took earlier.
- Three languages are included. More can be [added by file](languages/README.md), but each needs a
  translator. Some paid products list all 22 scheduled languages.
- There is no consent flow for parents. Children are refused in the demo and in your own projects.
- Models are small: logistic regression and a one-layer neural network. The auditor redoes all the
  training, so its cost grows with the model.
- Names in notes can be missed. That is why notes are discarded and never reach training.
- Each full rebuild spends privacy budget. About seven fit. Rebuild weekly or monthly rather than after each
  withdrawal. The affected parts stay paused until then ([what that costs](docs/RESULTS.md#when-should-a-rebuild-run)).
- With few people the privacy noise costs a lot of accuracy. Around 1,200 people the model was clearly worse
  than one without privacy ([numbers](docs/RESULTS.md#against-careful-use-of-ordinary-tools)).
- The keys in the contract cannot be replaced in a running project. If a party's signing key leaks, start a new project.
- Stored data is readable by anyone who can read your files, unless you [lock it](SECURITY.md) with `--lock`.
- We did our own [security review](SECURITY.md). No outside review has been done.

## Running a party on another computer

1. `python -m consenttrace keys --project my-project > peers.json` prints your public keys. Send that file to
   each party.
2. Each party starts its own program and tells you the address and the key that it prints. Start the auditor
   first, and add its key to `peers.json` as `"auditor"`, so that providers open records only to it:
   `python -m consenttrace party --kind provider --name clinic-a --store store.db --peers peers.json --host 0.0.0.0 --port 9100 --cert cert.pem --key key.pem`
   The auditor also needs `--providers`, a JSON file like `{"clinic-a": {"url": "https://…", "ca": "ca.pem"}}`.
3. Write `parties.json`: `{"clinic-a": {"url": "https://…", "key": "…", "ca": "ca.pem"}, …}`, with
   `data-auditor` and `consent-manager` too. Then `python -m consenttrace serve --project my-project --parties parties.json`.

Off this computer a TLS certificate is required. Tested on Linux with every party on its own network address,
with pulled cables and a killed auditor (`experiments/network_lab.py`), and not between separate computers.

## Documents

- [docs/RELATED_WORK.md](docs/RELATED_WORK.md): the rules, the existing projects, and the gap
- [docs/OWN_DATA.md](docs/OWN_DATA.md): use your own files
- [docs/CONNECT.md](docs/CONNECT.md): connect other software
- [SECURITY.md](SECURITY.md): locking the data, our own security review, and what is still open
- [docs/RESULTS.md](docs/RESULTS.md): measurements and how to repeat them
- [docs/REVIEW.md](docs/REVIEW.md): what a lawyer, a security reviewer and native readers should look at

## Tests

```
pip install -r requirements-dev.txt
python -m pytest tests
```
