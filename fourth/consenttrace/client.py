"""Use ConsentTrace from your own training code. One file, no packages: copy it where you need it.

    check = ConsentCheck("http://127.0.0.1:8740", key)      # a system key that may check training data
    keep, clearance = check.clear(numbers, "clinic-a", fields)
    model.fit(X[keep], y[keep])
    check.register("risk-model", clearance, "model.pkl")
    ...
    check.current("risk-model", "model.pkl")                # before each use: raises when somebody left
"""

import hashlib
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request


class ConsentProblem(Exception):
    pass


def _fingerprint(file):
    with open(file, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class ConsentCheck:
    def __init__(self, url, key, ca=None):
        self.url, self._key = url.rstrip("/"), key
        self._tls = ssl.create_default_context(cafile=ca)

    def _call(self, path, body=None):
        request = urllib.request.Request(self.url + path, None if body is None else json.dumps(body).encode(),
                                         {"X-Token": self._key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=300, context=self._tls) as reply:
                return json.loads(reply.read())
        except urllib.error.HTTPError as error:
            raise ConsentProblem(json.loads(error.read()).get("error", str(error))) from error
        except OSError as error:  # no answer is not a yes
            raise ConsentProblem(f"ConsentTrace did not answer: {error}") from error

    def clear(self, people, organisation=None, fields=()):
        """(positions of the people you may train on now, clearance ID).

        `people` are the organisation's own numbers, or consent IDs without an organisation. `fields` are
        your column names. By calling this you confirm that the model has the project's purpose.
        """
        out = self._call("/api/clear", {"people": [str(p) for p in people], "provider": organisation,
                                        "fields": list(fields), "sameTerms": True})
        if out["notCovered"]:
            raise ConsentProblem(f"no consent covers these fields: {', '.join(out['notCovered'])}")
        return out["keep"], out["clearance"]["id"]

    def register(self, name, clearance, file=None):
        """Watch a model that was trained on the cleared people. The same name replaces the one before."""
        return self._call("/api/model", {"name": name, "clearance": clearance, "file": _fingerprint(file) if file else ""})

    def must_stop(self, consents):
        """Of the consent IDs you hold, the ones you must stop using: {ID: why}. Compare your whole list now and then."""
        return self._call("/api/stop-list", {"consents": list(consents)})["stop"]

    def state(self, name, registration=None):
        """One word for a registry: `current`, `stop`, or `unknown` when nobody can say now.

        `registration` is the ID that register() gave, so a model that was replaced since says `stop`."""
        try:
            found = self._call("/api/models?" + urllib.parse.urlencode({"name": name}))
        except ConsentProblem as problem:
            return "stop" if "no such model" in str(problem) else "unknown"
        return "current" if found["current"] and registration in (None, found["id"]) else "stop"

    def passport(self, name):
        """A signed statement to keep next to the model file. verify.py checks it offline."""
        return self._call("/api/passport?" + urllib.parse.urlencode({"name": name}))

    def current(self, name, file=None):
        """The model's state. Raises when it must be trained again, or when nobody can say.

        Give the model `file` too, so that another file under the same name is refused.
        """
        state = self._call("/api/models?" + urllib.parse.urlencode({"name": name}))
        if file and _fingerprint(file) != state["file"]:
            raise ConsentProblem(f"{file} is not the file that was registered as {name}")
        if state["held"]:
            raise ConsentProblem("the project was restored from a backup and waits for a person's confirmation")
        if not state["current"]:
            raise ConsentProblem(f"{state['gone']} people in {name} have withdrawn. Train it again without them")
        return state
