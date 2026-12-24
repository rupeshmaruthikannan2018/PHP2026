"""Demo scenarios: real public health and credit outcomes with made-up identities.

The rows come from the `rdatasets` package: `survival::flchain` (7,874 residents of
Olmsted County, Minnesota) and `modeldata::credit_data` (4,454 loans). Those people are
already anonymous. Names, Aadhaar numbers, phones and notes are invented here so there is
something to redact. Without the package, similar rows are generated and labelled so.
"""

import math
import random

from .redact import verhoeff_digit

FIRST = ("Aarav Vihaan Ishaan Kabir Rohan Arjun Karthik Suresh Ramesh Manoj Imran Farhan Joseph "
         "Gurpreet Tenzin Ananya Diya Meera Kavya Priya Lakshmi Sunita Fatima Ayesha Mary Harpreet "
         "Nandini Revathi Shalini Deepa").split()
LAST = ("Sharma Verma Iyer Nair Reddy Patel Khan Singh Das Ghosh Kulkarni Menon Pillai Rao Gupta "
        "Joshi Fernandes Bhat Mishra Chauhan").split()
STREETS = ("MG Road", "Anna Salai", "Station Road", "Gandhi Nagar", "Park Street", "Link Road")
CITIES = (("Chennai", "600"), ("Pune", "411"), ("Kochi", "682"), ("Kolkata", "700"), ("Delhi", "110"))

SCENARIOS = {
    "health": {
        "title": "Hospital mortality risk",
        "consumer": "asha-health-ai",
        "providers": ["hospital-a", "hospital-b", "hospital-c"],
        "source": ("survival", "flchain"),
        "size": 7874,
        "purpose": "Train a model that estimates mortality risk from routine blood tests",
        "features": [
            {"name": "age", "meaning": "Age", "min": 50, "max": 100},
            {"name": "sex", "meaning": "Sex", "values": ["F", "M"], "shown": ["Female", "Male"]},
            {"name": "kappa", "meaning": "Kappa (blood protein)", "min": 0.01, "max": 20, "log": True},
            {"name": "lambda", "meaning": "Lambda (blood protein)", "min": 0.01, "max": 20, "log": True},
            {"name": "creatinine", "meaning": "Creatinine (kidney test)", "min": 0.4, "max": 10, "log": True,
             "fromNote": r"(?i)creatinine\s*(?:is|was|:)?\s*(\d{1,2}(?:\.\d{1,2})?)"},
            {"name": "mgus", "meaning": "MGUS diagnosis", "values": [0, 1]},
        ],
        "label": {"name": "death", "meaning": "Died during follow-up"},
        "groups": ["sex", "age"],
        "purposeText": {
            "en": "train an AI model that estimates health risk from routine blood tests",
            "hi": "सामान्य रक्त जाँच से स्वास्थ्य जोखिम का अनुमान लगाने वाले AI मॉडल का प्रशिक्षण",
            "ta": "வழக்கமான இரத்தப் பரிசோதனைகளிலிருந்து உடல்நல அபாயத்தைக் கணிக்கும் AI மாதிரியைப் பயிற்றுவித்தல்"},
        "fieldText": {
            "en": ["Age", "Sex", "Kappa and lambda (blood protein levels)", "Creatinine (kidney test)",
                   "MGUS diagnosis", "Whether the person died during the study",
                   "Doctor's note (only the creatinine value is taken, the note is discarded)"],
            "hi": ["आयु", "लिंग", "कप्पा और लैम्ब्डा (रक्त प्रोटीन स्तर)", "क्रिएटिनिन (गुर्दे की जाँच)",
                   "MGUS निदान", "अध्ययन के दौरान मृत्यु हुई या नहीं",
                   "डॉक्टर का नोट (केवल क्रिएटिनिन का मान लिया जाता है, नोट हटा दिया जाता है)"],
            "ta": ["வயது", "பாலினம்", "கப்பா, லாம்டா (இரத்தப் புரத அளவுகள்)", "கிரியேட்டினின் (சிறுநீரகப் பரிசோதனை)",
                   "MGUS கண்டறிதல்", "ஆய்வின்போது இறந்தாரா என்பது",
                   "மருத்துவர் குறிப்பு (கிரியேட்டினின் மதிப்பு மட்டும் எடுக்கப்படும், குறிப்பு அழிக்கப்படும்)"]},
        "useText": {"en": "Earlier warning for patients at higher risk. A doctor always decides.",
                    "hi": "अधिक जोखिम वाले मरीज़ों के लिए पहले से चेतावनी। निर्णय हमेशा डॉक्टर लेते हैं।",
                    "ta": "அதிக அபாயமுள்ள நோயாளிகளுக்கு முன்கூட்டிய எச்சரிக்கை. முடிவை எப்போதும் மருத்துவரே எடுப்பார்."},
    },
    "finance": {
        "title": "Loan default risk",
        "consumer": "udhaar-score-ai",
        "providers": ["bank-a", "bank-b", "nbfc-c"],
        "source": ("modeldata", "credit_data"),
        "size": 4454,
        "purpose": "Train a model that estimates the risk of loan default",
        "features": [
            {"name": "Seniority", "meaning": "Years in job", "min": 0, "max": 40},
            {"name": "Home", "meaning": "Home", "values": ["owner", "rent", "parents", "priv", "other", "ignore"],
             "shown": ["Owned", "Rented", "With parents", "Private", "Other", "Not known"]},
            {"name": "Time", "meaning": "Loan length in months", "min": 6, "max": 72},
            {"name": "Age", "meaning": "Age", "min": 18, "max": 70},
            {"name": "Records", "meaning": "Past payment problems", "values": ["no", "yes"], "shown": ["No", "Yes"]},
            {"name": "Job", "meaning": "Type of job", "values": ["fixed", "freelance", "partime", "others"],
             "shown": ["Permanent", "Freelance", "Part time", "Other"]},
            {"name": "Expenses", "meaning": "Monthly expenses", "min": 30, "max": 180,
             "fromNote": r"(?i)expenses\s*(?:are|of|:)?\s*(\d{2,3})\b"},
            {"name": "Income", "meaning": "Monthly income", "min": 0, "max": 1000, "log": True},
            {"name": "Assets", "meaning": "Assets", "min": 0, "max": 300000, "log": True},
            {"name": "Debt", "meaning": "Debts", "min": 0, "max": 30000, "log": True},
            {"name": "Amount", "meaning": "Loan amount", "min": 100, "max": 5000},
            {"name": "Price", "meaning": "Price of the item", "min": 100, "max": 11000, "log": True},
        ],
        "label": {"name": "default", "meaning": "Did not repay on time"},
        "groups": ["Age", "Home"],
        "purposeText": {
            "en": "train an AI model that estimates the risk of loan default",
            "hi": "ऋण न चुकाए जाने के जोखिम का अनुमान लगाने वाले AI मॉडल का प्रशिक्षण",
            "ta": "கடன் திருப்பிச் செலுத்தப்படாத அபாயத்தைக் கணிக்கும் AI மாதிரியைப் பயிற்றுவித்தல்"},
        "fieldText": {
            "en": ["Age", "Years in job and type of job", "Type of home", "Income, expenses, assets and debts",
                   "Past payment problems", "Loan amount, length and price of the item",
                   "Whether the loan was repaid on time",
                   "Loan officer's note (only monthly expenses are taken, the note is discarded)"],
            "hi": ["आयु", "नौकरी के वर्ष और प्रकार", "घर का प्रकार", "आय, खर्च, संपत्ति और कर्ज़",
                   "पिछली भुगतान समस्याएँ", "ऋण राशि, अवधि और वस्तु की कीमत", "ऋण समय पर चुकाया गया या नहीं",
                   "ऋण अधिकारी का नोट (केवल मासिक खर्च लिया जाता है, नोट हटा दिया जाता है)"],
            "ta": ["வயது", "பணி ஆண்டுகளும் வகையும்", "வீட்டின் வகை", "வருமானம், செலவு, சொத்து, கடன்",
                   "முந்தைய கட்டணச் சிக்கல்கள்", "கடன் தொகை, காலம், பொருளின் விலை",
                   "கடன் உரிய நேரத்தில் செலுத்தப்பட்டதா என்பது",
                   "கடன் அதிகாரியின் குறிப்பு (மாதச் செலவு மட்டும் எடுக்கப்படும், குறிப்பு அழிக்கப்படும்)"]},
        "useText": {"en": "Fairer and quicker loan decisions. A loan officer always decides.",
                    "hi": "अधिक निष्पक्ष और तेज़ ऋण निर्णय। निर्णय हमेशा ऋण अधिकारी लेते हैं।",
                    "ta": "நியாயமான, விரைவான கடன் முடிவுகள். முடிவை எப்போதும் கடன் அதிகாரியே எடுப்பார்."},
    },
}


def load_rows(scenario, limit=None, seed=7):
    """Return (rows, where they came from)."""
    spec = SCENARIOS[scenario]
    try:
        import rdatasets
        frame = rdatasets.data(*spec["source"])
        rows = [{k: _plain(v) for k, v in r.items()} for r in frame.to_dict("records")]
        for row in rows:
            if "Status" in row:
                row["default"] = {"bad": 1, "good": 0}.get(row["Status"])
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


def make_note(scenario, record, person, rng):
    a = person["aadhaar"]
    spaced = f"{a[:4]} {a[4:8]} {a[8:]}"
    if scenario == "health":
        value = record.get("creatinine")
        fact = f"Serum creatinine {value} mg/dL." if value is not None else "Creatinine not done."
    else:
        value = record.get("Expenses")
        fact = f"Monthly expenses {value}." if value is not None else "Expenses not stated."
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
