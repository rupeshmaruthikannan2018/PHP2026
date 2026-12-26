# Connect another system

A hospital or bank often has other software that acts on the same consent. Under Duties, Connected
systems, create a key for it. The key can only do what is below.

**Ask whether a consent is live**

```
GET /api/status?consent=<consent ID>        header X-Token: <key>
{"consentId": "…", "live": false, "why": "withdrawn", …}
```

`consentId` in the answer is the newest version, so an old ID keeps working after a renewal. `why` is
`withdrawn`, `ended` or `unknown`.

**Collect what changed, then confirm it**

```
GET  /api/events                             header X-Token: <key>
{"events": [{"id": "…", "kind": "withdrawn", "consentId": "…", "at": 1798140000.0}]}

POST /api/events   {"events": ["<event id>"]}
```

| `kind` | What to do |
|---|---|
| `withdrawn`, `ended` | Stop using the data |
| `changed` | Ask for the new status |
| `ending` | The consent ends soon. Send the person a reminder |
| `answered` | Their request has an answer. Tell them to open their page |
| `breach` | A breach notice was released to them. Tell them to open their page |

This program holds no phone numbers or addresses. Your system knows them, so it can send the SMS or
e-mail. An event stays in the list until it is confirmed, and the
dashboard shows how long it has waited.

**Or be told.** Give an `https://` address when you create the key. The program posts the same
`{"events": […]}` there within seconds. Any 2xx answer confirms them. Otherwise it tries again every
minute. Redirects are not followed. Check that the message is really ours:

```python
expected = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
ok = hmac.compare_digest(expected, headers["X-Signature"])
```

The same event can arrive twice, so use its `id` to skip repeats.

**Ask the model for an estimate,** if you ticked that box when creating the key:

```
POST /api/predict   {"values": {"age": 70, "sex": "F"}}
{"type": "Answer", "score": 0.61, "release": 251, "models": {…}, "values": {…}, "sig": "…"}
```

It is refused with status 409 while the consents behind the model are not all in order. If only some
parts are paused, the others answer. Nothing you send is stored, but each call is in the access log.
An auditor can check an answer against the evidence:
`python consenttrace/verify.py audit.json.gz --trust trust.json --answer answer.json`

Messages carry consent IDs only, never a name or a record. Confirming means the other system received
the message. It does not prove that it stopped using the data. Asking and
collecting work from the same computer, or from anywhere once the dashboard has a
[public address](../README.md#open-it-from-a-phone-or-another-computer). Being told works across the
network.
