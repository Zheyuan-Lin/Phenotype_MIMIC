# EvoPheno

**Clinical phenotyping with LLM agents and recursive self-improvement**

EvoPheno is a research framework for extracting clinical phenotypes from discharge summaries with frozen large language models (LLMs). It compares zero-shot inference, tool-augmented agents and multi-model review, and is the foundation for later work on recursive self-improvement (RSI). The current stage establishes trustworthy baselines; no self-improvement is implemented.

## Dataset and task

We use the MIPA dataset, built on MIMIC-IV discharge summaries: 1,388 summaries, 16 phenotypes, split by patient.

| Split | Patients | Notes | Tasks | Use |
|---|---:|---:|---:|---|
| Build | 368 | 516 | 8,256 | development and pilots |
| Validation | 137 | 192 | 3,072 | comparing versions |
| Test | 506 | 680 | 10,880 | sealed; official MIPA test split |

A task is one discharge summary × one phenotype. The model must reply with exactly one JSON object:

```json
{"label": 1}
```

`1` is positive and `0` negative. Every task ends in one of three states, `0`, `1` or `FAIL`. A timeout, server error, truncated reply, unparseable reply, context overflow or exhausted budget is `FAIL`: it is never retried, never repaired and never turned into a negative. A FAIL stays in the evaluation.

## Experiment configurations

| ID | Strategy | Description |
|---|---|---|
| Z | Zero-shot | One request with the note and the phenotype definition |
| B0 | Basic agent | Multi-turn; may search the note and re-read context, or submit at once |
| B1 | Advanced agent | B0 plus three clinical skills (S8–S10); same model, prompt and budget |
| B2 | Cached review | B1's predictions and another model's Z predictions; disagreements go to one anonymous arbitration request |
| C0 / C1 | Offline voting | Majority votes over finished runs; no model requests |
| Oracle | Offline analysis | Any run right counts as recoverable; an upper bound, not a strategy |

Each configuration in `configs/` names one parent run and the one thing it changes.

### Agent skills

| Skill | What it returns |
|---|---|
| `search_note` | Lines containing 1–12 literal terms (at most 40 lines) |
| `read_context` | The lines around one line |
| `discover_evidence` (S8) | Spelling variants of the terms, hits grouped by section, numbers with units |
| `analyze_events` (S9) | The model's events bound to note lines, with subject, time, negation and status |
| `verify_criteria` (S10) | The model's met / not met / unresolved claims against the card's positive rule, insufficient-alone limit and time window |

Skills read only the current note and definition card, and never return a label. An empty result means "not found by this search", not "absent".

### Evaluation

The scorer is independent of the agent code and sends no model requests. It reports:

- **F1 in two views.** *Answered* leaves FAIL out. *All tasks* counts a FAIL on a positive as a false negative and a FAIL on a negative as a false positive, so failing on hard cases cannot raise the score. Both views give per-phenotype F1, Macro-F1 and Micro-F1.
- **Accuracy** over all tasks with a reference (FAIL counts as wrong), and the error rate among answered tasks.
- **Completeness:** FAIL count and reasons, fill rate, and the share of notes with every phenotype answered.
- **Paired comparisons:** every transition between right, wrong and FAIL, corrections and regressions, and a patient-level bootstrap of the Macro-F1 difference (10,000 draws, both runs resampled with the same patients).
- **Cost and skill use:** requests, tokens, latency, tool calls and tool errors.

A paired score also lists which of cards, prompts, tools, criteria and endpoints differ between the runs; a card or endpoint difference marks the pair as not controlled.

## Repository structure

```text
evopheno/
├── core.py          # phenotypes, final states, strict label parsing
├── config.py        # RunConfig and its validation
├── client.py        # llama.cpp endpoint client: token count, context check, no retries
├── data.py          # controlled-area access, partition checks, sealed reference
├── prompts.py       # shared and role prompts, task payload
├── task.py          # one task's input, budget and logged calls
├── runner.py        # single-writer dispatch, resume, prediction export
├── strategies/      # zeroshot, agent, arbitrate
├── skills/          # tool registry and skills (text, discovery, events, criteria, definitions)
└── scoring/         # metrics, paired bootstrap, cost and skill reports, voting

scripts/
├── prepare_dataset.py # build and verify the controlled dataset
├── build_cards.py     # definition-card prose -> frozen card file
├── build_criteria.py  # frozen cards -> S10 criteria
├── run.py             # run one configuration
├── score.py           # score a run, or a candidate against its parent
├── analyze.py         # offline complementarity, voting and skill analysis
└── slurm/             # cluster environment, endpoint check, preflight, batch script

cards/     # definition cards: prose source, frozen card files, S10 criteria
configs/   # experiment configurations
tests/     # offline tests on synthetic notes
```

### Definition cards

`cards/` holds the definitions the runs actually used. They contain no patient data.

| File | Use |
|---|---|
| `MIPA_Definition_Cards_EN.md` | prose source of the current revision (EN-draft-2026-12-20) |
| `frozen_cards_2026-12-20.json` | current cards (library digest `1fedbf5e302a2f14`); B0, B1 and every `-c2` config |
| `criteria_2026-12-20.json` | S10 criteria derived from the current cards (digest `592d1f514ec47b13`) |
| `frozen_cards_2026-12-19.json` | earlier revision (digest `2ae08e6fe563d91f`); the existing zero-shot runs |

Runs read the copies in the controlled area (`controlled/frozen_cards_2026-12-20.json`, `controlled/criteria_2026-12-20.json`); `tests/test_cards.py` checks that the committed files carry the recorded digests and that the current cards rebuild from the prose source.

Design documents are kept locally in `docs/` and are not committed; the definition cards are in `cards/`.

## Installation

Python 3.11 or later. The only runtime dependency is numpy; tests need pytest.

```bash
python3 -m pip install -r requirements.txt
```

## Running local tests

The tests use synthetic notes and a mock endpoint; they need no clinical data or model access.

```bash
python3 -m pytest -q
python3 -m compileall -q evopheno scripts
```

## On the cluster

Copy `scripts/slurm/env.example.sh` to `scripts/slurm/env.sh` (gitignored) and fill in the endpoint routes, model ids, per-slot context sizes, the host allowlist and `EVOPHENO_DATA_ROOT`, the absolute path of the controlled area. Python must run inside a compute session (`srun` or `sbatch`), not on the login node.

```bash
source scripts/slurm/env.sh
```

### Preparing and verifying data

```bash
python scripts/prepare_dataset.py build <discharge.csv> <MIPA-datacard dir>
python scripts/prepare_dataset.py verify

python scripts/build_cards.py cards/MIPA_Definition_Cards_EN.md $EVOPHENO_DATA_ROOT/controlled/frozen_cards_2026-12-20.json
python scripts/build_criteria.py $EVOPHENO_DATA_ROOT/controlled/frozen_cards_2026-12-20.json \
    $EVOPHENO_DATA_ROOT/controlled/criteria_2026-12-20.json
```

`build` never regenerates the salt or reassigns patients once products exist. `verify` reads the sealed reference, including Test, so run it only when that is intended.

### Running zero-shot or an agent

Check the endpoint, then the configuration:

```bash
python scripts/slurm/t0.py --alias gemma31 --out preflight/capabilities.csv
python scripts/slurm/preflight.py --config configs/z-gemma31-build.json
```

Run a pilot on the first three patients, then full runs one after another. `run_configs.sh` runs preflight, the run, scoring, and a paired comparison when the parent run exists:

```bash
sbatch scripts/slurm/run_configs.sh --patients 3 configs/b0-agent-build.json
sbatch scripts/slurm/run_configs.sh configs/z-gemma31-build.json configs/b0-agent-build.json
```

Or run one configuration directly; `--measure` only counts first-turn tokens:

```bash
python scripts/run.py --config configs/b1-agent-build.json --out ../runs/B1-gemma31-build-c2 --measure
python scripts/run.py --config configs/b1-agent-build.json --out ../runs/B1-gemma31-build-c2
```

An interrupted run resumes with the same command. A task that was sent but has no final state stops the resume until the service logs are checked; then `--resolve-unanswered` records it as `FAIL(INTERRUPTED)`.

### Scoring and comparing runs

```bash
python scripts/score.py --run ../runs/Z-gemma31-build-c2 --out ../runs/Z.metrics.json --feedback
python scripts/score.py --run ../runs/Z-gemma31-build-c2 --candidate ../runs/B0-gemma31-build-c2 \
    --out ../runs/B0-vs-Z.json

python scripts/analyze.py complement --run gemma=../runs/Z-gemma31-build-c2 \
    --run med=../runs/Z-med27-build-c2 --out ../runs/an/complement.json
python scripts/analyze.py vote --name C0 --baseline gemma --run gemma=... --run med=... \
    --run oss=... --out ../runs/an/C0.metrics.json
python scripts/analyze.py skills --run ../runs/B1-gemma31-build-c2 \
    --parent ../runs/B0-gemma31-build-c2 --out ../runs/an/B1-skills.json
```

Every read of the reference is logged to `controlled/scoring_log.jsonl`. `--feedback` and `analyze.py` refuse Test.

### Run outputs

| File | Content |
|---|---|
| `run.json` | configuration and fingerprints of tasks, cards, prompts, tool descriptions, criteria and endpoints; a resume must match it |
| `tasks.csv` | the expected tasks |
| `events.jsonl` | every request in full (including note text), reply and tool call |
| `results.jsonl` | one final state per task |
| `predictions.csv` | written once every task has a final state |

Scoring writes `<run_id>.metrics.json` and, for Build and Validation, `<run_id>.feedback.jsonl` with per-example results.

## Adding a skill or a strategy

**A skill:** write a function `(task, args) -> observation` in `evopheno/skills/tools.py` (or a helper module), validate its arguments there, register it in `TOOLS` with its argument description, purpose, expected corrections and risks, open it in a configuration's `skills`, and add tests in `tests/skills/`. The tool descriptions shown to the model are recorded in `run.json`.

**A strategy:** write `async (task, ctx) -> Outcome` in `evopheno/strategies/`, register it in `strategies/__init__.py` and in `config.STRATEGIES`, add a configuration and tests. Strategies send requests only through `ctx.call` and use skills only through `ctx.tool`, so every request and tool call is budgeted and logged.

Neither requires changing the dataset code or the scorer.

## Data privacy and research integrity

**No clinical data is stored in this repository.** Notes, reference labels and run outputs stay in the controlled area on the cluster; all handling of MIMIC-IV data must comply with the PhysioNet Data Use Agreement.

- Partitions are by patient; preflight and scoring recheck that no patient or note spans splits.
- The prediction side reads only the note and the definition card. The reference lives in `sealed/`, kept at mode 000; prediction refuses to start while it is readable, and the scorer opens it only briefly. This is a permission gate under one account, not isolation between users.
- Output directories are created owner-only and refused inside the repository, including through symlinks.
- Requests go only to allowlisted hosts, never through environment proxies, and never follow redirects.
- `.gitignore` and `.githooks/pre-commit` block data files.

## Known limitations

- Rerun variance at temperature 0 on the llama.cpp servers has not been measured.
- The gateway cuts requests off at about 100 seconds, which affects slow models (GPT-OSS).
- B2's arbiter is the same model as the primary agent.
- Selection on Build (for example B2's reviewer) makes Build scores optimistic; confirm on Validation.
- Requests inside the cluster use plain HTTP.

## Research roadmap

The current focus is competitive agent baselines. Later experiments will study whether agents can improve themselves through execution feedback (prompt, skill, workflow and memory evolution), with model weights and phenotype definitions kept fixed.
