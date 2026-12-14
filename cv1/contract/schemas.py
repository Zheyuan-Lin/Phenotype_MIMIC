"""数据契约 —— 方案 §20。

每一张表的列、主键和核查要求都定义在这里,``templates/`` 下的空表由它生成。
二者因此不可能脱节:改了契约就改了模板,审阅者看到的表头永远是代码实际写的
表头。

模板均为**空表**,不含任何受限文本。每张表须有版本与负责人 —— 这两列不是
元数据装饰,它们是方案 §20「每张表须有版本与负责人」的落地。
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: 每张表都带的尾列。``owner`` 是对这张表内容负责的人,``table_version`` 在
#: 内容定义变化时递增 —— 版本不同的两张表不可直接相比。
COMMON_COLUMNS: tuple[str, ...] = ("table_version", "owner", "written_at")


@dataclass(frozen=True)
class Table:
    """一张契约表。"""

    name: str
    group: str
    row_means: str
    columns: tuple[str, ...]
    primary_key: tuple[str, ...]
    check: str
    visible_to: tuple[str, ...] = field(default=("custodian",))

    @property
    def all_columns(self) -> tuple[str, ...]:
        return self.columns + COMMON_COLUMNS


TABLES: tuple[Table, ...] = (
    # ---------------------------------------------------- sources, exposure
    Table(
        name="sources",
        group="sources, exposure",
        row_means="一个数据版本",
        columns=(
            "source_id", "dataset", "release", "component", "file_path",
            "sha256", "n_rows", "obtained_at", "license", "obtained_by",
        ),
        primary_key=("source_id",),
        check="主键唯一;每个文件都有 SHA-256、行数与获取日期,缺一不可入 raw/",
    ),
    Table(
        name="exposure",
        group="sources, exposure",
        row_means="一次历史接触",
        columns=(
            "group_key", "exposure_type", "source", "evidence_ref", "occurred_at",
            "recoverable", "notes",
        ),
        primary_key=("group_key", "exposure_type", "source"),
        check="exposure_type ∈ {human, compute, duplicate, pretrain_unknown};"
              "未知视为不能进入 T,保留依据",
    ),
    # ------------------------------------------- records, duplicates, split
    Table(
        name="records",
        group="records, duplicates, split",
        row_means="一条入选的住院记录",
        columns=(
            "record_id", "group_key", "subject_key", "visit_key", "note_key",
            "corpus", "text_sha256", "normalised_sha256", "n_chars",
            "age_at_admission", "exclusion_reason",
        ),
        primary_key=("record_id",),
        check="一个住院只属于一人;一个文本键只映射一条正文;"
              "exclusion_reason 按第一排除理由互斥计数",
    ),
    Table(
        name="duplicates",
        group="records, duplicates, split",
        row_means="一对候选重复",
        columns=(
            "left_record_id", "right_record_id", "minhash_candidate",
            "exact_jaccard", "verdict", "adjudicated_by", "group_key_assigned",
        ),
        primary_key=("left_record_id", "right_record_id"),
        check="≥0.85 必须有盲审 verdict;禁止自动合并相同模板",
    ),
    Table(
        name="split",
        group="records, duplicates, split",
        row_means="一项分区映射",
        columns=("group_key", "role", "fold", "seed", "purpose_order"),
        primary_key=("group_key",),
        check="role ∈ {D0, D1, B, T, backup};禁止不同折共享重复组",
    ),
    # ------------------------------------------------- definitions, queries
    Table(
        name="definitions",
        group="definitions, queries",
        row_means="一项表型定义",
        columns=(
            "phenotype", "label", "manual_version", "source_citation",
            "source_section", "licence", "rule_text_sha256",
            "positive_requirements", "exclusions", "time_window",
            "evidence_priority", "unmentioned_coding", "reviewer_1", "reviewer_2",
            "signed_at",
        ),
        primary_key=("phenotype", "manual_version"),
        check="手册来源、签名、版本齐全;两名审阅者用构造例独立测试过",
        visible_to=("custodian", "annotator", "model_runner", "analyst"),
    ),
    Table(
        name="queries",
        group="definitions, queries",
        row_means="一条研究查询",
        columns=(
            "qid", "expression", "required_phenotypes", "truth_vector",
            "purpose", "weight", "catalogue_version", "reviewer_1", "reviewer_2",
            "frozen_at",
        ),
        primary_key=("qid", "catalogue_version"),
        check="真值向量为 16 位;主分析等权;冻结早于任何新预测",
        visible_to=("custodian", "analyst"),
    ),
    # ---------------------------------------------------- annotation, gold
    Table(
        name="annotation",
        group="annotation, gold",
        row_means="一票",
        columns=(
            "record_id", "phenotype", "annotator", "value", "span_start",
            "span_end", "rule_id", "manual_version", "round", "minutes_spent",
        ),
        primary_key=("record_id", "phenotype", "annotator", "round"),
        check="value ∈ {1, 0, U, M};阳性与争议项记录原文字符区间与规则编号",
        visible_to=("custodian", "annotator"),
    ),
    Table(
        name="gold",
        group="annotation, gold",
        row_means="一项最终参考",
        columns=(
            "record_id", "phenotype", "value", "adjudicated", "adjudicator",
            "disagreement", "final_rationale", "manual_version",
        ),
        primary_key=("record_id", "phenotype"),
        check="按记录和表型生成全网格,缺失有原因;不可裁决保留 U/M,"
              "**不得默认为 0**",
    ),
    # ------------------------------------------------ request_map, requests
    Table(
        name="request_map",
        group="request_map, requests",
        row_means="一次请求的私有映射",
        columns=("request_key", "record_id", "phenotype", "created_at"),
        primary_key=("request_key",),
        check="随机键唯一;这张表**只有保管人可读**,是隔离的关键",
        visible_to=("custodian",),
    ),
    Table(
        name="requests",
        group="request_map, requests",
        row_means="一次请求的无标签载荷",
        columns=(
            "request_key", "prompt_version", "prompt_sha256", "definition_sha256",
            "note_json_sha256", "n_input_chars",
        ),
        primary_key=("request_key",),
        check="推理仅见键、文本和定义;出现任何答案或标识字段即拒绝",
        visible_to=("custodian", "model_runner"),
    ),
    # --------------------------------------------------- runs, predictions
    Table(
        name="runs",
        group="runs, predictions",
        row_means="一个模型版本的一次运行",
        columns=(
            "run_id", "model", "weights_path", "revision", "tokenizer",
            "template", "precision", "engine", "hardware", "context_limit",
            "seed", "batch_size", "sampling_disabled", "hidden_thinking_disabled",
            "settings_not_disableable", "started_at", "cost_unique_requests",
            "cost_retries", "cost_forward_passes",
        ),
        primary_key=("run_id",),
        check="逐模型固化全部推理参数;**不覆盖旧运行**",
        visible_to=("custodian", "model_runner", "analyst"),
    ),
    Table(
        name="predictions",
        group="runs, predictions",
        row_means="一条请求的输出",
        columns=(
            "run_id", "request_key", "logprob_1", "logprob_0", "score",
            "score_valid", "readout_status", "raw_output", "parse_status",
            "retried", "call_ms",
        ),
        primary_key=("run_id", "request_key"),
        check="保留原始分数与失败;读出失败 score_valid=False 且 score 为空,"
              "**不补零**",
        visible_to=("custodian", "model_runner", "analyst"),
    ),
    # ------------------------------------------------ thresholds, query_eval
    Table(
        name="thresholds",
        group="thresholds, query_eval",
        row_means="一项拟合规则",
        columns=(
            "run_id", "strategy", "phenotype", "threshold", "loss", "n_used",
            "n_positive", "n_negative", "n_distinct_scores",
            "n_dropped_invalid_score", "fallback_reason", "fit_region",
            "fit_region_sha256",
        ),
        primary_key=("run_id", "strategy", "phenotype"),
        check="训练患者摘要齐全;fit_region 不得含留出键",
        visible_to=("custodian", "analyst"),
    ),
    Table(
        name="query_eval",
        group="thresholds, query_eval",
        row_means="一次入组判断",
        columns=(
            "run_id", "strategy", "qid", "record_id", "reference_enrolled",
            "predicted_enrolled", "outcome", "masked_reason",
        ),
        primary_key=("run_id", "strategy", "qid", "record_id"),
        check="统一掩码;outcome ∈ {TP, FP, FN, TN, technical, masked};"
              "逐行前后可追溯",
        visible_to=("custodian", "analyst"),
    ),
    # ------------------------------------ audit, lock, access, deviations
    Table(
        name="audit",
        group="audit, lock, access, deviations",
        row_means="一次诊断",
        columns=(
            "audit_id", "stratum", "record_id", "primary_cause", "secondary_cause",
            "coder_1", "coder_2", "disagreement", "sampling_probability",
        ),
        primary_key=("audit_id",),
        check="富集样本不能直接估计总体原因比例;保留抽样概率",
        visible_to=("custodian", "analyst"),
    ),
    Table(
        name="lock",
        group="audit, lock, access, deviations",
        row_means="一次封存",
        columns=(
            "lock_id", "stage", "artefact", "sha256", "signed_by", "signed_at",
            "scope",
        ),
        primary_key=("lock_id",),
        check="stage ∈ {lock1_pre_sampling, lock2_pre_inference, lock3_pre_unblinding}",
    ),
    Table(
        name="access",
        group="audit, lock, access, deviations",
        row_means="一次访问",
        columns=("access_id", "actor", "role", "resource", "action", "at", "script_sha256"),
        primary_key=("access_id",),
        check="有时间、范围和处理依据;受控区的每次读写都在此留痕",
    ),
    Table(
        name="deviations",
        group="audit, lock, access, deviations",
        row_means="一次偏离",
        columns=(
            "deviation_id", "stage", "what_changed", "why", "detected_at",
            "decided_by", "affects_results", "downstream_marked_exploratory",
        ),
        primary_key=("deviation_id",),
        check="凡 T 的反馈影响了改法,affects_results=True 且后续结果标探索",
    ),
)

BY_NAME = {t.name: t for t in TABLES}

GROUPS = tuple(dict.fromkeys(t.group for t in TABLES))


def table(name: str) -> Table:
    if name not in BY_NAME:
        raise KeyError(f"契约中没有表 {name!r}。已定义:{sorted(BY_NAME)}")
    return BY_NAME[name]
