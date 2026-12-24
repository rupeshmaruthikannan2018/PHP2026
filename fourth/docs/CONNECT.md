# Connect another system

A hospital or bank often has other software that acts on the same consent. Under Duties, Connected
systems, create a key for it. The key can only do the three things below.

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

`kind` is `withdrawn`, `changed` or `ended`. An event stays in the list until it is confirmed, and the
dashboard shows how long it has waited.

**Or be told.** Give an `https://` address when you create the key. The program posts the same
`{"events": […]}` there within seconds. Any 2xx answer confirms them. Otherwise it tries again every
minute. Redirects are not followed. Check that the message is really ours:

```python
expected = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
ok = hmac.compare_digest(expected, headers["X-Signature"])
```

The same event can arrive twice, so use its `id` to skip repeats.

Messages carry consent IDs only, never a name or a record. Confirming means the other system received
the message. It does not prove that it stopped using the data. Asking and
collecting work from the same computer, or from anywhere once the dashboard has a
[public address](../README.md#open-it-from-a-phone-or-another-computer). Being told works across the
network.
