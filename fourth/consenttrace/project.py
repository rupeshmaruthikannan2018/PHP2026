"""Your own data: a project.json beside one CSV file per organisation.

`python -m consenttrace template --out my-project` writes a working example to change.
Everything is checked before anything is stored, and a problem names the file and the line.
"""

import csv
import io
import json
import math
import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import settings
from .demo_data import EXAMPLES, SCENARIOS

IST = timezone(timedelta(hours=5, minutes=30))
FEWEST = 200  # people with consent. Fewer drown in the privacy noise.
IDENTITY = ("name", "aadhaar", "phone", "email", "address")
CONSENT = ("person_id", "consent", "consent_date", "consent_expires", "language", "max_steps", "synthetic", "adult")
YES, NO = ("yes", "y", "1", "true"), ("no", "n", "0", "false", "")
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{1,30}")


class ProjectError(Exception):
    pass


def need(ok, problem):
    if not ok:
        raise ProjectError(problem)


@dataclass(frozen=True)
class Upload:
    """A file chosen in the browser. It is read from memory and never written to disk."""
    name: str
    text: str

    def __str__(self):
        return self.name


def read_table(file):
    """The column names of a CSV file, and its rows. Commas, semicolons and tabs all work."""
    if isinstance(file, Upload):
        text = file.text
    else:
        try:
            text = Path(file).read_bytes().decode("utf-8-sig")
        except FileNotFoundError as error:
            raise ProjectError(f"{file} does not exist") from error
        except UnicodeDecodeError as error:
            raise ProjectError(f"{file} is not UTF-8. In Excel, save it as “CSV UTF-8”") from error
    need("\0" not in text and not text.startswith("PK"), f"{file} is not a CSV file. In Excel, choose Save as, then “CSV UTF-8”")
    first = text.split("\n", 1)[0]
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=max(",;\t", key=first.count))
        found = [{k: (v or "").strip() for k, v in line.items() if isinstance(k, str) and not isinstance(v, list)}
                 for line in reader]
    except csv.Error as error:
        raise ProjectError(f"{file} cannot be read as a table: {error}") from error
    return [n for n in reader.fieldnames or () if n], found


def load(path):
    """Read and check a project file. Returns its name, and adds it to the known scenarios."""
    path = Path(path)
    if path.is_dir():
        path = path / "project.json"
    try:
        spec = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as error:
        raise ProjectError(f"{path} does not exist") from error
    except ValueError as error:
        raise ProjectError(f"{path} is not valid JSON: {error}") from error
    return use(spec, path)


def use(spec, path, uploads=None):
    """Check a project and add it to the known scenarios. Returns its name."""
    spec = check(spec, path, uploads)
    SCENARIOS[spec["name"]] = spec
    return spec["name"]


def check(spec, path, uploads=None):
    """Check a project and fill in what it leaves out. `uploads` stand in for its files."""
    need(isinstance(spec, dict), "project.json must hold one object")
    for key in ("name", "title", "consumer", "contact", "purpose", "providers", "features", "label",
                "noticeShown", "purposeText", "fieldText", "useText"):
        need(spec.get(key), f"project.json needs {key}")
    name = spec["name"]
    need(isinstance(name, str) and SLUG.fullmatch(name) and name not in EXAMPLES,
         f"name must be short, in small letters, digits and dashes, and not {' or '.join(EXAMPLES)}")
    files = spec["providers"]
    need(isinstance(files, dict) and len(files) >= 2,
         "at least two providers are needed, so that neither can read the other's update")
    for provider in [*files, spec["consumer"]]:
        need(isinstance(provider, str) and SLUG.fullmatch(provider) and provider not in (
            "consent-manager", "data-auditor", "consumer", "rights-desk", "retention-officer",
            "operator"), f"{provider} cannot be used as the name of an organisation")
    need(spec["consumer"] not in files, "the consumer cannot also be a provider")
    need(spec.get("checked", True) is True,
         f"please look at every line of {path}, above all min and max, then set checked to true")
    _check_fields(spec)
    _check_columns(spec)
    try:
        settings.check(spec.setdefault("settings", {}))
    except settings.SettingError as error:
        raise ProjectError(str(error)) from error
    for text in ("purposeText", "fieldText", "useText", "noticeShown"):
        need(isinstance(spec[text], dict) and (spec[text].get("en") or text == "noticeShown" and any(spec[text].values())),
             f"{text} needs at least English (en)")
    spec["files"] = uploads or {p: str(path.parent / f) for p, f in files.items()}
    spec["providers"] = list(files)
    spec.setdefault("groups", [])
    known = {f["name"] for f in spec["features"]}
    need(set(spec["groups"]) <= known, "groups must be names of features")
    return spec


def _check_fields(spec):
    names = [f.get("name") for f in [*spec["features"], spec["label"]]]
    need(all(isinstance(n, str) and n and ":" not in n for n in names) and len(set(names)) == len(names),
         "every feature and the label need a name of their own, without a colon")
    taken = set(names) & {*IDENTITY, *spec.setdefault("identity", []), *CONSENT, "note"}
    need(not taken, f"these names have another meaning: {', '.join(sorted(taken))}")
    for f in spec["features"]:
        if "values" in f:
            need(isinstance(f["values"], list) and len(f["values"]) >= 2, f"{f['name']} needs two or more values")
            f.setdefault("shown", [str(v) for v in f["values"]])
            need(len(f["shown"]) == len(f["values"]), f"{f['name']}: shown must match values")
        else:
            lo, hi = f.get("min"), f.get("max")
            need(all(isinstance(v, (int, float)) for v in (lo, hi)) and lo < hi,
                 f"{f['name']} needs min and max, taken from general knowledge and not from the data")
            need(lo >= 0 or not f.get("log"), f"{f['name']}: log needs a min from 0 up")
        if "fromNote" in f:
            try:
                groups = re.compile(f["fromNote"]).groups
            except re.error as error:
                raise ProjectError(f"{f['name']}: fromNote is not a valid pattern") from error
            need(groups == 1 and "values" not in f, f"{f['name']}: fromNote needs one group that holds a number")


def _check_columns(spec):
    """The project's own column names, extra identifying columns, masks, and how the outcome is written."""
    label, features = spec["label"], [f["name"] for f in spec["features"]]
    need(("yes" in label) == ("no" in label) and (label.get("yes") != label.get("no") or "yes" not in label),
         "the label needs both yes and no, which must differ, or neither")
    if "ageField" not in spec:  # any other name has to be given
        spec["ageField"] = next((n for n in features if n.lower() == "age"), None)
    need(spec["ageField"] in (None, *features), "ageField must be the name of a feature")
    need(isinstance(spec["identity"], list) and all(isinstance(i, str) and i for i in spec["identity"]),
         "identity must be a list of column names")
    ours = {*features, label["name"], *IDENTITY, *spec["identity"], *CONSENT, "note"}
    columns = spec.setdefault("columns", {})
    need(isinstance(columns, dict) and all(isinstance(v, str) and v for v in columns.values()),
         "columns must say which column in your file holds each of ours")
    need(set(columns) <= ours, f"columns has unknown names: {', '.join(sorted(set(columns) - ours))}")
    need(isinstance(spec.setdefault("missing", []), list), "missing must be a list of texts, such as NA")
    need(isinstance(spec.setdefault("masks", []), list), "masks must be a list")
    for m in spec["masks"]:
        need(isinstance(m, dict) and re.fullmatch(r"[A-Z][A-Z_]*", str(m.get("name", ""))),
             "each mask needs a name in capital letters, like PATIENT_NUMBER")
        try:
            empty = re.compile(m.get("pattern") or "").search("")
        except re.error as error:
            raise ProjectError(f"mask {m['name']}: that is not a valid pattern") from error
        need(empty is None, f"mask {m['name']} needs a pattern that does not match nothing")


def _date(text, where, end=False):
    for shape in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            day = datetime.strptime(text, shape).replace(tzinfo=IST)
        except ValueError:
            continue
        return (day + timedelta(days=1) if end else day).timestamp()
    raise ProjectError(f"{where}: {text} is not a date like 2026-05-31 or 31-05-2026")


def _yes(text, where, column):
    text = text.lower()
    need(text in YES + NO, f"{where}: {column} must be yes or no")
    return text in YES


def number(text):
    """The number in a cell, also when written like ₹1,20,000. None if it is not one."""
    text = re.sub(r"^(?:₹|\$|€|£|Rs\.?|INR)\s*", "", text)
    if re.fullmatch(r"-?\d{1,3}(?:,\d{2,3})+(?:\.\d+)?", text):
        text = text.replace(",", "")
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _value(text, feature, where, missing=()):
    if text == "" or text in missing:
        return None
    if "values" in feature:
        found = [v for v in feature["values"] if str(v).lower() == text.lower()]
        need(found, f"{where}: {feature['name']} is {text}, which is not one of its values")
        return found[0]
    value, low = number(text), min(0, feature["min"])
    need(value is not None and value >= low, f"{where}: {feature['name']} is {text}, not a number from {low:g} up")
    return value


def _marks(line):
    """What tells that two rows are the same person."""
    v = {k: re.sub(r"[^\w@]", "", line.get(k, "")).lower() for k in ("person_id", *IDENTITY)}
    v["phone"] = v["phone"][-10:]
    return [(k, v[k]) for k in ("person_id", "aadhaar") if v[k]] + [
        (k, v["name"], v[k]) for k in ("phone", "email") if v["name"] and v[k]]


def rows(spec, now, files=None, problems=None):
    """Every row of every file, as {provider, identity, record, note, consent}.

    `files` are extra ones, {provider: path}, with people who joined later. A row with a mistake stops
    everything, unless `problems` is a list: then the row is left out and the mistake is added there.
    """
    out, seen = [], {}
    if problems is None and spec.get("skipBadRows"):
        problems = []
    for provider, file in (files or spec["files"]).items():
        names, found = read_table(file)
        theirs = {v: k for k, v in spec["columns"].items()}
        columns = {theirs.get(name, name) for name in names}
        wanted = {f["name"] for f in spec["features"] if "fromNote" not in f}
        wanted |= {spec["label"]["name"], "consent", "consent_date"}
        missing = sorted(spec["columns"].get(name, name) for name in wanted - columns)
        need(not missing, f"{file} has no column {', '.join(missing)}")
        short = file.name if isinstance(file, Upload) else Path(file).name
        for i, line in enumerate(found, 2):
            where = f"{short} line {i}"
            line = {theirs.get(k, k): v for k, v in line.items()}
            try:
                row = _row(spec, provider, where, i, now, line)
                for mark in _marks(line) if row["consent"] else ():
                    first = seen.setdefault((provider, *mark), i)
                    # Two consents for one person would let one stay after a withdrawal.
                    need(first == i, f"{where} and line {first} are the same person ({mark[0]}). "
                         "Keep one row per person")
            except ProjectError as error:
                if problems is None:
                    raise
                problems.append(str(error))
                continue
            out.append({**row, "file": short, "person": line.get("person_id", "")})
    agreed = sum(r["consent"] is not None and r["consent"]["adult"] and r["consent"]["expires_at"] > now for r in out)
    need(files or agreed or not any(r["consent"] for r in out) or any(r["consent"]["adult"] for r in out if r["consent"]),
         "nothing says who is an adult. Add a column named adult with yes or no, or say which field holds the age")
    need(files or agreed >= FEWEST, f"only {agreed} adults have a consent that is still live. At least {FEWEST} are needed, "
         "and a few thousand for a useful model")
    label = spec["label"]["name"]
    need(files or len({r["record"][label] for r in out if r["consent"]} - {None}) == 2,
         f"{label} is the same for everyone, so there is nothing to learn")
    return out


def _row(spec, provider, where, number, now, line):
    record = {f["name"]: _value(line[f["name"]], f, where, spec["missing"])
              for f in spec["features"] if "fromNote" not in f}
    outcome, name = line[spec["label"]["name"]], spec["label"]["name"]
    outcome = "" if outcome in spec["missing"] else outcome
    no, yes = (str(spec["label"].get(k, usual)) for k, usual in (("no", 0), ("yes", 1)))
    found = [v for v, text in ((0, no), (1, yes)) if outcome.lower() == text.lower()]
    need(found or not outcome, f"{where}: {name} must be {no} or {yes}")
    record[name] = found[0] if found else None
    row = {"provider": provider, "line": number, "record": record, "note": line.get("note", ""), "consent": None,
           "identity": {k: line[k] for k in (*IDENTITY, *spec["identity"]) if line.get(k)}}
    if not _yes(line["consent"], where, "consent"):
        return row
    need(line["consent_date"], f"{where}: a consent needs its date")
    given = _date(line["consent_date"], where)
    need(given <= now, f"{where}: the consent date is in the future")
    language = line.get("language") or "en"
    need(language in spec["noticeShown"], f"{where}: noticeShown has no text for language {language}")
    limit = line.get("max_steps", "")
    need(not limit or limit.isdigit() and int(limit) > 0, f"{where}: max_steps must be a whole number from 1")
    row["consent"] = {
        "created_at": given, "language": language, "max_uses": int(limit) if limit else None,
        "expires_at": (_date(line["consent_expires"], where, True) if line.get("consent_expires")
                       else given + spec["settings"].get("consentDays", 365) * 86400),
        # What nobody wrote down counts as no.
        "synthetic": _yes(line.get("synthetic", ""), where, "synthetic"), "adult": _adult(spec, line, record, where)}
    return row


def _adult(spec, line, record, where):
    """Said to be an adult, or old enough by the age field when no column says it."""
    age = record.get(spec["ageField"]) if spec["ageField"] else None
    if age is not None and age < 18:
        return False
    return _yes(line["adult"], where, "adult") if "adult" in line else age is not None


def outside(spec, found):
    """How many values lie beyond their feature's min and max. They count as the limit itself."""
    ranges = [(f["name"], f["min"], f["max"]) for f in spec["features"] if "min" in f and "fromNote" not in f]
    return sum(not lo <= r["record"][name] <= hi for r in found for name, lo, hi in ranges
               if r["record"][name] is not None)


def shown_notice(spec, provider, language):
    """The words people really agreed to earlier, kept as the notice of an imported consent."""
    text = spec["noticeShown"][language]
    return {"id": f"{spec['name']}/{provider}/{language}/imported", "language": language,
            "title": text.strip().splitlines()[0][:200], "text": text, "imported": True}


def template(folder, people=1500):
    """Write a small working project with made-up people."""
    folder = Path(folder)
    if folder.exists() and any(folder.iterdir()):
        raise ProjectError(f"{folder} is not empty")
    folder.mkdir(parents=True, exist_ok=True)
    spec = {
        "name": "my-project", "sector": "health", "title": "Diabetes follow-up", "consumer": "my-ai-lab",
        "contact": "privacy-officer@example.com",
        "purpose": "Train a model that estimates who needs an early diabetes check",
        "providers": {"clinic-a": "clinic-a.csv", "clinic-b": "clinic-b.csv"},
        "features": [
            {"name": "age", "meaning": "Age", "min": 18, "max": 100},
            {"name": "sex", "meaning": "Sex", "values": ["F", "M"], "shown": ["Female", "Male"]},
            {"name": "bmi", "meaning": "Body mass index", "min": 12, "max": 60},
            {"name": "sugar", "meaning": "Fasting sugar", "min": 50, "max": 400, "log": True}],
        "label": {"name": "diabetes", "meaning": "Diabetes found within a year"},
        "groups": ["sex"],
        "noticeShown": {"en": "May we use your data to train an AI model?\nPut the exact text people agreed to here."},
        "purposeText": {"en": "train an AI model that estimates who needs an early diabetes check"},
        "fieldText": {"en": ["Age", "Sex", "Body mass index", "Fasting sugar", "Whether diabetes was found"]},
        "useText": {"en": "Earlier checks for people at higher risk. A doctor always decides."}}
    (folder / "project.json").write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    rng, day = random.Random(4), (datetime.now(IST) - timedelta(days=30)).strftime("%Y-%m-%d")
    for file in spec["providers"].values():
        with open(folder / file, "w", newline="", encoding="utf-8") as f:
            out = csv.writer(f)
            out.writerow(["person_id", "name", "age", "sex", "bmi", "sugar", "diabetes", "consent", "consent_date",
                          "language", "max_steps", "synthetic", "adult"])
            for i in range(people):
                age, bmi, sugar = rng.randint(18, 90), rng.uniform(17, 42), rng.uniform(70, 220)
                risk = 0.04 * (age - 50) + 0.1 * (bmi - 27) + 0.03 * (sugar - 125)
                out.writerow([f"{file[-5].upper()}-{i + 1:05}", f"Person {i + 1}", age, rng.choice("FM"), f"{bmi:.1f}", f"{sugar:.0f}",
                              int(rng.random() < 1 / (1 + 2.718 ** -risk)), "yes" if rng.random() < 0.95 else "no",
                              day, "en", rng.choice(["", "", "", "5"]), rng.choice(["yes", "yes", "no"]), "yes"])
    return folder
