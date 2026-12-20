#!/bin/bash -l
#SBATCH -J z-build
#SBATCH -p batch
#SBATCH -n 1
#SBATCH -c 2
#SBATCH --mem=8G
#SBATCH -t 3-00:00:00
#SBATCH -o ../runs/z-build/%x_%j.out
#
# Z 零样本 × Build,四个模型依次跑,一次只压一个端点。
#
#   cd /labs/sarkerlab/zlin252/mipa/evopheno-v3
#   mkdir -p ../runs/z-build && sbatch scripts/slurm/z_build.sh
#   sbatch scripts/slurm/z_build.sh gemma31 med27        # 只跑指定模型
#
# 顺序:gemma31 → med27 → llama70 → oss120。gpt-oss 每个标签都要先花约 120 个
# 推理 token,又不吃并发,放最后。每个模型的在途请求上限是配置里的 concurrency
# (4,即服务 8 个槽位的一半),给实验室其他人留出余量。
#
# 中断后同一命令重投即可续跑:已有终态跳过。若提示“已发出请求但没有终态”,
# 先查服务记录,再对该模型加 --resolve-unanswered 手动续跑。
set -uo pipefail
umask 077

# 环境装不起来就整体退出,不要逐个模型“预检未通过”地跳过
module load python/3.13 && . .venv/bin/activate && source scripts/slurm/env.sh &&
    python -c "import evopheno" || { echo "环境初始化失败"; exit 1; }

RUNS=../runs/z-build
BASE_URL=${EVO_LLM_BASE}
declare -A ROUTE=([gemma31]=gemma4 [med27]=medgemma-27b [llama70]=llama3_70B [oss120]=gpt-oss-120b)
[ $# -gt 0 ] && MODELS=("$@") || MODELS=(gemma31 med27 llama70 oss120)

up() { [ "$(curl -s -m 15 -o /dev/null -w '%{http_code}' "$BASE_URL/${ROUTE[$1]}/v1/models")" = 200 ]; }

for alias in "${MODELS[@]}"; do
    echo "===== $alias  $(date '+%F %T')"
    if ! up "$alias"; then
        echo "跳过 $alias:端点不可用"; continue
    fi
    if [ "$alias" = llama70 ]; then
        # 服务恢复后才知道 GGUF 路径与每槽上下文,现取现填,再走一遍 T0。
        export EVO_LLAMA70_MODEL=$(curl -s "$BASE_URL/llama3_70B/v1/models" |
            python -c 'import json,sys; print(json.load(sys.stdin)["data"][0]["id"])')
        export EVO_LLAMA70_CONTEXT=$(curl -s "$BASE_URL/llama3_70B/props" |
            python -c 'import json,sys; print(json.load(sys.stdin)["default_generation_settings"]["n_ctx"])')
        python scripts/slurm/t0.py --alias llama70 --out preflight/capabilities.csv || {
            echo "跳过 llama70:T0 未通过"; continue; }
    fi
    cfg=configs/z-$alias-build.json
    if ! python scripts/slurm/preflight.py --config "$cfg"; then
        echo "跳过 $alias:预检未通过"; continue
    fi
    python -u scripts/run.py --config "$cfg" --out "$RUNS/$alias" || {
        echo "$alias 运行中止(见上),继续下一个模型"; continue; }
    python scripts/score.py --run "$RUNS/$alias" --out "$RUNS/$alias.metrics.json" --feedback &&
        python - "$RUNS/$alias.metrics.json" <<'EOF'
import json, sys
m = json.load(open(sys.argv[1]))
keys = ("k", "n", "a", "fail", "accuracy", "macro_f1", "macro_f1_estimable_only", "micro_f1")
print({k: m.get(k) for k in keys})
print("cost:", {k: m["cost"].get(k) for k in ("requests_sent", "input_tokens", "output_tokens",
                                              "usage_missing", "task_latency_ms_median")})
EOF
done
echo "===== 全部结束 $(date '+%F %T')"
