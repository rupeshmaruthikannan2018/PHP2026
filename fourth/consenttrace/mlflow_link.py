"""Keep an MLflow model registry in step with ConsentTrace. One file: copy it next to client.py.

    link = RegistryLink(ConsentCheck("http://127.0.0.1:8740", key), MlflowClient())
    link.attach("risk-model", version, check.register("risk-model", clearance, "risk.pkl"))
    link.sync()                                          # every few minutes, from a timer

A version whose people have withdrawn loses its aliases, so `models:/risk-model@champion` stops
loading it. MLflow still lets anybody load a version by its number: close that in MLflow's own access
rules, or call `check.current(...)` before each use.
"""

import time

MODEL, WHICH, STATE, AT, TAKEN = "consenttrace.model", "consenttrace.registration", "consenttrace.state", "consenttrace.checked_at", "consenttrace.aliases_removed"


class RegistryLink:
    def __init__(self, check, client):
        self.check, self.client = check, client

    def attach(self, registered, version, watched):
        """This registered version is the model that check.register() gave back as `watched`."""
        self.client.set_model_version_tag(registered, str(version), MODEL, watched["name"])
        self.client.set_model_version_tag(registered, str(version), WHICH, watched["id"])

    def sync(self):
        """Mark every attached version, and take the aliases off those that must stop. Returns what each one is.

        Without an answer a version is marked `unknown` and keeps its alias. The caller decides whether
        that is good enough, because switching off on every network fault is a decision too.
        """
        found = {}
        for v in self.client.search_model_versions():
            version = self.client.get_model_version(v.name, v.version)
            name = version.tags.get(MODEL)
            if name is None:
                continue
            state = self.check.state(name, version.tags.get(WHICH))
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self.client.set_model_version_tag(v.name, v.version, STATE, state)
            self.client.set_model_version_tag(v.name, v.version, AT, now)
            if state == "stop":
                aliases = [a for a, at in self.client.get_registered_model(v.name).aliases.items() if str(at) == str(v.version)]
                for alias in aliases:
                    self.client.delete_registered_model_alias(v.name, alias)
                if aliases:
                    self.client.set_model_version_tag(v.name, v.version, TAKEN, ",".join(aliases))
            found[f"{v.name}/{v.version}"] = state
        return found
