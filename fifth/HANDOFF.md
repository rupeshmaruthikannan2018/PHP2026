# Handoff

State on 28 December 2026. Start here if you pick this project up without the earlier chat.

* **What it is:** TrimGuard, in `fifth/`. Finds unused cloud permissions and writes the verified Terraform change.
* **Branch:** `claude/project-thread-h58on3`. **Pull request:** number 4, open. The owner decides when to merge.
* **Rules from the owner:** leave everything outside `fifth/` alone; report only when something is really done and checked.

## What was asked last

Make what must be deterministic deterministic and the rest not, close the gaps, support all cloud platforms, and add an
option to choose one, and then to check for gaps once more. Done in versions 0.3.0 and 0.4.0: Google Cloud and Azure beside AWS and Kubernetes, `--cloud`, cloud buttons in
the report, byte-for-byte repeatable output, and optional AI advice (`--advice`) that cannot change a decision.
Version 0.4.0 also judges a grant only by logs from its own project or subscription, gives back Kubernetes permissions,
and adds weekly workflows for Google Cloud and Azure.

After that the owner asked for a comparison with similar tools, for the gaps to be closed, and for the AI part to be accurate.
Version 0.5.0: the model may only pick numbers from a list (`trimguard/advice.py`), a fixed rule does most of that work
(`trimguard/kin.py`), `tools/eval_advice.py` measures both, AWS's free event history works as a log source, and
`examples/trimguard-watch.yml` watches after each merge. The comparison is in `docs/reading-notes.md`.

Version 0.6.0 came from testing it like an outsider: random clusters, trails and policies against a separate reading of the
rules, until a full round found nothing. The mistakes it found are listed under "Traps" in `docs/reading-notes.md`, each
with a test. Line endings are handled in `trimguard/textfile.py`, requests that carry a key in `trimguard/net.py`.

Version 0.6.1: a repair now survives the next run in JSON and Kubernetes too, and a wrong folder is an error.

Version 0.7.0: the owner asked to finish the gap, a run on a real account. `live/start.sh` does it with one line in AWS CloudShell,
and `lab/live_rehearsal.py` rehearses it. The run itself needs the owner's account. When its result is known, update the
README, this file and the pull request.

Version 0.8.0: the owner asked to close every gap, not to hardcode what need not be, and to add features. Terraform code is
now worked out in general (`trimguard/functions.py`, checked with `lab/expressions.py` against Terraform), `.tofu` and
`.tf.json` files are read, `--fix` repairs misconfigurations from rules anybody can extend (`trimguard/repair.py`,
`policies/repairs.rego`), and which services take a role comes from AWS's service models instead of a list
(`tools/build_catalog.py`, `data/graph.yaml`). Give-backs on Google Cloud and Azure survive the next run.

Version 0.9.0: the owner asked whether it is easy to use and navigate. `trimguard/start.py` holds everything for the first
minutes (`--demo`, `trimguard FOLDER`, `--setup`, `--logs-help`, `--undo`, the steps printed at the end), and the report got a menu,
search, filters and tick boxes that build the command. `tests/test_start.py` runs every command the program prints.
In `tfmodel.py`, `Fails` marks a value on which Terraform certainly stops. Only then may `try()` go on to its fallback; any other
`Unknown` stays unknown.

Version 0.10.0: the owner asked whether this is sensible and what others in the field have achieved, and for more of the features that are
needed. New: `--guard` (`trimguard/guard.py`), `--quarantine` (`trimguard/dormant.py`), marks and exceptions with an end date
(`trimguard/marks.py`) and who to ask (`trimguard/owners.py`). The comparison is at the end of `docs/reading-notes.md`.

Version 0.11.0: the owner asked for a check of the architecture (`docs/architecture.md`). Five gaps were found by breaking them. One code used in
several places was judged by one place only (`trimguard/envs.py`: every place is one more copy of the root module). New permissions
counted as unused (`trimguard/age.py`). Chosen edits were never checked together (`settle` in `engine.py`). Old logs gave no warning, and
unused AWS managed policies could not be detached. Tests: `tests/test_places.py`.

Version 0.12.0: the owner sent an improvement roadmap and asked for all of it, leaving out what would not help. Eight cases were found in
which a change was wrongly called safe (yearly timetables, identities hardly seen, unknown trail settings, shared or exported policies, unread
boundaries, bindings elsewhere, short lives, a run before the identity was at work): `trimguard/doubt.py`, `trimguard/schedules.py`, tests in
`tests/test_doubt.py`. New: receipts and signatures, remembered decisions, comparison with the live account (`tests/test_memory.py`); findings of
other tools, `--needs`, `--aws-check`, `--render` (`tests/test_others.py`); a read-only first look and a request limit in `live/`; a workflow
that really runs on GitHub (`.github/workflows/fifth.yml`); and `tools/compare.py`, a comparison with 0.11.0 and with a plain list, with its losses in the README.

Left out on purpose: special handling of late log delivery (the log's own times already cover it), an AWS budget as an emergency stop (it is updated only a few times a
day, so a request limit does it), removal without a person, access on request, and more clouds.

Version 0.13.0: the owner said to carry on. `trimguard/waits.py` tells doubts for a person apart from those that a file or newer logs may settle, and
names the day; `--keep-unsure`; `tools/compare.py --after 90` measures whether the waiting pays. That run found a ninth wrong label: work that
began the day after a yearly run was taken for that run (`schedules.missed`). Tests: `tests/test_waits.py`.

## Run and test

```
pip install './fifth[lab]'          # also needs the opa and terraform programs, see README.md
cd fifth
pytest                              # 598 tests, about ten minutes; two and a half in four parallel parts
TRIMGUARD_FULL=1/4 pytest tests/test_real_policies.py     # also 2/4, 3/4 and 4/4: all 1,644 AWS managed policies
python tools/eval_advice.py          # how often the hints are right; add --url and --model for the AI part
python lab/expressions.py --work /tmp/x --seed 5    # random expressions, compared with Terraform
python lab/clouds.py                # Google Cloud and Azure, simulated
python lab/run.py --kube-bin DIR    # AWS (needs LocalStack 4.14.0 in Docker) and Kubernetes, see README.md
python lab/live_rehearsal.py         # the live AWS test on Moto, about four minutes
python lab/weekly.py --log /tmp/trimguard-lab/cloudtrail.json
```

All of these passed with this version. If Terraform's registry is blocked, download the providers from
releases.hashicorp.com into a filesystem mirror. For an offline Google plan set `GOOGLE_OAUTH_ACCESS_TOKEN=x`.

## What is left

* Not tried: any live cloud account (`live/start.sh` is ready for AWS), `--open-pr` and the sample workflows on GitHub, `--aws-check` against AWS itself (only a stand-in), `--advice` with a large hosted model.
  It was measured with Qwen3 4B (Docker Hub `ai/qwen3:4b-instruct-2507`, run with llama-cpp-python).
* Not covered: Oracle, Alibaba and IBM Cloud; narrowing the scope of Google Cloud and Azure grants. See Limits in README.md.
* No Google Cloud emulator was used. Running floci-gcp was refused by the safety check in the earlier session, as
  was fakecloud for AWS. Do not work around that; `lab/clouds.py` replaces them.
