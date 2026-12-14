# CV2 条款 → 模块映射

预分析方案 **CV2**(2026-12-14)原件:`Cohort_Validity_Protocol_CV2.docx`。
前一版 CV1 留在 `Cohort_Validity_Protocol_CV1_superseded.docx` 供追溯,**不再
作为依据**。

本文件只做一件事:把方案的每一条可执行要求对应到仓库里的具体位置,这样审阅者
可以逐条核对「写了的是不是做了」。方案本身是权威;冲突时以方案为准,并把差异
登记进 `deviations.csv`。

## CV2 相对 CV1 的结构性改变

| 项 | CV1 | CV2 |
|---|---|---|
| 主要问题 | 未参与开发的**新患者** | **逐人留出的内部验证** |
| E00 | 历史暴露审计 | **冻结端点下的重跑** —— 不更改模型,新建批次 |
| 路径 A/B/C | 三选一 | 取消,直接重跑 |
| 新患者、试标、重新裁决 | 路径 A 的主体 | **全部取消**;MIPA 为本轮唯一主参考 |
| 分区 | D0 / D1 / B / T / 后备池 | **D0=80(含 24 人工程试跑)+ D1 五折** |
| 规模 | 待 D1 估出 s 后定(428–1,708 人) | **固定**:1,011 → D1=931 |
| 读出 | 必须有完整候选分数 | **两种模式**:分数 → T2;只有二值 → 硬标签 H |
| 契约表 | 19 张 | **17 张**(删 `exposure`、`annotation`) |
| 发表表述 | 同院独立验证 | **患者分组内部验证**,不得声称新的外部样本 |

## 条款映射

| 方案 | 要求 | 落地位置 |
|---|---|---|
| §1 E00 | 不更改模型;新建 run_id 与独立输出目录;禁用旧缓存 | `split/leakage.py` 的 `assert_fresh_run`、`assert_no_legacy_inputs`;`templates/runs.csv` |
| §1 | 新流程不读旧评分、阈值、预测、批注或排除名单 | `LEGACY_PATH_PATTERNS` + 工具层 deny 规则 |
| §2 E01 | 逐文件版本、SHA-256、行数、来源 | `scripts/inventory_sources.py`、`templates/sources.csv`、`docs/PROVENANCE.md` |
| §3 | 研究对象是 MIPA 中有可用出院小结的成人患者 | `split/assign.py` 的 `pick_one_visit` |
| §3 | 只保留与发布标注精确对应的小结;无法解析的键登记为关联失败 | `templates/records.csv` 的 `exclusion_reason` |
| §3 | 不得根据模型表现或疾病分布选择入院记录 | `pick_one_visit` 用哈希序,不看任何标签 |
| §4 | 请求文件 / 评分文件 / 运行清单三份材料分开 | `templates/requests.csv`、`query_eval.csv`、`runs.csv` |
| §4 | 答案字段不得进入请求 | `assert_request_clean` |
| §4 | D0 与 D1、每轮拟合与留出侧的键交集均为零 | `assert_disjoint`、`assert_fit_region_clean` |
| §4 | 严禁跨折共享用参考标签拟合的阈值与选择结果 | `thresholds` 表以 `outer_fold` 为主键的一部分 |
| §5 | D0=80;D1 按患者五折;每人恰好一次折外结果 | `split/assign.py` 的 `split_patients`、`outer_folds` |
| §5 | 内层四折用于选模型 / 选方法 | `inner_folds` |
| §5 | person → visit → dev → fold 四个哈希,种子 `CV1-20261214` | `PURPOSES`、`SEED` |
| §6 | 四项表型手册;其余 12 项仅作扩展 | `cohort_validity/defs/`、`templates/definitions.csv` |
| §7 | 全网格左连接;仅明确 0/1 有效;U/M 另存 | `templates/gold.csv`、`metrics/cohort.py` 的 `INVALID` |
| §8 | 固定规模的精度算例 | `docs/SIGNOFF.md` |
| §9 | 八条查询冻结 + 16 位真值向量 | `queries/catalog.py`、`templates/queries.csv` |
| §10 | 提示词字节级固定 | `cohort_validity/prompts/*.txt` + 哈希 |
| §10 | 模型不直接回答入组问题 | `catalog.enrol` 从表型表做布尔运算 |
| §11 | 两种读出模式;缺失候选绝不作零概率 | `infer/readout.py` |
| §11 | 分数缺失回退硬标签并报告数量;皆缺记 INVALID | `thresholds/fit.py` 的 `resolve` |
| §11 | 服务指纹变化须隔离批次 | `assert_same_endpoint` |
| §11 | 工程试跑 24 人,每个长度四分位 6 人,含最长记录 | `split/assign.py` 的 `engineering_pilot` |
| §12 | 确定性阈值搜索,T1/T2 回退阶梯 | `thresholds/fit.py` |
| §13 | 主指标 per-1000,三分量 | `metrics/cohort.py` |
| §14 | E09a–E09d 分解恒等式 | `metrics/decompose.py` |
| §15 | E10 四格替换,入组贡献 / 测量贡献 | `metrics/estimates.py` |
| §18 | 患者级重抽样 5,000 次,种子 271828 | `stats/bootstrap.py` |
| §18 | 四个锁定时间点 | `docs/SIGNOFF.md`、`templates/lock.csv` |
| §20 | 17 张契约表 | `contract/schemas.py` → `templates/` |
| §20 | 256 组合验收 + 注入必须被拒 | `tests/test_truth_grid.py`、`tests/test_destruction.py` |
| §21 | 六项签署单 | `docs/SIGNOFF.md` |

## 尚未落地

| 项 | 状态 | 放行条件 |
|---|---|---|
| `cohort_validity/acquire/` | 待写 | 需 `gcloud auth` 与 BigQuery 访问 |
| `cohort_validity/split/dedup.py` | 待写 | 需 `datasketch`,在受控区运行 |
| `cohort_validity/defs/` 四项手册 | 待写 | 需核实 MIPA 补充表 S1 与发布版本 |
| 端点连接层 | 不在工具包范围 | 方案 §20:「工具包只提供部分参考代码,不包含推理端点连接」 |

## 一条贯穿全仓库的纪律

**每一条内容要么出自方案 docx,要么出自第一手实测。** 不转述旧项目的数字、
口径或结论 —— 转述来的事实无法复核,而且会把别人当时的判断一起带进来。

- `docs/PROVENANCE.md` 把「第一手实测」与「转述待核」分成两节
- 旧仓库(`~/Desktop/mipa-workspace`、`~/MIPA`)与受控区在工具层被整体封禁
- `assert_no_legacy_inputs` 在代码层拒绝任何指向旧目录的输入路径

## 这个仓库不做的事

真实取数、模型推理、预注册提交。合成测试全绿**不等于**通过真实数据审计
(方案 §20 明确要求区分)。
