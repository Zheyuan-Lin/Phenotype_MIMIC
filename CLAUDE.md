# CLAUDE.md — 进度与发现

仓库结构见 README.md;设计文档在本地 `docs/`(不入库)。本文件记录截至 **2026-12-20** 的进度、运行中发现的问题和尚未决定的事项。

## 必须遵守

- **数据不出受控区。** 不提交、不打印、不复制病历原文、参考标签、doc_key 列表或 events.jsonl;仓库有公开远端。产物目录必须在仓库外(代码会拒绝)。
- **Test 封存。** 不跑、不评分、不做选择分析;`analyze.py` 与 `score.py --feedback` 已拒绝 Test。
- **参考只给评分器。** `sealed/` 平时 000,预测侧开跑前核对读不到;评分经 `data.unsealed()` 读完即封回,每次记入 `controlled/scoring_log.jsonl`。
- **失败即失败。** 超时、截断、解析失败、超上下文、复核或意见失败都记 FAIL,不重试、不回退到另一答案。
- **一次只改一处。** 每个候选配置声明唯一父版与改动(`parent_id`、`change`);换卡、换模板都是新运行号。
- 集群任务控制并发(每模型 4,即服务 8 槽位的一半),一次只压一个端点。

## 实验设计(Before RSI)

| 组 | 设计 | 状态 |
|---|---|---|
| Z | 四模型零样本 | 旧卡版本已跑(见下);需在新卡上重跑 |
| B0 | Gemma-4 Agent + search_note、read_context | 配置就绪,未跑 |
| B1 | B0 + S8、S9、S10 | 配置就绪,条件集未在集群生成 |
| B2 | B1 预测 + 另一模型 Z 预测;分歧时 Gemma 仲裁(匿名标签) | 代码就绪,复核模型待按规则选定 |
| C0 / C1 / Oracle | 多数投票与上限,零新增调用 | `analyze.py` 就绪 |

B0 与 B1 只差开放的技能(同模型、提示、任务、预算 8 请求 / 7 工具 / 输出 8,192 token)。B2 复核模型规则:Build 上 P(对 | B1 错) − P(错 | B1 对) 最大者。投票:FAIL 弃权,须全部投票者严格多数,否则 FAIL。试跑门槛:3 人试跑中用工具的任务不足 10% 时先查原因。暂缓:单技能消融、预算梯度、多 Critic、辩论。

## Z 结果(Build,卡版本 EN-draft-2026-12-19,摘要 981325a44bcd30fb)

| 模型 | 完成 | FAIL | Macro-F1 | Micro-F1 | 请求中位时延 |
|---|---|---|---|---|---|
| Gemma-4-31B | 8,256 / 8,256 | 0 | 0.830 | 0.869 | 10.2 s |
| MedGemma-27B | 8,256 / 8,256 | 192(全部 CONTEXT,12 份小结) | 0.818 | 0.866 | 4.2 s |
| GPT-OSS-120B | 运行中,6,302 / 8,256 时 | 428(377 网关截断、48 CONTEXT、3 截断) | — | — | 最慢 |
| Llama-3.3-70B | 未跑 | — | — | — | 端点 502 |

**这些结果用的是旧卡。** 2026-12-20 卡修订后,Z 要在新卡上重跑(新运行号),B0/B1/B2 和投票对照都必须与之同卡;`analyze.py` 会拒绝组合不同卡的运行。

## 运行中发现的问题

1. **网关约 100 秒截断,且无法提高。** GPT-OSS 有 6% 请求在 95–100 s 被切断(远低于客户端 300 s 超时),客户端记为 `TIMEOUT`。均匀分布于整轮,是系统性的:耗时长的(通常是长或难的小结)必然失败,会压低 GPT-OSS 分数。可选应对(未决定):降低 GPT-OSS 并发以缩短单次耗时;降低其推理强度;报告时把网关截断与模型失败分列;或在比较中把 GPT-OSS 标为不可比。
2. **上下文上限。** 每槽位 n_ctx:GPT-OSS、MedGemma 12,544;Gemma-4 32,768。Build 约 2% 的小结超过 12,544,超限按任务记 `FAIL(CONTEXT)`、不阻断整轮(`not_sent` 事件带 `first_turn`)。Agent 每轮重发全文,所以 Agent 主模型选 Gemma-4。
3. **端点是 llama.cpp,不是 vLLM。** 计数走 `/apply-template` + `/tokenize`;超限返回 HTTP 400;回包 `model` 是 GGUF 路径(配置必须一致,否则阻断);默认采样非贪心(配置显式 temperature 0);GPT-OSS 每个标签先花约 120 个推理 token(max_tokens 设 1024);MedGemma 会给 JSON 套代码栅栏(解析器会剥离)。
4. **前缀缓存。** 载荷改为正文在前、定义在后后,同一小结的 16 个表型共享前缀,Gemma 试跑中位时延 20 s → 9 s,结果不变。
5. **Llama-3.3-70B 端点一直 502。** `z_build.sh` / `run_configs.sh` 在轮到它时会重新探测。
6. **集群操作。** `sbatch --wrap` 用 sh,没有 `module`,脚本须 `#!/bin/bash -l`;`scancel -n a,b` 没匹配上,要按作业号取消;正在运行的 sbatch 脚本不能覆盖(bash 边跑边读)。集群默认 umask 0002,项目目录已收紧为仅本人;`~/.bashrc` 的 `umask 077` 和旧 test 产物(`mipa/output`、`mipa-workspace/experiments/results*`、`reports`)需用户自行处理。
7. **已修的代码问题。** `--measure` 原为串行(改为 16 路并发);多个模型评分写同一个 feedback.jsonl 互相覆盖(改为 `<模型>.feedback.jsonl`);工具次数用完原会让整项任务 FAIL(改为返回观察,模型仍可提交)。

## 定义卡与 S10

- **卡修订 EN-draft-2026-12-20**(摘要 8f2cc035d5954c10),只改四张卡的措辞:T2D 的 Insufficient alone 明确为「没有二型诊断的胰岛素使用」(依据本卡阳性规则和 T1D 卡的同类措辞;原始来源 Supplementary Table S1 尚未核对);HFpEF、HFrEF、转移癌删去无法用 0/1 执行的 “Flag …” 指令(**未**自定时间规则);文档的共享规则改为二元、未提及判 0。
- **刻意未改**:HTN 的 essential、RA 的 “describes the disease”、SLE、肥胖无 BMI、淋巴瘤归属、GLP-1/饮食控制、酒精阈值、HFpEF 命名、LVEF 多值规则、HFpEF 与 HFrEF 能否同时为 1 —— 这些属于研究定义,需原始标注标准,不按常识补。
- **“Insufficient alone” 不是排除规则**:某条证据不满足不代表整个表型阴性(如 BMI = 30 但满足手术条件)。
- **S10 criteria-v2**:每卡三条(`I` 阳性规则 / `L` 单独不足 / `T` 时间窗),各为整段原文,机械生成,无阈值、无 AND/OR 拆分,无需签核。旧版人工拆分丢修饰语(PE 丢 active、dementia 只剩 “delirium”)且把单独不足当否决。工具只归档 met / not_met / unresolved 认领,冲突保留两边。
- 低 F1 不能单独证明是卡措辞造成的;要衡量措辞影响需只改措辞的对照。

## 下一步

1. GPT-OSS 旧卡 Z 跑完后存档,不作比较。
2. 集群写新卡到新文件(`controlled/frozen_cards_2026-12-20.json`,不覆盖正在使用的旧文件),配置指向它;生成 criteria-v2;preflight。
3. 新卡上重跑 Z(先 Gemma,B0 的父版;再 MedGemma、GPT-OSS 按问题 1 的应对)。
4. B0、B1 各 3 人试跑 → 看工具使用率 → 完整 Build。
5. `analyze.py complement / vote / skills` → 按规则选复核模型 → B2 → 有希望的方案上 Val。
