# CV1 — 从临床表型到研究队列的有效性验证

> *From Phenotype Accuracy to Cohort Validity: Evaluating the Reliability of
> LLM-Derived Phenotypes for Clinical Research*

同一批出院小结,模型筛出的人数即使与人工筛选完全相同,名单也可能不同。本研究
直接数清哪些住院记录被误纳、哪些被漏纳,再检验这两类错误会怎样改变研究估计。

**预分析方案:** `Cohort_Validity_Protocol_CN.docx`(CV1,2026-12-14,21 节,
E00–E13)。条款到代码的映射见 [`docs/PROTOCOL_CV1.md`](docs/PROTOCOL_CV1.md)。

## 唯一主要问题

固定一套表型提取方法和八条研究查询,在未参与本项目开发的新患者中,每 1,000 条
可判定住院记录平均有多少条入组判断失败?用患者级 95% 区间报告,保留**误纳**、
**漏纳**和**技术失败**三个分量。

## 这个仓库里没有数据

受限数据住在 `CV1_DATA_ROOT` 指向的受控区,**不在仓库内,也不在仓库的任何相对
路径下**。忘记设置环境变量时模块会报错,而不是退化成去别处找数据。

```bash
export CV1_DATA_ROOT=~/mimic-controlled/cv1
```

三道防线:

1. `.gitignore` —— 整棵数据树 + 数据形状的扩展名在仓库任何位置一律拒绝
2. `.githooks/pre-commit` —— 拒绝含患者/住院/病历标识列头的 CSV,以及含 MIMIC
   去标识占位符 `[**...**]` 的任何文件
3. `cv1/split/leakage.py` —— 请求载荷里出现答案或标识字段即抛异常

> MIMIC-III/IV 是 PhysioNet Credentialed Health Data(许可 v1.5.0)。
> `golden_notes.csv` 曾进入前身仓库的公开 git history —— 上面第 1、2 条是那次
> 事故的直接产物。一旦进入 git 历史,即使删除文件也无法补救。

## 布局

```
cv1/
  config/paths.py      CV1_DATA_ROOT 解析,拒绝相对路径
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
uv run pytest -q        # 142 项,不需要任何真实数据
uv run ruff check .
```

验收测试全绿**不等于**通过真实数据审计 —— 方案 §20 明确要求区分这两件事。

## 现在不做什么

真实取数、人工标注、模型推理、GPU 作业、预注册提交、独立验证。
全部由 [`docs/SIGNOFF.md`](docs/SIGNOFF.md) 的六项签署单放行。

旧实验(`~/Desktop/mipa-workspace`)**不删** —— 不知道哪些患者已暴露就抽不出
未暴露的 T,方案 §1 也明言「直接删除全部痕迹会使独立性无法核查」。但它只作为
**排除键的来源**存在:`cv1/exposure/audit.py` 按模式发现来源、只让标识列通过、
只向调用者返回计数。它的代码、预测、阈值和结论一律不进入本流水线。

同一条纪律也适用于文档:仓库里每一条内容要么出自方案 docx,要么出自第一手实测。
`docs/PROVENANCE.md` 把「转述待核」单列一节,在独立核实之前不得作为设计依据。
