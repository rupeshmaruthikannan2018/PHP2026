# TrimGuard

TrimGuard finds cloud permissions nobody uses and writes the pull request that removes them.
It works on AWS, Google Cloud, Azure and Kubernetes. It reads your Terraform and Kubernetes YAML next to
your real access logs, edits the files you already have, and proves each change before you see it.
It runs offline and needs no cloud account.

**[Start](#start-in-three-commands) · [Your own code](#check-your-own-code) · [The report](#reading-the-report) ·
[Undo](#if-something-breaks) · [Guard](#keep-it-that-way) · [Unused identities](#identities-nobody-uses) · [Real AWS test](#try-it-on-your-own-aws-account) · [How it differs](#what-is-different) ·
[Limits](#limits)**

## Start in three commands

You need Python 3.11 or newer.

```
pip install "git+https://github.com/rupeshmaruthikannan2018/php2026@claude/project-thread-h58on3#subdirectory=fifth"
trimguard --setup          # fetches one extra program, Open Policy Agent, and checks its checksum
trimguard --demo --open    # runs on a built-in example and opens the report
```

The example has code and logs for all four clouds. Nothing leaves your machine and no cloud account is needed.

## Check your own code

1. Put your access logs in a folder beside your code. `trimguard --logs-help` prints the commands that fetch them.
2. Run `trimguard FOLDER`. It looks inside the files to tell Terraform, Kubernetes YAML, logs and settings apart, and says what
   it found. If the folder holds several Terraform projects, it lists the command for each.
3. Follow the numbered steps it prints. Your files change only with `--apply`.

```
trimguard .                            # look, change nothing
trimguard . --only 1,4-6 --apply       # write the changes with these numbers
trimguard . --verified-only --apply    # write everything that passed every check
trimguard . --open-pr OWNER/REPO       # or open a draft pull request
trimguard . --guard main               # say what access your branch adds compared with main
trimguard . --quarantine               # also switch off identities nobody uses
```

## Test, production and other accounts

The same code often runs in several places, and a permission nobody uses in test may be needed in production. So one text is judged by
the use in all its places together, and proved for each.

* Files such as `prod.tfvars` beside the code are found by themselves, and so are accounts and Google Cloud projects in which the
  logs show the same identities at work.
* Name what it cannot find: `--var-file envs/prod.tfvars` for each place, or `--workspace prod` for each Terraform workspace.
* Give it the logs of every place. If one has none, the changes that touch it need your judgement, and the report says which place is silent.

## Reading the report

`trimguard-out/report.html` opens in any browser, also on a phone, and needs no network. The menu at the top jumps between
changes, risky settings, identities nobody uses, attack routes and what was left alone, and the search box filters all of them. Each change says in one
sentence who loses what. Tick the ones you want, and the command that makes exactly those appears at the bottom.
Beside it are `report.json`, `report.sarif` (for GitHub code scanning), `changes.patch`, `pull-request.md` and `receipt.json`.

"Passed every check" is strong evidence, not a promise. A change goes to a person instead when an identity was at work on fewer than
three days or only for a short time, when a job in the same code still has to come round, when others may hold the same policy, when
nobody said what the trail records, or when another tool disagrees.

Not every such change needs an answer today. **Can wait** names the day after which newer logs may settle it, and **needs a file** names the
file. Run it again then; it becomes safe only if the new evidence says so. `--keep-unsure` asks less about wide AWS policies: it keeps the
few permissions that only a wildcard grants and no log can show. In the example, 9 instead of 7 changes then pass every check.
 `trimguard --support` lists for each cloud what the checks
cover, what stays as it is, and what this tool does not look at. The report carries the same list.

## Deciding, and proving it later

```
trimguard . --reject 3 --why "the auditors need it in January"     # stays away until the logs are 90 days newer
trimguard . --approve 4 --why "agreed with the web team"           # noted for exactly this change
trimguard . --sign ~/.ssh/id_ed25519                               # sign the receipt of this run with your own key
trimguard . --check-receipt trimguard-out --signers people.txt     # does it still fit the code? who signed it?
```

* Decisions are kept in `trimguard-decisions.yaml` beside the code, so commit it. A rejected change comes back only with newer logs
  (`--until 2027-06-30` picks the day), or when the policy itself has changed, and then it says who rejected it and why.
* What `--restore` gives back carries a dated `trimguard:keep` comment and is never taken away again by itself. When the logs reach 90
  days past that date, the report says so, and you decide.
* `receipt.json` holds fingerprints of the code before and after, the logs and the results, and four separate answers for every change:
  the evidence, what the logs could show, what the proof covers, and the replayed work. No key is ever stored here.

## Ask other tools too

Put their output in the folder, or name it with `--evidence`. They never cause a removal: agreement is noted, and a contradiction
goes to a person.

| What | Command |
|---|---|
| The live AWS account | `aws iam get-account-authorization-details`. Finds policies changed by hand, and who else holds a policy |
| The live project, subscription or cluster | `gcloud projects get-iam-policy PROJECT --format=json`, `az role assignment list --all`, `kubectl get clusterroles,roles,clusterrolebindings,rolebindings -A -o json` |
| IAM Access Analyzer | `aws accessanalyzer get-finding-v2 ...` for each finding about unused access. AWS charges for that analyzer |
| Google's role recommender | `gcloud recommender recommendations list --recommender=google.iam.policy.Recommender --format=json ...` |
| What a program needs | `--needs ROLE=FILE`, with an IAM policy, the output of [iam-policy-autopilot](https://github.com/awslabs/iam-policy-autopilot), or one permission per line |
| The AWS policy simulator | `--aws-check`. Free and read-only, but the policies are sent to the account your `aws` command is signed in to |

`--render` writes out Helm charts and Kustomize folders with `helm` and `kubectl` first. Their roles are judged, and the smaller
rules are printed for you to put into the chart, since the text comes from there.

## If something breaks

* `trimguard --undo trimguard-out` puts the files back as they were before the last `--apply`.
* `trimguard . --restore trimguard-out`, with fresh logs in the folder, finds the calls that are refused since and gives
  back only those permissions. See [Rare jobs](#rare-jobs).

## Keep it that way

A clean-up only lasts if the next change does not bring the access back. `trimguard FOLDER --guard main` compares your code with
an older version (a branch, tag, commit or folder) and says what the newer one adds:

```
TrimGuard: 5 things to settle before merging
- New way from IAM role shop-notifier to AWS administrator
  IAM role shop-notifier -> IAM role shop-reports -> AWS administrator (can give any user any permission)
- shop-notifier may do iam:PassRole, lambda:* on everything (infra/iam.tf:127)
  The logs show no refused call that this would repair
```

* It covers AWS, Google Cloud, Azure and Kubernetes, and reports new permissions, new attack routes, who may newly take on a role or
  read a resource, removed Deny rules and new risky settings. Moving or rewriting a policy without giving more is not reported.
* It needs no logs, no cloud account and no secrets, so it also works for pull requests from forks. With logs it adds
  whether anybody was ever refused what is asked for.
* It only calls something new when Z3 finds a request that is allowed now and was not before. What it cannot read, it lists.
* [examples/trimguard-guard.yml](examples/trimguard-guard.yml) runs it on every pull request.

To accept something, say so in `trimguard.yaml`, with a date after which it is reported again. Protect that file with CODEOWNERS,
because a pull request could otherwise accept itself.

```yaml
accept:
  - what: shop-notifier may do        # part of the finding's first line
    until: 2027-03-31
    why: migration, agreed with the platform team
```

## Identities nobody uses

The report lists AWS roles and users and Google service accounts that are in your code and never appear in the logs. A role counts as
used when somebody took it on, even if its own work leaves no trace. `--quarantine` offers a change that switches them off and
deletes nothing: a policy that denies everything on AWS, `disabled = true` on Google Cloud.

* It is always marked for your judgement, because an emergency account looks exactly like an abandoned one. Write
  `trimguard:keep` beside those, or `trimguard:keep until 2027-03-31` if the answer may change.
* It is not offered when the logs are too short, would not have shown the work, or when the same code makes an identity that is in use.
* If the identity is refused afterwards, `--restore` removes the block again (AWS only).

Each change also says who to ask: the `owner` or `team` tag, else CODEOWNERS, else who last changed those lines in git.

## Results in the lab

`lab/` holds a small shop with the usual mistakes: `s3:*`, an AdministratorAccess "just to get it
working", a deployer that can rewrite its own policy, and a cluster-admin dashboard.
The lab runs its normal work, trims it, then runs the work and a set of attacks again.

| | Normal work after the change | Attacks before | Attacks after |
|---|---|---|---|
| AWS shop (built on LocalStack, IAM enforced by Moto) | 15 of 15 still work | 12 of 12 succeed | 12 of 12 refused |
| Kubernetes (a real API server with real RBAC and audit log) | 7 of 7 still work, and a rare job is repaired by `--restore` | 7 of 7 succeed | 7 of 7 refused |
| Google Cloud shop (simulated, see Limits) | 6 of 6 still work | 7 of 7 succeed | 7 of 7 refused |
| Azure shop (simulated, see Limits) | 5 of 5 still work | 7 of 7 succeed | 7 of 7 refused |

The AWS policies it changed went from 25,091 granted actions to 18, and routes to administrator from
3 to 1. The one left is the emergency role, which it refuses to touch by itself.

The same run with a tool that reads "not in the logs" as "not used" also stops the attacks, but breaks
3 of the 15 normal jobs: both queue workers and the alerts. CloudTrail does not record those calls by
default. In the two simulated shops it would break 4 of 6 and 3 of 5 jobs, because Google Cloud never logs a Pub/Sub
message and Azure never logs a read. That difference is the reason this project exists.

## Compared with the version before, and with a plain list

`tools/compare.py` makes roles whose needs are known, writes the log CloudTrail would have kept, and counts what breaks when somebody
takes every change that was called safe. In this test each role gets a random start, 1 to 60 working days, and any mix of timetables,
shared policies, unrecorded work and rare needs. The rules were not
tuned on these 1,200 roles (seeds 301 to 304), but the kinds of trouble in them are the ones we already knew about:

| | Called safe | Of these, broke something | Sent to a person | Useless permissions gone, safe changes only |
|---|---|---|---|---|
| "Not in the logs" taken as unused | 1,200 | 637 (53%) | 0 | 100% |
| Version 0.11.0 | 946 | 394 (42%) | 254 | 79% |
| This version | 422 | 50 (12%) | 778 | 38% |
| This version, run again 90 days later | 845 | 31 (4%) | 355 | 75% |

* The 50 and the 31 are all of one kind: a need that is written nowhere in the code and did not come up while the logs were kept. No tool
  that reads code and logs can know it. That is what `--restore`, `--needs` and "ask the owner" are for.
* The price is more questions. Of the 778 changes sent to a person, 436 (56%) would really have broken something and 342 would not.
* Most of them can wait. For 491 of the 778 the tool says that time or a file may settle them, and names the day. 90 days later 355
  questions were left, and 304 of those (86%) were right to ask. This needs logs that go back that far, or `--history`.
* A made-up mix is not a real account. Most of these roles are thinly used on purpose. Tested one kind at a time, roles with steady work
  or a monthly job were called safe in all 80 cases, and none broke.
* Access Analyzer and Google's recommender are not in the table, because they need a live account.

## Try it on your own AWS account

`live/` runs the whole tool against real AWS. Open CloudShell in the AWS website or the AWS phone app, where you are
already signed in, and paste:

```
git clone --depth 1 -b claude/project-thread-h58on3 https://github.com/rupeshmaruthikannan2018/php2026 && bash php2026/fifth/live/start.sh
```

It only looks at first: which account this is, exactly what it would make, what it reads, and what it costs. Nothing is made until you
type `build`, and then exactly the plan it showed is built. `--look` stops after looking. Use an account for tests.

After that it builds one user, two roles, two settings and one queue, lets them work, reads AWS's own record of
that work, trims the permissions, tries the work and five thefts again, repairs a rare job from its refusal, and removes
everything. Every name starts with `trimguard-live-`, and the test's identities can only touch those names. The things it makes
are ones AWS does not charge for at this size, and it stops by itself after 3,000 requests. It takes 10 to 30 minutes, because AWS shows its records some minutes late.
If CloudShell closes half way, `bash php2026/fifth/live/start.sh --clean` removes the rest.

It also compares the code with the live account and asks AWS's policy simulator, and keeps a `result.json`. This has been rehearsed on Moto (`lab/live_rehearsal.py`), also with a trim that does nothing, a trim that cuts too much, a
lost record, a window closed at two moments and a killed program. Moto has no simulator, so that one step has only met a stand-in. **It has not been run on a real account yet.**

## Choosing the cloud

`--cloud` takes `aws`, `gcp`, `azure`, `kubernetes`, several of them with commas, or `auto` (the default), which looks
at everything it finds. `--logs` takes any mix of files and folders and sorts them by content, not by name. When a
report covers more than one cloud, buttons at the top show one at a time.

| | What is trimmed | What the logs never show, so it is kept |
|---|---|---|
| AWS | inline and customer policies, AWS managed policies | queue, topic and object work, unless the trail records it |
| Google Cloud | grants of basic and predefined roles, custom roles | Pub/Sub messages, attaching an account; reads unless Data Access logs are on |
| Azure | role assignments, custom roles | all reads, joining a network; blob and vault work unless a diagnostic setting is there |
| Kubernetes | Roles and ClusterRoles | whatever the audit policy leaves out |

## What is repeatable, and what is not

Everything that decides is repeatable: the evidence, the verdicts, the edits, the proofs and the pull request. The
same input gives the same files, byte for byte, on any number of cores and with the logs in any order. The solver
stops after a number of steps, not after a time, so a slow computer reaches the same answer as a fast one.
Only `timing.json` differs.

One question stays open whatever the logs say: which removed permission belongs to a job that simply has not run yet?
Two helpers answer it, and both only write a line for the reviewer. Neither decides anything.

* **A fixed rule**, always on. A job that creates network interfaces will delete them one day. The rule
  names removed permissions about the same thing as the used ones, and the report says "Ask the owner first".
* **A language model**, only if you ask. It looks at what the rule did not pick:

```
trimguard ... --advice http://localhost:11434/v1 --advice-model llama3.1    # Ollama on your own computer
```

The model cannot invent a fact, because it cannot write anything. It gets a numbered list and may only answer with numbers.
An answer with any other content is thrown away, and a number counts only when the model picks the same
permission again from a shuffled list. The words around it come from this program. No name of an identity, file, project or
resource is sent, only names of permissions; use a local model if even that list is confidential. The tests compare every
other file with and without it, also when the model misbehaves. A hosted model gets its key from `TRIMGUARD_AI_KEY`.

It can still judge badly, so **it has to pass an exam before each use**: 24 jobs whose needs are known, because AWS
publishes a policy for each. Unless three in four of its picks are right, you see none of its suggestions.

| On jobs with known needs | Picks that were right | By chance |
|---|---|---|
| The fixed rule, 296 jobs | 688 of 747 (92%), covering 37% of what the jobs need | 33% |
| Qwen3 4B on a laptop-size computer, on what the rule left over | 21 of 39 (54%): **failed, suggestions left out** | 29% |

In the lab, the first report asked about deleting a row in the orders table. That is the one permission a yearly job
then turned out to need (`lab/weekly.py`).

So the rule carries this feature, and a small model adds nothing you can rely on. A larger one may pass; none has been
tried. `tools/eval_advice.py` repeats the measurement. The rule was chosen on these same AWS jobs, and it has not been
measured for the other clouds, which publish no such policies.

## What is different

1. **It knows what the logs cannot show.** Every permission is judged used, unused, blind or assumed,
   using your trail's own settings or your cluster's audit policy. Blind ones are kept and listed.
   Assumed ones came only from a wildcard and have no known log record, so that change is marked for
   your judgement.
2. **It edits your code.** Comments, modules, `for_each`, heredocs, `jsonencode` and policy documents
   are changed in place, and resources are named by Terraform reference, not by pasted ARN.
3. **It proves the edited file.** After writing, it reads the files again and checks them four ways:
   * Z3 proves that no request is allowed now that was refused before.
   * Open Policy Agent, a separate engine, replays every logged request.
   * The same analysis on the first 80% of the log is tested on the last 20%.
   * `terraform plan` shows that only the intended policies change.

   A change that fails a check is not offered.
4. **All clouds share one attack graph.** It shows the routes to administrator or sensitive data
   that the change closes, and those it leaves open, including from a Kubernetes account into a cloud identity.
5. **It doubts its own evidence.** A change is sent to a person, not marked as verified, when the log has a
   silent stretch, when object or table events only start late in the log, when the trail covers one
   region, when calls do not say who made them, or when the permission is newer than the time the logs should cover. The git
   history tells that, so check out with `fetch-depth: 0` in a workflow.
6. **It can take a mistake back.** After a merge, `--restore` finds calls that are refused since, and gives
   back only that permission on only that resource, proved to be no more than was allowed before.
7. **Its AI has to pass an exam.** It can only pick from a list, and is not heard unless it scores well enough first.
8. **It works out Terraform code instead of guessing.** Loops, conditions, `dynamic` blocks, merged documents, types and about
   75 functions give the value Terraform gives, checked on thousands of random expressions. What it cannot work out it calls unknown.
9. **Repairs are rules, not code.** `--fix` handles a rule you wrote yourself the same way as the ones it comes with.

[docs/reading-notes.md](docs/reading-notes.md) compares it with iam-autopilot, AWS Access Analyzer, an AWS sample that
writes such pull requests with a language model, AirIAM, IAM-PolicyRefiner, audit2rbac and others, and says where
they are ahead.

10. **It keeps the result.** The guard uses the same proof on every pull request, on all four platforms.
11. **It knows that one code runs in several places.** Test and production, workspaces and accounts are judged together.
12. **It checks the whole, not only the parts.** At the end all chosen edits are read together once more. What would break or open a
    route in combination is held back, also when you pick only some of the changes.

13. **It keeps the evidence with the decision.** Receipt, signature, reasons, and a rejected change that waits for newer logs.

[docs/architecture.md](docs/architecture.md) shows the steps in order and which file does what.

### Is it worth using?

The problem is real. [Sonrai](https://sonraisecurity.com/blog/why-92-percent-cloud-permissions-never-used/), which sells a competing
product, reports that 92% of identities with sensitive permissions did not use them in 90 days, and that 61% of cloud identities are
dormant. No single part here is a first. AWS can check a policy for new access, an AWS sample and others' agents draft such pull requests
and even give access back, and commercial products do far more around it. What we found nowhere else in one free tool is the combination: your own code edited in place, evidence that says what the logs cannot show,
a proof of the edited file, a way back, and a guard, for four platforms and without giving anybody access to your account.

**Use something else** if you need access on request with approval in Slack, alerts within minutes, a live inventory of many accounts, or
compliance reports. Commercial products (Sonrai, Wiz, Entra, CyberArk and others) do that and this does not. If your permissions
are not in Terraform or Kubernetes YAML, this tool has nothing to edit. And it has not yet been proved on a live account.

## Install

The three commands are [at the top](#start-in-three-commands). From a copy of this repository, `pip install ./fifth` does the same.
Already have [`opa`](https://www.openpolicyagent.org/docs/latest/#running-opa)? If it is on your PATH, skip `--setup`; `TRIMGUARD_OPA` can
point at it too. `--terraform-plan` also needs [`terraform`](https://developer.hashicorp.com/terraform/install) or `tofu`.

## What to feed it

`trimguard FOLDER` finds these by itself. Name them one by one when they live in different places.

| Option | Where it comes from |
|---|---|
| `--cloudtrail` | the trail's S3 folder, copied down (`.json.gz` is fine) |
| `--logs`, without a trail | AWS keeps 90 days of management events for free in every account. Fetch them for each region you use: `aws cloudtrail lookup-events --region REGION --output json > logs/REGION.json`. AWS answers two requests of 50 events a second, so this suits small accounts. Object, table and queue work is never in there, so it is kept |
| `--trail` | `aws cloudtrail get-event-selectors --trail-name NAME`, ideally joined with `get-trail` as in the sample workflow. Without it, only management events count as visible |
| `--state` | `terraform show -json`. Gives real names for values only Terraform knows |
| `--last-accessed` | optional: IAM service last-accessed details, by role ARN |
| `--logs` | any mix of the logs here. For Google Cloud `gcloud logging read 'logName:cloudaudit.googleapis.com' --freshness=400d --format=json` or a log bucket export; for Azure `az monitor activity-log list --offset 90d --max-events 100000`, or what a diagnostic setting writes to storage |
| `--evidence` | optional, about the project named by `--project`. Google Cloud: `gcloud services list --enabled`, policy insights (`gcloud recommender insights list --insight-type=google.iam.policy.Insight`), `gcloud iam list-testable-permissions`; Azure: `az monitor diagnostic-settings list`. All as JSON |
| `--project` | the Google Cloud project, when neither the code nor the logs say it |
| `--k8s`, `--k8s-audit`, `--audit-policy` | rendered YAML, the audit log and the API server's audit policy |

## Repairing misconfigurations

The report also lists risky settings. `--fix RULE` (or `--fix all`) repairs the ones that come down to a setting, for example
`--fix EC2_IMDSV1,K8S_PRIVILEGED`. The edit is made in a copy, read back and judged again: the finding must be gone, no new one may
appear, and nothing but the named setting may differ. With `--terraform-plan`, a repair that would delete or rebuild something is
reported as a problem. Each one says what may stop working.

Which setting repairs which finding is data (`trimguard/policies/repairs.rego`). Add a rule of your own in a `--policy-dir`:

```rego
package trimguard.misconfig
import rego.v1

findings contains finding(r, "QUEUE_PLAIN", "medium", "Queue is not encrypted", "Turn on encryption") if {
	some r in input.resources
	r.type == "aws_sqs_queue"
	not r.values.sqs_managed_sse_enabled == true
}
repairs["QUEUE_PLAIN"] := repair({"sqs_managed_sse_enabled": true}, "nothing known")
```

Dots reach into nested blocks (`metadata_options.http_tokens`), and a path that starts with `container.` belongs to the container
the finding names.

The public access block for S3 buckets needs no `--fix`, because the logs can prove it: it is added when every object
read is logged and none was anonymous.

What counts as risky or sensitive can be set in the `--config` file:

```yaml
public_ports: [80, 443, 8443]          # may be open to everyone
admin_ports: {9000: Our console}       # report as an administration port
sensitive: [arn:aws:s3:::invoices]     # data that matters, by name
sensitive_tags: {tier: [gold], owner-data: "*"}   # or by tag or label
```

## Rare jobs

A job that runs once a year is the classic way such clean-ups go wrong. Three things help:

* `--history FILE` remembers who used what between runs, so evidence can be older than your log retention.
  Calls are forgotten after 400 days (`forget_days`). The file names identities and resources, so keep it as
  private as the logs.
* `trimguard --restore REPORT --terraform infra --logs logs` (or `--k8s DIR`) gives back what is refused since that
  report. `REPORT` is one `report.json` or a folder of them. A restored statement carries a `trimguard:keep`
  comment with the date, or in JSON an id that starts with `TrimguardKeep`, so the next run leaves it alone. Always check that you know the job: a stolen key trying doors
  leaves the same trace, so these changes are never marked as verified.
* `keep_actions` and `trimguard:keep` protect what you already know about.

To protect something, put `trimguard:keep` (or `trimguard:keep until 2027-03-31`) in a comment on a policy, or list actions and identities
in a `--config` file (`keep_actions`, `keep_principals`, `min_days`, `min_active_days`). `keep_tags: {trimguard: exempt}` leaves every AWS role or user and
Azure identity with that tag alone.
[examples/trimguard.yml](examples/trimguard.yml) is a weekly GitHub Actions job that does all of this for AWS, with
[one for Google Cloud](examples/trimguard-gcp.yml) and [one for Azure](examples/trimguard-azure.yml). Its shell
steps pass a two-week run against emulators (`lab/weekly.py`): the clean-up is merged, a yearly job is
refused, and the next run proposes giving back that one permission. That workflow has not run on GitHub itself. The tests, the guard and a trim
of the example do run there for this repository, on Linux and Windows ([fifth.yml](../.github/workflows/fifth.yml)), with read-only rights.
[examples/trimguard-watch.yml](examples/trimguard-watch.yml) does not wait for Monday: it starts with each merge, looks every five
minutes for 50 minutes, and turns red with a pull request ready when work is refused. With `--fail-on-findings`, `--restore` ends
with exit code 3 whenever something needs to go back, so any scheduler can do the same for the other clouds.

## Does it scale?

One million log events and 500 roles took about 21 seconds on 4 CPU cores (1,000 changes, all proved), and the
largest process used 243 MB. Reading the log took 4 to 5 of those seconds. 50,000 events and 50 roles took 2.
All 1,644 AWS managed policies in the bundled catalogue were trimmed against random usage, and every
result was proved.

Logs are read in parallel and reduced to one entry per identity, action and resource as they are read, so
memory follows the number of different calls, not the length of the log. Everything after reading depends
on the size of the policies. Going by that speed, 100 million events would take
under ten minutes to read; that is an estimate, not a test. Beyond it, filter the trail first, for example with Athena.

## Limits

* A place that appears neither in a variable file beside the code, nor in the logs, nor on the command line is not known. Values that a pipeline passes with
  `-var` are such a case: put them in a file and name it with `--var-file`.
* The age of a permission comes from git. Without the history (a shallow clone, or a folder outside git) only AWS roles and users made during the log are recognised as new, and the
  report says so when the clone is shallow.
* No Oracle, Alibaba or IBM Cloud. A cloud with roles needs one module like `trimguard/azure.py` and a list of its
  permissions; the judging, proving, graph and report are shared.
* One log usually covers one project or subscription. A grant that works in another one is left alone until those logs are
  added too; when the code does not say where it works, the change needs a person.
* The Google Cloud and Azure labs are simulations: `lab/clouds.py` enforces roles and leaves out of the log what
  the providers' documentation says is left out. Google's Terraform provider planned the result and Azure's validated
  it (its plan needs a sign-in). Neither has run on a live account.
* On Google Cloud and Azure only the permissions shrink, not the scope: a role on a whole project stays on the project.
* Google Cloud grants on folders and organisations, grants to groups, deny policies and Azure Key Vault access
  policies are reported or skipped, not changed. The Activity Log keeps 90 days; `--history` remembers longer.
* It judges the window the logs cover, plus what `--history` remembers. A rarer job looks unused until it is
  refused and given back. Changes need 90 days of
  history to count as verified, and an identity with no activity is never emptied automatically.
* The lab's log events come from real API calls to emulators, but are written in CloudTrail's format by the lab,
  since the free emulators have no CloudTrail. It has not been run on a live AWS account; `live/` is ready for that.
* Moto passes "*" as the resource for most services, so `lab/moto_server.py` hands it the real name.
  Moto's own policy check is unchanged.
* `--restore` works for AWS policies, custom roles written in Terraform and Kubernetes roles. Azure's Activity Log does not record requests
  refused for lack of permission, so there it only helps for blob and vault work. A policy or role that is no longer in the
  code is not given back automatically.
* Service control policies, permission boundaries and bucket policies are not trimmed.
* What an override file changes is left alone, and the report names the file. Files ending in `.tf.json` or `.tofu.json` are
  read and judged, but only a policy written there as one quoted string is edited.
* A policy that an expression builds (`merge`, a loop, `templatefile`) is worked out and judged, but there is no text to edit.
  The report then prints the smaller policy, with the same proof, to paste by hand.
* About one in twenty of the random expressions in `lab/expressions.py` stays unknown to the reader. An unknown value is
  never guessed: what depends on it is left alone and listed.
* `--fix` writes settings, and logs cannot show who relied on the old one. So every such change asks for a person's
  judgement and none is on by default. Settings that would make Terraform rebuild something have no repair.
* When the logs record almost nothing, a very broad AWS policy cannot be written out within AWS's size limit. It is then left
  as it is, with the reason.
* What a Helm chart or Kustomize folder makes is judged with `--render`, but not edited. Policies whose text depends on values only Terraform
  knows need `--state`; otherwise they are skipped and listed.

* `--quarantine` covers AWS roles and users and Google service accounts. Unused Azure and Kubernetes identities are not listed yet.
  A role that is only named in Kubernetes YAML counts as used only if the logs show it.
* A job is known to be due only when its timetable is in the code and leads to its identity in a few steps. Timetables of other systems, such as
  Airflow or a CI service, are not read.
* The files other tools print carry no signature. The report names their date where they have one.
* `--guard` compares code with code. Access changed by hand in the console is not seen. It does not judge AWS service control
  policies, Google Cloud deny policies or organisation policies.

## Tests and lab

```
pip install './fifth[lab]'
cd fifth && pytest                                 # 598 tests, about ten minutes
TRIMGUARD_FULL=1/4 pytest tests/test_real_policies.py   # a quarter of all 1,644 AWS managed policies
python tools/benchmark.py --roles 500 --events 1000000
python tools/compare.py --old FOLDER_OF_0.11.0 --mixed 300 --seed 301 --after 90

docker run -d --name ls -p 4566:4566 -v /var/run/docker.sock:/var/run/docker.sock localstack/localstack:4.14.0
python lab/run.py --kube-bin DIR                   # DIR holds kube-apiserver, etcd and kubectl
python lab/clouds.py                               # Google Cloud and Azure; needs nothing else
python lab/expressions.py --work /tmp/x --seed 5   # random Terraform expressions, compared with Terraform
python lab/live_rehearsal.py                       # the live AWS test on Moto, with six deliberate failures and a look without building
```

LocalStack 4.14.0 is the last version found that needs no account. On a machine that cannot resolve
`*.localhost`, add `127.0.0.1 000000000000.localhost 123456789012.localhost` to `/etc/hosts`.
Use `--only aws` or `--only k8s` for one half. After the AWS half,
`python lab/weekly.py --log /tmp/trimguard-lab/cloudtrail.json` runs the weekly job for two simulated weeks.

Bundled data comes from Policy Sentry, botocore, Moto and iam-dataset; see [NOTICE](NOTICE).
