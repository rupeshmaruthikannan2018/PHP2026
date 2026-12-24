# Results

Measured on 24 December 2026 on a 4-core cloud machine without a GPU. Outcomes and medical or loan
values are from real public datasets. Identities, notes and consents are invented.
Repeat with `python experiments/run.py health`, `finance`, `network`, `scale` or `notes`. The raw output is in
`experiments/results`.

## Does the model still work?

Scores are AUC on held-out people (0.5 is guessing, 1.0 is perfect).

| | Hospital (5,267 trained on) | Lender (3,021 trained on) |
|---|---|---|
| All data in one place, no privacy | 0.817 | 0.840 |
| This system | 0.816 | 0.790 |
| Trained only on synthetic rows | 0.806 | 0.797 |

The held-out people are chosen at random on each run, so scores move by a few points. Four earlier
runs gave 0.83 to 0.87 for the hospital. Compare within a run, not across runs.

The neural network scored 0.741 on the lender's data, against 0.815 for plain pooled training. With so
few people and this much privacy noise, the simpler model is the better choice. The network shows
that consent tracing and inspection also work for one.

**Groups.** Each release compares people by sex and age, or by age and home. The hospital's gap was
0.01 within each. The lender's was 0.10 between owners (0.79) and people living with their parents
(0.69). That is just over the 0.1 the demo contract allows, so the dashboard flagged this release. It
is a warning, not a block. Someone has to look at it.

Privacy loss (epsilon, at delta 0.00001) is 0.98 for people who use the model and 4.6 to 4.9 for
someone who reads the batch lists. The accountant agrees with Google's `dp-accounting` to nine decimals.

## What do inspection and withdrawal cost?

| | Hospital | Lender |
|---|---|---|
| Training, 240 steps | 6.4 s | 5.5 s |
| Auditor redoes every step, then release | 3.1 s | 1.6 s |
| One person withdraws: share of training redone | 24% | 23% |
| One person withdraws: rebuild time, with synthetic data replaced and inspected | 3.0 s | 2.8 s |
| 1% of people at once: time | 8.9 s | 8.5 s |
| 1% of people at once: score afterwards | 0.816 | 0.799 |

Repeated rebuilds are the real limit. If every rebuild touches all four parts, epsilon grows to 1.41
after one, 1.75 after two, 2.31 after four and 3.19 after eight. The demo stops at 3. So withdrawals
should be rebuilt in batches, for example weekly or monthly. Affected parts stay paused until then,
so this costs some availability, not compliance.

## Does it catch cheating?

The tests play a dishonest trainer or provider, in most cases holding the real signing keys. All were
caught: hiding a person, adding someone without consent, altering a consent, undoing a withdrawal,
training after a withdrawal and backdating it, rewriting or cutting the log, changing an update,
serving a different model, changing a notice, and one party playing two roles.

The auditor also blocked the release each time a provider skipped a person, trained on flipped
outcomes, changed its noise key, or left out someone who had been drawn.

A rebuilt part is also bit-for-bit equal to one trained from the start without the person, when both
use the same random numbers.

**Why new noise matters.** We compared an update before and after one person left. With the old noise
reused, the difference pointed exactly at that person's contribution (similarity 1.00 of 1). With new
noise it was close to nothing (0.01 to 0.09).

## Does masking work?

On 32 hand-written notes that do not follow the demo's patterns, containing 42 identifiers:

| | Masked | Held back | Missed |
|---|---|---|---|
| First try | 31 | 2 | 9 |
| After fixing the patterns that failed | 38 | 2 | 2 |

The first row is the fair estimate for new text, about 79% stopped. The second was measured on notes
the fixes were made for. The two still missed are names with no title or cue, one of them in Tamil.
A missed name does not reach training, because only the contract's fields are taken from a note
before it is discarded.

## Does it scale?

| | |
|---|---|
| Consents signed | about 13,900 per second on one core |
| Withdrawal checks | over 5 million per second |
| Withdrawal list for 2 million consents | 250 KB, or about 2.5 KB compressed with 1,000 withdrawn |
| Independent check of 723 batches and 36,980 record uses | 1.6 seconds |

The checking part should carry to millions of people. Three things would not without more work: each
party uses a single SQLite file, a rebuild takes as long as the model part takes to train, and the
auditor's work is as large as the training itself.
