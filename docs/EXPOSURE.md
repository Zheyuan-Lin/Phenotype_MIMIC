# 历史暴露审计 —— E00(方案 §1)

> 保留只读历史清单。旧代码、缓存、预测、阈值、调参日志和人工错误笔记
> **禁止被新流水线导入**。单独的保管人只从历史材料提取排除键和暴露类型。
> 直接删除全部痕迹会使独立性无法核查。

## 已定位的排除键来源

全部位于 `~/Desktop/mipa-workspace/`(只读)与 `~/mimic-controlled/legacy-copy-2026-12-14/`。

| 来源 | 提供什么 | 暴露类型 |
|---|---|---|
| `experiments/reference/splits.csv`(sha256 `1167065958…b9144`) | legacy 与 resplit 的患者级分区 | human / compute |
| `experiments/reference/records_mimic3.csv`、`records_mimic4.csv`、`records.csv` | 判定网格的患者与病历键 | compute |
| `experiments/results/**/predictions.csv`(88 个) | 曾被评估过的每一条判定 | compute |
| `experiments/reference/pilot_*`(n24、n100 清单与 manifest) | 工程试跑与试标样本 | human |
| `data/filters/test_subject_ids.csv`、`golden_labels.csv` | 1,388 篇 golden 的患者键 | human |
| `reports/_archive_pre_resplit_2026-12-08/` | 2026-12-08 重划分**之前**已读过的汇总 | human |
| `experiments/wave2/DATA_CONTRACT.md` §2.7 + `legacy_split` 列 | 见下方「最硬的那条证据」 | human |
| `git log`(mipa-workspace) | 人为接触的时间线 | human |

## 最硬的那条证据

历史项目自己的数据契约写着:

> **The new `test` is not a blind set.** All of MIMIC-III and 412 of the 694 IV
> `test` notes were read in aggregate under the legacy scheme (`legacy_split`
> keeps this auditable). It evaluates a frozen method; it is not independent
> evidence.

两点直接后果:

1. **MIMIC-IV 的 694 条历史 test 中至少 412 条已暴露**,对应患者整人留在开发侧。
2. **全部 MIMIC-III 已被汇总读取** —— 在方案 §1 的规则下,MIMIC-III 的
   暴露类型是 `human`,覆盖率 100%。它**永远**不能充当 CV1 的独立验证集。

mipa-workspace 的提交信息也显示队列层结论已被看过(例如
"Explain the cohort reversal: it is query composition, not error structure"、
"Measure the routing ceiling: 8.5%, and only at query level")。方案 §1:
**更换随机种子或重新调用模型均无法消除研究者已获得的信息。**

## 输出

两张表,只含键与暴露类型,**不含任何分数、预测或文本**:

- `exposure.csv` —— 一行一次历史接触
- `eligibility.csv` —— 一行一位患者,`exposed` / `unknown` / `eligible_for_T`

## 放行条件

能把抽样框里的全部患者分成三类,且三类无交集。`unknown` 一律不得进 T ——
方案 §1:**不能把无法核对写成没有重叠。**

## 模型预训练风险

单列。核查模型卡、已知 MIMIC 微调、发布日期与本地 checkpoint 来源。
**不能仅凭新划分保证模型从未见过原文。**
