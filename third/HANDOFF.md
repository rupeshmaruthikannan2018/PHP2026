# Handoff

State on 31 December 2026, version 0.2.0. Everything for this project is in `third/`; nothing else in the repository was changed.

- **Asked for by rupesh:** a tool that records AI agent runs, replays them, finds the step that failed, and turns failures into tests and training examples. Later: compare with existing apps and add what is new or missing. Finished end to end, checked for whether it solves the goal, how it differs from other tools and whether it scales. All work stays in this folder.
- **Branch:** `claude/project-thread-l0fekj`. Pull request 6.
- **Main finding:** automatic cause-finding already exists. The narrower gap is requiring a controlled proof before anything becomes a test or training data. See "How it differs" in `README.md`.

## Run and test

```bash
cd third
pip install -e '.[dev]'
pytest                 # 243 tests, about two minutes, no model needed (one needs langgraph; those in test_libraries.py need openai, anthropic and openai-agents)
faultline demo         # everything at once, no model needed; README.md has the rest
```

## Done

Everything asked for is built and measured. The results, including the ones that did not work out, are in `README.md`; raw numbers are in `bench/results/`.

The music store trial (`examples/music_store`): copy the folder, put `Chinook_Sqlite.sqlite` from https://github.com/lerocha/chinook-database there as `shop/chinook.db`, run `python make_tasks.py shop/chinook.db 40 1 > tasks.jsonl`, then `faultline init --program "python agent.py {question}" --folder shop --tasks tasks.jsonl ...`.

The music store and coding agent examples run in the closed space of `isolation.py`. It needs Linux with user namespaces (Ubuntu 24.04: `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`).

## Left out of the improvement plan of 31 December, and why

- Docker as a second kind of isolation: no Docker service here to test it with, and untested protection is worse than none.
- Hosted monitoring, alerts and team accounts: another product, and the big ones do it better.
- Naming several causes that only work together: still research; Faultline says "no single step" instead of guessing.
- Another round of training on failures: the first gave no clear gain, and nothing suggests the second would.
- A run of `examples/github-workflow.yml` on GitHub and a trial on a large hosted model: both change or spend something outside, so rupesh decides.

## Could come next

1. Try it on a large hosted model and on an agent someone really uses. `--program` makes the second easy: a command, a folder and checkable tasks are enough.
2. Training on proven failures did not clearly beat training on successes (498 against 486 of 800, p = 0.24). More failures per round, or a much stronger helper model, may change that. The trained agent as helper solved only 2 of 40 failures the agent never recovers from.
3. Compare with tracefork 1.0.0 side by side. It records at the Anthropic client, so the test agent needs an adapter.

The coding agent trial: `examples/coding_agent/README.md`. On CPUs, use a llama.cpp built for the machine; the conda build was four times slower.

## Repeat the measurements

The trained model is not in the repository (270 MB). These steps rebuild it; run from `third/` with Python packages `torch`, `transformers` and `numpy`. `BASE` is a folder with SmolLM2-135M-Instruct (Docker Hub `ai/smollm2:135m-safetensors`, or Hugging Face).

```bash
mkdir -p work
python -m bench.expert 0 720 > work/a.jsonl
python -m bench.expert 720 1440 > work/b.jsonl
python -m bench.train sft BASE work/a.jsonl work/v0 --lr 3e-4
python -m bench.train sft work/v0 work/b.jsonl work/v1 --lr 2e-4

python -m bench.evaluate record   --model work/v1 --count 700
python -m bench.evaluate score    --model work/v1 --db work/x.db --count 400 --out bench/results/score_v1.json
python -m bench.evaluate plant    --model work/v1 --count 60 --out bench/results/plant.json
python -m bench.evaluate diagnose --model work/v1 --count 300 --recheck 80 --out bench/results/diagnose.json
python -m bench.evaluate export

python -m bench.train dpo work/v1 work/pairs.jsonl work/pairs_model --keep work/own_wins.jsonl --epochs 3 --batch 8 --lr 5e-5
python -m bench.train sft work/v1 work/own_wins.jsonl work/control --epochs 2 --batch 8 --lr 5e-5
python -m bench.train sft work/v1 work/wins_and_repaired.jsonl work/repaired_model --epochs 2 --batch 8 --lr 5e-5
python -m bench.train sft work/v1 work/own_wins.jsonl work/control_matched --epochs 3 --batch 8 --lr 5e-5
# score each one; set B is --start 10000
python -m bench.evaluate score --model work/repaired_model --db work/x.db --count 400
python -m bench.evaluate score --model work/repaired_model --db work/x.db --count 400 --start 10000
python -m bench.evaluate rules --model work/v1 --out bench/results/rules.json
python -m bench.evaluate score --model work/v1 --db work/x.db --count 400 --rules bench/results/rules.json
# second agent: the same steps with --desk expense and its own examples
python -m bench.expert 0 720 expense > work/ea.jsonl
# failures the agent never recovers from, with a stronger model suggesting decisions
python -m bench.evaluate diagnose --model work/v1 --verdict beyond_agent --helper work/repaired_model --count 40
# untrained models (any OpenAI-compatible server, here llama.cpp with Qwen3-1.7B on port 8090)
faultline record --harness examples.room_desk:harness --tasks examples.room_desk:make_task --count 40 --url http://127.0.0.1:8090/v1 --model qwen3 --param 'chat_template_kwargs={"enable_thinking":false}'
faultline rules --harness examples.room_desk:harness --url http://127.0.0.1:8090/v1 --model qwen3 --explain --param 'chat_template_kwargs={"enable_thinking":false}'
python -m bench.scale bench/results/scale.json
# next to a published tool: pip install causal-agent-replay==0.0.1
python -m bench.compare_methods bench/results/methods.json
```

On 4 CPU cores the diagnosis takes about two hours and each training or scoring run 5 to 12 minutes. No API key is needed.
