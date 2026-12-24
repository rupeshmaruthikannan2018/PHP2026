# ConsentTrace

Train a model on hospital or bank data only where each person has a live consent, and give an
auditor a file that proves it for every training batch.

When someone withdraws, their record is erased at once and the part of the model that used it
stops answering. That part is then retrained without them. An independent checker, which shares
no code with the pipeline, can confirm all of this offline.

It follows India's DEPA design and the DPDP Act and Rules. It is a working prototype that runs on
one computer, not a certified product. See [what it does not prove](#what-it-does-not-prove).

## Run it

Tested with Python 3.13 on Linux.

```
cd fourth
pip install -r requirements.txt
python -m consenttrace serve
```

The first start takes about 20 seconds, because it trains two models: mortality risk across three
hospitals, and loan default across three lenders. Open the link it prints.

To see the whole story in the terminal instead:

```
python -m consenttrace demo
```

To check an evidence file as an auditor would, with only `verify.py` and the `cryptography` package:

```
python consenttrace/verify.py evidence/audit.json.gz --trust evidence/trust.json
```

## How it works

1. **Contract.** The providers and the model builder sign machine-readable terms: purpose, fields,
   privacy budget and training settings.
2. **Consent.** The consent manager signs one consent per person and provider. It also publishes a
   single signed list of withdrawals that everyone downloads. No one has to ask about a particular
   person, so the consent manager does not learn whose data is being used.
3. **Intake.** A record without a matching consent is refused and not stored. Notes are masked for
   Aadhaar, PAN, ABHA, UPI, phone, name, address and other identifiers. If something still looks
   like an identifier, the whole record is held back. Only the contract's fields are kept, encrypted
   with one key per person. The note is discarded.
4. **Training.** Data stays with each provider. For every batch the provider checks consent again,
   adds noise (differential privacy), masks its update so that only the sum of all providers can be
   read, and signs a receipt that commits to the exact consents used.
5. **Synthetic data.** Optionally, noisy tables are published and artificial rows drawn from them,
   under the same consent checks and the same privacy budget.
6. **Withdrawal.** The model is an average of four parts, and each person is in only one. A
   withdrawal pauses that part, rolls it back to before the person's first batch, and retrains it
   with fresh noise. If the privacy budget cannot pay for that, the part is dropped.
7. **Evidence.** The checker recomputes the model from the signed updates, ties every batch to its
   consents, and checks each against the withdrawal list in force at that moment.

Each withdrawal list also signs the current length and hash of the training log. So a batch run
after a withdrawal cannot be passed off as an earlier one, even if the trainer and a provider
agree to backdate it.

## What it does not prove

- **That a provider computed its update from the listed records.** The provider can recompute any
  batch from its encrypted records, but an outsider has to trust it. Closing this gap needs secure
  hardware or zero-knowledge proofs. DEPA expects secure hardware rooms, and this project has none.
- **That nobody kept a copy.** Erasure covers this system's own stores. It cannot reach backups or
  a provider's original systems.
- **That a person really gave consent.** It proves the consent manager signed it. In the demo, one
  program plays every party, and all people and consents are simulated.
- **Legal compliance.** It produces evidence for a review. A lawyer has to judge the rest,
  especially how the one-year retention rule fits with erasure.
- **That every name in a note is found.** See the masking results. This is why notes are discarded
  and never reach training.
- **Large models.** It trains logistic regression. The consent, receipt and checking parts do not
  depend on the model, but deep networks are untested.

Two further limits: if one provider is offline the round stops, and the noise uses ordinary
floating-point sampling, which has known theoretical weaknesses.

## Documents

- [docs/RELATED_WORK.md](docs/RELATED_WORK.md): the rules, the existing projects, and the gap
- [docs/RESULTS.md](docs/RESULTS.md): measurements and how to repeat them

## Tests

```
pip install -r requirements-dev.txt
python -m pytest tests
```
