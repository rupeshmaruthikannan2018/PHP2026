# Handoff

State on 24 December 2026. Everything for this project is in `third/`; nothing else in the repository was changed.

- **Asked for by rupesh:** a tool that records AI agent runs, replays them, finds the step that failed, and turns failures into tests and training examples. Finished end to end, checked for whether it solves the goal, how it differs from other tools and whether it scales. All work stays in this folder.
- **Branch:** `claude/project-thread-l0fekj`. The pull request is the one opened from this branch.
- **Main finding:** automatic cause-finding already exists. The narrower gap is requiring a controlled proof before anything becomes a test or training data. See "How it differs" in `README.md`.

## Run and test

```bash
cd third
pip install -e '.[dev]'
pytest                 # 40 tests, about 10 seconds, no model needed
faultline --help       # README.md has the full walk-through
```

## Done

Recording, replay, diagnosis, tests and training export, importers, command line, browser page, example agent, planted-mistake measurement (`bench/results/plant.json`).

## Left

1. **Natural failures.** 300 real failures were being diagnosed when this was written, with 80 of them re-checked by fresh replays. Save the output as `bench/results/diagnose.json` and put it in `README.md`.
2. **Does training help?** Train on the proven pairs, train a control only on the agent's own successes for a similar number of steps, and score both on the same 400 unseen tickets. The starting agent passes 167.
3. **Scale:** `python -m bench.scale bench/results/scale.json`.
4. Add a screenshot and the final numbers to `README.md`.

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

python -m bench.train dpo work/v1 work/pairs.jsonl work/lessons --keep work/own_wins.jsonl --epochs 3 --batch 8 --lr 5e-5
python -m bench.train sft work/v1 work/own_wins.jsonl work/control --epochs 2 --batch 8 --lr 5e-5
python -m bench.evaluate score --model work/lessons --db work/x.db --count 400
python -m bench.evaluate score --model work/control --db work/x.db --count 400
```

On 4 CPU cores the diagnosis takes about two hours and each training or scoring run 5 to 12 minutes. No API key is needed.
