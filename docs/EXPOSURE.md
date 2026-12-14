# 历史暴露审计 —— E00(方案 §1)

> 保留只读历史清单。旧代码、缓存、预测、阈值、调参日志和人工错误笔记
> **禁止被新流水线导入**。单独的保管人只从历史材料提取排除键和暴露类型。
> 直接删除全部痕迹会使独立性无法核查。

这两句话要同时成立,靠的是**只让标识列通过**。实现:`cv1/exposure/audit.py`。

## 为什么是程序提键,而不是人去读

不知道哪些患者已暴露,就抽不出未暴露的 T —— 所以旧项目必须作为**排除键的来源**
存在。但只要有人为了列出"键在哪些文件里"而去读一遍旧项目,旧项目的数字、口径和
结论就已经进了这个人的脑子,再写进新研究的设计里。这与"旧实验只用于提出科学
问题"直接冲突。

所以来源**按模式发现**,不接受任何手工抄来的文件清单:

```python
from pathlib import Path
from cv1.exposure.audit import audit

summary = audit(
    [Path("~/Desktop/mipa-workspace"), Path("~/mimic-controlled/legacy-copy-2026-12-14")],
    out_dir=Path(os.environ["CV1_DATA_ROOT"]) / "controlled",
)
print(summary)   # 只有计数,没有键
```

## 过滤层

| 规则 | 实现 |
|---|---|
| 只有标识列的值进入输出 | `IDENTIFIER_COLUMNS` 白名单,其余列不进输出 |
| 暴露以**整位患者**为单位 | `PATIENT_COLUMNS`,只按患者键聚合 |
| 输出列不得含分数/标签/预测/正文 | `assert_output_clean()`,命中即 `FilterBreach` |
| 无法判定的路径归 `unknown` | `classify()` 的默认分支 |
| 只要出现过真实暴露即 `exposed` | `unknown` 与其他类型并存时取 `exposed` |

调用者**只拿到计数**:扫了多少文件、多少次接触、多少患者 exposed / unknown。
键只写进受控区的 `exposure.csv` 与 `eligibility.csv`。

过滤层由 `tests/test_exposure.py` 在合成历史树上验证:夹具里的
`predictions.csv` 故意带了 `gold_label`、`p_yes`、`S3`、`score` 四列,测试逐列断言
它们的值一个都没出现在输出里。

> 设计过程中这个守卫拦下过自己人:原本的输出列名叫 `evidence_ref`,命中了
> `evidence` 模式。列名改成了 `basis` —— 守卫没有为了放行而放宽。

## 四类暴露(方案 §1)

| 类型 | 判定 | 处置 |
|---|---|---|
| `human` | 看过答案、输出,或被用来选方法 | **整位患者**留在开发侧 |
| `compute` | 进过微调、检索库、缓存、评分脚本或日志 | 旧评估全集保守排除 |
| `duplicate` | 同人多次入院、跨号复制、转院重复 | 按患者与确认复制组联合隔离(§4) |
| `pretrain_unknown` | 模型可能在预训练中见过原文 | **单列**,不声称新划分能排除 |

## 输出与放行条件

- `exposure.csv` —— 一行一次接触:`group_key, exposure_type, source, basis`
- `eligibility.csv` —— 一行一位患者:`exposed` / `unknown`

`eligible_for_T` **不由审计产生**,它是新抽样框减去 exposed 与 unknown 之后的
余集,必须在抽样框建立之后算。审计脚本凭空产生"可入 T"是错的。

放行条件:抽样框里的全部患者可分成三类且三类无交集。`unknown` 一律不得进 T ——
方案 §1:**不能把无法核对写成没有重叠。**

## 一项必须由保管人核实的说法

旧项目的文档里有一处自述,大意是:新 `test` 不是盲集,全部 MIMIC-III 和 IV
`test` 中的多数病历已在此前方案下被汇总读取。

**本研究不把它当作已确立的事实。** 方案 §21 明确:

> 原项目历史使用依据为用户提供的方案及历次进度记录,仍需保管人用**实际成员表**
> 逐项核验。

核验方式就是上面那段 `audit()` —— 它直接从历史成员表里数患者键,不依赖任何
文字自述。若核验结果与自述不符,以核验为准,并把差异记入 `deviations.csv`。
