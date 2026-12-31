"""Demo scenarios: real public health and credit outcomes with made-up identities.

The rows come from the `rdatasets` package: `survival::flchain` (7,874 residents of
Olmsted County, Minnesota) and `modeldata::credit_data` (4,454 loans). Those people are
already anonymous. Names, Aadhaar numbers, phones and notes are invented here so there is
something to redact. Without the package, similar rows are generated and labelled so.
"""

import json
import math
import random
from pathlib import Path

from .redact import verhoeff_digit

FIRST = ("Aarav Vihaan Ishaan Kabir Rohan Arjun Karthik Suresh Ramesh Manoj Imran Farhan Joseph "
         "Gurpreet Tenzin Ananya Diya Meera Kavya Priya Lakshmi Sunita Fatima Ayesha Mary Harpreet "
         "Nandini Revathi Shalini Deepa").split()
LAST = ("Sharma Verma Iyer Nair Reddy Patel Khan Singh Das Ghosh Kulkarni Menon Pillai Rao Gupta "
        "Joshi Fernandes Bhat Mishra Chauhan").split()
STREETS = ("MG Road", "Anna Salai", "Station Road", "Gandhi Nagar", "Park Street", "Link Road")
CITIES = (("Chennai", "600"), ("Pune", "411"), ("Kochi", "682"), ("Kolkata", "700"), ("Delhi", "110"))

# Each example is a file, like a project of your own.
SCENARIOS = {p.stem: json.loads(p.read_text(encoding="utf-8"))
             for p in sorted((Path(__file__).parent / "examples").glob("*.json"), reverse=True)}
EXAMPLES = tuple(SCENARIOS)


def load_rows(scenario, limit=None, seed=7):
    """Return (rows, where they came from)."""
    spec = SCENARIOS[scenario]
    try:
        import rdatasets
        frame = rdatasets.data(*spec["source"])
        rows = [{k: _plain(v) for k, v in r.items()} for r in frame.to_dict("records")]
        made = spec.get("labelFrom")
        for row in rows if made else ():
            row[spec["label"]["name"]] = made["values"].get(row[made["column"]])
        origin = "{}::{}, real and already anonymous".format(*spec["source"])
    except ImportError:
        rows, origin = _generate(spec, seed), "generated rows, not real people"
    random.Random(seed).shuffle(rows)
    return rows[:limit], origin


def _plain(value):
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float):
        if math.isnan(value):
            return None
        return int(value) if value.is_integer() else value
    return value


def _generate(spec, seed):
    rng = random.Random(seed)
    rows = []
    for _ in range(spec["size"]):
        row, risk = {}, -1.2
        for i, f in enumerate(spec["features"]):
            u = rng.random()
            if "values" in f:
                row[f["name"]] = f["values"][int(u * len(f["values"]))]
            else:
                row[f["name"]] = round(f["min"] + (f["max"] - f["min"]) * u, 2)
                risk += (3.0 if i == 0 else 0.6) * (u - 0.5)
        row[spec["label"]["name"]] = int(rng.random() < 1 / (1 + math.exp(-risk)))
        rows.append(row)
    return rows


def make_identity(rng):
    """An invented person. The Aadhaar number starts with 0, which UIDAI never issues."""
    name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
    stem = "0" + "".join(rng.choices("0123456789", k=10))
    city, pin = rng.choice(CITIES)
    return {
        "name": name,
        "aadhaar": stem + verhoeff_digit(stem),
        "phone": "5" + "".join(rng.choices("0123456789", k=9)),
        "email": f"{name.split()[0].lower()}{rng.randint(1, 99)}@example.com",
        "address": f"{rng.randint(1, 200)} {rng.choice(STREETS)}, {city} {pin}{rng.randint(0, 999):03d}",
    }


def make_note(spec, record, person, rng):
    a, about = person["aadhaar"], spec["exampleNote"]
    spaced = f"{a[:4]} {a[4:8]} {a[8:]}"
    value = record.get(about["value"])
    fact = about["unknown"] if value is None else about["known"].format(value)
    return rng.choice([
        f"Patient {person['name']}, Aadhaar {spaced}. {fact} Call {person['phone']}.",
        f"{fact} Contact +91 {person['phone'][:5]} {person['phone'][5:]} or {person['email']}.",
        f"{person['name']} came with wife {rng.choice(FIRST)} {rng.choice(LAST)}. {fact} "
        f"Address: {person['address']}.",
        f"{fact} UPI {person['name'].split()[0].lower()}@okaxis, Aadhaar {a}.",
        f"{fact} Seen by Dr {rng.choice(FIRST)} {rng.choice(LAST)} on 14/08/2025.",
    ]) if rng.random() > 0.01 else (
        # A few notes carry an identifier in a shape the detectors do not know.
        f"{fact} Aadhaar read out as {' - '.join(a)}.")
