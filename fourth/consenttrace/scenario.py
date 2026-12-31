"""Sets up a complete run: the parties, their contract, the consents and the data."""

import csv
import json
import random
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import settings
from .auditor import Auditor
from .bundle import step_key, trust_file
from .consent import TRAINING_PURPOSE, ConsentManager, is_revoked
from .contract import sign_contract
from .coordinator import Coordinator, Offline, TrainingError
from .crypto import digest, sha, verify
from .custodian import Custodian
from .demo_data import SCENARIOS, load_rows, make_identity, make_note
from .elsewhere import Elsewhere
from .notice import TEXT, build_notice
from .policy import Policy
from .project import outside, shown_notice
from .project import rows as own_rows
from .provider import Provider, valid_value
from .remote import LocalParty, Remote, role_signer
from .rights import RightsDesk
from .staff import Staff
from .store import Hold, Store
from .systems import Systems

DAY = 86400
IST = timezone(timedelta(hours=5, minutes=30))
CONTRACT_VERSION = "3.0"

DEFAULTS = {
    "model": {"kind": "logistic"},
    "training": {"shards": 4, "rounds": 60, "learningRate": 2.0, "l2": 0.0005,
                 "fixedPoint": 1024, "minProviders": 2},
    "privacy": {"unit": "one person's consent at one provider", "clip": 1.0,
                "noiseMultiplier": 4.0, "sampleRate": 0.1, "delta": 1e-5, "epsilonCap": 3.0},
    "synthetic": {"bins": 12, "rows": 2000, "noiseMultiplier": 8.0},
    "consent": {"maxListAgeSeconds": 300, "clockSkewSeconds": 2, "rebuildWithinDays": 30,
                "days": 365, "remindDays": 30,
                # A consent that ran out: "leave" keeps it out of every new release, "stay" does not.
                "afterExpiry": "leave",
                # what a person can pick on the consent form, besides no limit
                "useLimits": list(settings.DEFAULT_LIMITS)},
    # Rule 8(3) of the DPDP Rules: keep data and logs for a year. Zero days means erase at once.
    "retention": {"days": 365, "logDays": 365, "basis": "DPDP Rules 2025, rule 8(3)"},
    "release": {"approval": False},
    # Section 9 of the Act. The health exemption covers a child's treatment, not AI training.
    "children": {"allowed": False},
    "rights": {"answerWithinDays": 90, "contact": "privacy-officer@example.com"},
    "fairness": {"minPeople": 40, "maxGap": 0.1},
    "dataLocation": "India",
}
# A small network has far more weights than the logistic model, so it needs bigger batches.
NETWORK = {"model": settings.MODELS["network"],
           "training": {"learningRate": 1.5}}

KINDS = {"consent-manager": "manager", "data-auditor": "auditor"}


class NotPossible(Exception):
    pass


class Run:
    """One project on disk. Every party keeps its own store.

    With `separate`, the consent manager and each provider run as their own process and are
    reached only by signed messages. `parties` instead points to ones on other computers:
    {name: {"url": ..., "key": ..., "ca": ...}}.
    """

    def __init__(self, folder, scenario, clock=time.time, separate=False, parties=None):
        self.scenario = scenario
        self.spec = SCENARIOS[scenario]
        self.folder = Path(folder) / scenario
        self.folder.mkdir(parents=True, exist_ok=True)
        self.hold = Hold(Path(folder) / f"{scenario}.lock")
        self.clock = lambda: round(clock(), 3)
        self.stores, self.processes = {}, {}
        self._recovered, self._recorded = False, None
        self.coordinator = Coordinator(self.spec["consumer"], self._store("consumer"), self.clock)
        self._hold_if_restored()
        self.custodian = Custodian(self._store("retention-officer"), self.clock)
        self.desk = RightsDesk(self._store("rights-desk"), self.clock)
        self.systems = Systems(self.desk.store, self.clock)
        self.staff = Staff(self.desk.store, self.clock)
        self.policy = Policy(self.coordinator, self.desk, self.clock)
        self.elsewhere = Elsewhere(self)
        if separate or parties:
            try:
                self._join(parties)
            except BaseException:
                self.close()
                raise
        else:
            self.manager = ConsentManager(
                "consent-manager", self._store("consent-manager"), self.clock)
            self.providers = [Provider(n, self._store(n), self.clock)
                              for n in self.spec["providers"]]
            self.auditor = Auditor("data-auditor", self._store("data-auditor"), self.clock)
            self.auditor.reach = lambda name, key: self.provider(name)
            self.coordinator.connect(self.manager, self.providers, self.auditor)

    def _store(self, name):
        self.stores[name] = Store(self.folder / f"{name}.db")
        return self.stores[name]

    def _join(self, parties):
        store = self._store("operator")
        signers = {"trainer": self.coordinator.signer, **{r: role_signer(store, r) for r in ("evidence", "desk", "officer")}}
        self.peers, self.directory = self.folder / "peers.json", self.folder / "providers.json"
        peers = {r: s.public for r, s in signers.items()}
        self._where = {}
        missing = [n for n in ["data-auditor", "consent-manager", *self.spec["providers"]] if parties and n not in parties]
        if missing:
            raise NotPossible(f"the file with the other computers does not name {', '.join(missing)}")
        for name in ["data-auditor", "consent-manager", *self.spec["providers"]]:
            kind = KINDS.get(name, "provider")
            self.peers.write_text(json.dumps(peers), encoding="utf-8")
            if parties:
                self._where[name] = (kind, parties[name]["url"], parties[name]["key"],
                                     parties[name].get("ca"))
            else:
                self.start_party(name)
            if kind == "auditor":
                peers["auditor"] = self._where[name][2]  # so providers open records only to it
        self._check_keys()
        self.directory.write_text(json.dumps(
            {n: {"url": self._where[n][1], "ca": self._where[n][3]} for n in self.spec["providers"]}),
            encoding="utf-8")

        def reach(name, roles):
            kind, url, key, ca = self._where[name]
            return Remote(kind, name, url, key, {r: signers[r] for r in roles}, ca)

        names = self.spec["providers"]
        self.manager = reach("consent-manager", ("evidence", "desk"))
        self.providers = [reach(n, ("evidence", "desk", "officer")) for n in names]
        self.auditor = reach("data-auditor", ("trainer", "evidence", "desk"))
        self.coordinator.connect(reach("consent-manager", ("trainer",)),
                                 [reach(n, ("trainer",)) for n in names], self.auditor)

    def start_party(self, name):
        kind = KINDS.get(name, "provider")
        port = self.processes[name].port if name in self.processes else 0  # keep its address
        party = LocalParty(kind, name, self.folder / f"{name}.db", self.peers, port,
                           self.directory if kind == "auditor" else None)
        self.processes[name] = party
        self._where[name] = (kind, party.url, party.key, None)

    def _check_keys(self):
        """After a restart, every party must still hold the key named in the contract."""
        contract = self.coordinator.contract
        if contract:
            keys = {p["id"]: p["key"] for p in contract["providers"]}
            keys["consent-manager"] = contract["consentManager"]["key"]
            keys["data-auditor"] = contract["auditor"]["key"]
            for name, (_, _, key, _) in self._where.items():
                if keys[name] != key:
                    raise NotPossible(f"{name} no longer has the key in the contract")

    def close(self):
        for party in self.processes.values():
            party.stop()
        for store in self.stores.values():
            store.close()
        self.hold.release()

    @property
    def languages(self):
        """Those that have both the general wording and this project's own."""
        return [code for code in TEXT if all(
            code in self.spec[k] for k in ("purposeText", "fieldText", "useText"))]

    def check_project(self):
        """A project whose terms changed needs new consents, so it cannot carry on under this name."""
        c, s = self.coordinator.contract, self.spec
        if c and (c["features"], c["label"], c["purpose"]["text"], c["consumer"]["id"],
                  [p["id"] for p in c["providers"]]) != (
                s["features"], s["label"], s["purpose"], s["consumer"], s["providers"]) or (
                    not settings.kept(c, s.get("settings", {})) or c.get("masks", []) != s.get("masks", [])):
            raise NotPossible("project.json changed after the contract was signed. "
                              "People agreed to the old terms, so give the new ones a new name")

    @property
    def ready(self):
        return self.coordinator.last_release() is not None

    def provider(self, name):
        return next(p for p in self.providers if p.name == name)

    def choice(self, name):
        """One of the contract's consent terms. Contracts signed before these were terms had the defaults."""
        return self.coordinator.contract["consent"].get(name, DEFAULTS["consent"][name])

    def child(self, values):
        """Is this person under 18, by the age field the project names?"""
        age = values.get(self.spec.get("ageField"))
        return age is not None and age < 18

    def fresh_list(self):
        """The current withdrawal list, signed again if it is getting old."""
        head, bits = self.manager.latest()
        if self.clock() - head["issuedAt"] > self.coordinator.contract["consent"][
                "maxListAgeSeconds"] / 2:
            self.manager.publish()
            head, bits = self.manager.latest()
        return head, bits

    # --- Setting up

    def terms(self, people, overrides=None):
        s, parts = self.spec, DEFAULTS
        chosen = settings.overrides(s.get("settings", {}), people) if "files" in s else {}
        for layer in (chosen, overrides or {}):
            parts = {k: {**v, **layer.get(k, {})} if isinstance(v, dict) else layer.get(k, v)
                     for k, v in parts.items()}
        # Set from the agreed size of the project, not from a count of the data.
        parts["training"].setdefault("lotSize", round(
            people * 0.7 * parts["privacy"]["sampleRate"] / parts["training"]["shards"], 3))
        parts["retention"]["officerKey"] = self.custodian.public
        parts["fairness"]["groups"] = s["groups"]
        parts["rights"]["contact"] = s.get("contact", parts["rights"]["contact"])
        fields = [f["name"] for f in s["features"]] + [s["label"]["name"], "note"]
        settings.affordable(parts)
        return {
            "type": "ElectronicContract", "version": CONTRACT_VERSION,
            "id": f"{self.scenario}-{secrets.token_hex(4)}", "createdAt": self.clock(),
            "title": s["title"],
            "purpose": {"code": TRAINING_PURPOSE, "text": s["purpose"]},
            "consumer": {"id": s["consumer"], "key": self.coordinator.signer.public},
            "providers": [p.identity() for p in self.providers],
            "consentManager": {"id": "consent-manager", "key": self.manager.public},
            "auditor": {"id": self.auditor.name, "key": self.auditor.public},
            "features": s["features"], "label": s["label"], "consentFields": sorted(fields),
            **({"masks": s["masks"]} if s.get("masks") else {}), **parts,
        }

    def set_up(self, limit=None, overrides=None, seed=7):
        """Sign the contract, collect consents, and ingest. Returns where the rows came from."""
        own = "files" in self.spec
        if own:
            rows = own_rows(self.spec, self.clock())
            rows = rows[::max(1, len(rows) // limit)][:limit] if limit else rows
            wild = outside(self.spec, rows)
            origin = "your own files" + (
                f". {wild} values lie outside min and max, and count as the limit. Please check them" if wild else "")
        else:
            rows, origin = load_rows(self.scenario, limit, seed)
        contract = self._sign(self.terms(len(rows), overrides))
        for provider in self.providers:
            provider.accept(contract)
        self.manager.publish()
        self.coordinator.start(contract)
        if own:
            self._ingest_own(rows, contract)
        else:
            self._ingest(rows, contract, random.Random(seed))
        self.coordinator.store.put("meta", "origin", {"rows": origin, "people": len(rows), "own": own})
        self._count_in()
        return origin

    def _sign(self, terms):
        contract = sign_contract(terms, {self.spec["consumer"]: self.coordinator.signer})
        for party in [self.auditor, *self.providers]:
            contract["signatures"][party.name] = party.sign_terms(terms)
        return contract

    def notice(self, provider, language):
        contract = self.coordinator.contract
        until = datetime.fromtimestamp(self.clock() + self.choice("days") * DAY, IST)
        return build_notice(self.spec, contract, provider, language, until.strftime("%d-%m-%Y"))

    def _ingest_own(self, rows, contract):
        """Take in people from the project's own files, with the consents they gave earlier."""
        notices, requests, slots = {}, [], []
        for row in rows:
            given = row["consent"]
            if given is None:
                continue  # refused at the provider for want of a consent
            key = row["provider"], given["language"]
            if key not in notices:
                notices[key] = self.manager.add_notice(shown_notice(self.spec, *key))
            requests.append({
                "provider": row["provider"], "consumer": contract["consumer"]["id"],
                "principal": secrets.token_hex(16), "purpose": TRAINING_PURPOSE,
                "fields": contract["consentFields"], "created_at": given["created_at"],
                "expires_at": given["expires_at"], "notice": notices[key], "adult": given["adult"],
                "max_uses": given["max_uses"], "uses": self._uses(given["synthetic"]),
                "source": "imported"})
            slots.append(row)
        for row, consent in zip(slots, self.manager.issue_many(requests)):
            row["consent"] = consent
        self._joining([r["consent"] for r in slots])
        head, bits = self.manager.latest()
        for provider in self.providers:
            mine = [r for r in rows if r["provider"] == provider.name]
            if not mine:
                continue
            provider.ingest([{k: r[k] for k in ("identity", "record", "note", "consent")}
                             for r in mine], head, bits)
            self._write_ids(provider, mine)
        self._joining([])

    def _count_in(self):
        self.coordinator.store.put("meta", "countedIn", self._admitted())

    def _admitted(self):
        return sum(len(p.consent_ids()) for p in self.providers)

    def joined(self, admitted):
        """How many people came in since everyone was last trained on."""
        counted = self.coordinator.store.get("meta", "countedIn")
        if counted is None:  # data from before this was counted
            self._count_in()
            return 0
        return max(0, admitted - counted)

    def add_people(self, provider, file):
        """Take in one more file for one provider. Returns (let in, refused)."""
        if "files" not in self.spec:
            raise NotPossible("people can be added by file only in your own project")
        if provider not in self.spec["providers"]:
            raise NotPossible(f"{provider} is not a provider in this project")
        rows = own_rows(self.spec, self.clock(), {provider: file})
        known = {}
        with open(self._ids(provider), newline="", encoding="utf-8") as f:
            for line in csv.DictReader(f):
                if line.get("person_id") and line["taken_in"] == "yes":
                    known[line["person_id"]] = line["consent_id"]
        for row in rows:
            old = known.get(row["person"]) if row["consent"] else None
            if old and self.consent_status(old)["live"]:
                raise NotPossible(f"{row['file']} line {row['line']}: {row['person']} already has a live consent")
        before = self._admitted()
        self.fresh_list()
        self._ingest_own(rows, self.coordinator.contract)
        taken = self._admitted() - before
        return taken, len(rows) - taken

    def known_as(self, number):
        """Today's consents of whoever has this number in an organisation's own files."""
        found = (self.numbers(p).get(number.lower()) for p in self.spec["providers"])
        return {self.consent_status(consent_id)["consentId"] for consent_id, let_in in filter(None, found) if let_in}

    def numbers(self, provider):
        """{an organisation's own number: (consent ID, was it let in)}. Whoever came back has the newer one."""
        if not self._ids(provider).exists():
            return {}
        with open(self._ids(provider), newline="", encoding="utf-8") as f:
            return {line["person_id"].lower(): (line["consent_id"], line["taken_in"] == "yes")
                    for line in csv.DictReader(f) if line.get("person_id")}

    def _ids(self, provider):
        return self.folder / "consent-ids" / f"{provider}.csv"

    def _write_ids(self, provider, rows):
        """For the provider alone: which consent belongs to which line of its own file."""
        path, kept = self._ids(provider.name), set(provider.consent_ids())
        path.parent.mkdir(exist_ok=True)
        new = not path.exists()
        with open(path, "a", newline="", encoding="utf-8") as f:
            out = csv.writer(f)
            if new:
                out.writerow(["file", "line", "person_id", "consent_id", "taken_in"])
            out.writerows([r["file"], r["line"], r["person"], c["consentId"], "yes" if c["consentId"] in kept else "no"]
                          for r in rows if (c := r["consent"]))

    def _ingest(self, rows, contract, rng):
        now = self.clock()
        requests, slots, revoke = [], [], []
        choices = random.Random(1)  # separate, so the other draws stay the same
        notices = {(p.name, lang): self.manager.add_notice(self.notice(p.name, lang))
                   for p in self.providers for lang in self.languages}
        intake = {p.name: [] for p in self.providers}
        for i, record in enumerate(rows):
            person = make_identity(rng)
            name = self.providers[i % len(self.providers)].name
            row = {"identity": person, "record": record, "consent": None,
                   "note": make_note(self.spec, record, person, rng)}
            intake[name].append(row)
            kind = rng.random()
            if kind < 0.04:
                continue  # never asked, or said no
            request = {
                "provider": name, "consumer": contract["consumer"]["id"],
                "principal": secrets.token_hex(16), "purpose": TRAINING_PURPOSE,
                "fields": contract["consentFields"], "created_at": now - DAY,
                "expires_at": now + self.choice("days") * DAY,
                "notice": notices[name, rng.choice(self.languages)], "adult": not self.child(record),
                **self._demo_choices(choices, now)}
            if kind < 0.08:
                request["purpose"] = self.spec["otherPurpose"]
            elif kind < 0.11:
                request["fields"] = contract["consentFields"][1:]
            elif kind < 0.13:
                request["expires_at"] = now - 60
            elif kind < 0.15:
                revoke.append(len(requests))
            requests.append(request)
            slots.append(row)
        consents = self.manager.issue_many(requests)
        for row, consent in zip(slots, consents):
            row["consent"] = consent
        self.manager.revoke([consents[i]["consentId"] for i in revoke])
        head, bits = self.manager.latest()
        for provider in self.providers:
            provider.ingest(intake[provider.name], head, bits)

    def _demo_choices(self, rng, now):
        """Give some invented people a use limit, no synthetic use, or a consent ending soon."""
        out, pick = {}, rng.random()
        if pick < 0.2:
            limits = self.choice("useLimits")[::-1]
            out["max_uses"] = limits[int(pick / 0.2 * len(limits))]
        if rng.random() < 0.1:
            out["uses"] = ("federated",)
        if rng.random() < 0.02:
            out["expires_at"] = now + rng.randint(5, 25) * DAY
        return out

    # --- What people can do

    def _joining(self, consents):
        """Remember consents whose records are not yet with their provider."""
        self.desk.store.put("meta", "joining", [[c["dataProvider"], c["consentId"]] for c in consents])

    def recover(self):
        """After a sudden stop: finish withdrawals and intake that were cut off."""
        store = self.desk.store
        half = store.get("meta", "joining", [])
        if half:  # a consent with no record helps nobody
            held = {c for p in self.providers for c in p.consent_ids()}
            self.manager.revoke([c for _, c in half if c not in held])
            self._joining([])
        cut = [*store.get("meta", "withdrawing", []), *store.all("withdrawing")]  # the first is how it was kept before
        if cut:
            self.manager.revoke(cut)
            self._told(cut)
            store.put("meta", "withdrawing", [])
        self.coordinator.recover()
        self._recovered = True

    def enrol(self, provider, language, agree, values, name, note, adult, max_uses=None,
              synthetic=True):
        """One person's answer to the notice. Returns the consent ID, or None if they said no."""
        contract = self.coordinator.contract
        known = {p.name for p in self.providers}
        if provider not in known or language not in self.languages or not name.strip():
            raise NotPossible("please fill in every field")
        self._check_limit(max_uses)
        shown = self.manager.add_notice(self.notice(provider, language))
        if not agree:
            self.manager.refuse(provider, shown)
            return None
        if not adult:
            raise NotPossible("only adults can take part in this project")
        for f in [*contract["features"], contract["label"]]:
            if "fromNote" not in f and not valid_value(values.get(f["name"]), f):
                raise NotPossible(f"please check the value for {f['name']}")
        if self.child(values):
            raise NotPossible("only adults can take part in this project")
        now = self.clock()
        consent = self.manager.issue_many([{
            "provider": provider, "consumer": contract["consumer"]["id"],
            "principal": secrets.token_hex(16), "purpose": TRAINING_PURPOSE,
            "fields": contract["consentFields"], "created_at": now,
            "expires_at": now + self.choice("days") * DAY, "notice": shown, "adult": True,
            "max_uses": max_uses, "uses": self._uses(synthetic)}])[0]
        row = {"identity": {"name": name}, "record": values, "note": note, "consent": consent}
        self._joining([consent])
        try:
            report = self.provider(provider).ingest([row], *self.fresh_list())
        except Offline as error:
            self.manager.revoke([consent["consentId"]])  # a consent with no record helps nobody
            raise NotPossible(f"{provider} is offline, so nothing was saved. Please try again later") from error
        if consent["consentId"] not in self.provider(provider).consent_ids():
            self.manager.revoke([consent["consentId"]])
            self.coordinator.react()
            why = "the note looks like it holds an ID number" if report else "it was refused"
            raise NotPossible(f"the record was not taken in: {why}")
        self._joining([])
        return consent["consentId"]

    @staticmethod
    def _uses(synthetic):
        return ("federated", "synthetic") if synthetic else ("federated",)

    def _check_limit(self, max_uses):
        if max_uses not in (None, *self.choice("useLimits")):
            raise NotPossible("please choose one of the listed limits")

    def renew(self, consent_id, language, max_uses=None, synthetic=True):
        """Replace a live consent with a new one for a year, with the person's new choices.

        The notice is shown again, because this is a fresh consent. Returns the new ID.
        """
        self._check_limit(max_uses)
        versions, now = self.manager.history(consent_id), self.clock()
        if not versions or language not in self.languages:
            raise NotPossible("no such consent")
        old = versions[-1]
        provider, unit = self.provider(old["dataProvider"]), old["principal"]["ref"]
        if (self.manager.revoked_at(old["consentId"]) or now >= old["permission"]["expiresAt"]
                or provider.custody(unit)["state"] != "in use"):
            raise NotPossible("this consent has ended, so please give a new one")
        new = self.manager.issue_many([{
            "provider": old["dataProvider"], "consumer": old["dataConsumer"], "principal": unit,
            "purpose": old["purpose"], "fields": old["fields"], "created_at": now,
            "expires_at": now + self.choice("days") * DAY,
            "notice": self.manager.add_notice(self.notice(old["dataProvider"], language)),
            "adult": old["principal"]["adult"], "guardian": old["principal"]["guardian"],
            "max_uses": max_uses, "uses": self._uses(synthetic), "replaces": old["consentId"]}])[0]
        self.desk.store.put("renewal", unit, new)  # until the provider has it
        try:
            self.finish_renewals()
        except (Offline, TrainingError) as error:
            raise NotPossible(f"the new consent is saved, but {error}. "
                              "It takes effect as soon as every program is back") from error
        return new["consentId"]

    def finish_renewals(self):
        """Give providers the new consents they missed, then stop any use that was ended."""
        waiting = self.desk.store.all("renewal")
        for unit, new in waiting.items():
            provider = self.provider(new["dataProvider"])
            if not self.manager.revoked_at(new["consentId"]) and provider.custody(unit)["state"] == "in use" \
                    and provider.current_consent(unit) != new["consentId"]:
                provider.replace_consent(new, *self.fresh_list())
                self._tell("changed", new["replaces"])
        if waiting:
            self.coordinator.forget_answers()
            self.coordinator.react()
            for unit in waiting:
                self.desk.store.delete("renewal", unit)

    def rebuild(self, everyone=False):
        self.finish_renewals()  # so that no step runs under a consent that was replaced
        for left in (2, 1, 0):
            try:
                report = self.coordinator.remediate(everyone=everyone)
                break
            except TrainingError as error:
                # Somebody withdrew, or a consent ran out, while this was running. Start from the new state.
                try:
                    changed = self.coordinator.blockers() or self.coordinator.lapsed()
                except Offline:
                    raise error from None  # it already says who is away
                if not left or not changed:
                    raise
                everyone = False
        if everyone:
            self._count_in()
        return report

    def rebuild_by(self):
        """When the oldest pause since the last release must be over, or None."""
        co = self.coordinator
        release = co.last_release()
        paused = [e["at"] for e in co.log if e["type"] == "Pause" and e["index"] > release["index"]]
        return min(paused) + co.contract["consent"]["rebuildWithinDays"] * DAY if paused else None

    def housekeep(self):
        """What must happen on time, even if nobody presses anything. Returns what was done.

        Ended consents leave training, sealed copies past their period are deleted, unfinished
        renewals are completed, and a rebuild starts when its deadline comes.
        """
        if not self._recovered:
            self.recover()
            self._look_beside()
        done = []
        since = self.desk.store.get("meta", "endedUntil", self.coordinator.contract["createdAt"])
        now = self.clock()
        for consent_id in self.manager.ended(since):
            self._tell("ended", consent_id)
        self.desk.store.put("meta", "endedUntil", now)
        self._remind()
        logs = self.coordinator.contract["retention"].get("logDays", 365)
        self.systems.tidy(logs)
        self.desk.forget_visits(logs)
        if self.desk.store.all("renewal"):
            self.finish_renewals()
            done.append("renewals")
        self._write_record()
        late, now_listed = [], self.fresh_list()
        for p in self.providers:
            try:
                if p.overdue(*now_listed):
                    late.append(p)
            except Offline:  # asked again next time
                continue
        if late:
            for p in late:
                p.purge()
            self.coordinator.react()
            done.append("records")
        due = self.rebuild_by()
        if due is not None and self.clock() >= due and not self.held:
            self.rebuild()
            done.append("rebuild")
        return done

    def _remind(self):
        """Tell connected systems once about each consent that ends soon. They know how to reach people."""
        if not self.systems.listing():
            return
        told = self.desk.store.all("reminded")
        new = [c for c in self.ending() if c not in told]
        with self.desk.store.together():
            self.systems.tell("ending", new)
            self.desk.store.put_many("reminded", [(c, self.clock()) for c in new])

    def answer_request(self, request_id, text):
        request = self.desk.answer(request_id, text)
        self._tell("answered", request["consentId"])
        return request

    def duty_done(self, breach_id, duty):
        """Mark a notice as sent. Releasing the one to people also tells the connected systems."""
        affected = self.desk.duty_done(breach_id, duty)
        if duty == "people":
            self.systems.tell("breach", affected)

    def lawful_open(self, consent_id, authority, reason):
        """Open one sealed record for a lawful written demand. It is logged before it is shown."""
        versions = self.manager.history(consent_id)
        if not versions:
            raise NotPossible("no such consent")
        if not authority.strip() or not reason.strip():
            raise NotPossible("please give the order and the legal reason")
        consent = versions[-1]
        record = self.custodian.open(self.provider(consent["dataProvider"]),
                                     consent["principal"]["ref"], authority[:300], reason[:1000])
        if record is None:
            raise NotPossible("there is no sealed copy: the record is still in use, or already deleted")
        return record

    def personal_link(self, consent_id):
        versions = self.manager.history(consent_id)
        if not versions:
            raise NotPossible("no such consent")
        return self.desk.make_link(versions[0]["consentId"])

    def everyones_links(self, provider, again=False):
        """New links for all live consents of one organisation: [its number, consent ID, secret].

        People who have a link keep it, unless `again` is set.
        """
        if provider not in self.spec["providers"]:
            raise NotPossible(f"{provider} is not a provider in this project")
        _, bits = self.fresh_list()
        first, newest = {}, {}
        for c in self.manager.versions(self.provider(provider).consent_ids()).values():
            first.setdefault(c["principal"]["ref"], c["consentId"])
            newest[c["principal"]["ref"]] = c
        have = set() if again else self.desk.linked()
        live = [p for p, c in newest.items() if first[p] not in have and not is_revoked(bits, c["statusIndex"])
                and self.clock() < c["permission"]["expiresAt"]]
        made, number = self.desk.make_links([first[p] for p in live]), {c: n for n, (c, _) in self.numbers(provider).items()}
        return [[number.get(first[p], ""), newest[p]["consentId"], made[first[p]]] for p in live]

    def connect_system(self, name, url="", answers=False, trains=False):
        """A new system also hears of everyone who withdrew before it was connected."""
        made = self.systems.add(name, url, answers, trains)
        self.systems.tell("withdrawn", self.manager.withdrawn_ids(), made["id"])
        return made

    def stop_list(self, consent_ids):
        """Of these consents, the ones another system must stop using: {ID: why}. To compare whole lists at once."""
        found = {c: self.consent_status(c) for c in dict.fromkeys(consent_ids)}
        return {c: s["why"] for c, s in found.items() if not s["live"]}

    def attack(self):
        """Can someone who holds the model tell who was in it? 0.5 is a coin toss, 1 is always."""
        served = self.coordinator.store.get("served", "models", {})
        hits, pairs, spread = 0.0, 0, 0.0
        for p in self.providers:
            for share, members, others in p.attack(served, *self.fresh_list()).values():
                n = members * others
                hits, pairs, spread = hits + share * n, pairs + n, spread + n * (members + others + 1) / 12
        if not pairs:
            return {"score": None, "chance": None}
        return {"score": round(hits / pairs, 4), "chance": round(3 * spread ** 0.5 / pairs, 4)}

    def ending(self):
        return self.manager.ending(self.clock() + self.choice("remindDays") * DAY)

    def prove_removal(self, consent_id):
        """Ask the auditor to confirm that a withdrawn person is not in today's model."""
        co, versions = self.coordinator, self.manager.history(consent_id)
        if not versions or not self.manager.revoked_at(versions[-1]["consentId"]):
            raise NotPossible("this consent has not been withdrawn")
        release, entries = self._release_steps()
        live = co.live_synthetic()
        return self.auditor.certify_removal(co.contract, versions[-1], release,
                                            entries + ([live] if live else []), *self.fresh_list())

    def _release_steps(self):
        """The release in use with every step behind it. Refused while a part is missing."""
        co = self.coordinator
        release, served = co.last_release(), co.store.get("served", "models", {})
        if co.blockers() or not release or set(served) != set(release["models"]):
            raise NotPossible("the model must be rebuilt first")
        return release, [e for shard, done in co.lineage().items() if str(shard) in served for e in done.values()]

    def model_file(self):
        """The model in use as a small file, for use without this program."""
        c, models = self.coordinator.contract, self.coordinator.model()
        return json.dumps({"format": "consenttrace-model/1", "title": c["title"], "purpose": c["purpose"]["text"],
                           "model": c["model"], "features": c["features"], "label": c["label"], "weights": models},
                          sort_keys=True, ensure_ascii=False).encode()

    def passport(self, days=7):
        """A short signed statement about the model in use. It names nobody, so it can travel with the model."""
        if type(days) is not int or not 1 <= days <= 30:
            raise NotPossible("a passport can be valid for 1 to 30 days")
        co = self.coordinator
        co.model()  # refuses on hold, without approval, or without a clean part
        release, entries = self._release_steps()
        approval = next((e for e in co.log if e["type"] == "Approval" and e["releaseHash"] == digest(release)), None)
        statement = self.auditor.certify_release(co.contract, release, entries, self.manager.withdrawal_record(),
                                                 *self.fresh_list(), approval, days)
        return {"format": "consenttrace-passport/1", "keys": trust_file(self), "contract": co.contract, "statement": statement,
                "builder": co.signer.sign({"type": "PassportFile", "statement": digest(statement), "file": sha(self.model_file())})}

    def note_withdrawal(self, consent_ids):
        """Record withdrawals at once. Safe while a rebuild runs: its next step or release is then refused."""
        new = [c for c in dict.fromkeys(consent_ids)
               if self.manager.history(c) and not self.manager.revoked_at(c)]
        self.desk.store.put_many("withdrawing", [(c, self.clock()) for c in new])  # a sudden stop cannot lose it
        self.manager.revoke(consent_ids)

    def withdraw(self, consent_ids):
        self.note_withdrawal(consent_ids)
        self._told(list(self.desk.store.all("withdrawing")))
        return self.coordinator.react()

    def _told(self, consent_ids):
        with self.desk.store.together():
            for consent_id in consent_ids:
                self._tell("withdrawn", consent_id)
                self.desk.store.delete("withdrawing", consent_id)
        self._write_record()

    # --- A project that came back from a backup

    @property
    def held(self):
        """Set while nobody has confirmed that a restored project knows the later withdrawals."""
        return self.coordinator.store.get("meta", "held")

    def _write_record(self):
        """Keep the signed list of withdrawals next to the project, where a restore will look for it."""
        path = self.folder.parent / f"{self.scenario}.withdrawals.json"
        gone = self.manager.withdrawn_ids()
        if self.held or not gone or (path.is_file() and self._recorded == len(gone)):
            return
        half = path.with_suffix(".half")
        half.write_text(json.dumps(self.manager.withdrawal_record()), encoding="utf-8")
        half.replace(path)
        self._recorded = len(gone)

    def catch_up(self, text):
        """Repeat the withdrawals in such a list. Returns (how many were new, when the list was signed)."""
        try:
            record = json.loads(text)
            genuine = record["type"] == "WithdrawalRecord" and verify(self.coordinator.contract["consentManager"]["key"], record)
        except (ValueError, KeyError, TypeError, AttributeError):
            genuine = False
        if not genuine:
            raise NotPossible("this is not the list of withdrawals of this project")
        known = self.manager.artefacts(record["consents"])  # people who joined after the backup are not here
        new = [c for c in known if not self.manager.revoked_at(c)]
        if new:
            self.withdraw(new)
        if self.held:
            self.coordinator.store.put("meta", "held", {**self.held, "listAt": max(record["at"], self.held.get("listAt") or 0)})
        return len(new), record["at"]

    def _hold_if_restored(self):
        mark = self.folder / "restored.json"
        if mark.is_file():
            self.coordinator.store.put("meta", "held", {"at": json.loads(mark.read_text(encoding="utf-8"))["at"], "listAt": None})
            mark.unlink()

    def _look_beside(self):
        """Bring in the withdrawals that lie next to a restored project."""
        beside = self.folder.parent / f"{self.scenario}.withdrawals.json"
        if self.held and self.held["listAt"] is None and beside.is_file():
            self.catch_up(beside.read_text(encoding="utf-8"))

    def release_hold(self, reason, by="The operator"):
        """Someone answers for it that no withdrawal is missing."""
        if not self.held:
            raise NotPossible("this project is not on hold")
        if not reason.strip():
            raise NotPossible("please say how you know that no withdrawal is missing")
        self.desk.store.put("restored", str(self.clock()), {**self.held, "by": by, "reason": reason.strip()[:500], "liftedAt": self.clock()})
        self.coordinator.store.delete("meta", "held")
        self.coordinator.react()

    # --- What became of a withdrawal

    def trace(self, consent_id):
        """How far a withdrawal has come. Each answer is read from the records, never from a promise."""
        first = self.manager.history(consent_id)
        at = first and self.manager.revoked_at(first[-1]["consentId"])
        if not at:
            return None
        co, consent = self.coordinator, first[-1]
        provider, unit = self.provider(consent["dataProvider"]), consent["principal"]["ref"]
        mine, served = set(provider.batches_of(unit)), co.store.get("served", "models", {})
        parts = {str(s) for s, done in co.lineage().items() for e in done.values() if step_key(e) in mine}
        live = co.live_synthetic()
        told = self.systems.about([v["consentId"] for v in first])
        return {"at": at, "stopped": not parts & set(served) and not (live and step_key(live) in mine),
                "custody": provider.custody(unit), "rebuilt": not parts, "systems": told}

    def owed(self):
        """What withdrawals still ask for, over everybody."""
        records, unknown = 0, []
        for p in self.providers:
            try:
                records += p.overdue(*self.fresh_list())
            except Offline:
                unknown.append(p.name)
        listed = self.systems.listing()
        return {"records": records, "unknown": unknown, "messages": sum(s["waiting"] for s in listed),
                "failed": [s["name"] for s in listed if s["failed"]]}

    def _tell(self, kind, consent_id):
        """Systems may know a person by any version of the consent, so each one is named."""
        if self.systems.listing():
            self.systems.tell(kind, [v["consentId"] for v in self.manager.history(consent_id)])

    def consent_status(self, consent_id):
        """For connected systems: may this consent be relied on right now?"""
        versions = self.manager.history(consent_id)
        if not versions:
            return {"consentId": consent_id, "live": False, "why": "unknown"}
        c = versions[-1]
        why = ("withdrawn" if self.manager.revoked_at(c["consentId"]) else
               "ended" if self.clock() >= c["permission"]["expiresAt"] else None)
        return {"consentId": c["consentId"], "live": why is None, "why": why, "purpose": c["purpose"],
                "uses": c["permission"]["uses"], "expiresAt": c["permission"]["expiresAt"]}

    def preview(self, receipt):
        """What a withdrawal by this person would change today, before they decide."""
        co, first = self.coordinator, None
        rounds, out = co.contract["training"]["rounds"], {"synthetic": False}
        for use in (u for u in receipt["uses"] if u["inCurrentModel"]):
            kind, *rest = use["step"].split("/")
            if kind == "synthetic":
                out["synthetic"] = True
            else:
                shard, step = int(kind), int(rest[0])  # a person is in one part only
                first = min(step, first or step)
        again = rounds - first + 1 if first else 0
        return {**out, "part": shard + 1 if first else None, "steps": again,
                "dropped": bool(first) and co.epsilon(again, shard) > co.contract["privacy"]["epsilonCap"],
                "systems": len(self.systems.listing())}

    def withdraw_and_say(self, consent_ids):
        """Withdraw and put the outcome in words. An offline provider does not undo it."""
        try:
            self.withdraw(consent_ids)
        except TrainingError as error:
            return f"Withdrawn, but {error}."
        return "Withdrawn. The record is out of use."

    def request(self, kind, consent_id, text="", changes=None):
        """Handle a rights request. What can be done by the system is done at once."""
        versions = self.manager.history(consent_id)
        if not versions:
            raise NotPossible("no such consent")
        consent, consent_id = versions[-1], versions[0]["consentId"]  # one file per person
        provider, unit = self.provider(consent["dataProvider"]), consent["principal"]["ref"]
        answer = None
        if kind == "access":
            answer = "Shown on this page."
        elif kind == "correction":
            provider.correct(unit, changes or {})
            text = "Changed: " + ", ".join(sorted(changes or {}))
            answer = "Corrected. New training uses the corrected record."
        elif kind == "erasure":
            answer = self.withdraw_and_say([consent_id])
        days = self.coordinator.contract["rights"]["answerWithinDays"]
        return self.desk.open(kind, consent_id, text, days, answer)

    def access(self, consent_id):
        """Section 11: a person's data, what was done with it, and who received what."""
        versions = self.manager.history(consent_id)
        consent, contract = versions[-1], self.coordinator.contract
        provider, unit = self.provider(consent["dataProvider"]), consent["principal"]["ref"]
        return {
            "record": provider.record_of(unit), "custody": provider.custody(unit),
            "requests": self.desk.requests(versions[0]["consentId"]),
            "trace": self.trace(consent_id),
            "breaches": self.desk.breach_letters([v["consentId"] for v in versions]),
            "sharedWith": [
                {"who": contract["consumer"]["id"],
                 "what": "Combined and blurred model updates. Never the record."},
                {"who": contract["auditor"]["id"],
                 "what": "The de-identified record, at the provider, to check the training."},
                {"who": "consent-manager", "what": "The consent. Never the record."}]}

    def breach(self, provider, facts):
        held = self.provider(provider).consent_ids()
        return self.desk.report_breach(
            provider, facts, held, self.coordinator.contract["rights"]["contact"])


def our_keys(folder, scenario):
    """The public keys that parties on other computers must accept, by role. Made here if they are new."""
    path = Path(folder) / scenario
    path.mkdir(parents=True, exist_ok=True)
    consumer, operator = Store(path / "consumer.db"), Store(path / "operator.db")
    try:
        return {"trainer": Coordinator(SCENARIOS[scenario]["consumer"], consumer, time.time).signer.public,
                **{r: role_signer(operator, r).public for r in ("evidence", "desk", "officer")}}
    finally:
        consumer.close()
        operator.close()


__all__ = ["Offline", "Run", "NotPossible", "DEFAULTS", "NETWORK"]
