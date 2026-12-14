# 数据来源清单

方案 CV2 §2:「逐文件记录版本、获取日期、SHA-256、行数和责任人。」

本文件严格分成两部分:**第一手实测**与**转述待核**。分这条线是因为转述来的
事实会把别人当时的判断、口径和笔误一起带进新研究,而且事后无法复核。凡标为
转述的,在被独立核实之前**不得作为任何设计决定的依据**。

机器可读的那一份由 `scripts/inventory_sources.py` 在真实文件上生成,落在受控区,
不进仓库。保管人执行:

```bash
python scripts/inventory_sources.py "$CV_DATA_ROOT/raw" \
    --out "$CV_DATA_ROOT/controlled/sources_raw.csv" --count-rows
```

---

## 一、CV2 自己的数据

**尚未取数。** `$CV_DATA_ROOT/raw/` 为空。

取数计划(来源:方案 §2 与已签署的决定,不是任何旧文档):

| 来源 | 版本 | 取法 | 状态 |
|---|---|---|---|
| MIMIC-IV `hosp.patients`、`hosp.admissions` | v2.2 | BigQuery `physionet-data` | 待取 |
| MIMIC-IV-Note `discharge` | 2.2 | 下载后逐文件哈希再入 `raw/` | 待取 |
| MIPA 人工标签与表型手册 | 指定提交版 | 核对官方数据卡与补充表 S1 | 待取 |

CV2 **不新增人工标注** —— MIPA 已发布的共识标签是本轮唯一主参考(方案 §2)。

**缺 SHA-256 的文件不得进 `raw/`。**

---

## 二、第一手实测:受控区的历史副本

`~/mimic-controlled/legacy-copy-2026-12-14/` —— 2026-12-14 从本仓库根目录移出。
以下全部由 `scripts/inventory_sources.py` 在文件上量得,未参考任何既有文档。

**689 个文件,11,430,893,626 bytes(10.65 GiB)。**

### `raw/` 的三棵子树

| 路径 | 实测内容 |
|---|---|
| `raw/mimic-iii-1.4/` | **只有** `NOTEEVENTS.csv`(4,007,718,005 bytes)与 `NOTEEVENTS.csv.gz`(1,165,661,335 bytes,SHA-256 `5897590eb213c3ad…e82e25ec`) |
| `raw/mimic-iii-phenotype-annotations-1.20.3/` | `ACTdb102003.csv`(144,970 bytes)、`LICENSE.txt`、`SHA256SUMS.txt` |
| `raw/mimic-iv-3.1/` | `hosp/` 14 个 `.csv.gz` + `note/discharge.csv.gz`(1,245,275,244 bytes)、`note/radiology.csv.gz`(868,620,285 bytes) |

### 两项独立核对

1. **注释集与上游校验和一致。** `ACTdb102003.csv` 实测 SHA-256
   `1c1a18c22c594bed42b65dc198a4cff67b8f43e7df7ec8923acbbd9f764e2674`,
   与随附 `SHA256SUMS.txt` 记载**逐字符相同**。
2. **注释集的形状。** 2,276 个数据行,20 列:`HADM_ID`、`SUBJECT_ID`、`ROW_ID`、
   `BATCH.ID`、`OPERATOR`、`NONE`、`UNSURE`,加 13 项表型列
   (`ADVANCED.CANCER`、`ADVANCED.HEART.DISEASE`、`ADVANCED.LUNG.DISEASE`、
   `ALCOHOL.ABUSE`、`CHRONIC.NEUROLOGICAL.DYSTROPHIES`、
   `CHRONIC.PAIN.FIBROMYALGIA`、`DEMENTIA`、`DEPRESSION`、
   `DEVELOPMENTAL.DELAY.RETARDATION`、`NON.ADHERENCE`、`OBESITY`、
   `OTHER.SUBSTANCE.ABUSE`、`SCHIZOPHRENIA.AND.OTHER.PSYCHIATRIC.DISORDERS`)。
   行数多于记录数,因为 `OPERATOR` 说明一条记录有多位标注者。

> 第 2 项直接决定 MIMIC-III 拓展的可行范围 —— 13 项里与 CV2 四项核心表型相交的
> 只有 `DEPRESSION` 与 `OBESITY`。见 `docs/MIMIC3_EXTENSION.md`。

### 另一棵同构的树

`~/Desktop/mipa-workspace/data/` —— 与上面那棵 inode 不同(实测 111537138 vs
115453263),是**独立副本**而非硬链接。两棵合计约 19 GiB 凭证数据。

---

## 三、转述待核(未独立核实,不得作为设计依据)

以下说法来自旧项目的文档。它们**可能是对的**,但本研究在独立核实之前不引用
它们做任何决定。方案 §21 亦要求:「文中与数据源相关的事实应在实际下载时按
当日版本复核。」

| 说法 | 核实方式 | 状态 |
|---|---|---|
| `raw/mimic-iv-3.1/note/` 实际是 MIMIC-IV-Note **2.2**(从无 3.1 编号的 note 发布) | 取数时比对 PhysioNet 发布页与文件校验和 | ⬜ 待核 |
| MIMIC-IV **3.1 不是 2.2 的超集**,2.2 有 187 条 `hadm_id` 在 3.1 中不存在 | E01 取数后对两版 `admissions` 的 `hadm_id` 做集合差,自己数一遍 | ⬜ 待核 |
| MIPA 论文建在 2.2 上,431,231 条住院 | 核对论文与数据卡 | ⬜ 待核 |
| `golden_notes.csv` 曾进入前身仓库的公开 git history | 需要前身仓库的历史才能核 | ⬜ 待核 |

最后一条特别说明:它是本仓库三道 git 防线的**动机**,但那三道防线的正当性不依赖
它成立 —— PhysioNet DUA 本身就禁止把受限数据交给第三方,这已足够。
