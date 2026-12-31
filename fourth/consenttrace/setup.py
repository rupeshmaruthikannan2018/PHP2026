"""Builds projects while the dashboard is open, and starts new ones from files chosen in the browser.

The files stay in memory and are never written to disk. Only the project's settings are, next to the
stores of its parties, so that the project is there again after a restart.
"""

import copy
import csv
import io
import json
import shutil
import tempfile
import threading
import time
from pathlib import Path

from . import guess, project
from .demo_data import EXAMPLES, SCENARIOS
from .project import ProjectError, Upload, need, read_table

SETTINGS = "project.json"
SHOWN = 20  # mistakes listed at once
HIDDEN = {"identity", "name", "aadhaar", "phone", "email", "address"}  # the page calls all of these "identity"


def saved(data):
    """Projects that were set up in the browser earlier: their settings files."""
    return sorted(Path(data).glob(f"*/{SETTINGS}"))


def upload(path):
    """A file from disk, also when Excel saved it in the old Windows encoding."""
    raw = Path(path).read_bytes()
    try:
        return Upload(Path(path).name, raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return Upload(Path(path).name, raw.decode("cp1252", "replace"))


def example():
    """The made-up clinics of the template, as if somebody had chosen their files."""
    with tempfile.TemporaryDirectory() as folder:
        made = project.template(Path(folder) / "p")
        return [upload(f) for f in sorted(made.glob("*.csv"))]


def _as_csv(name, rows):
    out = io.StringIO(newline="")
    table = csv.DictWriter(out, rows[0].keys())
    table.writeheader()
    table.writerows(rows)
    return Upload(name, out.getvalue())


class Setup:
    """`build(name, progress)` returns a trained Run. `lock` guards `runs`."""

    def __init__(self, runs, data, build, files=()):
        self.runs, self.data, self.build = runs, Path(data), build
        self.lock = threading.RLock()
        self.files, self.queue, self.job, self.mine = list(files), [], None, None

    # --- Building

    def status(self):
        """`mine` is the project that was set up here, `job` whatever is being built now."""
        return {"job": self.job and dict(self.job), "mine": self.mine and dict(self.mine),
                "files": [f.name for f in self.files], "projects": len(self.runs)}

    def building(self):
        return self.job["title"] if self.job and not self.job["done"] else ""

    def start(self, names, new=False):
        """Build these projects one after the other in the background. A new one goes first."""
        jobs = [{"name": n, "title": SCENARIOS[n]["title"], "stage": "Waiting for its turn", "share": 0,
                 "error": "", "done": False, "new": new} for n in names]
        with self.lock:
            idle = not self.queue and not self.building()
            self.queue[:0 if new else len(self.queue)] = jobs
            if new:
                self.mine = jobs[0]
            if idle:
                self.job = self.queue.pop(0)
                threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        while True:
            job, name = self.job, self.job["name"]
            job["stage"] = "Reading the records"
            try:
                run = self.build(name, lambda stage, share, job=job: job.update(stage=stage, share=share))
            except Exception as error:  # shown on the page, which has no other way to know
                run, job["error"] = None, str(error) or type(error).__name__
                print(f"[{name}] stopped: {job['error']}", flush=True)
                if job["new"]:
                    SCENARIOS.pop(name, None)
                    shutil.rmtree(self.data / name, ignore_errors=True)
            with self.lock:
                if run:
                    self.runs[name] = run
                    if job["new"]:
                        self.files = []
                job["done"] = True
                if not self.queue:
                    return
                self.job = self.queue.pop(0)

    # --- A new project

    def choose(self, files):
        found = [Upload(str(f["name"])[:100], str(f["text"]).removeprefix("\ufeff")) for f in files]
        need(found, "please choose one or more CSV files")
        need(len({f.name for f in found}) == len(found), "two of the files have the same name")
        self.forget()
        self.files = found
        return self.look({})

    def forget(self):
        self.files = []
        if self.mine and self.mine["done"]:
            self.mine = None
        return {}

    def look(self, wish):
        """What each column seems to be for, and what would keep the project from starting."""
        need(self.files, "please choose your files again")
        tables = [read_table(f) for f in self.files]
        out = {"files": [{"name": f.name, "rows": len(rows)} for f, (_, rows) in zip(self.files, tables)],
               "ask": None, "error": "", "problems": [], "problemCount": 0, "spec": None}
        roles, why, limits = dict(wish.get("use", {})), {}, {}
        try:
            spec, uploads, left = self._spec(wish)
            columns = {v: k for k, v in spec["columns"].items()}
            roles = {**{v: k for v, k in columns.items() if k in guess.ALSO}, **{c: "identity" for c in spec["identity"]},
                     **{n: "leave" for n, _ in left}, self._label(spec): "outcome"}
            for f in spec["features"]:
                roles[columns.get(f["name"], f["name"])], limits[columns.get(f["name"], f["name"])] = "learn", f
            if len(self.files) == 1:
                roles |= {n: "organisation" for n in tables[0][0] if n not in roles and n not in guess.ALSO}
            why = dict(left)
            out |= self._check(spec, uploads)
        except guess.Unclear as error:
            out["ask"] = {"role": {"label": "outcome", "by": "organisation"}[error.role], "choices": error.choices}
        except ProjectError as error:
            out["error"] = str(error)
        names = list(dict.fromkeys(n for found, _ in tables for n in found))
        out["columns"] = [self._column(n, tables, roles.get(n, n if n in guess.ALSO else ""), why, limits) for n in names]
        return out

    @staticmethod
    def _label(spec):
        return spec["columns"].get(spec["label"]["name"], spec["label"]["name"])

    @staticmethod
    def _column(name, tables, role, why, limits):
        seen = list(dict.fromkeys(r.get(name, "") for _, rows in tables for r in rows[:50]))
        role = "identity" if role in HIDDEN else role
        samples = [v[:40] for v in seen if v][:3]
        if role == "identity" or not role and guess.looks_identifying(samples):
            samples = [v[:2] + "•••" for v in samples[:1]]
        return {"name": name, "use": role, "samples": samples, "why": why.get(name, ""),
                **{k: limits[name][k] for k in ("min", "max", "meaning") if k in limits.get(name, {})}}

    def _check(self, spec, uploads):
        """Try every row, as the real start will."""
        ready, problems = project.check({**copy.deepcopy(spec), "checked": True}, Path(SETTINGS), uploads), []
        error, people = "", 0
        try:
            found = project.rows(ready, time.time(), problems=problems)
            people = sum(r["consent"] is not None for r in found)
        except ProjectError as stop:
            error = str(stop)
        label = spec["label"]
        return {"error": error, "people": people, "problems": problems[:SHOWN], "problemCount": len(problems),
                "outside": project.outside(ready, found) if not error else 0,
                "spec": {"title": spec["title"], "purpose": spec["purpose"], "outcome": label["meaning"],
                         "yes": str(label.get("yes", 1)), "no": str(label.get("no", 0)),
                         "providers": list(spec["providers"]), "languages": list(spec["noticeShown"])}}

    def _spec(self, wish):
        """The guess with everything the person changed. Returns (spec, files, what was left out)."""
        use = {str(k): str(v) for k, v in wish.get("use", {}).items() if v}
        single = {role: [n for n, r in use.items() if r == role] for role in ("outcome", "organisation")}
        for role, names in single.items():
            need(len(names) < 2, f"only one column can be the {role}, but {' and '.join(names)} are")
        spec, split, left = guess.propose(
            self.files, *(next(iter(names), None) for names in single.values()),
            use={n: r for n, r in use.items() if r not in single})
        uploads = ({p: _as_csv(f"{p}.csv", rows) for p, rows in split.items()} if split else
                   dict(zip(spec["providers"], self.files)))
        spec["providers"] = {p: f"{p}.csv" for p in spec["providers"]}
        self._limits(spec, wish.get("columns", {}))
        label = spec["label"]
        if wish.get("yes") == str(label.get("no", 0)):
            label.update(yes=str(label.get("no", 0)), no=str(label.get("yes", 1)))
        shown = spec["columns"].get("language", "language")
        languages = {r.get(shown) or "en" for f in uploads.values() for r in read_table(f)[1]}
        need(len(languages) <= 23, f"{shown} has too many different values to be the language of the notice")
        spec["noticeShown"] = dict.fromkeys(sorted(languages), "?")
        return spec, uploads, left

    @staticmethod
    def _limits(spec, changes):
        """Limits and words the person typed instead of the guessed ones."""
        for f in spec["features"]:
            typed = changes.get(spec["columns"].get(f["name"], f["name"]), {})
            f["meaning"] = str(typed.get("meaning") or f["meaning"])[:100]
            for end in ("min", "max"):
                if end in f and str(typed.get(end, "")).strip():
                    value = project.number(str(typed[end]).strip())
                    need(value is not None, f"{f['name']}: {typed[end]} is not a number")
                    f[end] = int(value) if value.is_integer() else value
            if f.get("log") and f["min"] < 0:
                del f["log"]
        spec["fieldText"] = {"en": [f["meaning"] for f in [*spec["features"], spec["label"]]]}

    def create(self, wish):
        """Everything was looked at: write the settings down and train."""
        need(self.files, "please choose your files again")
        need(not self.mine or self.mine["done"],
             "your other project is still being built. Please wait for it")
        spec, uploads, _ = self._spec(wish)
        texts = {k: str(wish.get(k, "")).strip() for k in ("title", "purpose", "consumer", "contact", "benefit", "sector")}
        for key, asked in (("title", "a name for the project"), ("purpose", "what the model is for"), ("consumer", "who builds the model"),
                           ("contact", "where people can send questions"), ("benefit", "what this makes possible")):
            need(texts[key], f"please fill in {asked}")
        notices = {k: str(wish.get("notices", {}).get(k, "")).strip() for k in spec["noticeShown"]}
        need(all(notices.values()), "please paste the text people agreed to")
        spec.update(checked=True, title=texts["title"], purpose=texts["purpose"], contact=texts["contact"],
                    consumer=guess.slug(texts["consumer"], "model-builder"), noticeShown=notices,
                    purposeText={"en": texts["purpose"][:1].lower() + texts["purpose"][1:].rstrip(".")},
                    useText={"en": texts["benefit"]}, skipBadRows=wish.get("skip") is True)
        if wish.get("approval") is True:
            spec["settings"] = {**spec.get("settings", {}), "releaseApproval": True}
        if texts["sector"] in ("health", "finance"):
            spec["sector"] = texts["sector"]
        spec["name"] = self._free_name(guess.slug(texts["title"], "my-project"))
        project.rows(project.check(copy.deepcopy(spec), Path(SETTINGS), uploads), time.time())
        folder = self.data / spec["name"]
        folder.mkdir(parents=True)
        (folder / SETTINGS).write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        self.start([project.use(spec, folder / SETTINGS, uploads)], new=True)
        return self.status()

    def _free_name(self, name):
        taken = {*EXAMPLES, *SCENARIOS, *(p.name for p in self.data.glob("*"))}
        return next(n for i in range(1, 1000) if (n := name if i == 1 else f"{name[:26]}-{i}") not in taken)
