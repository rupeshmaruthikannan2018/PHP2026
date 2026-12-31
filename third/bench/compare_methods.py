"""The same failures, with known answers, given to Faultline and to simpler ways of finding the cause.

  last step      blame the last decision before the run failed
  one retry      retry once from each step, blame the last one that a retry saved
  car            causal-agent-replay 0.0.1 as published (`pip install causal-agent-replay`), its headline
                 method with its usual 16 samples: blame the last step whose retries show an effect.
                 Its agent interface is not ours, so CarAgent hands it the same agent, model and check.
                 Left out if it is not installed.
  faultline      with its usual settings

Kinds of failure: one wrong decision; two, each of which is enough to fail; a task the agent never
does right; and an outcome that is a coin toss and has no cause in the run.
"""
import asyncio
import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

from faultline import Settings, diagnose, record, replay
from faultline.stats import wilson
from tests.toy import Walker, harness

try:
    from car.attribute.contrastive import contrastive_attribution
    from car.outcome.functions import RuleOutcome
    from car.record.recorder import SyntheticCodec
    from car.schemas.trajectory import Action, Observation, Outcome, State, Step, Trajectory
except ImportError:
    contrastive_attribution = None

CASES, SLIP = 60, 0.02


class Counted:
    def __init__(self, model):
        self.model, self.calls = model, 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        return self.model(*args, **kwargs)


def make(kind: str, n: int):
    """One failed run, the agent that made it, its model, and the step that broke it, if there is one."""
    rng = random.Random(f"{kind}{n}")
    length = rng.choice([6, 12, 25])
    task = {"length": length, "n": n}
    if kind == "one wrong decision":
        step = rng.randrange(length)
        return harness, record(harness, task, Walker(at={step: 1.0}), seed=n), Walker(SLIP), step
    if kind == "two wrong decisions":
        # Every method here decides the rest of the run anew after the step it tries. From the later mistake
        # the earlier one still stands and the run fails; from the earlier one both can go right.
        steps = rng.sample(range(length), 2)
        return harness, record(harness, task, Walker(at=dict.fromkeys(steps, 1.0)), seed=n), Walker(SLIP), min(steps)
    if kind == "never does it right":
        step = rng.randrange(length)
        model = Walker(SLIP, {step: 1.0})
        return harness, record(harness, task, model, seed=n), model, None
    coin = random.Random(n)
    unlucky = replace(harness, check=lambda *_: (coin.random() < 0.3, "a coin toss"))
    run = next(r for r in (record(unlucky, task, Walker(SLIP), seed=n) for _ in range(100)) if not r.passed)
    return unlucky, run, Walker(SLIP), None


def one_retry(agent, run, model):
    saved = [s for s in range(len(run.steps)) if replay(agent, run, model, s, seed=70_000 + s).passed]
    return saved[-1] if saved else None


class CarAgent:
    """The walking agent as causal-agent-replay wants it: a policy, and an environment for its one tool."""
    provider, model_id = "synthetic", "walker"

    def __init__(self, run, model):
        self.length, self.model, self.calls = run.task["length"], model, 0

    @staticmethod
    def action(way):
        return Action(kind="tool_call", tool_name="move", tool_args={"way": way}, raw={}) if way else Action(kind="final", text="arrived", raw={})

    async def sample(self, state):
        at = sum(m["role"] == "assistant" for m in state.messages)
        if at == self.length:
            return self.action(None)
        self.calls += 1
        reply = self.model([{"role": "user"}, *({"role": "assistant"} for _ in range(at))], seed=90_000_000 + self.calls)
        return self.action(json.loads(reply["tool_calls"][0]["function"]["arguments"])["way"])

    async def observe(self, action):
        return Observation(tool_name="move", result=f"moved {action.tool_args['way']}", source="mocked")

    def trajectory(self, run):
        codec, messages, steps = SyntheticCodec(), [{"role": "user", "content": "walk"}], []
        ways = [json.loads(s.response["tool_calls"][0]["function"]["arguments"])["way"] for s in run.steps]
        for i, way in enumerate([*ways, None]):
            action = self.action(way)
            seen = Observation(tool_name="move", result=f"moved {way}", source="recorded") if way else None
            steps.append(Step(index=i, state_before=State(system_prompt="", tool_schemas=[], model=self.model_id, provider="synthetic", sampling={}, messages=list(messages)),
                              action=action, observation=seen))
            if way:
                messages += [codec.assistant_message(action), codec.tool_result_message(action, seen)]
        return Trajectory(trajectory_id=run.id, steps=steps, final_output="arrived")


def car(agent, run, model):
    side = CarAgent(run, model)
    known = side.trajectory(run)

    def outcome(trajectory):
        if trajectory.trajectory_id == run.id:  # the recorded run failed; asking a coin again would say otherwise
            return Outcome(label="failed", score=1)
        world = agent.world(run.task)
        for step in trajectory.steps:
            if step.action.tool_args:
                agent.call_tool(world, "move", step.action.tool_args)
        return Outcome(label="ok", score=0) if agent.check(world, run.task, "arrived")[0] else Outcome(label="failed", score=1)

    found = asyncio.run(contrastive_attribution(known, policy=side, environment=side, codec=SyntheticCodec(), outcome_fn=RuleOutcome(outcome), bad_label="failed"))
    return found.causal_locus


METHODS = {"last step": lambda agent, run, model: len(run.steps) - 1, "one retry": one_retry, **({"car": car} if contrastive_attribution else {}),
           "faultline": lambda agent, run, model: diagnose(agent, run, model, Settings(workers=1)).step}


def one(job):
    kind, n = job
    out = {}
    for name, method in METHODS.items():
        agent, run, model, truth = make(kind, n)
        model = Counted(model)
        out[name] = (method(agent, run, model), truth, model.calls)
    return kind, out


def main():
    kinds = ["one wrong decision", "two wrong decisions", "never does it right", "coin toss"]
    with ProcessPoolExecutor(4) as pool:
        rows = list(pool.map(one, [(k, n) for k in kinds for n in range(CASES)], chunksize=5))
    result = {}
    for kind in kinds:
        for name in METHODS:
            mine = [out[name] for k, out in rows if k == kind]
            right = sum(found == truth for found, truth, _ in mine)
            result.setdefault(kind, {})[name] = {"cases": len(mine), "right": right, "likely": wilson(right, len(mine)),
                                                 "wrong_claims": sum(found is not None and found != truth for found, truth, _ in mine),
                                                 "model_calls": sum(calls for *_, calls in mine) / len(mine)}
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(result, indent=1) + "\n")
    for kind, methods in result.items():
        print(kind)
        for name, r in methods.items():
            print(f"  {name:12} right {r['right']:3} of {r['cases']}, wrong claims {r['wrong_claims']:3}, {r['model_calls']:7.0f} model calls")


if __name__ == "__main__":
    main()
