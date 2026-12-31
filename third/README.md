# Faultline

Finds the decision that broke an AI agent run, proves it by replaying the run, and turns it into a safety rule, a regression test and a training example.

An agent that fails at step 7 often went wrong at step 2. Faultline restarts the recorded run from different steps, sees where the chance of success falls, and then runs a controlled check: the same run with that one decision replaced, against the same run with it kept. Only causes that pass the check can be saved. From many of them it learns plain rules such as *"use refund_order only when 'days ago' is between 1 and 30"*, and keeps a rule only if replays show it helps.

![The page showing where a run broke and the proof](docs/finding.png)

## Try it in a minute

Python 3.10 or newer, no other packages needed.

```bash
cd third
pip install -e .
faultline demo
```

The demo needs no model, key or network. A scripted stand-in plays a careless returns desk; everything after that is the real tool: it records 150 runs, proves what broke them, learns a rule, checks it on 100 new tasks and opens the page, where you can replay runs yourself.

## Set it up for your agent

```bash
faultline init        # writes faultline.json and a small starter agent, my_agent.py, that works as it is
faultline check       # can the agent be replayed, and what will a diagnosis cost?
```

The model can be any OpenAI-compatible service. The starter is a small Python agent; for a program you already have, see the next section. Settings live in `faultline.json`, so no flag has to be typed twice, and a flag still wins over the file. Then, in this order (each command says what comes next):

```bash
faultline record                              # run the agent on tasks and save every run
faultline diagnose --save                     # find and prove what broke the failed ones, keep the proven causes
faultline ui                                  # look at them in the browser, also possible at any other point
faultline patterns                            # what keeps going wrong
faultline rules --out rules.json              # learn rules that stop it, no training needed
faultline compare --start 100000 --to-rules rules.json     # did it help on new tasks? also --to-model, --to-harness ...
faultline export --out train.jsonl            # training file: whole repaired runs; or --format dpo, sft, openai-dpo
faultline export --tests cases/               # regression tests ...
faultline test cases/                         # ... and running them
```

To see it on a bigger example, use `--harness examples.shop_desk:harness --tasks examples.shop_desk:make_task`.

The page has five parts. **Runs** lists and searches the runs; a run shows where it broke, the proof, its time and cost, a place for your own verdict, note and tags, and a box at every step to try a decision of your own. **Overview** shows pass rates, cost, time, tool errors and how reliably repeated tasks are solved. **Rules** shows what keeps going wrong and the rules that were kept or rejected. **Tests** holds the saved failures and the training files. **Comparisons** shows whether a change helped. Every run and step has its own address, so the Back button and links work. `faultline report page.html` saves it all as one file that also opens on a phone.

## Prove causes for an agent you already have

Any program that asks a model can be recorded, replayed and diagnosed as it is, whatever language or framework it is written in. Say how to start it, what folder it works in, and how to tell whether it did well:

```bash
faultline init --program "python my_agent.py {question}" --folder shop --tasks tasks.jsonl --url https://your-model-service/v1 --model my-model
faultline check
```

`tasks.jsonl` has one task per line, such as `{"question": "How many customers live in Sweden?", "answer": 5}`. Each part can be used in the command as `{question}`. A run passes if it prints the answer, or, with `--check "pytest -q"`, if that command succeeds in the folder afterwards. From there on every command works as described above.

Each run gets a fresh copy of the folder and an address of its own in `OPENAI_BASE_URL` and `ANTHROPIC_BASE_URL`. The official libraries read these by themselves; for another program use `{url}` in the command, or `--env MY_MODEL_URL={url}`. All three common ways of asking a model are understood, streamed or not: Chat Completions, OpenAI Responses and Anthropic Messages. In a replay the program really runs again, tools included, and gets its recorded answers up to the chosen step.

- The time of day, as in a folder listing, may differ in a replay. Other text that differs every time, such as `3 passed in 0.12s`, would stop it. `faultline check` finds it and suggests the pattern to `--ignore`.
- `--keep tests` puts the tests back before the check, so an agent cannot pass by changing them.
- `--irreversible send_email` stops a replay before the program could do that again.
- **It is kept apart while it runs.** It can write only to its copy of the folder, sees none of your other files or secret variables, and reaches nothing over the network but its model. So a replay cannot send an email or change a real database, also when the agent crashes or runs too long. If it needs something from outside, allow it by name: `--readable FILE`, `--pass-env NAME`, or `--service "python fake_api.py=9000"` for a stand-in started beside it.
- This needs Linux (on Windows, use WSL). On Ubuntu 24.04 run `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` first. Where it is not possible Faultline refuses to start the program. `--isolation off` switches it off: then everything outside the folder is reached again in every replay.
- All questions go to the model in the settings, always as Chat Completions, whichever way the program asks. `--model "*"` keeps whichever model the program asks for. Tools that run at OpenAI or Anthropic themselves, such as web search, cannot be repeated and are refused with a message.

`examples/music_store` is such an agent: an ordinary OpenAI Agents SDK program that answers questions from a shop's database.

## Only record, or guard, an agent in use

```bash
faultline listen --url https://your-model-service/v1
```

It prints an address. Give that to your agent in place of its model's address and change nothing else. Requests and answers pass through, streamed ones too, and every conversation becomes a run. The key passes through and is never saved. OpenTelemetry traces sent to the same address as JSON (`OTEL_EXPORTER_OTLP_PROTOCOL=http/json`) are recorded too.

For busy agents, `--sample 0.1` keeps one run in ten, `--redact` replaces email addresses, phone and card numbers and keys before anything is saved, and `--keep-days 30` removes old runs that nobody marked. Patterns do not catch every name or address, so look at a few runs first.

Add `--rules rules.json` and the learned rules stand guard: an answer that breaks one is asked for again before the agent sees it. Streamed answers then arrive in one go, because they are looked at first.

Recorded this way, a run has no check of its own. Say in the page whether it went well, or let a model judge the rest:

```bash
faultline judge --rubric "The reply answers the question and names a price."
```

A judge can be wrong, so it is first measured on runs with a known outcome. If it agrees too little beyond luck, nothing is judged. Your own mark always wins. The same judge can be the check of an agent whose tasks no code can check: `Harness(..., check=JudgeCheck(model, "..."))` from `faultline.judge`.

Such runs can be read, marked, searched and grouped, and `faultline guess` can name a likely step. Proving a cause needs the agent set up as above, because only then can it be run again.

## More to use it with

- **Cost:** put `"price": [0.15, 0.60]` in `faultline.json`: what a million tokens cost to read and to write (or `"₹12,₹50"`). Runs, comparisons and the estimate of `faultline check` then show money.
- **Reliability:** `faultline record --repeat 5` runs every task five times and says how many are solved always, now and then, or never.
- **Another prompt:** `faultline compare --to-prompt new.txt` tries a new system prompt without touching the agent.
- **Pull requests:** `faultline test cases/ --junit out.xml --summary out.md` and `faultline compare ... --need 0.8` fail the build when old mistakes return. `examples/github-workflow.yml` is a ready example for GitHub (not yet run there). Both report the difference with its 95% interval, and `--json` gives everything to a script.
- **Coding assistants:** `faultline mcp` lets an assistant list runs, prove causes and test decisions. It can only look, unless you start it with `--allow-replays`, and then stops at `--max-calls`. For Claude Code: `claude mcp add faultline -- faultline mcp`, in the folder with `faultline.json`.
- **Spending limits:** `faultline diagnose --max-calls 500` or `--max-cost 0.20` for each failure.
- **Rule versions:** `faultline rulebook try 1` tries a set of rules on tasks it was not learned from, `approve 1` puts it in use for 90 days and for the model it was tried with, `undo` takes it back. Rules without that proof can be approved only with a written reason.
- **Task collections:** `faultline dataset` keeps versions of your tasks and sets 30% aside. Rules are never learned from that part.
- **Show somebody else:** `faultline bundle RUN` puts a proven cause into one file, without personal details. `faultline verify FILE` repeats the run without a model and says whether it fits; with a model it checks the whole claim again.
- **Other tools:** `faultline export --traces` writes OpenTelemetry, `faultline import` also reads OpenInference (Phoenix).

For a hosted model, `key_env` (or `--key-env`) is the name of the environment variable that holds the key. The key itself is never stored. Rate limits are waited out. Extra settings go in `--param`, for example `--param reasoning_effort=low`.

For a general model that was not fine-tuned for the job, add `--explain` to `faultline rules`. A blocked decision is then asked for again together with the rule it broke.

## Or describe the agent in Python

This is faster than starting a program for every replay, and tools can be answered from memory. Write a `Harness`. It says how to start a clean sandbox, how to run the agent, and how to tell whether the task was done.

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

Async agents, tools and checks work as they are. If the agent reads something that changes between runs, such as the time or a random number, wrap it so a replay gets the same value back: `now = ctx.value("now", time.time)`.

LangChain and LangGraph agents: give the graph `chat_model(ctx)` and `tool_node(ctx)` from `faultline.langchain` in place of its model and tool node.

To use learned rules in your running agent, put them in front of any model callable:

```python
from faultline import Guarded, Rule
model = Guarded(model, [Rule.from_dict(r) for r in json.load(open("rules.json"))])   # explain=True if they were proven that way
```

A blocked decision is asked for again, up to 6 times. Then it goes through, so rules reduce mistakes but are not a security barrier. Asking again only helps if the model can answer differently, so keep the temperature above 0.

`faultline import` reads OpenAI-style conversations and OpenTelemetry GenAI spans. Imported runs can be read and browsed. `faultline guess` lets a model read one and name a step, clearly marked as a guess. Proving a cause needs a harness that can repeat the run.

## How it works

1. **Record.** Every model call and tool result is saved. Messages are stored once by content, so long runs do not blow up the database.
2. **Replay.** The agent's own code runs again in a fresh sandbox and is handed its recorded decisions up to step *t*. After that it is live. If a repeated tool or request differs from the recording, Faultline stops and says so.
3. **Search.** The agent is restarted 4 times from several steps, and more often only where that leaves a doubt. The success rate falls at the damaging decision. Long runs are narrowed down in rounds. First the recorded result is checked 20 times without a model: if the check itself changes its mind, no cause is named.
4. **Find a better decision.** Restarts that succeeded contain one. If the agent never finds one, an optional stronger model (`--helper`) or you, in the browser, can suggest one.
5. **Prove it.** 6 to 36 fresh replays with the decision replaced, and as many with it kept. The difference must be at least 20 points and pass a one-sided Fisher exact test at 5%, shared across all suspects and looks at the data. Clear cases stop after 6.
6. **Find patterns and rules.** Proven mistakes of the same kind are grouped. Rules are filled in from 13 fixed templates by contrasting proven mistakes with good decisions, with no model involved. Two kinds need no proven mistake and are suggested as guesses. One is "look before you act", for a tool the agent has but does not use first. Whether a tool only looks is found by trying it in a sandbox and comparing the sandbox before and after, not by its name. The other is "do not just say it, do it", built from the words failed runs end with much more often than good ones. Nothing in the rules is tied to the examples or to English: the tests find the same shop policy with the key words in Tamil, in Chinese and Thai written without spaces, and with plain numbers as order codes. Each rule is then replayed on the runs where it would have stepped in, with it on and off, once each and then three more times if that is promising but not enough. It is kept only if it saves failed runs that a plain retry does not (one-sided sign test at 5%, shared across all rules and looks), and at least four of them for every good run it spoils.
7. **Learn.** A proven cause becomes a test (put the agent back in that spot and count) and a training example: the whole repaired run, or a chosen/rejected pair.

It can also answer "no single decision can be proven", "the agent cannot do this task yet", "the check is unstable" or "this run cannot be repeated".

## Does it work?

Tested on SmolLM2-135M, a small language model taught the example shop desk from 1,440 worked tickets. It passes 167 of 400 unseen tickets, so it makes plenty of its own mistakes. Scripts and raw results are in `bench/`.

**Finding the step: yes.** One wrong decision was put into runs that had passed, so the right answer is known.

| Method | Right step, 60 runs |
|---|---|
| Faultline | 58 |
| Retry once from each step, blame the last one a retry fixed | 43 |
| Always blame the last step | 23 |
| Pick at random (expected) | 17 |

**Version 0.2 needs about 30% fewer model calls for the same result.** Both versions got the same runs and the same small model.

| | Version 0.1 | Version 0.2 |
|---|---|---|
| Planted mistakes: right step, of 60 | 58 (169 calls each) | 57 (119 calls each) |
| Real failures: causes proven, of 60 | 32 (171 calls each) | 34 (119 calls each) |
| Of those, held up in 64 fresh replays | 32 | 33 |

On long runs the saving is larger, see "Does it scale?". The rest of this section was measured with version 0.1.

**Next to a published tool, on the same failures.** [causal-agent-replay](https://pypi.org/project/causal-agent-replay/) 0.0.1 was installed and given the same made-up agent, model and check, 60 failures of each kind. Its headline method retries 16 times from every step and names the last one that helps.

| Right answer, of 60 (model calls per failure) | One wrong decision | Two wrong decisions | Agent never does it right | Result is a coin toss |
|---|---|---|---|---|
| Faultline | 60 (465) | 60 (520) | 60 (309) | **60** (0) |
| causal-agent-replay | 60 (2,591) | 60 (2,195) | 60 (2,459) | 0 (2,687) |
| Retry once from each step | 52 (162) | 55 (137) | 60 (154) | 1 (168) |
| Always blame the last step | 3 (0) | 0 (0) | 0 (0) | 0 (0) |

So on clear failures it is as good at naming the step, and Faultline is about 4 to 8 times cheaper. The other difference is the coin toss, where the right answer is that there is no cause in the run: only Faultline says so. These are made-up failures with clear answers, chosen by this project; the last two kinds test exactly what Faultline was built to refuse. For two wrong decisions the expected answer in the script was first wrong (it said "none") and was corrected to the earlier one, which counts the same for every method. tracefork was read but not run.

**Real failures: about half get a proven cause.** Of 300 failures, 156 got a proven cause, 49 had no single provable step, and in 95 the agent did not recover from any point. The first 80 were re-checked with 64 fresh replays per claim. Faultline made 40 claims and all 40 held up. The single-retry method made 25 and 24 held up, so its claims are mostly sound too, but it finds fewer.

A stronger helper model did little for the failures without any recovery. Of 40 tried again with the trained agent as helper, 2 were solved by its suggestions, 6 by the agent itself with new luck, and 32 stayed unsolved.

**Rules learned from the failures: yes, a large gain without any training.** The 156 proven causes suggested 8 rules. Replays kept 6 and rejected 2. They were then tried on tickets that neither the agent nor the rules had seen, with the same random seeds on both sides.

| Agent | Without rules | With rules | Saved / spoiled |
|---|---|---|---|
| Shop desk, no extra training | 309 of 800 | **511 of 800** | 207 / 5 |
| Shop desk, after training on repaired runs | 258 of 400 | 287 of 400 | 29 / 0 |
| Expense desk, no extra training | 100 of 400 | **179 of 400** | 82 / 3 |

Among the kept rules are the shop's real 30-day refund limit and its half refund for opened items, worked out from behaviour alone. The price is extra model calls: 2,267 answers were blocked and asked for again over the 800 tickets, nearly 3 per ticket.

The rule types for amounts and outcomes were added after seeing which mistakes the shop desk made most, so the shop numbers flatter the tool. The expense desk is the fairer test. It has different rules and its tools answer in JSON. Reading JSON and one rule type were added with it in mind, but that rule type was not needed, and no rule type was changed after seeing its runs. There, 57 of 120 failures got a proven cause. They suggested two rules, the desk's real 60-day limit and staying on the claims that were asked about, and both were kept.

![Failure patterns and proven rules](docs/rules.png)

**Models nobody trained for the job: useful, and the check on good runs matters most.** The room desk was tried on two general Qwen3 models exactly as released, with `--explain`.

| Model | Its habit | Suggested rule | Failed runs, replays saved with the rule / by a plain retry | Good runs, replays still good with / without | Verdict |
|---|---|---|---|---|---|
| Qwen3-0.6B | books without looking | look before booking | 108 / 0 of 160 | 0 / 160 of 160 | rejected |
| Qwen3-1.7B | says "I will book it" and stops | do it, do not announce it | 88 / 9 of 100 | 0 / 25 of 28 | rejected, 3.4 saved per spoiled, 4 needed |

The first rule looks wonderful on failed runs alone. In truth the small model then stopped booking anything, and only the good runs show that. The second rule just missed the bar. Tried anyway on 40 unseen tasks it took the 1.7B model from 14 to 31 passes (22 saved, 5 spoiled).

That second rule first relied on a list of English phrases. Now the words are learned from the runs: Faultline picked "will book" by itself. With the bar lowered to 3 (`--worth 3`, chosen from the first try) the rule was kept, 23 of 25 failed runs saved against 1 by a plain retry. `faultline compare` on 60 fresh tasks then went from 23 to 43 passes: 29 newly pass, 9 newly fail, p = 0.0017. The 9 are honest losses: the agent now books a room that does not fit where it used to promise one and do nothing. These are small samples.

**An agent written without Faultline in mind, on a real database.** `examples/music_store` is an ordinary OpenAI Agents SDK program that answers questions with SQL on the public [Chinook](https://github.com/lerocha/chinook-database) sales database. It ran unchanged through `--program`, with Qwen3-1.7B as released.

- 10 of 20 questions failed. Three failures were looked into; the free model on 4 CPU cores was too slow for all ten, so short ones were picked. Two got a proven cause: a query that compared a customer number with the word "Portugal" (6 of 6 replays succeed with the better query, 0 of 6 without) and a first step that led away from the table with the names (8 of 12 against 0 of 12). In the third the agent never recovered.
- Reading the failed runs showed one habit behind most of them: guessing columns, or looking through one table after another. So the agent was told the columns of every table. On 16 new questions `faultline compare` went from 9 to 15 passes, with 6 newly passing, none newly failing, p = 0.03, and fewer tokens per run.
- The change was written after reading the runs, not by the tool, and before the proofs were in. 16 questions are a small sample.

The very first recording also paid off: every tool call answered "An error occurred". That was a real bug in the example, a database connection used from another thread.

![A cause proven in a program that was not changed](docs/program.png)

**A coding agent people use.** [mini-swe-agent](https://pypi.org/project/mini-swe-agent/) 3.1.0 repaired small broken Python files (`examples/coding_agent`) with Qwen3-1.7B, unchanged and in the closed space.

- It passed 1 of the 8 tasks it got through. The model is too weak for this job.
- At first none of its runs could be repeated: it lists its folder, and the times of the files are new in every replay. Faultline now recognizes the present moment on both sides. The three runs tried again then repeated exactly.
- Two failures were diagnosed with a limit of 250 and 400 model calls. Neither got a proven cause within it, because the agent rarely recovers at all. In the second one restarts succeeded 3 of 8 times before step 4 and 0 of 4 times after it.
- Reading that run, Claude, which wrote this tool, blamed the missing case for an empty list and wrote a better step 4. Replays said no: 0 of 6. The real trouble was that the edit before had failed without the agent noticing. A step that writes the file again passed 6 of 6, against 1 of 6 with the old one (p = 0.008).

**Training on the failures: not proven to add anything.** Every kind of training helped, but training on the agent's own successful runs did nearly all of the work.

| Trained on | Unseen tickets passed, set A | Set B |
|---|---|---|
| Nothing more | 167 of 400 | 162 of 400 |
| Own successes + good/bad pairs (DPO) | 192 of 400 | |
| Own successes, similar number of steps | 234 of 400 | |
| Own successes + whole repaired runs | 250 of 400 | 248 of 400 |
| Own successes, matched to the row above | 240 of 400 | 246 of 400 |

Repaired runs beat the matched control by 498 to 486 out of 800, which chance could explain (paired test, p = 0.24). `repaired` is the default export because pairs did worse; compare against a control on your own agent.

## Does it scale?

| Run length | Model calls per failure | In version 0.1 |
|---|---|---|
| 5 steps | 76 | 136 |
| 25 steps | 661 | 1,294 |
| 100 steps | 3,054 | 6,820 |
| 200 steps | 5,650 | 14,209 |

(From a scripted agent with one planted mistake; the right step was found 10 out of 10 times at each length, before and now.)

About 75 replays are enough at any length above 50 steps, but each replay of a long run is itself long, so model calls still grow roughly in line with run length. Diagnosing every failure of a long-running agent on a paid model would be expensive: pick a sample, or set `--max-cost`. Storage is not the limit: 20,000 runs of 12 steps took 3.3 KB each against 20 KB as plain JSON, and a page of the list opens in about a millisecond.

## Is it a sensible thing to build?

The need is real. In LangChain's [2027 State of Agent Engineering](https://langchain.com/state-of-agent-engineering) survey, 87% of teams run evaluations of their agents, but only 12% are very confident they would notice a drop in quality and only 31% use production data to catch one. Another company's survey is not proof, but it fits what this tool is for: turning a failure into a test that keeps it from coming back.

The method is sound as well. [ReplayRCA](https://arxiv.org/pdf/2610.41025) (October 2026) argues that replaying a run against a placebo is a better judge of a diagnosis than labels written by people. That is the check Faultline makes for every cause. The same paper shows its price: results from few replays are noisy.

It is worth using when an agent does the same kind of job many times, a run can be checked, and it can be repeated on a copy. It is not worth it for a one-off chat, or for an agent whose work cannot be repeated.

## How it differs from what exists

The first idea for this project was that nobody finds root causes automatically. That is not true any more, and it was checked before building. From the pages linked below, read on 24 and 25 December 2026:

| | Finds the step | Checks it against a control | Groups failures | Writes a fix | Tests the fix on failed **and** passing runs | Open source |
|---|---|---|---|---|---|---|
| [LangSmith Engine](https://docs.langchain.com/langsmith/engine-overview.md) | yes | not described | yes | prompt or code pull request | [replays up to five traces](https://dev.to/shubhampalriwala/tools-that-turn-ai-agent-failures-into-pull-requests-2026-1h1l) (beta, cloud) | no |
| [AgentDebugX](https://pypi.org/project/agentdebugx/) | yes | not described, [one rerun per task in its paper](https://www.alphaxiv.org/abs/2607.18754.md) | not described | suggestion for a retry | not described | yes |
| [causal-agent-replay](https://github.com/jaineet17/causal-agent-replay) | yes | repeated replays with intervals | not described | no | not described | yes |
| [tracefork](https://pypi.org/project/tracefork/1.0.0/) | yes | repeated replays with intervals, tested on planted faults | not described | no, but compares changes you write | not described | yes |
| [culprit](https://github.com/Lkumar209/culprit-agent-rca) | yes | by replaying with a repaired step | not described | no | not described | yes |
| [AgentCheck](https://arxiv.org/html/2607.11098v1) | shows where runs split | same fault with and without the fix | by fault type | general mitigations such as retry | not described | paper |
| [AgentGuard](https://www.alphaxiv.org/abs/2609.16287.md) | from reviewed traces | no | yes | rules added to the prompt | tested as a set, 19% over-refusal | paper |
| [VEPA](https://arxiv.org/html/2610.12813v1) | no | no | no | formal rules proposed by a model | scored on past decisions, not by re-running the agent | paper |
| **Faultline** | yes | yes | yes | readable rules, no model needed | yes, each rule on its own, against a plain retry | yes |

What looks new is the chain, not the links: **proven causes → readable rules → each rule proven again by re-running the agent on failed and passing runs**. We found no tool that describes all of it, but this was a search of public pages, not a proof that none exists. The second proof matters: in this test 2 of 8 sensible-looking rules did not help, and [other work](https://pith.science/paper/2607.13083) shows self-improving agents inventing rules for failures that never happened.

Three more replay tools were read on 28 December 2026:

| | Agent needs changes | Replays from a step | Compares with a control | Turns causes into |
|---|---|---|---|---|
| [Retrace](https://retraceai.tech/) (hosted) | a wrapper, or OpenTelemetry | yes, tools answered from the recording | a judge model; the page calls a difference a signal, not proof | checks for build systems |
| [Trajectory_Causal_Attribution](https://github.com/krishddd/Trajectory_Causal_Attribution) | calls go through its `ctx`, or decorators | yes | kept step against resampled step, with intervals | tests, training pairs, a guard for one step |
| [Laminar](https://laminar.sh/article/top-6-agent-observability-platforms)'s debugger | its tracing library | yes, for a person to look at | not described | not described |
| **Faultline** | none: a command and a folder | yes, the program and its tools really run again | yes | tests, training runs, and rules proven on failed and passing runs |

So replaying, and even causal replaying, is not unique. The closest tool is [tracefork](https://pypi.org/project/tracefork/1.0.0/), read again on 31 December: bit-exact replay, forks, blame with intervals, a proxy for programs in any language, hiding of secrets, OpenTelemetry and shareable files. For exact replay and framework plugins it is ahead of Faultline. What we did not find described there, or anywhere else we read: running the unchanged program in a closed space so that its tools really run again without reaching real systems, saying "the check is unstable" before naming a step, and rules that are proven one by one on failed and passing runs and can then guard the same program.

On 28 December 2026 the feature lists of the best-known commercial and open products were read as well ([Arize's comparison of 14](https://arize.com/blog/best-ai-observability-tools-for-autonomous-agents-in-2026/), [Laminar's of 7](https://laminar.sh/article/top-6-agent-observability-platforms), [Braintrust's](https://braintrust.dev/articles/best-ai-agent-debugging-tools-2026), [Langfuse's documentation](https://langfuse.com/docs)). Most are written by one of the competitors. What nearly all of them offer, and Faultline now has:

| Common in the top products | In Faultline |
|---|---|
| Recording without changing the agent (Helicone's changed address, OpenTelemetry) | `faultline listen`, `--program` |
| Cost, tokens and time | runs, overview, comparisons |
| A model as judge | `faultline judge`, `JudgeCheck`; measured against known outcomes before it is believed |
| People's verdicts, notes and tags | in every run |
| Dashboard | Overview |
| Data sets and experiments | tasks and `faultline compare`, with a test for luck |
| Checks on pull requests | `--junit`, `--summary`, `--need` |
| Access for coding assistants | `faultline mcp`, look-only unless allowed |
| Keeping a sample, hiding personal details, removing old runs | `faultline listen --sample --redact --keep-days` |
| Versions with approval and roll-back | `faultline rulebook`, for rules |

What they have and Faultline does not: hosted monitoring of live traffic, alerts, pull requests against your code, prompt versions, simulated users, many more framework plugins, team accounts.

## Limits

- To prove causes, the agent must be repeatable in a sandbox. Success must be checkable by code or by a judge good enough to trust. The judge was tried on one easy rule with Qwen3-1.7B (right on 16 of 16 runs); hard rules need a stronger model.
- Replays cost model calls, see "Does it scale?".
- The closed space keeps an agent from doing harm by accident. It shares the kernel with your computer, so it is not made for running hostile programs. An agent written in Python as a `Harness` runs inside Faultline itself: there only its network is blocked during replays, not its files.
- Most numbers come from two example agents on one small model, taught by the same project. Two untrained models up to 1.7B were tried on a short third task, and one of them on the database agent above. Rules were not tried on that agent: they need more good runs than it had. Large hosted models have not been tried, and the coding agent only with a model too small for it.
- Rules can only say what the 13 templates can say. In languages written without spaces, such as Chinese, Japanese and Thai, groups of 2 to 4 characters stand in for words, so a rule may quote part of a word. That was tested on translated tickets, not on a real agent in those languages.
- Agents that call the model from several threads can be replayed, but not if the threads change shared things in an order that matters, or send word-for-word identical requests at once. Faultline then says the run is not replayable.
- A proven fix is what would have worked. It can be a lucky guess the agent had no way of knowing, such as booking the other room without looking. Read a lesson before you train on it.
- When the agent fails from every starting point, there is nothing to compare; a helper model or a person has to suggest the better decision.

## Folders

- `faultline/` the tool: `replay.py`, `diagnose.py`, `lessons.py`, `rules.py`, `check.py`, `langchain.py`, `store.py`, `importers.py`, `judge.py`, `server.py`, `ui.html`, `cli.py`, `setup.py` (settings and starter agent), `demo.py`, `program.py` (agents that are only a command), `isolation.py` and `inside.py` (the closed space they run in), `rulebook.py`, `datasets.py`, `bundle.py`, `redact.py`, `dialects.py` (the three ways of asking a model), `listen.py` (recording and guarding by address), `assistant.py` (MCP), `reports.py`
- `examples/` three example agents with checkable tasks: `shop_desk.py`, `expense_desk.py` and `room_desk.py`, and `music_store/` and `coding_agent/`, for programs that know nothing about Faultline
- `bench/` the scripts and raw results behind the numbers above
- `tests/` run with `pytest`
