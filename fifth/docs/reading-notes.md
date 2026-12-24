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
| AWS blog sample, September 2026, "Operationalizing least privilege: Automate IAM remediation through your CI/CD pipeline" | Access Analyzer findings, a language model writes CDK Python, a pull request is opened | The nearest thing to this project. It describes no check of the result, no Terraform or Kubernetes, and no route analysis; shared policies only get an issue |
| [IAM-PolicyRefiner](https://dl.acm.org/doi/10.1145/3649852) (D'Antoni et al., OOPSLA 2024) | Refines policies from logs, with an SMT check; 76% of actions removed on average over 11 real roles | Assumes the log is complete; outputs policy JSON, not a code change |
| [Restricter](https://arxiv.org/abs/2601.14582) | Tightens Cedar rules by synthesis | Cedar only |
| IAM Policy Autopilot (AWS, 2026) | Reads application source to propose a first policy | Static analysis, no runtime evidence, for new code |
| [arXiv 2503.11573](https://arxiv.org/abs/2503.11573) | Tests policies written by GPT-4; 83.8% of requests judged correctly | A reason not to let a model write the policy. TrimGuard uses none |
| [AirIAM](https://github.com/bridgecrewio/AirIAM), [Repokid](https://github.com/Netflix/repokid), [CloudTracker](https://github.com/duo-labs/cloudtracker) | Remove or list unused AWS permissions | AirIAM writes new Terraform instead of editing yours; none proves the result |
| [PMapper](https://github.com/nccgroup/PMapper), [Cloudsplaining](https://github.com/salesforce/cloudsplaining) | Find routes to admin, or risky policies | Report only |
| [audit2rbac](https://github.com/liggitt/audit2rbac), KIEMPossible, kube-chainsaw, KubeHound | The same ideas for Kubernetes | audit2rbac writes new roles; the others report |
| [pathfinding.cloud](https://pathfinding.cloud) | 65 known AWS escalation routes, 27 of them missed by the open tools it checked | Source for the graph's escalation rules |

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
* Terraform's state can still list a policy that the code no longer attaches.

The event reader was also run on 445 sample events from the public tests of
[panther-analysis](https://github.com/panther-labs/panther-analysis). None failed to parse. They are not
copied here; the tests use made-up values in the same shapes.
