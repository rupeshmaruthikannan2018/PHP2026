# Results

Measured on 24 December 2026 on a 4-core cloud machine without a GPU. Outcomes and medical or loan
values are from real public datasets. Identities, notes and consents are invented.
Repeat with `python experiments/run.py health`, `finance`, `scale` or `notes`. The raw output is in
`experiments/results`.

## Does the model still work?

Scores are AUC on held-out people (0.5 is guessing, 1.0 is perfect).

| | Hospital (5,292 trained on) | Lender (3,033 trained on) |
|---|---|---|
| All data in one place, no privacy | 0.874 | 0.830 |
| This system | 0.874 | 0.803 |
| Trained only on synthetic rows | 0.848 | 0.779 |

The held-out people are chosen at random on each run. Another run gave 0.839 against 0.837 for the
hospital and 0.843 against 0.809 for the lender, so compare within a run, not across runs.

Privacy loss (epsilon, at delta 0.00001) is 0.98 for people who use the model and 4.9 for an auditor
who reads the batch lists. The accountant agrees with Google's `dp-accounting` to nine decimals.

## What does a withdrawal cost?

| | Hospital | Lender |
|---|---|---|
| One person: share of training redone | 25% | 25% |
| One person: time | 1.5 s | 1.4 s |
| 1% of people at once: time | 4.8 s | 4.4 s |
| 1% of people at once: score afterwards | 0.867 | 0.772 |

Repeated rebuilds are the real limit. If every rebuild touches all four parts, epsilon grows to 1.41
after one, 1.75 after two, 2.31 after four and 3.19 after eight. The demo stops at 3. So withdrawals
should be rebuilt in batches, for example weekly or monthly. Affected parts stay paused until then,
so this costs some availability, not compliance.

## Does it catch cheating?

The tests play a dishonest trainer or provider, in most cases holding the real signing keys. All were
caught: hiding a person, adding someone without consent, altering a consent, undoing a withdrawal,
training after a withdrawal and backdating it, rewriting or cutting the log, changing an update, and
serving a different model.

A rebuilt part is also bit-for-bit equal to one trained from the start without the person, when both
use the same random numbers.

**Why new noise matters.** We compared an update before and after one person left. With the old noise
reused, the difference pointed exactly at that person's contribution (similarity 1.00 of 1). With new
noise it was close to nothing (0.04).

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
| Consents signed | about 13,700 per second on one core |
| Withdrawal checks | over 3 million per second |
| Withdrawal list for 2 million consents | 250 KB, or about 2.5 KB compressed with 1,000 withdrawn |
| Independent check of 723 batches and 37,017 record uses | 1.7 seconds |

The checking part should carry to millions of people. Three things would not without more work: each
party uses a single SQLite file and one process, a rebuild takes as long as the model part takes to
train, and every provider must be online for every round.
