# Plan for the V2 measurements, written before the first run

Written on 31 December 2026 and committed before any of these scripts ran. Results go to
`experiments/results/` whatever they show, and `docs/RESULTS.md` reports the marks that were missed.
Seeds are 1 to N in every study. Nothing is re-run with other seeds because a result looks bad. If a
script has a mistake, the fix and the reason are written at the end of this file.

## A. Is the privacy number right? (`accounting.py`)

Our epsilon against three other programs for the same settings: Google `dp-accounting` (PLD), Microsoft
`prv-accountant`, and the RDP analysis of Opacus 1.6.0. Settings: sampling 0.01, 0.1 and 0.5; noise 1, 4
and 8; 60 and 500 steps; delta 1e-5.

- Mark A1: ours is never below the lower bound of the PRV accountant.
- Mark A2: ours is within 1% of the Opacus RDP number. Where it is not, the larger one must be ours.
- Reported without a mark: how much larger ours is than the tightest number.

## B. What does the privacy cost in quality? (`quality.py`)

Real rows of both examples, 20 seeds each. Every seed draws new consents, a new held-out group and new
noise. Three models on the same held-out people: ours, a plain logistic regression on all consented rows in
one place without privacy, and a constant (the base rate).

Measured: AUC, Brier score, calibration error (10 equal groups), the largest AUC gap between sexes or the
finance groups. Mean and 95% interval over seeds, and the paired difference to the plain model.

- Mark B1: the mean AUC is at most 0.05 below the plain model.
- Mark B2: the Brier score is better than the constant's, with the whole interval of the difference.
- Mark B3: the mean group gap is at most 0.02 larger than the plain model's.

## C. When should a rebuild run? (`schedule.py`)

Generated health rows, 1,500 people, 10 seeds. One person in the model withdraws every second day for 30
days. Three schedules: rebuild at once, every 7 days, and once at the end of the 30 days. With one part and
with four parts. Noise and steps as in the examples.

Measured: steps trained again, epsilon at the end, parts dropped, and the share of part-days in which a part
was out of use.

- Mark C1: no schedule goes over the contract's limit.
- Expected, not a mark: waiting costs less privacy and more days out of use. The table decides which
  schedule we recommend, and the default stays as it is unless the table speaks against it.

## D. Is this better than careful use of ordinary tools? (`compare.py`)

The same life of a project, 1,200 generated people, 5 seeds, played in three set-ups:

1. **List only.** Consent is checked when the training rows are chosen. The model goes to an MLflow registry
   and is served through an alias.
2. **Careful.** As 1, and the consent IDs used are stored with the model version, an OpenLineage event is
   written, and on every withdrawal a hook looks for models with this person, takes the alias away and trains
   the whole model again. This is written by us, in good faith, with real MLflow. Someone else may do it better.
3. **ConsentTrace** as shipped.

Questions, each answered by a check in code, not by opinion:

| # | What happens | Good answer |
|---|---|---|
| 1 | A person withdraws after release | The model with them is not served any more |
| 2 | A consent runs out before the next training | They are not in the next model |
| 3 | A consent is for another purpose | They are not in the model |
| 4 | Someone edits the stored list of who was used | A check by an outsider notices |
| 5 | The trainer uses a person without consent and does not write it down | A check by an outsider notices |
| 6 | The trainer says a person was removed, and serves the old weights | A check by an outsider notices |
| 7 | The model file is swapped under the same version | Loading through the documented way notices |
| 8 | The project is restored from an old backup | The people who left since are not used |
| 9 | The person asks for proof without seeing other people's data | They get something they can check |

Also measured: seconds and training steps to remove one person, AUC afterwards, size of the evidence.
Set-ups 1 and 2 train without privacy noise, so they should win on AUC and probably on speed. We report that.

- Mark D1: ConsentTrace gives the good answer to all nine for every seed.
- No mark for the others. Where set-up 2 does as well, the text says so.

## Changes after the first run

Mistakes in the scripts, found when they ran. The questions, marks and seeds stayed the same.

- `quality.py` took the first comparison group of each example. For finance that is the age, a number, so there
  were no groups and the script stopped at the end. It now takes the first group with named values: sex for
  health, home for finance. Health was not affected.
- `compare.py`, question 8: the ordinary set-ups were restored into the same folder while MLflow still had the
  old database open. They are now restored next to it.
- `compare.py`, question 7: the model file was "swapped" by replacing the text `0.1`, which does not occur in
  every file, so for seed 5 nothing was swapped and the honest file was rightly accepted. It now changes a weight.

## B2. A second try at the missed mark, written before it ran

Study B missed mark B3 for the lender. We tried eight combinations of parts (1, 2, 4) and learning rate (0.5, 1, 2)
with six seeds each (101 to 106). These six are too few to decide anything. Four parts with learning rate 1.0,
instead of 2.0, looked best: a smaller gap and the same AUC.

`fairer.py` now runs both learning rates on 40 seeds that nobody has looked at (201 to 240). The lender example
changes to 1.0 only if its mean gap is at most 0.02 above the plain model's, and its AUC is not more than 0.01 below that
of learning rate 2.0. Whatever comes out is reported, and the first result stays in the table.

**Outcome.** On the 40 new seeds the gap is no larger than the plain model's with either learning rate (-0.001 with 2.0,
+0.002 with 1.0). So the reason for a change is gone, and the example keeps 2.0.
