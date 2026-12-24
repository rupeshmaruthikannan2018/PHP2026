# Rules, related work and the gap

Researched on 24 December 2026.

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
| [MeitY consent management requirements](https://www.jsalaw.com/wp-content/uploads/2025/06/JSA-Prism-June-2025-consent-management.Final_.pdf) (law-firm summary) | Check consent before each use and log every check. Not binding. |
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

How these were read: through a page reader that answers questions about each document, not
line by line. Four long papers were cut off near the end. The MeitY consent framework PDF would not
open, so its fields come from the [CDPI summary](https://docs.cdpi.dev/technical-notes/digital-ids-and-electronic-registries/electronic-signature-pki-and-trust-infra/econsent).
Two GitHub projects with similar aims could not be opened and are **not** compared:
[consent-managed-ai](https://github.com/likithkumarkillamsetty/consent-managed-ai) and
[consent-pep](https://github.com/d4nish01/consent-pep). Check them before claiming to be first at
anything.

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
   made-up update, an added person or a quietly dropped one blocks the release. This does the job of a
   zero-knowledge proof at a small fraction of the cost, but needs an independent auditor.

## Who it helps

- A hospital or lender can show a regulator which consents stand behind a model.
- A person can see how their data was used, and that withdrawing it changed the model.
- A model builder can keep serving through a withdrawal and knows what each rebuild costs.
