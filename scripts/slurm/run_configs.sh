#!/bin/bash -l
#SBATCH -J evo-run
#SBATCH -p batch
#SBATCH -n 1
#SBATCH -c 2
#SBATCH --mem=8G
#SBATCH -t 5-00:00:00
#SBATCH -o ../runs/%x_%j.out
#
# 依次跑若干配置,一次只压一个端点;每个配置跑完即评分,有父版就配对比较。
#
#   cd /labs/sarkerlab/zlin252/mipa/evopheno-v3
#   sbatch scripts/slurm/run_configs.sh configs/b0-agent-build.json configs/b1-agent-build.json
#   sbatch scripts/slurm/run_configs.sh --patients 3 configs/b0-agent-build.json   # 试跑
#
# 产物:../runs/<run_id>/,评分 ../runs/<run_id>.metrics.json(及 .feedback.jsonl),
# 父版存在时另写 ../runs/<run_id>.vs-parent.json;开放技能的配置另写 .skills.json。
# 父版按 ../runs/<parent_id> 查找(Z 的结果在 z-build/ 下,用软链接指过去)。
# 中断后同一命令重投即可续跑。
set -uo pipefail
umask 077

module load python/3.13 && . .venv/bin/activate && source scripts/slurm/env.sh &&
    python -c "import evopheno" || { echo "环境初始化失败"; exit 1; }

RUNS=../runs
EXTRA=()
if [ "${1:-}" = --patients ]; then
    EXTRA=(--patients "$2"); RUNS=../runs/pilot; shift 2
fi
mkdir -p "$RUNS" && chmod 700 "$RUNS"
declare -A ROUTE=([gemma31]=gemma4 [med27]=medgemma-27b [llama70]=llama3_70B [oss120]=gpt-oss-120b)

field() { python -c "import json,sys; c=json.load(open(sys.argv[1])); print(eval(sys.argv[2]))" "$1" "$2"; }
up() { [ "$(curl -s -m 15 -o /dev/null -w '%{http_code}' "$EVO_LLM_BASE/${ROUTE[$1]}/v1/models")" = 200 ]; }

for cfg in "$@"; do
    run_id=$(field "$cfg" 'c["run_id"]')
    alias=$(field "$cfg" 'c["models"]["main"]')
    parent=$(field "$cfg" 'c.get("parent_id") or ""')
    skills=$(field "$cfg" 'len(c.get("skills", []))')
    echo "===== $run_id ($alias)  $(date '+%F %T')"
    up "$alias" || { echo "跳过 $run_id:端点不可用"; continue; }
    python scripts/slurm/preflight.py --config "$cfg" || { echo "跳过 $run_id:预检未通过"; continue; }
    python -u scripts/run.py --config "$cfg" --out "$RUNS/$run_id" "${EXTRA[@]}" || {
        echo "$run_id 运行中止(见上),继续下一个配置"; continue; }

    python scripts/score.py --run "$RUNS/$run_id" --out "$RUNS/$run_id.metrics.json" --feedback
    if [ -n "$parent" ] && [ -f "$RUNS/$parent/predictions.csv" ]; then
        python scripts/score.py --run "$RUNS/$parent" --candidate "$RUNS/$run_id" \
            --out "$RUNS/$run_id.vs-parent.json"
    fi
    if [ "$skills" -gt 0 ] && [ -n "$parent" ] && [ -f "$RUNS/$parent/predictions.csv" ]; then
        python scripts/analyze.py skills --run "$RUNS/$run_id" --parent "$RUNS/$parent" \
            --out "$RUNS/$run_id.skills.json"
    fi
    python - "$RUNS/$run_id" <<'EOF'
import json, pathlib, sys
run = pathlib.Path(sys.argv[1])
m = json.loads(run.with_name(run.name + ".metrics.json").read_text())
print({k: m.get(k) for k in ("k", "n", "fail", "accuracy", "macro_f1", "micro_f1")})
print("cost:", {k: m["cost"].get(k) for k in ("requests_sent", "input_tokens",
                                              "output_tokens", "tool_calls_by_name")})
for name in (".vs-parent.json", ".skills.json"):
    p = run.with_name(run.name + name)
    if p.exists():
        d = json.loads(p.read_text())
        if "net_corrections" in d:
            print("vs parent:", {k: d[k] for k in ("corrections", "regressions",
                                                   "net_corrections", "delta_macro_f1_pp")},
                  "CI95:", d["bootstrap"].get("ci95_pp"))
        if "usage" in d:
            u = d["usage"]
            print("skills:", {k: u[k] for k in ("tasks_using_any_tool", "tasks_using_advanced",
                                                "first_turn_submit_rate", "calls_by_name")})
EOF
done
echo "===== 全部结束 $(date '+%F %T')"
