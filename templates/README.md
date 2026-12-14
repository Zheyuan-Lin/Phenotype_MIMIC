# 数据契约空表(方案 §20)

由 `scripts/generate_templates.py` 从 `cohort_validity/contract/schemas.py` 生成。
**不要手工编辑** —— 改契约,然后重新生成。

这些文件是空表:只有表头。任何一张出现数据行都说明受限数据被写进了
仓库,pre-commit 钩子会拒绝提交。

| 表组 | 表 | 一行代表 | 列数 | 可见角色 |
|---|---|---|---:|---|
| sources | `sources` | 一个数据版本 | 13 | custodian |
| records, duplicates, split | `records` | 一条入选的住院记录 | 14 | custodian |
| records, duplicates, split | `duplicates` | 一对候选重复 | 10 | custodian |
| records, duplicates, split | `split` | 一项分区映射 | 8 | custodian |
| definitions, queries | `definitions` | 一项表型定义 | 18 | custodian, model_runner, analyst |
| definitions, queries | `queries` | 一条研究查询 | 13 | custodian, analyst |
| gold | `gold` | 一项发布版人工参考 | 11 | custodian |
| request_map, requests | `request_map` | 一次请求的私有映射 | 7 | custodian |
| request_map, requests | `requests` | 一次请求的无标签载荷 | 9 | custodian, model_runner |
| runs, predictions | `runs` | 一个模型版本的一次运行 | 19 | custodian, model_runner, analyst |
| runs, predictions | `predictions` | 一条请求的输出 | 15 | custodian, model_runner, analyst |
| thresholds, query_eval | `thresholds` | 一项拟合规则 | 17 | custodian, analyst |
| thresholds, query_eval | `query_eval` | 一次入组判断 | 12 | custodian, analyst |
| audit, lock, access, deviations | `audit` | 一次诊断 | 12 | custodian, analyst |
| audit, lock, access, deviations | `lock` | 一次封存 | 10 | custodian |
| audit, lock, access, deviations | `access` | 一次访问 | 10 | custodian |
| audit, lock, access, deviations | `deviations` | 一次偏离 | 11 | custodian |

## 核查要求

- **`sources`** — 主键 `source_id`。主键唯一;版本、来源及文件哈希齐全。**无需历史排除表**
- **`records`** — 主键 `record_id`。一个住院只属于一人;一个文本键只映射一条正文;exclusion_reason 按第一排除理由互斥计数
- **`duplicates`** — 主键 `left_record_id, right_record_id`。≥0.85 必须有盲审 verdict;禁止自动合并相同模板
- **`split`** — 主键 `group_key`。role ∈ {D0, D1, B, T, backup};禁止不同折共享重复组
- **`definitions`** — 主键 `phenotype, manual_version`。手册来源、签名、版本齐全;两名审阅者用构造例独立测试过
- **`queries`** — 主键 `qid, catalogue_version`。真值向量为 16 位;主分析等权;冻结早于任何新预测
- **`gold`** — 主键 `record_id, phenotype`。按记录和表型生成**全网格**再左连接,缺失有原因;仅明确的 0 或 1 有效,U 表示无法确定、M 表示缺失,**不得默认为 0**;同一记录和表型最多一个有效参考值
- **`request_map`** — 主键 `request_key`。随机键唯一;这张表**只有保管人可读**,是隔离的关键
- **`requests`** — 主键 `request_key`。推理仅见键、文本和定义;出现任何答案或标识字段即拒绝
- **`runs`** — 主键 `run_id`。全新 run_id 与独立输出目录,**不覆盖旧运行**;禁用旧回答缓存;服务不可见的配置记为未知而不是猜测;指纹变化须隔离批次
- **`predictions`** — 主键 `run_id, request_key`。保留原始分数与失败;**缺失候选绝不作零概率处理**;分数缺失时 label_source='hard_fallback' 并报告数量,两者皆缺记 INVALID;只允许技术失败原样重试一次,禁止按答案重试
- **`thresholds`** — 主键 `run_id, strategy, outer_fold, phenotype`。训练患者摘要齐全;**每折仅用训练侧拟合**,fit_region 不得含留出键,禁止按留出侧分数生成网格
- **`query_eval`** — 主键 `run_id, strategy, qid, record_id`。统一掩码;outcome ∈ {TP, FP, FN, TN, technical, masked};逐行前后可追溯
- **`audit`** — 主键 `audit_id`。富集样本不能直接估计总体原因比例;保留抽样概率
- **`lock`** — 主键 `lock_id`。stage ∈ {pre_rebuild, post_d0, pre_holdout_scoring, post_tables}
- **`access`** — 主键 `access_id`。有时间、范围和处理依据;受控区的每次读写都在此留痕
- **`deviations`** — 主键 `deviation_id`。凡 T 的反馈影响了改法,affects_results=True 且后续结果标探索
