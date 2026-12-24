# Faultline

Finds the decision that broke an AI agent run, proves it by replaying the run, and turns it into a regression test and a training example.

An agent that fails at step 7 often went wrong at step 2. Faultline restarts the recorded run from different steps, sees where the chance of success falls, and then runs a controlled check: the same run with that one decision replaced, against the same run with it kept. Only causes that pass the check can be saved as a test or used for training.

## Try it

Python 3.10 or newer, no other packages needed.

```bash
cd third
pip install -e .

# 1. record runs of the example agent on any OpenAI-compatible model
faultline record --harness examples.shop_desk:harness --tasks examples.shop_desk:make_task --count 20 \
  --url http://127.0.0.1:8080/v1 --model my-model

# 2. find and prove the causes, and keep the proven ones
faultline diagnose --harness examples.shop_desk:harness --url http://127.0.0.1:8080/v1 --model my-model --save

# 3. look at them in the browser
faultline ui --harness examples.shop_desk:harness --url http://127.0.0.1:8080/v1 --model my-model

# 4. use them
faultline export --format dpo --out pairs.jsonl     # or sft, openai-dpo
faultline export --tests cases/
faultline test cases/ --harness examples.shop_desk:harness --url http://127.0.0.1:8080/v1 --model my-model
```

For a hosted model add `--key-env NAME`, where `NAME` is the environment variable that holds the key. The key is never stored.

## Use it on your own agent

Write a `Harness`. It says how to start a clean sandbox, how to run the agent, and how to tell whether the task was done.

```python
from faultline import Harness

def agent(ctx, task):
    messages = [{"role": "user", "content": task["question"]}]
    while True:
        reply = ctx.llm(messages, tools=TOOLS)      # instead of calling the model yourself
        messages.append(reply)
        if not reply.get("tool_calls"):
            return reply["content"]
        for call in reply["tool_calls"]:
            result = ctx.tool(call["function"]["name"], json.loads(call["function"]["arguments"]))
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})

harness = Harness(
    world=lambda task: Sandbox(task),               # a fresh one for every replay
    agent=agent,
    call_tool=lambda world, name, args: world.call(name, args),
    check=lambda world, task, output: (output == task["answer"], "why it failed"),
    irreversible=frozenset({"send_email"}),         # never repeated by a replay
)
```

Agents written for the OpenAI client can use `ctx.openai.chat.completions.create(...)` unchanged. `examples/shop_desk.py` is a complete example.

`faultline import` reads OpenAI-style conversations and OpenTelemetry GenAI spans. Imported runs can be read and browsed. `faultline guess` lets a model read one and name a step, clearly marked as a guess. Proving a cause needs a harness that can repeat the run.

## How it works

1. **Record.** Every model call and tool result is saved. Messages are stored once by content, so long runs do not blow up the database.
2. **Replay.** The agent's own code runs again in a fresh sandbox and is handed its recorded decisions up to step *t*. After that it is live. If a repeated tool or request differs from the recording, Faultline stops and says so.
3. **Search.** The agent is restarted 8 times from several steps. The success rate falls at the damaging decision. Long runs are narrowed down in rounds.
4. **Find a better decision.** Restarts that succeeded contain one. If the agent never finds one, an optional stronger model (`--helper`) or you, in the browser, can suggest one.
5. **Prove it.** 12 to 36 fresh replays with the decision replaced, and as many with it kept. The difference must be at least 20 points and pass a one-sided Fisher exact test at 5%, shared across all suspects.
6. **Learn.** A proven cause becomes a test (put the agent back in that spot and count) and a chosen/rejected training pair.

It can also answer "no single decision can be proven", "the agent cannot do this task yet", "the check is unstable" or "this run cannot be repeated".

## Measured so far

The test agent is SmolLM2-135M, a small language model taught the shop desk from 1,440 worked tickets. It passes 167 of 400 unseen tickets.

**Planted mistakes.** One wrong decision was put into runs that had passed, so the right answer is known (60 runs).

| Method | Right step |
|---|---|
| Faultline | 58 of 60 |
| Retry once from each step, blame the last one a retry fixed | 41 of 60 |
| Always blame the last step | 23 of 60 |
| Pick a step at random (expected) | 17 of 60 |

Faultline used 64 replays per run on average. Results on natural failures and on training are not in yet; see `HANDOFF.md`.

## How it differs from what exists

The first idea for this project was that nobody finds root causes automatically. That is not true any more, and it was checked before building:

| Tool | What it already does | What its documentation does not describe |
|---|---|---|
| [LangSmith Engine](https://docs.langchain.com/langsmith/engine-overview.md) | Reads production traces, diagnoses issues, opens pull requests, makes dataset examples. Can replay traces before and after a fix (beta, cloud only). | Proving which step caused a failure, or training examples |
| [AgentDebugX](https://pypi.org/project/agentdebugx/) | Open source. Finds the step, suggests a recovery, reruns it, shares failures as regression cases. | A rerun without the fix to compare with, or training data. Its [paper](https://www.alphaxiv.org/abs/2607.18754.md) reruns each task once |
| [causal-agent-replay](https://github.com/jaineet17/causal-agent-replay) | Open source. Replays interventions many times and reports confidence intervals. | Tests or training data |
| [culprit](https://github.com/Lkumar209/culprit-agent-rca) | Open source. Bisects by replay on Arize Phoenix traces. | Its repair step is simulated in its benchmark; no training data |
| [tracefork](https://pypi.org/project/tracefork/1.0.0/) | Open source. Exact replay, forks, blame ranking with intervals. | Training data |
| [CSO](https://arxiv.org/html/2602.03412v1) | Research method: trains on verified critical steps. | It is a training recipe, not a debugging tool |

None of the parts here is new on its own. What Faultline adds is the join: one small open-source loop in which **nothing becomes a test or a training example until it beats a control**, and which says "no single step" when that is the honest answer. The table reflects the pages linked, read on 24 December 2026.

## Limits

- The agent must be repeatable in a sandbox and success must be checkable by code.
- Replays cost model calls, about 64 replays per failure in the test above.
- Tested on one example agent with one small model. Large hosted models have not been tried with it.
- When the agent fails from every starting point, there is nothing to compare; a helper model or a person has to suggest the better decision.

## Folders

- `faultline/` the tool: `replay.py`, `diagnose.py`, `lessons.py`, `store.py`, `importers.py`, `judge.py`, `server.py`, `ui.html`, `cli.py`
- `examples/shop_desk.py` an example agent with checkable tickets
- `bench/` the scripts and raw results behind the numbers above
- `tests/` run with `pytest`
