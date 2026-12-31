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

**Say that you stopped.** `POST /api/events` with `"stopped": true` says more than "I have the message". The
person then sees that you confirmed it. A system that does not confirm for three days is shown as failed.

**Compare your whole list now and then,** for example once a night. This also finds what was missed while a
system was off:

```
POST /api/stop-list   {"consents": ["<consent ID>", …]}
{"stop": {"<consent ID>": "withdrawn"}}
```

A system that is connected later hears of all earlier withdrawals at once.

**Ask the model for an estimate,** if you ticked that box when creating the key:

```
POST /api/predict   {"values": {"age": 70, "sex": "F"}}
{"type": "Answer", "score": 0.61, "release": 251, "models": {…}, "values": {…}, "sig": "…"}
```

It is refused with status 409 while the consents behind the model are not all in order. If only some
parts are paused, the others answer. Nothing you send is stored, but each call is in the access log.
An auditor can check an answer against the evidence:
`python consenttrace/verify.py audit.json.gz --trust trust.json --answer answer.json`

## Check training data from your own code

Tick "It trains its own models" when you create the key. Copy
[client.py](../consenttrace/client.py) next to your code: one file that needs no packages.

```python
check = ConsentCheck("http://127.0.0.1:8740", key)

keep, clearance = check.clear(data["patient_no"], "hospital-a", ["age", "sugar"])
model.fit(X.iloc[keep], y.iloc[keep])          # any tool
pickle.dump(model, open("risk.pkl", "wb"))
check.register("risk-model", clearance, "risk.pkl")

check.current("risk-model", "risk.pkl")        # before each use: raises when somebody left, or for another file
check.must_stop(my_consent_ids)                # the ones you must stop using, with the reason
```

`keep` holds the positions of the people you may train on now. Calling `clear` confirms that your model has the same
purpose as the consent, and keeps what the notice promised. For example, the usual notice says that
the data stays with its organisation. Fields that no consent covers are refused. People who set a limit on
training steps are left out, because nobody can count the steps of another tool.

`current` also raises when the program does not answer, so a broken connection is never taken for a yes.
Register again under the same name after training again. In other languages, call `POST /api/clear`,
`POST /api/model` and `GET /api/models?name=` as that file does. The signed clearance can be downloaded under Models
and checked with `verify.py`.

## Model registries and data catalogues

**MLflow.** Copy [client.py](../consenttrace/client.py) and [mlflow_link.py](../consenttrace/mlflow_link.py) next to your code:

```python
link = RegistryLink(check, MlflowClient())
link.attach("risk-model", version, check.register("risk-model", clearance, "risk.pkl"))
link.sync()                                    # every few minutes, from a timer
```

When someone in a version withdraws, `sync` marks it `consenttrace.state = stop` and takes its aliases away, so
`models:/risk-model@champion` no longer loads. If ConsentTrace does not answer, the version is marked `unknown`
and keeps its alias, because switching off on a network fault is your choice. **MLflow itself still lets
anyone load a version by its number.** Close that with its access rules, or call `check.current` before
use. Tested with MLflow 3.19 (`experiments/mlflow_check.py`).

**OpenLineage.** Proof, Files for an auditor, has a file with one event per trained part and synthetic set, for
a data catalogue. It holds batch fingerprints, the purpose and epsilon, and no person. The events fit the official
schema 2-0-2. They were not sent to a running catalogue.

**Passport.** `check.passport("risk-model")` gives a signed file to keep with the model. Because nobody here saw
the training, it says less than for a model trained here: who was cleared, for which file, and that nobody had left at that moment.

## Limits

Messages carry consent IDs only, never a name or a record. Confirming means the other system received
the message. It does not prove that it stopped using the data. Asking and
collecting work from the same computer, or from anywhere once the dashboard has a
[public address](../README.md#open-it-from-a-phone-or-another-computer). Being told works across the
network.
