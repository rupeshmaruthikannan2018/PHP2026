"""A person's consent as a JSON-LD record that other programs can read.

It uses the fields of ISO/IEC TS 27560:2023 in the W3C Data Privacy Vocabulary, following the
community group's guide: https://w3c-cg.github.io/dpv/guides/consent-27560.html. Nobody has
certified it against the ISO text. Names under `ct:` are our own, because neither has them.
"""

from datetime import datetime, timezone


def _time(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def consent_record(receipt, now):
    """`receipt` is the personal receipt from `bundle.personal_receipt`."""
    contract, versions, revoked = receipt["contract"], receipt["versions"], receipt["revokedAt"]
    c, notice = receipt["consent"], receipt["notice"]
    contact = contract["rights"]["contact"]
    events = [{
        "@type": "dpv:ConsentGiven", "dct:date": _time(v["createdAt"]),
        "dct:identifier": v["consentId"], "dpv:isIndicatedBy": v["principal"]["ref"],
        "dct:valid": {"start": _time(v["permission"]["validFrom"]),
                      "end": _time(v["permission"]["expiresAt"])}} for v in versions]
    if revoked is not None:
        events.append({"@type": "dpv:ConsentWithdrawn", "dct:date": _time(revoked),
                       "dpv:isIndicatedBy": c["principal"]["ref"]})
    return {
        "@context": {"dpv": "https://w3id.org/dpv#", "dct": "http://purl.org/dc/terms/",
                     "ct": "urn:consenttrace:"},
        "@id": f"urn:consenttrace:{c['consentId']}", "@type": "dpv:ConsentRecord",
        "dct:conformsTo": "https://w3id.org/dpv/schema/dpv-27560#record",
        "dct:identifier": c["consentId"], "dct:issued": _time(now),
        "dpv:hasDataSubject": c["principal"]["ref"],
        "dpv:hasDataController": [{"dct:identifier": c["dataProvider"], "dpv:hasContact": contact},
                                  {"dct:identifier": c["dataConsumer"], "dpv:hasContact": contact}],
        "dpv:hasRecipient": contract["auditor"]["id"],
        "dpv:hasJurisdiction": "IN",
        "dpv:hasLegalBasis": "dpv:Consent",
        "dpv:hasNotice": {"@type": "dpv:ConsentNotice", "dct:identifier": c["notice"]["id"],
                          "dct:language": c["notice"]["language"], "dct:title": notice["title"],
                          "ct:sha256": c["notice"]["hash"]},
        "dpv:hasProcess": {
            "dpv:hasPurpose": {"dct:identifier": c["purpose"],
                               "dct:description": contract["purpose"]["text"]},
            "dpv:hasPersonalData": c["fields"],
            "dpv:hasStorageCondition": {
                "dpv:hasLocation": contract["dataLocation"],
                "dpv:hasDuration": f"until withdrawal or expiry, then sealed for "
                                   f"{contract['retention']['days']} days"},
            "ct:allowedUses": c["permission"]["uses"],
            "ct:maxTrainingSteps": c["permission"]["maxUses"]},
        "dpv:hasConsentControl": {"@type": "dpv:WithdrawConsent",
                                  "dct:description": "“Withdraw consent” on the person's page"},
        "dpv:hasConsentStatus": events,
        "ct:signedConsent": c}
