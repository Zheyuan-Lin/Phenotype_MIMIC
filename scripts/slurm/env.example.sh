# 端点身份由**受控环境注入**,不写进仓库(§04.1)。
# 把本文件抄成 env.sh 填好真实值,env.sh 已被 .gitignore 排除。
#
#   source scripts/slurm/env.sh
#   python3 scripts/slurm/t0.py --alias oss120 --out preflight/capabilities.csv
#   python3 scripts/slurm/preflight.py --config runs/z-oss120.json
#
# 主机名、路由与凭据都不进这个仓库 —— 它有公开远端。BMI 的 LLM 文档给了
# 集群内与 VPN 两种基址,按你所在的网络填 EVO_LLM_BASE 即可:
#
#   集群内   http://<内网主机>:8000
#   VPN 代理 https://<代理主机>/<路径>
#
# 服务是 llama.cpp(GGUF)。回包里的 model 是服务端 GGUF 路径,请求里的 model 名
# 会被忽略 —— 所以 *_MODEL 必须填 /v1/models 返回的 id,客户端据此核对身份。
# *_CONTEXT 填 /props 里 default_generation_settings.n_ctx(每个槽位的上下文),
# 不是 n_ctx_train。t0.py 会核对两者一致。

# 集群默认 umask 是 0002(新文件组可读写)。本项目产物含病历原文与金标,一律仅本人可读。
umask 077

export E01_DATA_ROOT="$HOME/mimic-controlled/e01"
export E01_DATASET_VERSION="E01-v1"

# 基址与白名单。白名单**不能为空** —— 空白名单等于不设限。
export EVO_LLM_BASE="http://CHANGE-ME:8000"
export EVO_ALLOWED_HOSTS="CHANGE-ME"

# gpt-oss-120b —— 推理内容在 reasoning_content,占输出 token:max_tokens 要留余量
export EVO_OSS120_MODEL="gguf_models/unsloth/gpt-oss-120b-GGUF/gpt-oss-120b-F16.gguf"
export EVO_OSS120_ROUTE="${EVO_LLM_BASE}/gpt-oss-120b"
export EVO_OSS120_CONTEXT="12544"

# Llama-3.3-70B —— 2026-12-19 探测时 502(服务未起)
export EVO_LLAMA70_MODEL="CHANGE-ME"     # 服务恢复后取 /v1/models 的 id
export EVO_LLAMA70_ROUTE="${EVO_LLM_BASE}/llama3_70B"
export EVO_LLAMA70_CONTEXT="CHANGE-ME"

# gemma-4-31B
export EVO_GEMMA31_MODEL="gguf_models/unsloth/gemma-4-31B-it-GGUF/BF16/gemma-4-31B-it-BF16-00001-of-00002.gguf"
export EVO_GEMMA31_ROUTE="${EVO_LLM_BASE}/gemma4"
export EVO_GEMMA31_CONTEXT="32768"

# medgemma-27b —— chat 接口可用且比 completions 稳(completions 会续写不停)。
# 回复常带 ```json 围栏,客户端整段剥除。
export EVO_MED27_MODEL="gguf_models/unsloth/medgemma-27b-text-it-GGUF/BF16/medgemma-27b-text-it-BF16-00001-of-00002.gguf"
export EVO_MED27_ROUTE="${EVO_LLM_BASE}/medgemma-27b"
export EVO_MED27_CONTEXT="12544"
