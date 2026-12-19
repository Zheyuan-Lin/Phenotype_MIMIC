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
# 四个别名与它们的 served_model_id 已在 evopheno/client.py 的
# MODEL_ALIASES 里登记;这里只填**它们住在哪**。

export E01_DATA_ROOT="$HOME/mimic-controlled/e01"
export E01_DATASET_VERSION="E01-v1"

# 基址与白名单。白名单**不能为空** —— 空白名单等于不设限。
export EVO_LLM_BASE="http://CHANGE-ME:8000"
export EVO_ALLOWED_HOSTS="CHANGE-ME"

# gpt-oss-120b —— chat 接口
export EVO_OSS120_MODEL="gpt-oss-120b"
export EVO_OSS120_ROUTE="${EVO_LLM_BASE}/gpt-oss-120b"
export EVO_OSS120_CONTEXT="CHANGE-ME"     # 服务声明的上下文上限(token)

# Llama-3.3-70B —— chat 接口
export EVO_LLAMA70_MODEL="meta-llama/Llama-3.3-70B-Instruct"
export EVO_LLAMA70_ROUTE="${EVO_LLM_BASE}/llama3_70B"
export EVO_LLAMA70_CONTEXT="CHANGE-ME"     # 服务声明的上下文上限(token)

# gemma-4-31B —— chat 接口
export EVO_GEMMA31_MODEL="google/gemma-4-31B"
export EVO_GEMMA31_ROUTE="${EVO_LLM_BASE}/gemma4"
export EVO_GEMMA31_CONTEXT="CHANGE-ME"     # 服务声明的上下文上限(token)

# medgemma-27b —— **只有 completions**。消息的拼法记作模板 completions.v3,进 run.json。
export EVO_MED27_MODEL="google/medgemma-27b-text-it"
export EVO_MED27_ROUTE="${EVO_LLM_BASE}/medgemma-27b"
export EVO_MED27_CONTEXT="CHANGE-ME"     # 服务声明的上下文上限(token)
export EVO_MED27_API="completions"

