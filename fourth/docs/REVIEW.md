# For the people who review this

None of these reviews has happened yet. Each part can be sent on its own. Every example person in the
program is invented, so nothing here needs a confidentiality agreement.

## For a lawyer

**What it is, in short.** Hospitals or lenders keep their records. A model is trained on them only where a person gave a
consent for that purpose. A signed log ties each training step to those consents. When someone withdraws, their record
stops being used at once, and the part of the model that learned from it stops and is trained again without them.

To see it: open Duties, then Rules under Proof, and download the compliance report. The notice a person
reads is under People, Join.

| # | Question | What the program does today | Can it be changed? |
|---|---|---|---|
| 1 | Is consent (s.6 of the DPDP Act) the right ground for this training, or is another one? | Consent only | No, it is the core |
| 2 | Does rule 8(3) ask to keep a record for a year after a withdrawal, although s.8(7) asks to erase it? | Stops use at once, seals the record for 365 days, then deletes it | Yes, `sealDays`: 0 erases at once |
| 3 | Must a model be trained again after a withdrawal? The Act does not mention models | Yes, within 30 days. The affected part is out of use until then | The number of days, `rebuildWithinDays` |
| 4 | What does the end of a consent mean for a model already trained? | Its record leaves the next release. The model in use stays until then | Yes, `afterExpiry` |
| 5 | Is the notice (s.5, rule 3) complete and plain enough, in each language? | See People, Join. The exact text is kept with each consent | Yes, by file |
| 6 | Some people are kept apart to test the model. Is that covered by the purpose "train a model"? | Yes, it is treated as part of it and shown on their page | Needs new notice text |
| 7 | Two evidence files exist. The full one lists who was in each batch by a made-up number. Is that personal data for the auditor who receives it? | Treated as personal data: for auditors only. The release passport names nobody | - |
| 8 | Children are refused. Is refusing enough, or must age be verified? | The person ticks "I am 18 or older", and the record's age is checked where there is one | Needs work |
| 9 | Who is the Data Fiduciary, and who the processor, among provider, model builder and consent manager? | The contract names the parties, not these roles | The contract text |
| 10 | Does the operator need to register as a consent manager (rule 4)? | It is built as a party of its own, and is not registered | Use a registered one |
| 11 | For health data: is ethics committee approval needed? For loans: do the RBI directions allow this purpose? | Left to the organisation | - |

The answers can be recorded in the program: a reviewer writes the legal basis and open questions for each kind of data
under Proof, Rules, and approves that exact version. Until then that page says that nobody has approved it.

## For a security reviewer

Start with [SECURITY.md](../SECURITY.md), which lists who is kept out, what we found ourselves and what is open.

**What must hold**

1. No training step or release uses a record without a live consent, also after a crash, a restore or a cut connection.
2. Someone with only the evidence file and the trusted keys notices any change to it.
3. No raw record leaves a provider.
4. A link opens only what it was made for.

**Where to look first**

| Place | Why |
|---|---|
| `crypto.py` | Our own use of standard parts: Ed25519, AES-GCM, Merkle trees, masks that cancel out, and noise drawn from a committed key |
| `privacy.py`, `provider.py` | Whole-number noise, clipping, and the count of the privacy loss |
| `coordinator.py` | The checks before a release, and what happens when two things run at once |
| `remote.py`, `server.py` | Everything that reads from the network |
| `verify.py` | The independent checker. A false "accepted" here is the worst fault possible |
| `store.py`, `backup.py` | The password lock and changing it |

**Try this:** make a changed evidence file that `verify.py` accepts, find a use of a record after its withdrawal, or
read another person's page with your own link. The attacks we tried ourselves are in
`consenttrace/drills.py`, `tests/test_verify.py` and `tests/test_security.py`.

**Known and accepted:** a provider and the auditor working together, a provider's staff reading its own data, exact
accuracy figures outside the privacy limit, no second step for the operator's own link, and signing keys that cannot be
replaced in a running project.

## For Hindi and Tamil readers

The translations were written by an AI. No native speaker has read them. A sheet with the English next to the
translation is made by `python experiments/language_sheet.py`. For each line, please write a better wording if
it is wrong, stiff or hard to understand. Leave it empty if it is fine.

- The first lines are what a person reads before agreeing. They matter most.
- Keep `{0}`, `{until}` and similar marks. The program puts names and dates there.
- It should be polite, and simple enough for someone who seldom reads official letters.
- "Withdraw", "consent" and "sealed" must be clear. A person has to understand that they can stop at any time.
