"""Works out a project.json from your CSV files.

    python -m consenttrace new clinic-a.csv clinic-b.csv --label diabetes --out my-project

It looks at the columns, not at a list of known data sets. What it writes is a proposal: it is marked
`"checked": false`, and the program refuses to start until you have read it and set that to true.
"""

import csv
import json
import math
import re
import statistics
from pathlib import Path

from .project import NO, YES, ProjectError, need, number
from .redact import redact

# Other names people use for the columns that mean something to us. Compared without case and signs.
ALSO = {
    "person_id": "personid patientid customerid memberid mrn uid",
    "consent": "consent consented consentgiven hasconsent agreed optin",
    "consent_date": "consentdate dateofconsent consentedon consentgivenon agreedon optindate",
    "consent_expires": "consentexpires consentexpiry consentuntil validuntil",
    "language": "language noticelanguage consentlanguage",
    "max_steps": "maxsteps", "synthetic": "synthetic syntheticdata", "adult": "adult isadult over18",
    "name": "name fullname patientname customername", "aadhaar": "aadhaar aadhar aadhaarnumber",
    "phone": "phone mobile phonenumber mobilenumber contactnumber", "email": "email emailid emailaddress mail",
    "address": "address homeaddress residence", "note": "note notes remarks comments",
}
EMPTY = {"na", "n/a", "nan", "null", "none", "nil", "-", "--", "?", "."}  # ways to write that nothing is known
MOST_VALUES = 12  # more different words than this is not a category
IDENTIFYING = {"EMAIL", "UPI", "ABHA", "AADHAAR", "PHONE", "PAN", "GSTIN", "VOTER_ID", "PASSPORT",
               "DRIVING_LICENCE", "VEHICLE", "ACCOUNT", "IFSC"}


def _bare(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:30]


def _read(path):
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            found = [{k: (v or "").strip() for k, v in r.items() if isinstance(k, str) and not isinstance(v, list)}
                     for r in reader]
            return [n for n in reader.fieldnames or () if n], found
    except FileNotFoundError as error:
        raise ProjectError(f"{path} does not exist") from error
    except UnicodeDecodeError as error:
        raise ProjectError(f"{path} is not UTF-8. In Excel, save it as “CSV UTF-8”") from error


def _numbers(values):
    out = [number(v) for v in values]
    return out if out and None not in out else None


def _counter(values):
    """A row number or an ID: whole numbers that never repeat and fill their range closely."""
    numbers = _numbers(values)
    return (numbers is not None and len(values) >= 50 and len(set(values)) == len(values) and all(v.is_integer() for v in numbers)
            and max(numbers) - min(numbers) < 3 * len(values))


def _tidy(v):
    return int(v) if float(v).is_integer() else round(v, 6)


def _round_out(low, high):
    """Round numbers just outside what was seen, so that no single person sets a limit exactly."""
    step = 10 ** math.floor(math.log10(high - low))
    below, above = math.floor(low / step) * step, math.ceil(high / step) * step
    return _tidy(below - step if below == low and low > 0 else below), _tidy(above + step if above == high else above)


def _identifying(values):
    """Do most of these look like phone numbers, e-mail addresses or ID numbers?"""
    if any(v != int(v) for v in _numbers(values) or ()):
        return False  # a measurement with decimals, however long
    sample = values[:200]
    return sum(bool(set(redact(v)[1]) & IDENTIFYING) for v in sample) > len(sample) / 2


def _pick(what, option, choices, ask):
    need(choices, f"no column fits as {what}. Name one with {option}")
    if len(choices) == 1:
        return choices[0]
    if ask:
        print(f"\nWhich column is {what}?")
        for i, c in enumerate(choices, 1):
            print(f"  {i}. {c}")
        answer = ask("Number: ").strip()
        if answer.isdigit() and 0 < int(answer) <= len(choices):
            return choices[int(answer) - 1]
    raise ProjectError(f"which column is {what}? Choose with {option}: {', '.join(choices)}")


def propose(files, label=None, by=None, ask=None):
    """Returns (spec, rows to write per provider or None, [column, why it was left out])."""
    read = {str(f): _read(f) for f in files}
    names = [n for n in next(iter(read.values()))[0] if all(n in columns for columns, _ in read.values())]
    everyone = [r for _, found in read.values() for r in found]
    need(everyone, "there are no rows in these files")
    values = {n: [r[n] for r in everyone if r[n] != ""] for n in names}
    missing = set()
    for n, found in values.items():
        rest = [v for v in found if v.lower() not in EMPTY]
        if len(rest) < len(found) and _numbers(rest):  # a word among numbers, so it means nothing was measured
            missing |= {v for v in found if v.lower() in EMPTY}
            values[n] = rest
    kinds = {n: sorted(set(v)) for n, v in values.items()}

    columns, identity, left = {}, [], []
    for ours, others in ALSO.items():
        match = next((n for n in names if n == ours), None) or next((n for n in names if _bare(n) in others.split()), None)
        if match and match not in (label, by):
            columns[ours] = match
    for needed, meaning in (("consent", "says who agreed (yes or no)"), ("consent_date", "says when they agreed")):
        need(needed in columns, f"no column {meaning}. Add one named {needed}. Without it nobody can be used")
    free = [n for n in names if n not in columns.values()]
    for n in list(free):
        if n not in (label, by) and values[n] and _identifying(values[n]):
            identity.append(n)
            free.remove(n)
    for given, option in ((label, "--label"), (by, "--by")):
        need(given is None or given in names, f"{option}: there is no column named {given}")

    split = None
    if len(files) == 1:
        by = by or _pick("the organisation that holds each record", "--by",
                         [n for n in free if n != label and 2 <= len(kinds[n]) <= 20 and _numbers(kinds[n]) is None], ask)
        need(len(kinds[by]) >= 2, f"{by} names only one organisation. At least two are needed")
        split = {}
        for r in everyone:
            if r[by]:
                split.setdefault(_slug(r[by]), []).append(r)
        providers = {p: f"{p}.csv" for p in split}
        free.remove(by)
    else:
        providers = {_slug(Path(f).stem): str(Path(f).resolve()) for f in files}
        need(len(providers) == len(files), "two of the files have the same name")
    label = label or _pick("the outcome to predict", "--label", [n for n in free if len(kinds[n]) == 2], ask)
    need(len(kinds[label]) == 2, f"{label} has {len(kinds[label])} different values. An outcome needs exactly two")
    free = [n for n in free if n != label]

    outcome = {"name": label, "meaning": label}
    if kinds[label] != ["0", "1"]:
        no, yes = sorted(kinds[label], key=lambda v: (v.lower() in YES, v.lower() not in NO, v))
        outcome.update(yes=yes, no=no)
    features, groups = [], []
    for n in free:
        found = kinds[n]
        numbers = _numbers(found)
        if len(found) < 2:
            left.append([n, "it is the same for everyone"])
        elif all(_counter([r[n] for r in found_there if r[n] != ""]) for _, found_there in read.values()):
            left.append([n, "it looks like a row number or an ID"])
        elif numbers and len(found) > 2:
            low, high = _round_out(min(numbers), max(numbers))
            f = {"name": n, "meaning": n, "min": low, "max": high}
            middle = statistics.median(_numbers(values[n]))
            if low >= 0 and high > 20 * max(middle, 1e-9):
                f["log"] = True
            features.append(f)
        elif len(found) <= MOST_VALUES:
            features.append({"name": n, "meaning": n, "values": found})
            if len(found) <= 4 and len(groups) < 2:
                groups.append(n)
        else:
            left.append([n, f"it has {len(found)} different texts"])
    need(features, "no column is left to learn from")
    title = f"Estimate {label}"
    spec = {
        "checked": False, "name": _slug(title), "title": title, "consumer": "my-ai-lab",
        "contact": "privacy-officer@example.com", "purpose": f"Train a model that estimates {label}",
        "providers": providers, "columns": {k: v for k, v in columns.items() if k != v}, "identity": identity,
        "missing": sorted(missing),
        "features": features, "label": outcome, "groups": groups,
        "noticeShown": {"en": "Put here the exact text people agreed to."},
        "purposeText": {"en": f"train an AI model that estimates {label}"},
        "fieldText": {"en": [f["meaning"] for f in features] + [label]},
        "useText": {"en": "Say here what this makes possible, and who decides."}, "settings": {}}
    return spec, split, left


def write(files, out, label=None, by=None, ask=None):
    folder = Path(out)
    need(not folder.exists() or not any(folder.iterdir()), f"{folder} is not empty")
    spec, split, left = propose(files, label, by, ask)
    folder.mkdir(parents=True, exist_ok=True)
    for provider, rows in (split or {}).items():
        with open(folder / spec["providers"][provider], "w", newline="", encoding="utf-8") as f:
            table = csv.DictWriter(f, rows[0].keys())
            table.writeheader()
            table.writerows(rows)
    path = folder / "project.json"
    path.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path, spec, left, bool(split)
