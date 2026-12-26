# Results

Measured on 24 December 2026 on a 4-core cloud machine without a GPU. Outcomes and medical or loan
values are from real public datasets. Identities, notes and consents are invented.
Repeat with `python experiments/run.py health`, `finance`, `network`, `scale` or `notes`. The raw output is in
`experiments/results`.

## Does the model still work?

Scores are AUC on held-out people (0.5 is guessing, 1.0 is perfect).

| | Hospital (5,266 trained on) | Lender (2,992 trained on) |
|---|---|---|
| All data in one place, no privacy | 0.836 | 0.831 |
| This system | 0.832 | 0.785 |
| Trained only on synthetic rows | 0.824 | 0.732 |

The held-out people are chosen at random on each run, so scores move by a few points. Earlier
runs gave 0.82 to 0.87 for the hospital, and 0.80 for the lender's synthetic rows. Compare within a run, not across runs.

The neural network scored 0.776 on the lender's data, against 0.853 for plain pooled training. With so
few people and this much privacy noise, the simpler model is the better choice. The network shows
that consent tracing and inspection also work for one.

**Groups.** Each release compares people by sex and age, or by age and home. The hospital's gap was
at most 0.01 within each. The lender's was 0.08, between people living with their parents (0.79) and
people who rent (0.71). The demo contract allows 0.1. An earlier run was just over it and was flagged.
A flag is a warning, not a block. Someone has to look at it.

Privacy loss (epsilon, at delta 0.00001) is 0.98 for people who use the model and 4.8 for
someone who reads the batch lists. The accountant agrees with Google's `dp-accounting` to nine decimals.

In this demo about a fifth of the people set a limit of 2 or 5 training steps, and a tenth refuse
synthetic use. The hospital model still lands within 0.01 of plain pooled training.

## What do inspection and withdrawal cost?

| | Hospital | Lender |
|---|---|---|
| Training, 240 steps | 5.6 s | 5.7 s |
| Auditor redoes every step, then release | 3.8 s | 2.1 s |
| One person withdraws: share of training redone | 23% | 23% |
| One person withdraws: rebuild time, with synthetic data replaced and inspected | 2.9 s | 2.5 s |
| 1% of people at once: time | 12.6 s | 9.8 s |
| 1% of people at once: score afterwards | 0.830 | 0.790 |

A use limit also caps what the batch lists can reveal about that person. With 2 steps, epsilon for
someone who reads the lists is 1.6, and with 5 it is 2.5, against 4.8 for the most used person. The
model users' figure still holds for limited people in the direction the accountant computes, because
skipping a step only removes terms from the bound. We did not prove the reverse direction for them.

Repeated rebuilds are the real limit. If every rebuild touches all four parts, epsilon grows to 1.41
after one, 1.75 after two, 2.31 after four and 3.19 after eight. The demo stops at 3. So withdrawals
should be rebuilt in batches, for example weekly or monthly. Affected parts stay paused until then,
so this costs some availability, not compliance.

## Does it catch cheating?

The tests play a dishonest trainer or provider, in most cases holding the real signing keys. All were
caught: hiding a person, adding someone without consent, altering a consent, undoing a withdrawal,
training after a withdrawal and backdating it, rewriting or cutting the log, changing an update,
serving a different model, changing a notice, one party playing two roles, using a person beyond their
own limit, training under a consent that had been replaced, and asking for a proof of removal while
hiding a step.

We also changed every kind of field in an evidence file, one at a time, 676 changes in all. Three
things went unnoticed that should not have: the synthetic data totals, a key list that differs from
the one you were given, and a missing last log entry. All are now caught. The only other change that passes is dropping an inspection
report that nothing in use depends on.

The auditor also blocked the release each time a provider skipped a person, trained on flipped
outcomes, changed its noise key, or left out someone who had been drawn.

A rebuilt part is also bit-for-bit equal to one trained from the start without the person, when both
use the same random numbers.

**Why new noise matters.** We compared an update before and after one person left. With the old noise
reused, the difference pointed exactly at that person's contribution (similarity 1.00 of 1). With new
noise it was close to nothing (0.01 to 0.06).

## Does masking work?

On 32 hand-written notes that do not follow the demo's patterns, containing 42 identifiers:

| | Masked | Held back | Missed |
|---|---|---|---|
| First try | 31 | 2 | 9 |
| After fixing the patterns that failed | 38 | 2 | 2 |

The first row is the fair estimate for new text, about 79% stopped. The second was measured on notes
the fixes were made for. The two still missed are names with no title or cue, one of them in Tamil.
A second set of 28 new notes on 25 December, written to be harder: 17 were fully masked, 6 were held back and 5
still showed something (names in Hindi and Tamil script, an email spelled out, a GST number, a
father's surname). All five are fixed, but the first figure is again the fair one: about 82% stopped.
A missed name does not reach training, because only the contract's fields are taken from a note
before it is discarded.

## Does it survive rough use?

We ran random sessions of joining, renewing, correcting, withdrawing, rebuilding and waiting, and
checked the evidence after every step. In some we stopped the program in the middle of a write, and in
others we took providers offline.

| | Result |
|---|---|
| First try | A stop in the middle of a withdrawal could lock the project, or leave the withdrawal without effect until the next one. A model with no records left could not be rebuilt. |
| After the fixes | No failure in the same tests or in new random ones. A shorter version runs with the tests (`tests/test_stops.py`). |

The dashboard also passes an automatic accessibility check (axe-core, WCAG 2.2 AA rules) on every page,
light and dark. That finds common problems only. Nobody who uses a screen reader has tried it yet.

## Does it work on data it has never seen?

We gave `new` twelve public tables from the `rdatasets` package with a made-up consent, and trained on
what it proposed without editing.

| | Result |
|---|---|
| Trained, evidence checked | 9 of 12 tables, with 3 to 85 features |
| Asked for the outcome column | 3. Two had no column with two values, one had several |
| AUC in two runs | 0.83 to 0.99 for five tables. 0.54 to 0.81 for the other four, and it moved by up to 0.17 between runs, because the noise and the people tested differ. Below 0.60 the page says the model is hardly better than guessing |

The first try was worse: it took long decimals for phone numbers, and row numbers for a feature. Both are
fixed. AUC near 1 means a column that gives the outcome away, such as wages for predicting
employment. The program cannot see that, so a person has to.

**Number of parts.** Average AUC of three seeds, health example, learning rate 2.0:

| People | 1 part | 2 parts | 4 parts |
|---|---|---|---|
| 600 | 0.82 | 0.73 | 0.54 |
| 1,500 | 0.85 | 0.84 | 0.81 |
| 4,000 | 0.83 | 0.85 | 0.84 |

So small projects get fewer parts. Three seeds are few, so read this as a direction only.

## Does it scale?

| | |
|---|---|
| Consents signed | about 13,900 per second on one core |
| Withdrawal checks | over 5 million per second |
| Withdrawal list for 2 million consents | 250 KB, or about 2.5 KB compressed with 1,000 withdrawn |
| 50,000 people at two organisations, on one computer | 1 minute to take in, train and inspect, 8 seconds for a rebuild, 290 MB of memory |
| Independent check of 723 batches and 33,504 record uses | 2.6 seconds |

The checking part should carry to millions of people. Three things would not without more work: each
party uses a single SQLite file, a rebuild takes as long as the model part takes to train, and the
auditor's work is as large as the training itself.
