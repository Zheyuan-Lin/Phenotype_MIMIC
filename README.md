# CV2 — 从临床表型到研究队列的有效性验证

> *From Phenotype Accuracy to Cohort Validity: Evaluating the Reliability of
> LLM-Derived Phenotypes for Clinical Research*

同一批出院小结,模型筛出的人数即使与人工筛选完全相同,名单也可能不同。本研究
直接数清哪些住院记录被误纳、哪些被漏纳,再检验这两类错误会怎样改变研究估计。

**预分析方案:** `Cohort_Validity_Protocol_CV2.docx`(CV2,2026-12-14,21 节,
E00–E13)。条款到代码的映射见 [`docs/PROTOCOL_CV2.md`](docs/PROTOCOL_CV2.md)。
前一版留在 `Cohort_Validity_Protocol_CV1_superseded.docx` 供追溯,不再作为依据。

## 唯一主要问题

固定一套表型提取方法和八条研究查询,在**逐人留出的内部验证**中,每 1,000 条
可判定住院记录平均有多少条入组判断失败?用患者级 95% 区间报告,保留**误纳**、
**漏纳**和**技术失败**三个分量。

端点是冻结的。本轮重新取得 MIPA 发布的人工参考与对应原文,重新生成请求、预测
与全部结果 —— **不需要新患者、试标、重新裁决或历史成员排除**。

## 这个仓库里没有数据

受限数据住在 `CV_DATA_ROOT` 指向的受控区,**不在仓库内,也不在仓库的任何相对
路径下**。忘记设置环境变量时模块会报错,而不是退化成去别处找数据。

```bash
export CV_DATA_ROOT=~/mimic-controlled/cv1
```

三道防线:

1. `.gitignore` —— 整棵数据树 + 数据形状的扩展名在仓库任何位置一律拒绝
2. `.githooks/pre-commit` —— 拒绝含患者/住院/病历标识列头的 CSV,以及含 MIMIC
   去标识占位符 `[**...**]` 的任何文件
3. `cohort_validity/split/leakage.py` —— 请求载荷里出现答案或标识字段即抛异常

> MIMIC-III/IV 是 PhysioNet Credentialed Health Data(许可 v1.5.0)。
> `golden_notes.csv` 曾进入前身仓库的公开 git history —— 上面第 1、2 条是那次
> 事故的直接产物。一旦进入 git 历史,即使删除文件也无法补救。

## 布局

```
cohort_validity/
  config/paths.py      CV_DATA_ROOT 解析,拒绝相对路径
  contract/schemas.py  §20 十九张契约表的列与主键
  queries/catalog.py   §9 八条查询 + 16 位真值向量 + 目录指纹
  prompts/             §10 提示词字节(.txt 即契约)+ SHA-256
  split/assign.py      §5 确定性划分(SHA-256 排序,种子 CV1-20261214)
  split/leakage.py     §4 四类交集断言 + 三次破坏测试的守卫
  thresholds/fit.py    §12 确定性阈值搜索,T1/T2 回退阶梯
  metrics/cohort.py    §13 主指标 per-1000,三分量
  metrics/decompose.py §14 E09a–E09d 分解恒等式
  metrics/estimates.py §15 E10 四格替换,入组贡献 / 测量贡献
  stats/bootstrap.py   §18 患者级重抽样 5,000 次,种子 271828
templates/             §20 空表模板(由契约生成,勿手改)
docs/                  来源、角色、暴露审计、签署单、MIMIC-III 拓展
tests/                 256 组合验收、三次破坏测试、恒等式
```

## 跑测试

```bash
uv venv --python 3.11 && uv pip install pytest ruff
uv run pytest -q        # 184 项,不需要任何真实数据
uv run ruff check .
```

验收测试全绿**不等于**通过真实数据审计 —— 方案 §20 明确要求区分这两件事。

## 现在不做什么

真实取数、人工标注、模型推理、GPU 作业、预注册提交、独立验证。
全部由 [`docs/SIGNOFF.md`](docs/SIGNOFF.md) 的六项签署单放行。

旧实验(`~/Desktop/mipa-workspace`)**不删**,保留原件供追溯 —— 但 CV2 的新流程
**不读**它的评分、阈值、预测、病例批注或排除名单(方案 §1)。
`assert_no_legacy_inputs()` 在代码层拒绝任何指向旧目录的输入路径,旧仓库与受控区
在工具层被整体封禁。

同一条纪律也适用于文档:仓库里每一条内容要么出自方案 docx,要么出自第一手实测。
`docs/PROVENANCE.md` 把「转述待核」单列一节,在独立核实之前不得作为设计依据。
