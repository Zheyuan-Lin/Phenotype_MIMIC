"""S2–S4 原文坐标系 —— 规范 §2.3「原文是唯一坐标系」。

以严格 UTF-8 读取,**不改写换行**。按 CRLF、LF 或 CR 拆物理行,编号从 1 开始,
`L0001` 四位。偏移是**原文字节**的左闭右开区间 `[start, end)`,行内容不含换行符。

空行占号但不作为非空证据单元:`units()` 只给非空单元,编号仍按全部物理行算 ——
所以 `History of DVT.\\r\\n\\r\\nNo acute DVT.` 的第二个单元是 L0003 而不是 L0002。

查重用的标准化文本**禁止进入推理**,那条路径在 scripts/e01_dataset.py 的
derived/dedup/ 下,与这里完全分开。
"""

import hashlib
import re

from ..contract import fail


def digest(raw):
    """原文的 SHA-256。按原始 UTF-8 字节算,与 raw/MANIFEST.csv 同口径。"""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _spans(blob):
    """全部物理行的字节区间,不含换行符。CRLF 算一个换行。"""
    out, start, i, n = [], 0, 0, len(blob)
    while i < n:
        if blob[i:i + 2] == b"\r\n":
            out.append((start, i))
            i += 2
            start = i
        elif blob[i:i + 1] in (b"\n", b"\r"):
            out.append((start, i))
            i += 1
            start = i
        else:
            i += 1
    if start < n:
        out.append((start, n))
    return out


def all_units(raw):
    """全部物理行,含空行 —— 空行占号,所以编号必须从这里来。"""
    blob = raw.encode("utf-8")
    return [{"id": f"L{i:04d}", "start": s, "end": e,
             "text": blob[s:e].decode("utf-8")}
            for i, (s, e) in enumerate(_spans(blob), 1)]


def units(raw):
    """证据单元 —— **能承载引文的行**。空行和纯空白行有编号,但不在这里。

    原先只按字节长度判非空,于是只含空格的行也算证据单元:Build 的 160,368 个
    单元里有 12,860 个(8.0%)是纯空白,515/516 份小结的**第一个**证据单元就是
    空白行(2026-12-19 的实测)。这些行永远带不了引文 —— 引纯空白会被校验器按
    SCHEMA 拒 —— 却照常占上下文,还照常进 `coverage()` 的完整性分母,
    于是"读全了"包含了一批根本读不出东西的行。
    """
    return [u for u in all_units(raw) if u["text"].strip()]


def search(raw, queries):
    """S3 逐行字面串搜索,返回全部命中的**全局字节区间**。

    ASCII 字母忽略大小写(bytes.lower() 只映射 A–Z,多字节序列不受影响);同一个词
    从上一命中末端继续,所以同词不重叠;不同词可以重叠。按起点、终点、词序排序。

    无匹配只返回空集合,**不给标签** —— 没搜到不等于阴性。
    """
    if isinstance(queries, str):
        queries = [queries]
    blob = raw.encode("utf-8")
    hits = []
    for rank, query in enumerate(queries):
        needle = query.encode("utf-8").lower()
        if not needle:
            fail("搜索词不能为空")
        for unit in units(raw):
            hay = blob[unit["start"]:unit["end"]].lower()
            at = 0
            while True:
                found = hay.find(needle, at)
                if found < 0:
                    break
                start = unit["start"] + found
                hits.append((unit["id"], start, start + len(needle), rank))
                at = found + len(needle)
    hits.sort(key=lambda h: (h[1], h[2], h[3]))
    return [(unit_id, start, end) for unit_id, start, end, _ in hits]


def context(raw, anchor, radius):
    """S4 回读 anchor 周围的单元。**半径以非空行数计**,邻域按原序去重。

    行号越界报错;重叠区合并由调用方按返回的有序列表自行处理。
    """
    if radius < 0:
        fail(f"半径不能为负:{radius}")
    ids = [u["id"] for u in units(raw)]
    if anchor not in ids:
        fail(f"锚点 {anchor!r} 不是非空单元(可选 {ids[:5]}{'…' if len(ids) > 5 else ''})")
    at = ids.index(anchor)
    return ids[max(at - radius, 0):at + radius + 1]


def coverage(raw, shown_ids):
    """已展示单元的并集 —— 搜索过全文不等于读过全文(§2.3)。

    `complete` 按**精确集合**判,不按计数:原先比的是数量,于是把同一个 id 传两遍
    就能冒充读全(审查 2026-12-18)。空文书没有非空单元,`complete` 也只能是 False ——
    空白正文是数据配置错误,不是"读完了确实没有"。
    """
    ids = [u["id"] for u in units(raw)]
    seen = {i for i in shown_ids if i in ids}
    return {"shown": len(seen), "units": len(ids),
            "complete": bool(ids) and seen == set(ids),
            "unread": [i for i in ids if i not in seen]}


#: section 头的两种形态。**只认版式,不认词义** —— 这里没有任何一个科室名、
#: 检查名或疾病名,所以换一个表型、换一家医院的模板都不需要改这张表。
_LABELLED = re.compile(r"^([A-Z][A-Za-z0-9 /()&',.-]{0,59}?):\s*(.*)$")
#: 全大写行要**两个以上单词且不含数字**才算头。缺这两条时 `DM2`、`HTN`、`CHF`
#: 这些正文里的缩写会各自变成一个 section(刚加完就在合成例上撞到了)。
#: 漏判比误判安全:分组只影响排版,而误判会把一整段病史挂到错误的出处名下。
_SHOUTED = re.compile(r"^[A-Z][A-Z/&'.-]*(?: +[A-Z][A-Z/&'.-]*)+$")


def _header(line):
    """这一行是不是 section 头 —— 是就返回标签,不是就返回 None。

    两种形态:`Discharge Diagnosis:` 这样的带冒号标题,以及 `HOSPITAL COURSE`
    这样的全大写行。带冒号的那种**后面可以直接跟内容** —— 真实小结里
    `Past Medical History: HTN, DM2` 是一行而不是两行,把它判成"不是头"会让
    整段病史落到上一个 section 名下。
    """
    stripped = line.strip()
    if not stripped:
        return None
    found = _LABELLED.match(stripped)
    if found:
        return found.group(1).strip()
    if _SHOUTED.match(stripped) and any(c.isalpha() for c in stripped):
        return stripped.rstrip(":").strip()
    return None


def sections(raw):
    """非空单元 → 它所属的 section 名。认不出归属的落 `""`。

    S8 要"跨 section 呈现证据"(审查 2026-12-19 的 HFpEF 例:病史写 CHF、
    住院经过写 diastolic dysfunction、超声写 LVEF 55%、出院诊断写 heart failure),
    所以命中要能按出处分组。**分组不改变任何判断** —— 它只决定怎么排版返回值。

    section 头自身属于它自己那一节;第一个头之前的行归 `""`。
    """
    current, out = "", {}
    for unit in all_units(raw):
        label = _header(unit["text"])
        if label is not None:
            current = label
        if unit["text"].strip():
            out[unit["id"]] = current
    return out
