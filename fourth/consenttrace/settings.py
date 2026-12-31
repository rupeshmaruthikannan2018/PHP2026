"""What a project may choose for itself, under `settings` in its project.json.

Each choice becomes part of the contract that every party signs. Limits that come from the law are
checked here, so a project cannot choose a longer deadline than the rules allow.
"""

from .privacy import model_epsilon

DEFAULT_LIMITS = (2, 5)
MODELS = {"logistic": {"kind": "logistic"},
          "network": {"kind": "network", "hidden": 6, "seed": "consenttrace"}}


class SettingError(Exception):
    pass


def _number(low, high, whole=True):
    def fits(v):
        return isinstance(v, int if whole else (int, float)) and not isinstance(v, bool) and low <= v <= high
    return fits, f"a {'whole ' if whole else ''}number from {low} to {high}"


# name: (section of the contract, key there, check, what is allowed)
CHOICES = {
    "consentDays": ("consent", "days", *_number(1, 3650)),
    "remindDays": ("consent", "remindDays", *_number(1, 365)),
    "useLimits": ("consent", "useLimits",
                  lambda v: isinstance(v, list) and len(v) > 0 and all(type(n) is int and n > 0 for n in v)
                  and sorted(set(v)) == v, "a list of whole numbers, smallest first"),
    "rebuildWithinDays": ("consent", "rebuildWithinDays", *_number(1, 90)),
    "afterExpiry": ("consent", "afterExpiry", lambda v: v in ("leave", "stay"), "leave or stay"),
    # Rule 8(3): a year at least. Zero erases at once.
    "sealDays": ("retention", "days", lambda v: type(v) is int and (v == 0 or 365 <= v <= 3650),
                 "0, or at least 365 (rule 8(3))"),
    "logDays": ("retention", "logDays", *_number(365, 3650)),  # rule 6(1)(e): a year at least
    # Must a colleague say yes before a new model is used?
    "releaseApproval": ("release", "approval", lambda v: isinstance(v, bool), "true or false"),
    "answerWithinDays": ("rights", "answerWithinDays", *_number(1, 90)),  # rule 14: 90 at most
    "privacyLimit": ("privacy", "epsilonCap", *_number(0.1, 10, False)),
    "noise": ("privacy", "noiseMultiplier", *_number(0.5, 100, False)),
    "parts": ("training", "shards", *_number(1, 16)),
    "steps": ("training", "rounds", *_number(1, 500)),
    "learningRate": ("training", "learningRate", *_number(0.01, 10, False)),
    "syntheticRows": ("synthetic", "rows", *_number(100, 100_000)),
    "fairnessGap": ("fairness", "maxGap", *_number(0.01, 1, False)),
    "smallestGroup": ("fairness", "minPeople", *_number(20, 10_000)),
    "model": ("model", None, lambda v: v in tuple(MODELS), " or ".join(MODELS)),
    "dataLocation": ("dataLocation", None, lambda v: isinstance(v, str) and 0 < len(v) <= 100, "a place"),
}


def check(chosen):
    if not isinstance(chosen, dict):
        raise SettingError("settings must hold names and values")
    for name, value in chosen.items():
        if name not in CHOICES:
            raise SettingError(f"there is no setting named {name}. Known: {', '.join(CHOICES)}")
        if not CHOICES[name][2](value):
            raise SettingError(f"{name} must be {CHOICES[name][3]}")


def parts_for(people):
    """How many parts the model gets. Small parts drown in the noise (docs/RESULTS.md has the test)."""
    return 1 if people < 1000 else 2 if people < 3000 else 4


def overrides(chosen, people):
    """The contract sections these choices change."""
    out = {"training": {"shards": parts_for(people)}}
    if chosen.get("model") == "network":
        out["training"]["learningRate"] = 1.5
    for name, value in chosen.items():
        section, key = CHOICES[name][:2]
        if key is None:
            out[section] = MODELS[value] if section == "model" else value
        else:
            out.setdefault(section, {})[key] = value
    return out


def kept(contract, chosen):
    """Does the signed contract still say what the project file says?"""
    for name, value in chosen.items():
        section, key = CHOICES[name][:2]
        there = contract.get(section) if key is None else contract.get(section, {}).get(key)
        if there != (MODELS[value] if section == "model" else value):
            return False
    return True


def affordable(terms):
    """A first training must fit under the privacy limit."""
    needed = model_epsilon(terms, terms["training"]["rounds"], 1)
    if needed > terms["privacy"]["epsilonCap"]:
        raise SettingError(f"one full training needs a privacy limit of {needed:.2f}. Raise privacyLimit or "
                           "noise, or lower steps")
