# EvoPheno v3: phenotype extraction from MIMIC-IV discharge summaries

Compares zero-shot, agent and review strategies on the MIPA dataset (MIMIC-IV discharge summaries, 16 phenotypes, 1,388 notes) to find a competitive base agent for later self-improvement (RSI). A task is one note × one phenotype; the answer is strictly `{"label": 0|1}`. A timeout, server error, truncation, parse failure or context overflow is `FAIL`, with no retry and no fallback.

> **No data lives in this repo.** Notes, reference labels and run outputs stay in the controlled area on the cluster (`e01-controlled/`, `runs/`). The PhysioNet DUA forbids sharing them; `.gitignore` and `.githooks/pre-commit` block data files, and the code refuses to write outputs inside the repo.

## Layout

```
evopheno/                 core package
  core.py                 phenotypes, final states, strict JSON / label parsing
  config.py               RunConfig: strategy, model roles, budget, skills, opinions
  client.py               llama.cpp client: token count, context check, host allowlist, no retry
  data.py                 controlled area: partition check, note hashes, task list, sealed reference, output guard
  prompts.py              shared block + role block + task payload (note before definition)
  task.py                 TaskInput / Outcome / Budget / Context (every request and tool call is logged)
  runner.py               single-writer dispatch, resume, results.jsonl / predictions.csv
  strategies/             zeroshot · agent (multi-turn with skills) · arbitrate (cached-opinion review)
  skills/                 tools.py registry; text (coordinates), discovery (S8), events (S9), criteria (S10), definitions
  scoring/                independent scorer: metrics (F1, pairing, bootstrap), report (cost, telemetry), ensemble (vote, complementarity, oracle)
scripts/
  e01_dataset.py          build / verify the controlled area
  build_cards.py          definition-card prose -> frozen card file
  build_criteria.py       frozen cards -> S10 criteria (whole I / L / T fields per card)
  run.py                  run one configuration (--measure counts tokens, --patients N for a pilot)
  score.py                score one run, or --candidate against its parent; --feedback per example (not Test)
  analyze.py              offline analysis: complement / vote / skills; no model requests
  slurm/                  env.example.sh, preflight.py, t0.py (endpoint check), run_configs.sh
configs/                  z-<model>-build (zero-shot), b0-agent-build, b1-agent-build, b2-arbitrate-build
tests/                    offline tests named by acceptance id (D data, I client, AG strategies, R runner, M scoring)
docs/                     design documents, local only (not committed)
MIPA-datacard/            the public dataset card, local only
```

## Design documents (`docs/`, local)

| File | Content |
|---|---|
| 01_Research.md | research questions and hypotheses |
| 02_Protocol.md | data boundary, split use, experiment order, cost records |
| 03_Architecture.md | modules and contracts |
| 04_Agent_Guide.md | agent loop, skills and review hypotheses |
| 05_Engineering.md | isolation, logging and permissions |
| 06_Acceptance.md | acceptance items (tests use these ids) |
| 07_Roadmap.md | roadmap and the before-RSI experiment groups |
| MIPA_Definition_Cards_EN.md | the 16 definition cards (source of the frozen card file) |

## Commands

```bash
python3 -m pytest -q                                   # local tests; no data or models needed

# on the cluster, in evopheno-v3/, after `source scripts/slurm/env.sh`
python scripts/slurm/t0.py --alias gemma31 --out preflight/capabilities.csv
python scripts/slurm/preflight.py --config configs/b0-agent-build.json
sbatch scripts/slurm/run_configs.sh --patients 3 configs/b0-agent-build.json   # pilot
sbatch scripts/slurm/run_configs.sh configs/b0-agent-build.json configs/b1-agent-build.json
python scripts/analyze.py complement --run a=../runs/X --run b=../runs/Y --out ../runs/an/c.json
```

A run writes `../runs/<run_id>/` (directory 0700, files 0600): `run.json` (configuration and input fingerprints; a resume must match), `tasks.csv`, `events.jsonl` (every request in full, including note text), `results.jsonl`, `predictions.csv`. Scoring writes `<run_id>.metrics.json` and, for Build/Val, `<run_id>.feedback.jsonl`.
