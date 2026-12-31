"""Where the privacy limit went, and what it does not cover."""

from .privacy import model_epsilon

UNCOVERED = (
    "the accuracy of a release, in total and per group. It is an exact average over the people kept for testing, "
    "and only groups of the size the contract asks for are shown",
    "how many people joined, were refused or left",
    "the evidence files, which list who was in each batch by pseudonym. Give them only to auditors",
    "models trained in other tools")


def ledger(run):
    co = run.coordinator
    contract, runs = co.contract, co.synthetic_runs()
    parts, live = [], co.lineage()
    for s in range(contract["training"]["shards"]):
        mine = [e for e in co.log if e.get("shard") == s]
        kinds = [e["type"] for e in mine]
        steps = kinds.count("Round") + kinds.count("Discard")
        parts.append({
            "part": s + 1, "inModel": len(live.get(s, {})), "steps": steps, "discarded": kinds.count("Discard"),
            "rebuilds": kinds.count("Rollback"), "dropped": "Retire" in kinds,
            "epsilon": model_epsilon(contract, steps, runs)})
    return {
        "limit": contract["privacy"]["epsilonCap"], "delta": contract["privacy"]["delta"], "epsilon": co.epsilon(),
        "parts": parts, "syntheticSets": runs, "syntheticAlone": model_epsilon(contract, 0, runs),
        "releases": [{"at": e["at"], "epsilon": e["epsilon"]} for e in co.log if e["type"] == "Release"],
        "notCovered": UNCOVERED}


def across(runs):
    """People who are in several projects of this program, found by the organisation's own numbers.

    What several models reveal about one person adds up (basic composition), so each project's limit
    alone says too little about them. The same person under two numbers cannot be found.
    """
    where = {}
    for name, run in runs.items():
        for provider in run.spec["providers"]:
            for number, (_, taken_in) in run.numbers(provider).items():
                if taken_in:
                    where.setdefault((provider, number), set()).add(name)
    groups = {}
    for names in where.values():
        if len(names) > 1:
            groups[tuple(sorted(names))] = groups.get(tuple(sorted(names)), 0) + 1
    return [{"projects": [runs[n].spec["title"] for n in names], "people": people,
             "epsilon": sum(runs[n].coordinator.epsilon() for n in names),
             "delta": sum(runs[n].coordinator.contract["privacy"]["delta"] for n in names)}
            for names, people in sorted(groups.items())]
