# Endpoint identity is injected by the environment, never committed (the repo is public).
# Copy this file to env.sh (gitignored) and fill in the real values.
#
#   source scripts/slurm/env.sh
#   python3 scripts/slurm/t0.py --alias gemma31 --out preflight/capabilities.csv
#   python3 scripts/slurm/preflight.py --config configs/z-gemma31-build.json
#
# The servers are llama.cpp (GGUF). A reply's "model" is the server's GGUF path, so
# *_MODEL must be the id from /v1/models. *_CONTEXT is the per-slot n_ctx from /props
# (default_generation_settings.n_ctx), not n_ctx_train; t0.py checks they agree.

# Outputs contain note text and labels: owner-only. The cluster default umask is 0002.
umask 077

export EVOPHENO_DATA_ROOT="$HOME/mimic-controlled/evopheno"   # absolute path to the controlled area

# Base URL and host allowlist; an empty allowlist is refused.
export EVO_LLM_BASE="http://CHANGE-ME:8000"
export EVO_ALLOWED_HOSTS="CHANGE-ME"

# gpt-oss-120b: reasoning tokens count against max_tokens
export EVO_OSS120_MODEL="gguf_models/unsloth/gpt-oss-120b-GGUF/gpt-oss-120b-F16.gguf"
export EVO_OSS120_ROUTE="${EVO_LLM_BASE}/gpt-oss-120b"
export EVO_OSS120_CONTEXT="12544"

# Llama-3.3-70B: fill in from /v1/models and /props once the service is up
export EVO_LLAMA70_MODEL="CHANGE-ME"
export EVO_LLAMA70_ROUTE="${EVO_LLM_BASE}/llama3_70B"
export EVO_LLAMA70_CONTEXT="CHANGE-ME"

export EVO_GEMMA31_MODEL="gguf_models/unsloth/gemma-4-31B-it-GGUF/BF16/gemma-4-31B-it-BF16-00001-of-00002.gguf"
export EVO_GEMMA31_ROUTE="${EVO_LLM_BASE}/gemma4"
export EVO_GEMMA31_CONTEXT="32768"

# medgemma-27b: often wraps JSON in a code fence, which the parser strips
export EVO_MED27_MODEL="gguf_models/unsloth/medgemma-27b-text-it-GGUF/BF16/medgemma-27b-text-it-BF16-00001-of-00002.gguf"
export EVO_MED27_ROUTE="${EVO_LLM_BASE}/medgemma-27b"
export EVO_MED27_CONTEXT="12544"
