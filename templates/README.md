# 数据契约空表(方案 §20)

由 `scripts/generate_templates.py` 从 `cv1/contract/schemas.py` 生成。
**不要手工编辑** —— 改契约,然后重新生成。

这些文件是空表:只有表头。任何一张出现数据行都说明受限数据被写进了
仓库,pre-commit 钩子会拒绝提交。

| 表组 | 表 | 一行代表 | 列数 | 可见角色 |
|---|---|---|---:|---|
| sources, exposure | `sources` | 一个数据版本 | 13 | custodian |
| sources, exposure | `exposure` | 一次历史接触 | 10 | custodian |
| records, duplicates, split | `records` | 一条入选的住院记录 | 14 | custodian |
| records, duplicates, split | `duplicates` | 一对候选重复 | 10 | custodian |
| records, duplicates, split | `split` | 一项分区映射 | 8 | custodian |
| definitions, queries | `definitions` | 一项表型定义 | 18 | custodian, annotator, model_runner, analyst |
| definitions, queries | `queries` | 一条研究查询 | 13 | custodian, analyst |
| annotation, gold | `annotation` | 一票 | 13 | custodian, annotator |
| annotation, gold | `gold` | 一项最终参考 | 11 | custodian |
| request_map, requests | `request_map` | 一次请求的私有映射 | 7 | custodian |
| request_map, requests | `requests` | 一次请求的无标签载荷 | 9 | custodian, model_runner |
| runs, predictions | `runs` | 一个模型版本的一次运行 | 22 | custodian, model_runner, analyst |
| runs, predictions | `predictions` | 一条请求的输出 | 14 | custodian, model_runner, analyst |
| thresholds, query_eval | `thresholds` | 一项拟合规则 | 16 | custodian, analyst |
| thresholds, query_eval | `query_eval` | 一次入组判断 | 11 | custodian, analyst |
| audit, lock, access, deviations | `audit` | 一次诊断 | 12 | custodian, analyst |
| audit, lock, access, deviations | `lock` | 一次封存 | 10 | custodian |
| audit, lock, access, deviations | `access` | 一次访问 | 10 | custodian |
| audit, lock, access, deviations | `deviations` | 一次偏离 | 11 | custodian |

## 核查要求

- **`sources`** — 主键 `source_id`。主键唯一;每个文件都有 SHA-256、行数与获取日期,缺一不可入 raw/
- **`exposure`** — 主键 `group_key, exposure_type, source`。exposure_type ∈ {human, compute, duplicate, pretrain_unknown};未知视为不能进入 T,保留依据
- **`records`** — 主键 `record_id`。一个住院只属于一人;一个文本键只映射一条正文;exclusion_reason 按第一排除理由互斥计数
- **`duplicates`** — 主键 `left_record_id, right_record_id`。≥0.85 必须有盲审 verdict;禁止自动合并相同模板
- **`split`** — 主键 `group_key`。role ∈ {D0, D1, B, T, backup};禁止不同折共享重复组
- **`definitions`** — 主键 `phenotype, manual_version`。手册来源、签名、版本齐全;两名审阅者用构造例独立测试过
- **`queries`** — 主键 `qid, catalogue_version`。真值向量为 16 位;主分析等权;冻结早于任何新预测
- **`annotation`** — 主键 `record_id, phenotype, annotator, round`。value ∈ {1, 0, U, M};阳性与争议项记录原文字符区间与规则编号
- **`gold`** — 主键 `record_id, phenotype`。按记录和表型生成全网格,缺失有原因;不可裁决保留 U/M,**不得默认为 0**
- **`request_map`** — 主键 `request_key`。随机键唯一;这张表**只有保管人可读**,是隔离的关键
- **`requests`** — 主键 `request_key`。推理仅见键、文本和定义;出现任何答案或标识字段即拒绝
- **`runs`** — 主键 `run_id`。逐模型固化全部推理参数;**不覆盖旧运行**
- **`predictions`** — 主键 `run_id, request_key`。保留原始分数与失败;读出失败 score_valid=False 且 score 为空,**不补零**
- **`thresholds`** — 主键 `run_id, strategy, phenotype`。训练患者摘要齐全;fit_region 不得含留出键
- **`query_eval`** — 主键 `run_id, strategy, qid, record_id`。统一掩码;outcome ∈ {TP, FP, FN, TN, technical, masked};逐行前后可追溯
- **`audit`** — 主键 `audit_id`。富集样本不能直接估计总体原因比例;保留抽样概率
- **`lock`** — 主键 `lock_id`。stage ∈ {lock1_pre_sampling, lock2_pre_inference, lock3_pre_unblinding}
- **`access`** — 主键 `access_id`。有时间、范围和处理依据;受控区的每次读写都在此留痕
- **`deviations`** — 主键 `deviation_id`。凡 T 的反馈影响了改法,affects_results=True 且后续结果标探索
