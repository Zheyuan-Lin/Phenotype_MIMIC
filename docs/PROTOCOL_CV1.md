# CV1 条款 → 模块映射

预分析方案 **CV1**(2026-12-14)原件:`Cohort_Validity_Protocol_CN.docx`(仓库根目录)。
本文件只做一件事:把方案的每一条可执行要求对应到仓库里的具体位置,这样审阅者
可以逐条核对「写了的是不是做了」。

方案本身是权威。本仓库与方案冲突时,以方案为准,并把差异登记进 `deviations.csv`。

| 方案 | 要求 | 落地位置 |
|---|---|---|
| §1 E00 | 历史暴露审计,按模式发现来源,只让标识列通过 | `cv1/exposure/audit.py`、`templates/exposure.csv`、`docs/EXPOSURE.md` |
| §2 E01 | 逐文件版本、SHA-256、行数、来源 | `scripts/inventory_sources.py`、`templates/sources.csv`、`docs/PROVENANCE.md` |
| §3 | 患者等权抽样,一次住院一个观测 | `cv1.split.assign.pick_one_visit` |
| §3 | 样本流图,第一排除理由互斥计数 | `templates/records.csv` 的 `exclusion_reason` |
| §4 ① | 身份检查:住院只属一人、文本键唯一 | `templates/records.csv` 主键约束 |
| §4 ② | 文本哈希 + MinHash 候选 + 精确 Jaccard | `cv1/split/dedup.py`、`templates/duplicates.csv` |
| §4 ③ | 同患者/复制/近重复连成组,整组同分区 | `cv1.split.assign` 的 `group_key` |
| §4 ④ | 四类交集全为零 | `cv1.split.leakage.full_scan` |
| §4 | 角色可见性 | `docs/ROLES.md`、`schemas.Table.visible_to` |
| §5 | 确定性划分,种子 `CV1-20261214` | `cv1/split/assign.py` |
| §6 | 四项表型手册 | `cv1/defs/`、`templates/definitions.csv` |
| §7 | 两人独立标注 + 第三人裁决,U/M 另存 | `templates/annotation.csv`、`templates/gold.csv` |
| §8 | 样本量算例 | `docs/SIGNOFF.md`(待签),`scripts/` 待补模拟 |
| §9 | 八条查询冻结 + 16 位真值向量 | `cv1/queries/catalog.py`、`templates/queries.csv` |
| §10 | 提示词字节级固定 | `cv1/prompts/*.txt` + `cv1/prompts/__init__.py` |
| §10 | 模型不直接回答入组问题 | `cv1.queries.catalog.enrol` 从表型表做布尔运算 |
| §11 | logits 读出 `s = logP(1) − logP(0)` | `cv1/infer/readout.py`(待补) |
| §12 | 确定性阈值搜索,T1/T2 回退阶梯 | `cv1/thresholds/fit.py` |
| §13 | 主指标 per-1000,三分量 | `cv1/metrics/cohort.py` |
| §14 | E09a–E09d 分解恒等式 | `cv1/metrics/decompose.py` |
| §15 | E10 四格替换,入组/测量贡献 | `cv1/metrics/estimates.py` |
| §18 | 患者级重抽样 5,000 次,种子 271828 | `cv1/stats/bootstrap.py` |
| §18 | 三道锁与开封顺序 | `docs/SIGNOFF.md`、`templates/lock.csv` |
| §20 | 十一组契约表 | `cv1/contract/schemas.py` → `templates/` |
| §20 | 256 组合验收 + 三次破坏测试 | `tests/test_truth_grid.py`、`tests/test_destruction.py` |
| §21 | 六项签署单 | `docs/SIGNOFF.md` |

## 尚未落地

| 项 | 状态 | 放行条件 |
|---|---|---|
| `cv1/acquire/bq_22.py` | 待写 | 需 `gcloud auth` 与 BigQuery 访问 |
| `cv1/split/dedup.py` | 待写 | 需 `datasketch`,在受控区运行 |
| `cv1/defs/` 四项手册 | 待写 | 需核实 MIPA 补充表 S1 与发布版本 |
| `cv1/infer/readout.py` | 待写 | 需确定推理后端能给完整 logits |
| 样本量模拟 | 待写 | 需 D1 折外结果估出 s |

## 一条贯穿全仓库的纪律

**每一条内容要么出自方案 docx,要么出自第一手实测。** 不转述旧项目的数字、
口径或结论 —— 转述来的事实无法复核,而且会把别人当时的判断一起带进来。

落实方式:

- `docs/PROVENANCE.md` 把「第一手实测」与「转述待核」分成两节,后者在被独立
  核实之前不得作为任何设计依据
- `cv1/exposure/audit.py` 按**模式**发现排除键来源,不接受手工抄来的文件清单
- 旧仓库(`~/Desktop/mipa-workspace`、`~/MIPA`)与受控区在工具层被整体封禁;
  保管人脚本自己 `open()` 文件不受此限,所以键能流进文件,数字流不进任何人的
  视野

## 这个仓库不做的事

真实取数、人工标注、模型推理、GPU 作业、预注册提交、独立验证。
合成测试全绿**不等于**通过真实数据审计(方案 §20 明确要求区分这两件事)。
