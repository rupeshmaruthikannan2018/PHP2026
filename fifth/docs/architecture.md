# How it fits together

One run goes through these steps. Each one can only make the result more careful: a change that fails a step is held back or sent to
a person, and nothing later can undo that.

| Step | Question it answers | Where |
|---|---|---|
| 1. Read the logs | who used which permission on what, and who was refused | `events.py`, `gcp.py`, `azure.py`, `k8s.py`, `logs.py`, `history.py` |
| 2. Find the places | does this code run more than once: test and production, several accounts or projects? | `envs.py` |
| 3. Read the code | what does each place allow, and which text says so? | `hcl.py`, `functions.py`, `tfmodel.py`, `k8s.py`, `grants.py` |
| 4. Judge | is each permission used, unused, never shown by these logs, or only assumed? | `visibility.py`, `catalog.py`, `refine.py`, `grants.py` |
| 5. Write | the smallest edit of the existing text | `refine.py`, `textfile.py` |
| 6. Read again and prove | does the edited file say what was planned, and nothing that was refused before? | `engine.py`, `prove.py` (Z3) |
| 7. Replay | does a separate engine still allow every logged request? | `opa.py` |
| 8. Back-test | would the first 80% of the log have predicted the last 20%? | `engine.py` |
| 9. Doubt | is the log too short, silent, partial, or the permission younger than the log should cover? | `engine.py`, `age.py`, `doubt.py`, `schedules.py`, `workloads.py`, `waits.py` |
| 10. Look at the whole | with all edits together, does anything break or open a new route? | `engine.py`, `graph.py` |
| 11. Hear others (optional) | does the live account, another tool, a needs file or the AWS simulator disagree? | `live.py`, `others.py`, `awscheck.py` |
| 12. Ask Terraform (optional) | does `terraform plan` change only these policies, in every place? | `tfverify.py` |
| 13. Report | what to do next, who to ask, what a person already decided, and a receipt of it all | `report.py`, `pr.py`, `owners.py`, `start.py`, `decisions.py`, `receipt.py`, `support.py` |

Beside this line stand `guard.py` (does a branch add access?), `restore.py` (give back what is refused since), `dormant.py`
(identities nobody uses), `repair.py` and `harden.py` (risky settings), `render.py` (Helm and Kustomize) and `advice.py` (a language model that may only point, never decide).

## Rules that hold everywhere

* **Others can only slow it down.** The output of another tool, or a person's list of needs, may stop a removal or send it to a person. It never causes one.
* **Unknown is not unused.** A value that cannot be worked out, or a call the log cannot show, is kept and listed.
* **One text, several meanings.** A module used five times, a loop, or code run in three accounts is one text. It is judged by the use of
  all of them together, and proved for each.
* **What decides is repeatable.** The same input gives the same files. See README, "What is repeatable, and what is not".
* **No writing without being asked.** Files change with `--apply`, a pull request opens with `--open-pr`, and nothing is ever changed in a cloud account.

A new cloud needs steps 1, 3 and 4. The rest is shared.
