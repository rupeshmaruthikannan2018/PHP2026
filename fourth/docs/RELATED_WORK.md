# Rules, related work and the gap

Researched on 24, 25 and 28 December 2026.

## What the official documents ask for

| Document | What matters here |
|---|---|
| [DPDP Act 2023](https://www.indiacode.nic.in/bitstream/123456789/22037/2/a2023-22.pdf) | Consent must be specific and as easy to withdraw as to give (s.6). The organisation must be able to prove it. Data must be erased on withdrawal unless a law requires keeping it (s.8(7)). Research and statistics can be exempt if no decision is made about a person (s.17(2)(b)). |
| [DPDP Rules 2025](https://dpdpa.com/DPDP_Rules_2025_English_only.pdf) | A standalone, itemised notice (r.3). Security, access control and logs (r.6). Breach notices to people and the Board without delay, and a full report in 72 hours (r.7). A year of data and logs (r.8(3)). Four ways to verify a parent (r.10). Grievances within 90 days and a nominee (r.14). Consent managers keep records for seven years and cannot read the data (First Schedule). |
| [DEPA for AI Training, MeitY draft](https://www.meity.gov.in/static/uploads/2026/10/02d8224e4cd6c8c29be5a5198e795158.pdf), October 2026 | Electronic contracts, secure data environments, differential privacy with a tracked budget, unchangeable logs, and tracing from a model's output back to data and contracts. |
| [RBI Account Aggregator directions](https://www.rbi.org.in/scripts/BS_ViewMasDirections.aspx?id=12936) | What a consent artefact contains, that it can be revoked, and that it can be "logged, audited and verified". |
| [RBI Digital Lending Directions 2025](https://www.rbi.org.in/scripts/BS_ViewMasDirections.aspx?id=12848) | Need-based collection with explicit consent and an audit trail, the right to refuse, revoke and delete, purpose stated at each stage, and storage in India (paras 12 to 14). |
| [ICMR ethical guidelines for AI in healthcare, 2023](https://www.icmr.gov.in/icmrobject/custom_data/pdf/Ethical-guidelines/Ethical_Guidelines_AI_Healthcare_2023.pdf) | Informed consent, removing a person's data on opt-out, bias testing, a human in the loop, audits, and ethics committee review. |
| CERT-In directions, 28 April 2022 ([government note](https://pib.gov.in/PressReleasePage.aspx?PRID=1820904), [law-firm summary](https://jdsupra.com/legalnews/everything-you-need-to-know-about-india-3138528)) | Report incidents within 6 hours, keep logs in India for 180 days, synchronise clocks. The numbers come from the summary, not the directions themselves. |
| [ABDM Health Data Management Policy](https://abdm.gov.in:8081/uploads/health_management_policy_bac9429a79.pdf) and [consent format](https://kiranma72.github.io/abdm-docs/3-milestone2/understanding-consents) | Consent fields for health records, withdrawal at any time, strict audit trail. |
| [MeitY consent management requirements](https://www.jsalaw.com/wp-content/uploads/2025/06/JSA-Prism-June-2025-consent-management.Final_.pdf) (law-firm summary, and [another](https://conventuslaw.com/report/india-analysis-of-the-business-requirement-document-for-consent-management-system/)) | Check consent before each use and log every check. Let people renew, change and narrow a consent. Remind them before it ends. Give grievances a reference and escalate them. Not binding. |
| [ISO/IEC TS 27560 in the W3C vocabulary](https://w3c-cg.github.io/dpv/guides/consent-27560.html) | A common format for consent records and receipts. The ISO text itself is paid, so we used this guide. |
| [W3C Bitstring Status List](https://www.w3.org/TR/vc-status-list/) | The idea behind our withdrawal list. |

**What is in force.** According to a [law firm's tracker](https://emergelegal.in/dpdp-act-tracker/), the
consent manager rules started on 13 November 2026, and the notice, security, breach, retention,
children's and rights rules start on 13 May 2027. No organisation has been named a Significant Data
Fiduciary yet. This project already follows the 2027 rules.

**An unsettled point.** Rule 8(3) asks for personal data to be kept for at least a year, and its
example keeps it even after a user deletes their account. Section 8(7) asks for erasure when consent
is withdrawn, unless a law requires keeping the data. We read these together as: stop using the data
at once, seal it for a year, then delete it. We found no official answer, so the period is a setting.

**An important point about DEPA.** The October 2026 draft says individual consent "is impractical at
this scale" for AI training, and relies on de-identified data and contracts. It mentions consent only
as something intermediaries "may be responsible for obtaining … where applicable", and sets out no way to
withdraw it. So per-person consent for training is stricter than DEPA requires. This project tests
whether it is really impractical. It uses DEPA's contract and privacy layers and adds consent under
them. The draft is still open for comment.

## Does this solve a real task?

Checked again on 28 December 2026, looking for reasons against it as well.

**For it.** A [guide for Indian companies](https://redacto.ai/blogs/dpdpa-ai-training-data) describes the
same problem: old exports became training sets, notices never mentioned training, and nobody can say
who is in which model. It advises a record for each training run with its consents and exclusions, and
retraining on a schedule. A [guide for banks](https://www.complydp.com/articles/dpdp-act-ai-regulation-consent-bfsi)
asks for each data feed to be mapped to a consent, with an evidence pack, before 13 May 2027.

**Against it.** The government's handbook calls individual consent
["impractical at this scale"](https://theprint.in/india/governance/govt-handbook-for-sharing-hospital-bank-data-to-train-ai-models-says-individual-consent-impractical/3089636/)
and prefers de-identified data under contracts. If that becomes the rule, many projects
will not need this. The Act itself says nothing about model weights, so rebuilding a model after a
withdrawal is careful practice, not a stated duty.

**Our view.** It is sensible where consent is the chosen legal ground and somebody will ask for
proof: a hospital study, a lender, a group of clinics. It is too much for data that is truly
anonymous. The first versions had one clear weakness: they helped only with models trained in this program, and most
teams already have their own tools. That is why Models was added.

**Why not only test the model from outside?** [Recent research](https://arxiv.org/pdf/2611.18658) fooled
tests of that kind about 97% of the time. So our proof follows the training steps, and
the attack under Proof is only an extra check.

## What already exists

| Project | What it does | What it leaves open |
|---|---|---|
| [iSPIRT depa-training](https://github.com/iSPIRT/depa-training) | The reference for DEPA: secure hardware rooms, signed contracts, private training. Much stronger isolation than ours. | Its page describes contracts between organisations, not individual consents. |
| [dpdp-data-rights-framework](https://github.com/koushikmohanbhat/dpdp-data-rights-framework) | Consent records, tokenised personal data, lineage and signed erasure certificates for AI agents. | Can flag a model for retraining, but describes no retraining or per-batch proof. |
| [consent-withdrawal-fl](https://github.com/WooyeongJang/consent-withdrawal-fl) | The closest match: a careful study of withdrawal in hospital federated learning, recorded on a blockchain. | Its page lists an open race between a withdrawal and accepting an update, and does not mention the privacy cost of retraining. |
| [OriginBlame](https://arxiv.org/html/2607.13037v2) | Traces training text back to its authors for removal. | Authorship, not consent. No proof of what the model was trained on. |
| [Verifiable Fine-Tuning](https://arxiv.org/html/2510.16830) | Zero-knowledge proof that training followed a committed dataset. Stronger than our receipts. | About 17 to 31 seconds of proving per step on a GPU server. No way to handle revocation. |
| [Verifiable and Provably Secure Unlearning](https://arxiv.org/html/2210.09126v3) | Proof that a deleted record is not in the training set. | Tested only on very small models. No consent or privacy accounting. |
| [Blockchain-enhanced unlearning](https://arxiv.org/pdf/2405.20776) | Logs unlearning requests on a ledger. | Works per client, not per person or batch. |
| [SISA](https://ar5iv.labs.arxiv.org/html/1912.03817) | Splitting a model into parts so that removal is cheaper. We use this idea. | No consent, evidence or differential privacy. |
| [Discrete Gaussian mechanism](https://arxiv.org/abs/2004.00010) | Privacy noise on whole numbers, which avoids the known weakness of ordinary floating-point noise. We use this idea. | A method, not a system. |
| [When Unlearning Jeopardizes Privacy](https://arxiv.org/pdf/2005.02205) | Shows that comparing a model before and after removal can expose the removed person. | A warning rather than a tool. It shaped our rebuild step. |

A [survey of verifiable AI pipelines](https://arxiv.org/html/2503.22573v1) names the same broken link:
the steps between raw data and training input are only partly verifiable.

## Is there an exact copy?

**We found none in what we could read.** That is not proof that none exists. The closest are below.
"Not mentioned" means the page we read does not say it, not that the product lacks it.

| | Tied to each person's consent | Every batch traceable | Removed from the trained model | Privacy budget | Data stays at each organisation | Person sets a use limit | Proof signed by an outside auditor |
|---|---|---|---|---|---|---|---|
| **ConsentTrace** | Yes | Yes | Yes, retrained | Yes | Yes | Yes | Yes |
| [Lethe](https://github.com/ilaigold/lethe) | Per customer, consent not mentioned | Signed receipt per training run | Yes, retrained | Not mentioned | No | Not mentioned | Certificate with its own checker, signer not stated |
| [consent-withdrawal-fl](https://github.com/WooyeongJang/consent-withdrawal-fl) | Yes | Blockchain record | Studied | Not mentioned | Yes | Not mentioned | Not mentioned |
| [depa-training](https://github.com/iSPIRT/depa-training) | No, contracts | Not mentioned | No | Yes | Secure hardware room | No | No |
| [Privy by IDfy](https://www.privybyidfy.com/products/consent-governance) | Yes | Not mentioned | Not mentioned | Not mentioned | Not mentioned | Not mentioned | Not mentioned |
| [Transcend](https://transcend.io/blog/ai-auditability-can-you-trace-your-training-data) | Yes, "do not train" choice | Per dataset | Not mentioned | Not mentioned | Not mentioned | Not mentioned | Not mentioned |
| [LLMConsent](https://dev.to/bassrehab/we-need-a-consent-layer-for-ai-and-im-trying-to-build-one-29ej) | Yes, a proposed standard | No | A flag, no method | No | No | No | No |
| [consent-pep](https://github.com/d4nish01/consent-pep) | Yes | No, it does not cover training | No | No | No | No | Signed receipts, hash-chained log |
| [ConsentML](https://github.com/KaranamLokesh/consentml) | Yes | Per training run | Lists the affected models, no retraining | No | No | No | Hash-chained log, own check |
| [FL-Net](https://arxiv.org/pdf/2609.20650) | No, each site approves | Per-patient logging | No | No | Yes | No | No |
| [Individualized DP-SGD](https://proceedings.neurips.cc/paper_files/paper/2023/file/3cbf627fa24fb6cb576e04e689b9428b-Paper-Conference.pdf) | A privacy level per person | No | No | Yes, per person | No | Privacy level, not a count | No, people must trust the trainer |

**Lethe is the nearest neighbour.** It is a hackathon project that also splits data into parts,
retrains only the affected part, and issues a deletion certificate with a separate checker. We
reached the same basic idea because both follow SISA. It fine-tunes a small language model, which we
do not. We add consent, several organisations, privacy noise, a budget and an outside auditor.

**The two next nearest.** consent-pep checks a signed consent before each use, refuses with a reason,
and passes a withdrawal on to processors. It is a service without a web page, and does not touch
training. ConsentML records which people were behind each model, and shows what a withdrawal affects
before you confirm it. It stops there: retraining is left to you.

**What the largest companies have achieved.** [BigID](https://bigid.com/blog/consent-for-ai/) advertises
consent rules for AI and handling of withdrawals. [One vendor's comparison](https://www.ethyca.com/guides/onetrust-alternatives) covers Transcend, Ethyca,
Ketch, Securiti, BigID, DataGrail and OneTrust. They find personal data across hundreds of systems and
serve companies far larger than this can. Neither page describes checking each person
in a training file, linking a model to the consents behind it, or a proof that an outsider can check.

**Read for V2, on 31 December 2026.**

- [RevokeGraph](https://devpost.com/software/revokegraph) (a hackathon entry of August 2026) is the closest new neighbour. It follows a
  withdrawal to the affected models, rebuilds the affected part, binds an approval to hashes, blocks a release on
  five checks and gives a receipt. We found
  no privacy budget, no training at separate organisations and no way for an outsider to recompute the model.
- [A fail-closed gate with signed, fresh evidence](https://arxiv.org/abs/2610.27672) and
  [AIBoMGen](https://arxiv.org/abs/2601.05703), which signs what a training run used. Both prove what happened in a
  run. Neither page describes a person's consent or its withdrawal.
- MLflow's registry and [OpenLineage](https://openlineage.io/) are what most teams already have. They record models and data
  sets, and have no notion of a person's consent. We connect to both instead of replacing them. Snowflake's model
  governance has approval by a second person, which we adopted.
- [Work on certified unlearning](https://arxiv.org/abs/2506.06985) supports our choice to retrain: it is slower than
  approximate removal, and exact.

**Paid platforms.** We read vendor and comparison pages for
[Redacto, OneTrust, Securiti, Privy, Consentin, TrustArc and Consently](https://redacto.ai/blogs/consent-management-platform-india),
and a second [comparison of DPDP tools](https://protectcomply.com/blog/best-dpdp-platform-in-india/).
They are far ahead in languages, scale, website banners, integrations and support. None of these
pages mentions tying a consent to an AI training batch, or retraining after a withdrawal. The pages
are partly marketing, and we did not try the products.

### What others had and we did not

| Seen in | Feature | Now here |
|---|---|---|
| ConsentML, paid platforms | Work on your own data and bring in earlier consents | Yes, from a settings file and CSV files. No direct database connection. |
| consent-pep, Redacto, Consentin | Tell other systems about a withdrawal, with follow-up | Yes, signed messages repeated until confirmed |
| ConsentML, BigID | Cover models made in other tools | Yes, clean the training file, watch the model, and give a day to train again |
| Privy, Consentin, consent-pep | Let other software ask if a consent is live | Yes, with a key per system |
| ConsentML | Show what a withdrawal affects before confirming | Yes, on the person's own page, in their language |
| ConsentML | A file per person to print | Yes, print or save as PDF |
| Consentin, Redacto, Consently | 22 or more languages | Partly. Three are included and others are added by file, after translation. |
| Redacto, Privy | Consent by a parent | No. Children are refused. |
| Paid platforms | Website banners, mobile kits, phone calls, finding data across a company | No. These are outside the goal of this project. |

Other things we read:

- [SuperTruth](https://supertruth.ai/blog/consent-revocation-what-happens-to-downstream-ai-models-when-consent-is-withdraw)
  says trained models keep the influence of withdrawn data, and calls removal in federated training
  an open problem.
- An [SCC Online article](https://scconline.com/blog/post/2026/06/27/right-to-digital-erasure-machine-unlearning-analysis)
  notes that people in India cannot check for themselves that a model forgot them. Our proof of
  removal is one answer.
- [ExecCert](https://arxiv.org/html/2610.02268) checks a model before release after an unlearning
  step, inside one organisation. It does not cover consent.
- [ERC-8356](https://eips.ethereum.org/EIPS/eip-8356) drafts revocable grants that include training.
  Use is self-reported.
- [VERIDP](https://eprint.iacr.org/2026/542) (PETS 2026, abstract read) proves with zero-knowledge proofs that
  each training step clipped and added noise correctly. That is stronger than our auditor in one way:
  nobody has to see the records. The abstract does not mention consent or withdrawal.
- ["Can AI be Consentful?"](https://arxiv.org/pdf/2507.01051) says consent to AI fades with time and
  should be adjustable. That supports renewal and use limits.

**Patents.** Dell's [US 12,688,454](https://patentsgazette.uspto.gov/week29/OG/html/1548-3/US12688454-20260721.html)
covers removing one person from a device-tuning model by keeping a second model trained without them.
We saw a summary of its first claim. It looks different from what we do, but we are not patent
lawyers. Ava Labs' [US 12,613,942](https://patents.google.com/patent/US12613942B2/en) covers training on a
blockchain: owners approve through a smart contract and are paid, and secure hardware certifies the
training. We use no blockchain, payment or secure hardware, and its claims as summarised to us say nothing about
withdrawal. Microsoft's US 12,339,995 ("Consent data pipeline architecture and operation", granted June 2025)
turns consent data into rules and enforces them in AI training by splitting the training data. The part we
could read does not mention tracing a batch to its consents or removing a person from a trained model.
The end of the text, with its claims, was cut off, so it needs a closer look. **Ask a patent attorney before selling this.**

We also saw only the titles of several older US patents on consent management in general, such as
11,928,241 and 12,353,596.

**Not read.** GitHub limited our page reader, so
[consent-managed-ai](https://github.com/likithkumarkillamsetty/consent-managed-ai) is not compared,
nor is a change to openmed named
["Record consent withdrawal across private rounds"](https://github.com/maziyarpanahi/openmed/pull/5863),
whose title is close to our subject. An
[article on blockchain patient consent](https://pmc.ncbi.nlm.nih.gov/articles/PMC13378124/) also did
not open. Check these before claiming to be first at anything.

How the rest was read: through a page reader that answers questions about each document, not line by
line. Some long papers were cut off near the end. The MeitY consent framework PDF would not open, so
its fields come from the [CDPI summary](https://docs.cdpi.dev/technical-notes/digital-ids-and-electronic-registries/electronic-signature-pki-and-trust-infra/econsent).

## Fair design

The consent form was checked against a list of [32 points on misleading consent designs](https://www.dpdpa.com/templates/dpdp-dark-pattern-free-consent-checklist.html).
Changed because of it: "no" is as large and as strong as "yes", the age question comes before any
details, no optional box is ticked in advance, and nothing stays in English on a Hindi or Tamil form.
Withdrawing takes one confirmation. Still open: trying the wording with real users.

The page for your own files follows [common advice on importing data](https://www.saasui.design/blog/saas-data-import-mapping-ux-patterns):
show samples, propose a meaning for each column, let people correct it from a list, and count the rows
that have a mistake.

## What this project adds

None of the pieces is new alone. In the projects we could read, we did not find these together:

1. **Each batch is tied to the individual consents behind it**, checked again at training time, and
   an outsider can recompute the final model from the signed updates.
2. **Order without trusting the trainer's clock.** Every withdrawal list signs the state of the
   training log, so ignoring a withdrawal and backdating the batch is detectable.
3. **Withdrawal takes effect before retraining.** The affected part stops answering and the rest
   continue.
4. **Rebuilding is charged to the privacy budget and uses new noise.** With the old noise, comparing
   the two models gives away the person who left. When the budget runs out, the part is dropped.
5. **The privacy cost of the audit trail is stated.** Batch lists show who was sampled, which weakens
   the usual privacy guarantee for whoever reads them. We report both numbers.
6. **A receipt for each person** shows their own batches and names nobody else.
7. **An auditor redoes every step without seeing names.** It opens the committed noise and masks, so a
   made-up update or an added person blocks the release. This does the job of a
   zero-knowledge proof at a small fraction of the cost, but needs an independent auditor.
8. **Each person sets how often training may use their record.** The limit is inside the signed
   consent. The provider counts, the auditor accepts a skipped person only if the limit was reached,
   and the person's own receipt shows the count. We found personal privacy levels in research, but
   no system where the person can check that theirs was kept.
9. **A proof of removal signed by the auditor.** It follows every step from the starting weights to
   today's model and confirms the person is in none. The trainer cannot leave out a step, because
   the chain would break.
10. **Renewal and change without losing the past.** A new version replaces the old one, later batches
    must use it, and a withdrawal reaches training done under every earlier version.
11. **A rebuild plan.** Before retraining, the dashboard shows the steps to repeat, the privacy it
    will use, and how long it can wait so that several withdrawals share one rebuild.

12. **Models from other tools under the same consents.** The training file is checked person by person, the
    result is signed, and a withdrawal reaches the model wherever it was trained. ConsentML also lists
    affected models. We add the clean file, the date, and a stop for the code that serves the model.

Added in V2: a **release passport**, a small signed file that travels with the model, names nobody, and
shows that everyone in it still agreed at a stated time; a **privacy ledger** across releases and projects; and field
rules whose change needs a second person. Approvals, signed model files and lineage exist elsewhere. What we did not
find is a passport tied to live consents. We measured the whole against a careful MLflow set-up, including where
we lose: [results](RESULTS.md#against-careful-use-of-ordinary-tools).

## Who it helps

- A hospital or lender can show a regulator which consents stand behind a model.
- A person can see how their data was used, and that withdrawing it changed the model.
- A model builder can keep serving through a withdrawal and knows what each rebuild costs.
