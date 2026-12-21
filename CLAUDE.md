# CLAUDE.md: progress and findings

See README.md for the layout; design documents are in the local `docs/` (not committed). This file records progress, findings from the runs, and open decisions as of **2026-12-20**.

## Rules

- **Data stays in the controlled area.** Never commit, print or copy note text, reference labels, doc_key lists or events.jsonl; the repo has a public remote. Output directories must be outside the repo (the code refuses otherwise).
- **Test is sealed.** Do not run, score or analyse it; `analyze.py` and `score.py --feedback` refuse Test.
- **Only the scorer reads the reference.** `sealed/` stays 000; prediction refuses to start while it is readable; scoring opens it inside `data.unsealed()` and logs each read to `controlled/scoring_log.jsonl`.
- **A failure is a failure.** Timeout, server error, truncation, parse failure, context overflow and a failed opinion are all FAIL, with no retry and no fallback to another answer.
- **One change per configuration.** Each candidate names one parent (`parent_id`) and one change (`change`); new cards or templates mean a new run_id.
- Cluster jobs cap concurrency at 4 per model (half of each server's 8 slots) and load one endpoint at a time.
- Code, comments and messages are in English; experiment logic only (no dry-run or test-only branches).

## Experiment design (before RSI)

| Group | Design | Status |
|---|---|---|
| Z | zero-shot, four models | run on the old cards (below); must be rerun on the new cards |
| B0 | Gemma-4 agent + search_note, read_context | `b0-agent-build.json`, not run |
| B1 | B0 + S8, S9, S10 | `b1-agent-build.json`; criteria not yet generated on the cluster |
| B2 | B1 predictions + another model's Z predictions; Gemma arbitrates disagreements (anonymous labels) | `b2-arbitrate-build.json`; reviewer med27 is provisional until the rule is applied after B1 |
| C0 / C1 / Oracle | majority votes and upper bound, no new calls | `analyze.py` ready |

B0 and B1 differ only in the skills they open (same model, prompt, tasks, and budget of 8 requests / 7 tool steps / 8,192 output tokens). B2's reviewer is the Z model with the highest P(right | B1 wrong) − P(wrong | B1 right) on Build. Votes: FAIL abstains; a label needs a strict majority of all voters, otherwise FAIL. Pilot gate: if under 10% of pilot tasks use any tool, find out why before the full runs. Deferred: single-skill ablations, budget sweeps, multiple critics, debate.

## Z results (Build, cards EN-draft-2026-12-19, digest 981325a44bcd30fb)

| Model | Done | FAIL | Macro-F1 | Micro-F1 | Median request |
|---|---|---|---|---|---|
| Gemma-4-31B | 8,256 / 8,256 | 0 | 0.830 | 0.869 | 10.2 s |
| MedGemma-27B | 8,256 / 8,256 | 192 (all CONTEXT, 12 notes) | 0.818 | 0.866 | 4.2 s |
| GPT-OSS-120B | running; at 6,302 / 8,256 | 428 (377 gateway cut-off, 48 CONTEXT, 3 truncated) | — | — | slowest |
| Llama-3.3-70B | not run | — | — | — | endpoint 502 |

**These used the old cards.** After the 2026-12-20 card revision, Z must be rerun on the new cards under new run_ids; B0/B1/B2 and the vote controls must use the same cards, and `analyze.py` refuses to combine runs on different cards.

## Model roles

| Role | Model | Why |
|---|---|---|
| B0 / B1 primary agent | gemma31 | only 32k context fits the full note resent every turn; 0 FAIL in Z |
| B2 arbiter | gemma31 | one request per disagreement; it judges its own B1 answer, so anonymised, shuffled labels only reduce, not remove, self-preference |
| B2 reviewer (cached Z) | med27, provisional | speed is irrelevant for cached predictions; FAIL counts (no fallback): med27 ~2.3%, oss120 6%+; confirm by the selection rule |
| C0 / C1 voters | gemma31, med27, oss120 (+ llama70 if it returns) | no new calls; FAIL abstains |
| oss120 | zero-shot only | the ~100 s gateway cut-off gets worse over multiple turns |
| llama70 | none until the endpoint returns | then Z, as a fourth voter or reviewer candidate |

All configs use cards `controlled/frozen_cards_2026-12-20.json` and run_ids ending `-c2`; B1 uses `controlled/criteria_2026-12-20.json`; B2 reads its opinions from `../runs/<run_id>` (relative to `evopheno-v3/`).

## Findings from the runs

1. **The gateway cuts requests off at about 100 s, and the limit cannot be raised.** 6% of GPT-OSS requests were cut at 95–100 s, well under the 300 s client timeout. They were spread evenly over the run, so the effect is systematic: the slowest requests (usually long or hard notes) always fail, which biases GPT-OSS's score down. The old run recorded them as `TIMEOUT`; the client now records a 5xx as `SERVER_ERROR`. Options, not yet decided: lower GPT-OSS concurrency to shorten each request, lower its reasoning effort, report gateway cut-offs apart from model failures, or mark GPT-OSS as not comparable.
2. **Context limits.** Per-slot n_ctx is 12,544 for GPT-OSS and MedGemma and 32,768 for Gemma-4. About 2% of Build notes exceed 12,544; each such task is `FAIL(CONTEXT)` without stopping the run (the `not_sent` event carries `first_turn`). The agent resends the full note every turn, so its primary model is Gemma-4.
3. **The endpoints are llama.cpp, not vLLM.** Token counts use `/apply-template` + `/tokenize`; overflow returns HTTP 400; a reply's `model` is the GGUF path (the configuration must match or the run is blocked); default sampling is not greedy (configs set temperature 0); GPT-OSS spends about 120 reasoning tokens before each label (max_tokens 1024); MedGemma wraps JSON in code fences (the parser strips one whole-reply fence).
4. **Prefix cache.** With the note before the definition, the 16 phenotypes of a note share a prefix; the Gemma pilot's median request fell from 20 s to 9 s with the same results.
5. **Llama-3.3-70B has returned 502 throughout.** `run_configs.sh` skips an endpoint that is down.
6. **Cluster pitfalls.** `sbatch --wrap` runs sh without `module`, so scripts use `#!/bin/bash -l`; `scancel -n a,b` did not match, so cancel by job id; never overwrite a script a running job is executing (bash reads it as it goes). The cluster default umask is 0002; project directories are now owner-only. Still for the user: `umask 077` in `~/.bashrc`, and removing old test outputs (`mipa/output`, `mipa-workspace/experiments/results*`, `reports`).
7. **Fixed in code.** `--measure` was sequential (now 16 at a time); several models' feedback overwrote one feedback.jsonl (now `<model>.feedback.jsonl`); running out of tool steps failed the whole task (now an observation, so the model can still submit).

## Definition cards and S10

- **Card revision EN-draft-2026-12-20** (definitions_sha256 4ff9f4e8e958cfd8, library digest 1fedbf5e302a2f14, criteria digest 592d1f514ec47b13) changed four cards' text only: T2D's Insufficient alone now reads "insulin use without an identified type 2 diabetes diagnosis" (from the card's own positive rule and the T1D card's wording; the original source, Supplementary Table S1, is not yet checked); HFpEF, HFrEF and metastatic cancer lose their "Flag …" instructions, which a 0/1 answer cannot carry (no time rule was invented); the shared rules are binary with no mention = 0.
- **Deliberately unchanged:** HTN's "essential", RA's "describes the disease", SLE, obesity without a BMI, whether lymphoma is a blood cancer, GLP-1 drugs and diet control, the alcohol threshold, the HFpEF name, which LVEF value governs, and whether HFpEF and HFrEF can both be 1. These are study definitions that need the original annotation standard.
- **"Insufficient alone" is not an exclusion rule:** one piece of evidence failing does not make the phenotype negative (e.g. BMI = 30 with a qualifying surgery).
- **S10 criteria-v2:** three criteria per card (`I` positive rule, `L` insufficient alone, `T` time window), each the whole field text, generated mechanically with no thresholds and no AND/OR splitting, so no sign-off is needed. The old hand split dropped modifiers (PE lost "active", dementia kept a bare "delirium") and treated "insufficient alone" as a veto. The tool only files met / not_met / unresolved claims and keeps both sides of a conflict.
- A low F1 alone does not show that card wording is at fault; measuring that needs a run that changes only the wording.

## Next steps

1. Archive GPT-OSS's old-card Z run when it finishes; do not use it in comparisons.
2. On the cluster, build the new cards into `controlled/frozen_cards_2026-12-20.json` (not over the file in use) and criteria-v2 into `controlled/criteria_2026-12-20.json`; run preflight.
3. Rerun Z on the new cards (Gemma first, as B0's parent; then MedGemma and GPT-OSS with a decision on finding 1).
4. 3-patient pilots of B0 and B1 → check tool use → full Build runs.
5. `analyze.py complement / vote / skills` → choose B2's reviewer by the rule → B2 → promising configs on Val.
