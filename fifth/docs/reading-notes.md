# Reading notes

What already exists, what the official guidance says, and what that changed in TrimGuard.
Read in December 2026. Each entry says what was taken from the source.

## Is this really the number one cause of breaches?

The project brief says so. The largest yearly breach study does not back it. In the
[Verizon DBIR 2026](https://www.verizon.com/business/resources/reports/dbir/) breaches most often
started with a vulnerability (31%), then phishing (16%) and stolen or abused credentials (13%).
Misconfiguration is not ranked there. What is well supported is that weak permissions are common:
Intruder's 2026 Cloud Security Index found weak IAM in 98% of large enterprises' accounts. Too
much permission rarely starts a breach. It decides how far one goes after a key leaks, and that
is the problem TrimGuard works on.

## Official guidance

| Source | What it says | What it changed here |
|---|---|---|
| [AWS Well-Architected SEC03-BP04](https://docs.aws.amazon.com/wellarchitected/latest/security-pillar/sec_permissions_continuously_reduce.html) | Reduce permissions continuously, from evidence of use | The tool is made to be run on a schedule, not once |
| [IAM Access Analyzer policy generation](https://docs.aws.amazon.com/IAM/latest/UserGuide/access-analyzer-policy-generation.html) | No action-level detail for data events, `iam:PassRole` is not tracked, refused calls count as use, 90 days at most | TrimGuard keeps what a trail cannot show, infers PassRole from the calls that need it, and ignores refused calls |
| [IAM last accessed information](https://docs.aws.amazon.com/IAM/latest/UserGuide/access_policies_last-accessed.html) | Service use over 400 days, refused attempts included | Optional second source with `--last-accessed` |
| [CloudTrail data events](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/logging-data-events-with-cloudtrail.html) | Off by default; must be chosen by type | The trail's own selectors decide which permissions can be judged at all |
| [Kubernetes RBAC good practices](https://kubernetes.io/docs/concepts/security/rbac-good-practices/) | `escalate`, `bind`, `impersonate`, reading secrets, creating workloads and `nodes/proxy` are routes to full control; `nodes/proxy` bypasses the audit log | These are the escalation edges of the graph, and `nodes/proxy` is never called unused on log evidence |

## Closest existing work

| Work | What it does | What it leaves open |
|---|---|---|
| [iam-autopilot](https://github.com/singha105/iam-autopilot) (open source, 2026) | The nearest running tool. Shrinks AWS roles from 90 days of event history and Access Advisor, tests with the free IAM policy simulator, opens a pull request, watches 45 minutes after the merge and rolls back by itself. Reports 2,110 to 11 permissions on 3 roles and one real rollback in a live account | AWS only, one managed policy per role in its own files, no formal proof, no attack routes. **It is ahead in two ways: it has run on a live account, and its rollback needs nobody.** TrimGuard now reads the same free history and watches after a merge, but asks a person before giving access back |
| [ScopeDown](https://www.ischool.berkeley.edu/projects/2025/scopedown) (Berkeley student project, 2025) | CloudTrail and Access Analyzer in, Terraform pull request out: the same basic idea as this project, a year earlier | AWS only; its page describes no check of the result and nothing about what the logs cannot show |
| AWS blog sample, September 2026, "Operationalizing least privilege: Automate IAM remediation through your CI/CD pipeline" | Access Analyzer findings, a language model writes CDK Python, a pull request is opened | It describes no check of the result, no Terraform or Kubernetes, and no route analysis; shared policies only get an issue |
| [IAM-PolicyRefiner](https://dl.acm.org/doi/10.1145/3649852) (D'Antoni et al., OOPSLA 2024) | Refines policies from logs, with an SMT check; 76% of actions removed on average over 11 real roles | Assumes the log is complete; outputs policy JSON, not a code change |
| [Restricter](https://arxiv.org/abs/2601.14582) | Tightens Cedar rules by synthesis | Cedar only |
| IAM Policy Autopilot (AWS, 2026) | Reads application source, or a [Terraform plan](https://aws.amazon.com/about-aws/whats-new/2026/08/iam-policy-autopilot-now-supports-terraform-plan-files), to propose a first policy | Static analysis, no runtime evidence, for new code |
| [arXiv 2503.11573](https://arxiv.org/abs/2503.11573) | Tests policies written by GPT-4; 83.8% of requests judged correctly | A reason not to let a model write the policy. TrimGuard lets one pick questions from a list, after an exam, and never decide |
| [AirIAM](https://github.com/bridgecrewio/AirIAM), [Repokid](https://github.com/Netflix/repokid), [CloudTracker](https://github.com/duo-labs/cloudtracker) | Remove or list unused AWS permissions | AirIAM writes new Terraform instead of editing yours; none proves the result |
| [PMapper](https://github.com/nccgroup/PMapper), [Cloudsplaining](https://github.com/salesforce/cloudsplaining) | Find routes to admin, or risky policies | Report only |
| Google IAM Recommender and policy insights | Suggests a smaller role from 90 days of use | Google Cloud only; insights need a paid Security Command Center tier. No code change. TrimGuard reads its insights as evidence |
| CIEM products (Wiz, Tenable, CyberArk) | Show unused rights across clouds | Commercial and need a connected account; judged from public pages only, not tried. [Sonrai](https://sonraisecurity.com) says the fix is "usually up to your team, identity by identity", though it sells a rival product |
| Sonrai Cloud Permissions Firewall | Blocks unused sensitive permissions centrally and lets people ask for them back at once | Commercial. Leaves the roles in your code as wide as they were |
| [arXiv 2609.19425](https://arxiv.org/abs/2609.19425) | Checks every name a model gives against a fixed list before acting; 322 invented names from ten models, none carried out | The idea behind the numbered list in `advice.py` |
| [audit2rbac](https://github.com/liggitt/audit2rbac), KIEMPossible, kube-chainsaw, KubeHound | The same ideas for Kubernetes | audit2rbac writes new roles; the others report |
| [pathfinding.cloud](https://pathfinding.cloud) | 65 known AWS escalation routes, 27 of them missed by the open tools it checked | Source for the graph's escalation rules |

Two more projects turned up in the search and could not be opened, because the fetch service was at its limit for GitHub:
`koushikbal/autonomous-iam-security-agent` and `fabiocicerchia/iam-shrink`. They are not judged here.

This table is what the reading for this project turned up, not proof that nothing else exists.

## The gap

The usual shortcut is to treat "not in the logs" as "not used". That is wrong whenever the log
could not have shown the use, and CloudTrail leaves out queue reads, message sends and object
reads by default. CloudTracker marks such actions with a question mark, and Access Analyzer's
guide warns about them, but neither carries that through to a finished code change. The lab shows
the cost: the log-only version stops both queue workers and the alerts.

TrimGuard gives each permission one of these answers, and shows the reason:

* **used**: seen in the logs.
* **blind**: these logs could not have shown it. It is kept.
* **unused**: the logs would have shown it, and did not. It is removed.
* **assumed**: granted only through a wildcard and no record type is known. It is removed, but
  the change is marked as needing a person.

## Traps found by testing

Each of these would have removed something in use, and has a test now.

* Mounting an EFS file system, reaching an EKS cluster and cloning a CodeCommit repository leave no CloudTrail
  event. Asked for by name, they are kept.
* Creating something with tags also needs the service's tagging permission. AWS checks it and writes no event
  for it, so the tags in the request count as evidence.
* Trail settings say what is logged today, not since when. The log itself now has to show it.
* Some events leave out the role's ARN, and a federated session acts with its user's permissions.
* A read without sign-in is written as `anonymous`. `ANONYMOUS_PRINCIPAL` is accepted too, as a precaution: no official page
  was found that shows it, but missing one spelling could close a bucket the public uses.
* One block of code can make many buckets. Each one now has to show that nobody reads it without signing in.
* Going through a set in Terraform gives each value as its own key, where a list gives positions.
* Terraform's state can still list a policy that the code no longer attaches.

The event reader was also run on 445 sample events from the public tests of
[panther-analysis](https://github.com/panther-labs/panther-analysis). None failed to parse. They are not
copied here; the tests use made-up values in the same shapes.

## Google Cloud and Azure (December 2026)

Read: Google's pages on Data Access logs and the audit pages of Storage, Pub/Sub, Secret Manager, KMS, SQL, Run,
Functions, GKE, Logging, DNS and Artifact Registry, custom roles, quotas and policy insights; Microsoft's pages on the
Activity Log and its schema, custom roles, Blob Storage logs and linked access checks.

| | Google Cloud | Azure |
|---|---|---|
| Always logged | Admin Activity | control-plane writes, deletes and actions, kept 90 days |
| Off by default | Data Access (reads and data work), except some BigQuery | resource logs (blob, vault) |
| Never logged | publishing and pulling Pub/Sub messages, writing log entries, access by `allUsers` | reads in the Activity Log; requests refused for lack of permission; checks on a second resource such as `subnets/join/action` |
| Custom role limits | 3,000 permissions, 64 KB, 300 per project | 5,000 per tenant; not on a single resource; no data actions on a management group |

What that changed in the code:

* A read or join that a broad role gives is kept even when its service looks idle, because silence proves nothing.
* Google's own insights count as evidence when supplied; a permission it only infers is kept, not called used.
* The audit pages of Compute Engine, BigQuery and Resource Manager could not be read in full, so their unclear
  permissions count as "the logs cannot show it" and are kept.
* A log speaks for one project or subscription. An identity can be busy in one and hold a role in another, so each
  grant is now judged only by logs from where it works. The first version missed this and called such changes verified.
* Some Azure names, such as `vaults/keys/read`, mean one thing for managing and another for data. Both have to be visible.
* With only the Logs Viewer role Google leaves Data Access entries out of an export without a word. When the settings say
  they are on and the log holds none, the change goes to a person.
* In Kubernetes a 403 can come from an admission check. Only the audit log's own `forbid` counts as a missing permission.
* A few unused permissions in a small role used to be left as "close enough". The lab showed that one of them can be
  the delete that wipes a file store, so deletes and rights over access now always count.

* A Kubernetes audit policy is a list where the first fitting rule wins and a request that fits none is not logged. A
  rule may cover one namespace or name only. Reading it more simply cut off calls in use in 45 of 218 random clusters.
* A trail can record one bucket or table. Use of the others is invisible, so the resources are not narrowed then.
* CloudTrail files `kms:Decrypt` under reads, the IAM catalogue under writes. A trail with one half needs care.
* AWS says why it refused a call. A central deny or a permissions boundary is not repaired by giving anything back.
* Files from Windows have other line endings, and PowerShell saves what a program prints as UTF-16.

## What testing a real model showed

* Free text cannot be checked. Asked for two sentences about a change, Qwen3 4B wrote that a role "removes" permissions
  and called a list of losses its purpose. The old check, which only looked for unknown names, accepted that.
* A fixed list of answers stops invented names, not bad judgement. For a job that only reads an organisation, the model
  picked closing the account. A job that only looks at a service is no longer matched with permissions that change it.
* A fixed rule beat the model clearly, so the rule is always on and the model has to earn its place each time.

## What stops people from using tools like this (December 2026)

Read: [Sonrai on why unused access stays](https://sonraisecurity.com/blog/why-iam-access-analyzer-tells-you-about-unused-permissions-but-wont-remove-them/),
[AWS on remediation through the pipeline](https://aws.amazon.com/blogs/security/operationalizing-least-privilege-automate-iam-remediation-through-your-ci-cd-pipeline/) and
[Mamede et al., ASE 2025](https://www.clairelegoues.com/assets/papers/mamede2025ase.pdf), a study with 25 participants on how security findings should be shown.
Sonrai sells a competing product.

| What people struggle with | What TrimGuard does |
|---|---|
| No fast way back after a wrong removal | `--undo` for the last `--apply`, `--restore` for a single job |
| Rare jobs look unused | "Ask the owner first" list, `--history`, `--restore` |
| Thousands of findings and no order | the few that need a person come first; filters, search, `--only` |
| Reports full of jargon that say no next step | one plain sentence per change, a "What to do next" box, words explained under Help |
| Detail that buries the point | short line first, evidence and the exact edit when opened |
| Finding who owns a permission | the `owner` or `team` tag, CODEOWNERS, or who last changed those lines; there is no message to them |

## Is this sensible, and who is ahead? (28 December 2026)

Read: [Sonrai, why 92% of permissions are never used](https://sonraisecurity.com/blog/why-92-percent-cloud-permissions-never-used/) (a competitor; the page
does not describe its sample), Token Security's guide to right-sizing permissions, the GigaOm radar for cloud
entitlement tools, [AWS on remediation through the pipeline](https://aws.amazon.com/blogs/security/operationalizing-least-privilege-automate-iam-remediation-through-your-ci-cd-pipeline/),
[IAM Policy Autopilot reading Terraform plans](https://aws.amazon.com/about-aws/whats-new/2026/08/iam-policy-autopilot-now-supports-terraform-plan-files),
[Smolen's talk at fwd:cloudsec 2026](https://pretalx.com/fwd-cloudsec-2026/talk/9LRLDS/) and what [Nimbus](https://awesome.ecosyste.ms/projects/github.com%2Fhritvikgupta%2Fnimbus) says about itself.

| Others have | Here |
|---|---|
| Smolen: agents that read CloudTrail, change the Terraform and draft a pull request when something is refused. AWS only as described, and the closest idea | the same loop with proofs instead of an agent, for four platforms. Ahead there: it talks to people in Slack and checks the reason for emergency access |
| AWS `CheckNoNewAccess`: is this policy wider than that one? For AWS policies, through an AWS account | `--guard`: whole code bases, new routes and trust, four platforms, offline |
| IAM Policy Autopilot: writes a first policy from application code or a Terraform plan, without logs | starts from what is there and what was used. For new applications theirs is the better start |
| Sonrai and others: quarantine of unused identities, access on request, approvals in chat | quarantine in the code, with a way back. No requests and no chat |
| Commercial tools: live inventory, alerts in real time, compliance reports, many accounts | not built, on purpose: they need standing access to the accounts |
| Token Security's advice: exceptions need an owner, a reason and an end | `until` dates on `trimguard:keep` and under `accept` |

Gaps chosen for version 0.10.0: access creeping back after a clean-up, identities nobody uses, exceptions that never end, and nobody
knowing whom to ask.

## Traps found while checking the architecture (28 December 2026)

Each was reproduced first: a change that carried the mark "passed every check" would have stopped real work.

| Trap | What it does now |
|---|---|
| The same code runs in test and production; the logs of one place decide for both | every place is one more copy of the code; a silent place needs a person |
| A permission added last week was never used, of course | the code of `min_days` ago is read from git; what came later needs a person |
| Two edits are right alone and wrong together, or only some are applied | the whole result is read again with exactly the chosen edits |
| Logs from last spring say nothing about today | a note when they ended more than 14 days ago |
| `terraform workspace select -or-create` can create a workspace in a shared backend | the plan check sets `TF_WORKSPACE` and creates nothing |

## Traps and tools looked at for version 0.12.0 (31 December 2026)

Each trap was reproduced first: a change that carried the mark "passed every check" would have stopped real work.

| Trap | What it does now |
|---|---|
| A job in the same code runs once a year | its timetable is read; a run the logs did not cover needs a person |
| An identity was at work on one or two days, or only for a short time | fewer than three days need a person |
| Nobody said what the trail records | the result says so, and what depends on it needs a person |
| Another code base may hold the same policy (an output, a shared name) | needs a person, or the live account export settles it |
| A permission boundary that could not be read | needs a person |
| A role bound from outside the files (Kubernetes) | needs a person |
| A yearly run inside the log, but before the identity had begun its work | counts as not seen |
| Work that began the day after a yearly run (found for 0.13.0) | is not taken for that run any more |

| Others have | Here |
|---|---|
| [IAM Policy Autopilot](https://github.com/awslabs/iam-policy-autopilot): permissions from application code | its output can stop a removal (`--needs`). It does not replace the logs, since it cannot know what never runs |
| IAM Access Analyzer for unused access: paid by the role each month, sees the live account | its findings are read as a second opinion. Not measured against each other: that needs an account |
| [Google's role recommender](https://docs.cloud.google.com/iam/docs/recommender-overview) | the same |
| Commercial tools remove access by themselves | not built: a wrong removal costs more than a slow one, and the comparison in the README shows how often a guess is wrong |
