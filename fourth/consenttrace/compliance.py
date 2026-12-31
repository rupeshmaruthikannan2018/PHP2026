"""What each rule asks for, what this run shows, and what the organisation must still do."""

from datetime import datetime, timedelta, timezone

from .notice import TEXT

IST = timezone(timedelta(hours=5, minutes=30))
MET, PART, YOURS = "Built in", "Partly", "Yours to do"


def rows(run):
    """[source, what it asks, status, evidence or what is left]"""
    co, c = run.coordinator, run.coordinator.contract
    counts, release = run.manager.counts(), co.last_release()
    desk, breaches = run.desk.requests(), run.desk.breaches()
    open_requests = sum(not r["answeredAt"] for r in desk)
    late = sum(r["late"] for r in desk)
    p, keep = c["privacy"], c["retention"]
    fair = release and release["fair"]
    sector = run.spec.get("sector", run.scenario)
    verdict = ("had no group large enough to compare" if not (release and release["groups"]) else "passed" if fair
               else "needs a look: the gap is wider than the contract allows")
    groups = " and ".join(c["fairness"]["groups"]) or "no group"
    systems, origin = run.systems.listing(), run.coordinator.store.get("meta", "origin", {})
    return [
        ["DPDP Act s.5, Rules r.3", "A clear, itemised notice on its own, with ways to withdraw, use rights and complain",
         MET, f"Shown before consent, in {' and '.join(', '.join(TEXT[c]['name'] for c in run.languages).rsplit(', ', 1))}. The exact text is kept and its hash is inside each consent. Have the wording reviewed, and add other languages your users need."],
        ["DPDP Act s.6(1), 6(4), 6(6)", "Specific consent, as easy to withdraw as to give",
         MET, f"{counts['given']} consents given (renewals count again), {counts['refused']} refusals recorded, {counts['withdrawn']} withdrawn. Checked again for every batch. People can also limit how many training steps use their record, and refuse synthetic data separately. Withdrawal takes two presses, fewer than giving consent, and stops use at once."],
        ["DPDP Act s.6(10)", "Be able to prove notice and consent",
         MET, "The audit file holds the signed consents and notices. Anyone can check it offline."],
        ["MeitY consent management requirements 2025 (not binding)", "Renew and change consents, remind before they end, reference numbers, escalate grievances",
         PART, f"{len(run.ending())} consents end within {run.choice('remindDays')} days, and each person sees a reminder on their page. A renewal shows the notice again. A grievance goes to the Data Protection Officer when two thirds of its time is used. Sending reminders by SMS or email is yours."],
        *([["DPDP Act s.5(2)", "For consents given earlier, send a fresh notice as soon as you can",
            PART, "These consents were brought in from your own files with the words shown at the time. Give each person their page link, where the full notice and all choices are ready. That the files are true is yours to vouch for."]]
          if origin.get("own") else []),
        ["DPDP Act s.6(6), s.8(7)(b)", "Make processors and other systems stop too when a consent is withdrawn",
         PART, f"{len(systems)} connected systems are told of each withdrawal, change and end, and {sum(s['waiting'] for s in systems)} messages wait for confirmation. Connecting every system that holds a copy is yours."],
        ["ISO/IEC TS 27560:2023", "Consent records and receipts in a common format",
         PART, "Each person's record downloads as JSON-LD in the W3C vocabulary, following its published guide. It was not checked against the ISO text or by a certifier."],
        ["DPDP Act s.6(9), Rules r.4 and First Schedule", "A registered consent manager, seven years of records, no access to the data",
         PART, "Records of consents, refusals, withdrawals and notices are kept and never deleted by the program. It never receives a record. Registration, a net worth of ₹2 crore and an Indian company are yours to arrange, or use a registered one."],
        ["DPDP Act s.8(2), s.10(2)(b), Rules r.13", "Contracts with processors, an independent data auditor, yearly assessment and audit",
         PART, "Every party signs the contract. An auditor with its own key redoes every step before release. You must appoint a real auditor, and s.10 applies only if the government names you a Significant Data Fiduciary."],
        ["DPDP Act s.8(3), s.12", "Accurate data, corrected on request",
         MET, "People can correct their values. New training uses the corrected record."],
        ["DPDP Act s.8(5), Rules r.6", "Encryption, access control, logs, backups, one year of logs",
         PART, f"Each record has its own key, each role has its own access list, and training logs are signed and chained. Every opening or change of a record is logged and kept for {keep.get('logDays', 365)} days. Links of colleagues end by themselves and can ask for a second step. Started with --lock, all stored data is encrypted under your password. Regular backups and key storage in hardware are yours."],
        ["DPDP Act s.8(6), Rules r.7", "Tell each affected person and the Board about a breach, with a full report in 72 hours",
         PART, f"{len(breaches)} recorded. The affected people are found, every notice is drafted and each deadline is tracked. People can read theirs on their own page. Sending the others is yours."],
        ["DPDP Act s.8(7), Rules r.8(3)", "Erase after withdrawal, but keep data and logs for one year for lawful demands",
         MET, (f"Withdrawn records leave training at once. A sealed copy is kept for {keep['days']} days, and only the retention officer can open it, for a written order that is logged. It is deleted on time without anyone asking, while the program runs. The rules do not say plainly how r.8(3) applies after withdrawal, so ask your lawyer to confirm."
               if keep["days"] else "This contract erases at once. Check that r.8(3) allows it.")],
        ["DPDP Act s.9, Rules r.10 to 12", "Verified consent of a parent for anyone under 18",
         MET, "Children are refused in this contract. The health exemption covers treating a child, not training AI. If a contract allows children, only the four checks in r.10 are accepted."
         if not c["children"]["allowed"] else "A child's consent needs a verified adult guardian, by one of the checks in r.10."],
        ["DPDP Act s.11, 13, 14, Rules r.14", "Access, grievances within 90 days, and a nominee",
         PART if late else MET, f"{len(desk)} requests, {open_requests} open, {late} late."],
        ["DPDP Act s.16, Rules r.13 and r.15", "Limits on sending data abroad",
         PART, f"The contract states the data location as {c['dataLocation']}. Records never leave the provider. Where the computers stand is yours to ensure."],
        ["DEPA for AI Training, MeitY draft 2026", "Electronic contract, secure environment, privacy budget, unchangeable log, checks before release",
         PART, f"All but the hardware: privacy budget {co.epsilon():.2f} of {p['epsilonCap']}, {len(co.log)} chained log entries. Secure hardware rooms are not included. The auditor's recomputation stands in for them, but it does not hide data from a provider's own staff."],
        ["CERT-In directions 2022", "Report incidents within 6 hours, keep logs for 180 days in India, synchronise clocks",
         PART, "The 6-hour deadline is tracked and a report is drafted. Sending it, clock synchronisation and server location are yours."],
        *([["ICMR AI ethics guidelines 2023", "Test for bias, keep humans in control, remove data on opt-out, ethics committee",
            PART, f"Scores are compared by {groups} at each release, and the last one {verdict}. Ethics approval and a doctor's final say are yours."]]
          if sector == "health" else
          [["RBI Digital Lending Directions 2025", "Need-based collection with explicit consent, revoke and delete, storage in India",
            PART, f"Only the contract's fields are kept. Scores are compared by {groups} at each release, and the last one {verdict}. The published privacy policy and storage in India are yours."],
           ["RBI Account Aggregator directions", "Standard consent with parties, purpose and dates, logged and revocable",
            PART, "The consent has these parts. Today's Account Aggregator network has no purpose for AI training, so it cannot carry this consent yet."]]
          if sector == "finance" else []),
    ]


def markdown(run):
    """A report for a compliance officer, with the outline of an impact assessment."""
    co, c = run.coordinator, run.coordinator.contract
    p, now = c["privacy"], datetime.fromtimestamp(run.clock(), IST).strftime("%d %B %Y, %H:%M IST")
    release = co.last_release() or {}
    lines = [
        f"# Compliance report: {c['title']}", "", f"Made on {now} from contract {c['id']}.", "",
        "This supports a review. It is not legal advice or a certificate.", "",
        "## Rule by rule", "", "| Rule | What it asks | Status | Evidence and what is left |",
        "|---|---|---|---|"]
    lines += ["| " + " | ".join(cell.replace("|", "/") for cell in r) + " |" for r in rows(run)]
    lines += [
        "", "## Draft data protection impact assessment", "",
        f"- **Purpose:** {c['purpose']['text']}.",
        f"- **Who:** {', '.join(x['id'] for x in c['providers'])} share data with {c['consumer']['id']}.",
        f"- **Data:** {', '.join(c['consentFields'])}.",
        "- **Legal basis:** consent for this purpose, section 6.",
        f"- **Kept:** in use until withdrawal or expiry, then sealed for {c['retention']['days']} days.",
        "", "| Risk to people | What reduces it | What remains |", "|---|---|---|",
        f"| The model reveals someone's data | Differential privacy, epsilon {co.epsilon():.2f} at delta {p['delta']} | A small, stated risk |",
        "| Use after withdrawal | Checked for every batch, and affected parts stop at once | Copies outside this system |",
        "| A provider cheats | An independent auditor redoes every step | The auditor and provider working together |",
        "| Unfair results for a group | Scores compared at each release: "
        + (", ".join(f"{k} {v}" for k, v in release.get("groups", {}).items()) or "none yet")
        + " | Groups that were not measured |",
        "| A decision made by the model alone | None in this program | Keep a person responsible for each decision |",
        "| Names left in notes | Notes are discarded after one number is taken | Mistakes in the source system |",
        "", "To complete: consultation with affected people, sign-off by the Data Protection Officer, review date.", ""]
    return "\n".join(lines)
