# CLAUDE.md

Development constraints, scientific invariants and commands for EvoPheno. README.md describes the framework; design documents are in the local `docs/` (not committed).

## Data rules

- Never commit, print or copy note text, reference labels, doc_key lists, `events.jsonl` or feedback files. The repository has a public remote.
- Run outputs live outside the repository; `data.guard_output` and `scoring.write` refuse repo paths, symlinks included.
- Test is sealed: do not run, score or analyse it. `analyze.py` and `score.py --feedback` refuse Test; a Test configuration needs `frozen: true`.
- Only the scorer reads the reference, through `data.reference`, and every read is logged to `controlled/scoring_log.jsonl`. `sealed/` stays at mode 000; prediction refuses to start when it is readable. This is a permission gate under one account, not isolation.
- Never regenerate the dataset salt, change the split seed, or reassign patients.

## Scientific invariants

- A task is one note × one phenotype; the only accepted reply is `{"label": 0}` or `{"label": 1}`; final states are `0`, `1`, `FAIL`.
- A failure is FAIL: no retry, no repair, no fallback to another answer, and never a negative. A FAIL stays in every denominator.
- F1 is reported twice: answered-only, and over all tasks with FAIL counted as an error. Report both whenever runs differ in FAIL counts.
- One change per configuration: each names one `parent_id` and one `change`. New cards, prompts or tool descriptions mean a new run_id; `run.json` refuses a resume when any fingerprint changes.
- A pair compared across different cards or endpoints is not controlled (`score.py` reports `differences`); label it preliminary.
- Tasks never share state: each gets a fresh Context and budget, and sees only its note and card. B2 opinions are prediction files, never the reference.
- Skills never return a label; an empty result means "not found", not "absent".
- Do not change definition cards, budgets, prompts or partitions as part of a refactor.
- `cards/` is the committed record of every card revision a run used; a new revision is a new file with its digest pinned in `tests/test_cards.py`, never an edit to an existing one.

## Code

- Plain Python; numpy is the only runtime dependency. Code, comments and messages in English.
- Experiment logic only: no dry-run or test-only branches in source.
- Validate at trust boundaries (configuration, dataset files, model replies, tool arguments, prediction files), once.
- New skill: function + `TOOLS` entry in `skills/tools.py`, enable in a config, tests in `tests/skills/`. New strategy: function in `strategies/`, register in `strategies/__init__.py` and `config.STRATEGIES`, config, tests.

## Cluster

- Python runs only inside `srun` / `sbatch`, never on the login node. `scp` is blocked; copy with `ssh ... 'cat > file' < file`.
- Each model runs at concurrency 4 (half of a server's 8 slots), one endpoint at a time.
- `EVOPHENO_DATA_ROOT` names the controlled area (`E01_DATA_ROOT` is still read as a fallback for old `env.sh` files).
- Never overwrite a script a running job is executing; deploy new code to a separate directory.
- The gateway cuts requests off at about 100 s; such replies are `SERVER_ERROR`.

## Commands

```bash
python3 -m pytest -q
python3 -m compileall -q evopheno scripts

source scripts/slurm/env.sh
python scripts/slurm/preflight.py --config configs/<config>.json
sbatch scripts/slurm/run_configs.sh [--patients N] configs/<a>.json configs/<b>.json
python scripts/score.py --run ../runs/<parent> --candidate ../runs/<run> --out ../runs/<run>.vs-parent.json
python scripts/analyze.py complement|vote|skills ...
```
