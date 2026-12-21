# EvoPheno v3 · MIMIC-IV 出院小结表型抽取

在 MIPA 数据集(MIMIC-IV 出院小结,16 个表型,1,388 份小结)上比较零样本、Agent 与复核策略,为后续自我改进(RSI)找到有竞争力的基础 Agent。每个任务是「一份小结 × 一个表型」,输出严格二元 `{"label": 0|1}`;失败(超时、截断、解析失败、超出上下文)记 `FAIL`,不回退、不重试。

> **数据不在仓库里。** 病历原文、参考标签和运行产物只存在于受控区(集群 `e01-controlled/` 与 `runs/`)。PhysioNet DUA 禁止外传;`.gitignore` 与 `.githooks/pre-commit` 拦截数据文件,代码也拒绝把产物写进仓库。

## 目录

```
evopheno/                 核心包
  core.py                 表型清单、终态、严格 JSON/标签解析
  config.py               RunConfig:策略、模型角色、预算、技能、复核、缓存意见
  client.py               llama.cpp 端点客户端:计数、上下文判断、主机白名单、不重试
  data.py                 受控区读取:分区核验、原文哈希、任务清单、封存参考、产物目录守卫
  prompts.py              共享块 + 角色块 + 任务载荷(正文在前、定义在后)
  task.py                 TaskInput / Outcome / Budget / Context(每次请求与工具调用都留痕)
  runner.py               单写入者派发、续跑判定、results.jsonl / predictions.csv
  strategies/             zeroshot · agent(多轮 + 技能) · review(实时复核) · arbitrate(缓存意见仲裁)
  skills/                 技能实现:tools.py 登记表;text / discovery(S8) / events(S9) / criteria(S10)
  scoring/                独立评分器:metrics(F1、配对、bootstrap) · report(成本、技能遥测) · ensemble(投票、互补、Oracle)
scripts/
  e01_dataset.py          构建/核验受控区(名册、原文、封存参考)
  build_cards.py          定义卡文稿 → 冻结卡包
  build_criteria.py       冻结卡包 → S10 条件集(每卡 I/L/T 三条整段原文)
  run.py                  跑一个配置(--measure 只计 token,--patients N 试跑)
  score.py                评分;--candidate 配对比较;--feedback 逐例反馈(Test 拒绝)
  analyze.py              离线分析:complement / vote / skills,不发模型请求
  slurm/                  集群:env.example.sh、preflight、t0 端点核验、probe_endpoints、run_configs.sh、z_build.sh
configs/                  z-<模型>-build(零样本)· b0-agent-build · b1-agent-build
tests/                    按验收编号组织(D 数据、I 客户端、AG 策略、R 运行器、M 评分),全部离线可跑
docs/                     设计文档,本地保存、不入库(01 研究 … 07 路线、定义卡文稿)
MIPA-datacard/            官方数据卡(本地,不入库)
```

## 设计文档(`docs/`,本地)

| 文件 | 内容 |
|---|---|
| 01_Research.md | 研究问题与假设 |
| 02_Protocol.md | 数据边界、分区用途、实验顺序、成本记录 |
| 03_Architecture.md | 模块划分与契约 |
| 04_Agent_Guide.md | Agent 循环、技能、复核的设计假设 |
| 05_Engineering.md | 工程约束(隔离、留痕、权限) |
| 06_Acceptance.md | 验收项(测试按此编号) |
| 07_Roadmap.md | 实现路线与 Before-RSI 实验组 |
| MIPA_Definition_Cards_EN.md | 16 张定义卡文稿(冻结卡包由它生成) |

## 常用命令

```bash
python3 -m pytest -q                                   # 本地测试,不需要数据和模型

# 集群(在 evopheno-v3/ 下,先 source scripts/slurm/env.sh)
python scripts/slurm/preflight.py --config configs/b0-agent-build.json
sbatch scripts/slurm/run_configs.sh --patients 3 configs/b0-agent-build.json   # 试跑
sbatch scripts/slurm/run_configs.sh configs/b0-agent-build.json configs/b1-agent-build.json
python scripts/analyze.py complement --run a=../runs/X --run b=../runs/Y --out ../runs/an/c.json
```

产物写到 `../runs/<run_id>/`(0700,文件 0600):`run.json`(配置与输入指纹,续跑须一致)、`tasks.csv`、`events.jsonl`(每次请求全文,含病历)、`results.jsonl`、`predictions.csv`;评分写 `<run_id>.metrics.json` 等。
