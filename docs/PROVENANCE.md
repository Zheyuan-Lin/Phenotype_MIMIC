# 数据来源清单

每一个数据文件的版本、哈希、获取日期与责任人。这份文件是在**不暴露任何数据**
的前提下让工作可审计的记录 —— 它描述数据的形状,不含数据本身。

机器可读的版本是 `templates/sources.csv`(受控区实例)。本文件是人读的那一份。

> **状态:CV1 尚未取数。** 下面「已在本机」的条目都是**历史项目**留下的,
> 它们是 E00 审计的对象,**不是** CV1 的输入。CV1 的 `raw/` 目前为空。

---

## CV1 计划取用(尚未执行)

| 来源 | 版本 | 取法 | 状态 |
|---|---|---|---|
| MIMIC-IV `hosp.patients`、`hosp.admissions` | **v2.2** | BigQuery `physionet-data` | 待取 |
| MIMIC-IV-Note `discharge` | **2.2** | 本地文件,逐文件哈希后复制进 `raw/` | 待取 |
| MIPA 人工标签 + 表型手册 | 指定提交版 | 核对官方数据卡与补充表 S1 | 待取 |
| 新增人工标注(B、T) | 本研究产生 | 两人盲标 + 第三人裁决 | 待做 |
| MIMIC-III(可选,E13) | 1.4 + 注释 1.20.3 | 见下节 | 待决 |

版本锁定为 **2.2** 的理由:方案 §2 引用的是 v2.2,MIPA 论文也建在 2.2 上
(431,231 条住院)。**3.1 不是 2.2 的超集** —— 2.2 有 187 条 `hadm_id` 在 3.1 中
不存在。两个版本的差异作为**预先登记的敏感性分析**另行报告,主分析不混用。

---

## 已在本机(历史项目遗留,E00 审计对象)

受控区:`~/mimic-controlled/legacy-copy-2026-12-14/`(9.6 GiB,2026-12-14 从
`Phenotype_MIMIC/data/` 移出)。另有一棵同构的树在 `~/Desktop/mipa-workspace/data/`
(9.6 GiB)—— 两棵是**独立的副本**,inode 不同。

### `raw/mimic-iv-3.1/`
- `hosp/` 全表 + `note/discharge.csv.gz`、`note/radiology.csv.gz`
- hosp/icu 为 **v3.1**;note 为 **MIMIC-IV-Note 2.2**(从无 3.1 编号的 note 发布)
- 许可:PhysioNet Credentialed Health Data License v1.5.0

### `raw/mimic-iii-1.4/`
- `NOTEEVENTS.csv` —— 3.7 GiB / 4,007,718,005 bytes
- `NOTEEVENTS.csv.gz` —— 1.1 GiB / 1,165,661,335 bytes,SHA-256
  `5897590eb213c3adaab1a95b3a4bf7290821f2dfe02a977d47805b02e82e25ec`。
  2026-12-14 从 `~/Desktop/` 移入(此前裸放在桌面,不在任何受控目录内);
  权限收紧为 `600`。尚未核对它解压后是否与同目录的 `.csv` 逐字节相同。
- **缺 `PATIENTS.csv` 与 `ADMISSIONS.csv`**
  —— 方案 §3 的成人入选与住院关联需要这两张表,本机无法满足,必须另取
  (BigQuery `physionet-data.mimiciii_clinical` 是与 IV 一致的取法)

### `raw/mimic-iii-phenotype-annotations-1.20.3/`
Gehrmann 等人对 MIMIC-III 出院小结的人工表型注释。

- `ACTdb102003.csv` 144,970 bytes,**2,276 个数据行**(投票级,非记录级)
- SHA-256 `1c1a18c2…4e2674` —— **与上游 `SHA256SUMS.txt` 核对一致**
- 许可:PhysioNet Credentialed Health Data License v1.5.0(见随附 `LICENSE.txt`)
- 列(20):`HADM_ID`、`SUBJECT_ID`、`ROW_ID`、`BATCH.ID`、`OPERATOR`、
  `NONE`、`UNSURE`,加 13 项表型

13 项表型:`ADVANCED.CANCER`、`ADVANCED.HEART.DISEASE`、`ADVANCED.LUNG.DISEASE`、
`ALCOHOL.ABUSE`、`CHRONIC.NEUROLOGICAL.DYSTROPHIES`、`CHRONIC.PAIN.FIBROMYALGIA`、
`DEMENTIA`、`DEPRESSION`、`DEVELOPMENTAL.DELAY.RETARDATION`、`NON.ADHERENCE`、
`OBESITY`、`OTHER.SUBSTANCE.ABUSE`、`SCHIZOPHRENIA.AND.OTHER.PSYCHIATRIC.DISORDERS`

> ⚠️ **与 CV1 四项核心表型的交集只有两项。**
>
> | CV1 | 表型 | Gehrmann 是否有 |
> |---|---|---|
> | A | 高血压 | ❌ **无** |
> | B | 2 型糖尿病 | ❌ **无** |
> | C | 抑郁 | ✅ `DEPRESSION` |
> | D | 肥胖 | ✅ `OBESITY` |
>
> 后果见 `docs/MIMIC3_EXTENSION.md`。

`OPERATOR` 与 `BATCH.ID` 说明一条记录有多位标注者 —— 正对应方案 §17
「保留所有有效票,None 与 Unsure 另存」「无裁决时主报一致项的覆盖率与表现,
分歧分别按各标注者重算」。

### 衍生物(历史)
`processed/`(3.8 GiB)、`filters/`(28 MiB)、`models/`(544 KiB)、
`mappings/`(34 MiB)。其中:

- `filters/golden_notes.csv` —— 1,388 篇 golden 患者的**真实出院小结正文**。
  **这个文件曾进入前身仓库的公开 git history。** 本仓库的 `.gitignore` 扩展名层
  与 `.githooks/pre-commit` 都是那次事故的直接产物。
- `mappings/` —— CMS GEMs、FDA NDC、缩写表,**公开参照数据,非患者数据**。

---

## 散落的受限文件(需处理)

| 路径 | 内容 | 大小 | 处置 |
|---|---|---:|---|
| ~~`~/Desktop/NOTEEVENTS.csv.gz`~~ | MIMIC-III 病历正文 | 1.1 GiB | ✅ **2026-12-14 已移入受控区**,权限 600 |
| `~/Desktop/mipa-workspace/data/` | 历史数据树副本之一 | 9.6 GiB | 保留(E00 审计需要),已加 deny 规则 |
| `~/MIPA/MIPA/handoff/data/` | 又一份 `golden_notes.csv` | 约 1.0 GiB | 待确认无用后清理 |

## 不在本机

- **BMI 集群** `/labs/sarkerlab/zlin252/mipa/data/raw/mimic-iv-note/` —— 另一份
  BigQuery 导出的 note 副本,用于历史微调工作。
