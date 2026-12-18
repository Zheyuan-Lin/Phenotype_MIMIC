"""暂缓实现的两项,只保留接口与约束 —— 2026-12-18 决定。

放在单独文件里是为了让"没实现"一眼可见:调用即 NotImplementedError,不会悄悄
返回一个看起来合理的数。两处约束现在就写下来,因为它们都容易在实现时踩错。
"""

from ..contract import rows_digest


def paired_bootstrap(rows, scope, *, draws=10000, seed=None):
    """患者级配对 bootstrap(§3.5 第 2 条)—— **未实现**。

    实现时的硬约束:

    1. **按患者抽,不按键抽。** 同一患者的全部住院、全部表型、两个版本必须一起
       进入同一次重抽,否则患者内的相关性被当成独立样本,区间会偏窄。
    2. **保留被重复抽中的权重。** 有放回抽样必然出现重复患者。`reconcile.unify()`
       对重复键是**硬失败**,所以 bootstrap 只能在已核对过的 rows 上做 —— 不能把
       重抽后的表再喂回 unify(),那会把重数当成重复键拒掉。
    3. **稀有表型的不可估重复要记账。** 记次数、比例和原因,**不补抽、不补零**。
       出现不可估重复时,只把有效重复的区间作为条件性描述,完整预定区间标不可估。
    4. 区间未完成前**仅报告点估计**,不得用部分重复的区间代替。

    Args:
        rows: 已经过 unify() 的合表。
        scope: 预注册表型清单。
        draws: 重抽次数,§3.5 建议 10,000。
        seed: 固定随机种子;与 SEED 无关,但同样一经确定不得更换。
    """
    raise NotImplementedError(
        f"患者级配对 bootstrap 暂缓实现(rows_digest={rows_digest(rows)}, "
        f"scope={len(tuple(scope))} 项, draws={draws})。"
        "在它就位之前只报告点估计,不得宣称区间。")


def verify_resources(events, manifest):
    """逐任务资源校验(§3.4)—— **未实现**。

    实现时的硬约束:

    1. **只数实际发送。** 重发计实际请求,`retry` 是附加标记不是额外发送;
       `submit` 是本地动作;缓存命中记本地事件、实际请求数为零。
    2. **不能用事件行数代替请求数。** 主调用与子调用互斥,汇总时分别列报。
    3. **在 K 个任务上逐键统计**,不是在 N 上 —— 成本与参考是否可用无关。
    4. 优化器的开发成本**单列**,不能把更多调用带来的收益归因于技能(§3.4)。

    `report.paired_document()` 现在只接收调用方汇总好的 `resource_change`,并做
    白名单与有限数值校验;它**不核验**那个数与 events 是否一致。这个函数就是
    用来补上那一步的。

    Args:
        events: events.jsonl 的逐条事件。
        manifest: 冻结的任务清单,提供 K 与启用范围。
    """
    raise NotImplementedError(
        f"逐任务资源校验暂缓实现(K={manifest['k']}, events={len(events)} 条)。"
        "在它就位之前,resource_change 只是调用方的声明,不是核验过的事实。")
