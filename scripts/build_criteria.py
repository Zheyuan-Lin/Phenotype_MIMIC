#!/usr/bin/env python3
"""把 16 张定义卡读成 S10 用的冻结条件矩阵。

    python3 scripts/build_criteria.py cards.json criteria.json

**输入是卡包,不是散文稿。** 条件要与**运行时实际读到的那份卡**逐字相符,而卡
是散文稿的派生物 —— 拿散文稿当输入,两次派生之间差一个空格就会在加载时才炸。
草稿包和冻结包都能当输入:`criteria.load` 只核条件是不是卡的逐字子串。

**结构读法是人写的,不是算出来的。** `READING` 里每条的 `text` 都是卡字段的逐字
片段(脚本当场核),但"哪几段算一条条件""它们之间是 AND 还是 OR""阈值是多少"
来自阅读卡的措辞 —— `and`/`or` 取自卡本身的连接词,`greater than 40%`、
`at or below 40%`、`above 30`、`more than seven drinks per week` 的算子和数值
取自卡本身的数。即便如此,**这份读法应当与定义卡走同一道两位复核者签核**
(验收项 Z03 的同一条理由:它决定每一张卡在 S10 下呈现成什么)。脚本不代签,
也不声称它已被批准。
"""

import argparse
import hashlib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from evopheno import DataError                                    # noqa: E402
from evopheno.skills import criteria as _criteria                 # noqa: E402
from evopheno.skills.definitions import Library                   # noqa: E402

#: 表型 → (纳入条件关系, [(字段, 卡内逐字片段, 阈值或 None)])。
#:
#: 纳入关系只作用于 inclusion:`ANY` 来自卡里的 `or`(DVT **or** PE),
#: `ALL` 来自卡里的 `and`(heart failure **and** LVEF)。排除项与时间窗不参与。
READING = {
    "vte_complication": ("ANY", [
        ("inclusion", "active deep vein thrombosis (DVT)", None),
        ("inclusion", "pulmonary embolism (PE)", None),
        ("exclusion", "A resolved clot", None),
        ("exclusion", "preventive treatment alone", None),
        ("exclusion", "a suspected event that was ruled out", None),
        ("time_window", "From arrival through discharge", None)]),
    "vte_past": ("ANY", [
        ("inclusion", "a previous deep vein thrombosis (DVT)", None),
        ("inclusion", "pulmonary embolism (PE)", None),
        ("exclusion", "Anticoagulation", None),
        ("exclusion", "preventive treatment", None),
        ("exclusion", "the current episode alone", None),
        ("time_window", "Before this admission", None)]),
    "c_diff_complication": ("ANY", [
        ("inclusion", "active C. difficile infection (CDI) on arrival", None),
        ("inclusion", "developed it during this stay", None),
        ("exclusion", "A resolved infection", None),
        ("exclusion", "a test order alone", None),
        ("exclusion", "explicit colonization alone", None),
        ("time_window", "From arrival through discharge", None)]),
    "c_diff_past": ("ALL", [
        ("inclusion", "a prior episode of C. difficile infection (CDI)", None),
        ("exclusion",
         "The current infection alone cannot establish a separate prior episode",
         None),
        ("time_window", "Before this admission", None)]),
    "diabetes_type_1": ("ALL", [
        ("inclusion", "type 1 diabetes", None),
        ("inclusion", "insulin therapy for the patient", None),
        ("exclusion", "Insulin use alone", None),
        ("exclusion", "diabetes of unspecified type", None),
        ("exclusion", "type 2 diabetes alone", None),
        ("time_window", "Use the history and treatment documented in this summary",
         None)]),
    "diabetes_type_2": ("ALL", [
        ("inclusion", "type 2 diabetes", None),
        ("inclusion",
         "treatment with an oral glucose-lowering drug, insulin, or both", None),
        ("exclusion", "Insulin alone", None),
        ("exclusion", "medication prescribed solely for another condition", None),
        ("time_window", "Use the history and treatment documented in this summary",
         None)]),
    "hfpef": ("ALL", [
        ("inclusion", "documents heart failure", None),
        ("inclusion", "left ventricular ejection fraction (LVEF) greater than 40%",
         {"metric": "LVEF", "op": ">", "value": 40, "unit": "%"}),
        ("exclusion", "An ejection fraction alone", None),
        ("exclusion", "only values at or below 40%", None),
        ("time_window", "Use heart failure history and measurements in this note",
         None)]),
    "hfref": ("ALL", [
        ("inclusion", "documents heart failure", None),
        # 「Exactly 40% qualifies」就是 `<=`,不另设 inclusive 开关。
        ("inclusion", "left ventricular ejection fraction (LVEF) of 40% or less",
         {"metric": "LVEF", "op": "<=", "value": 40, "unit": "%"}),
        ("exclusion",
         "A low ejection fraction alone, without documented heart failure", None),
        ("time_window", "Use heart failure history and measurements in this note",
         None)]),
    "hypertension": ("ALL", [
        ("inclusion", "a history of essential systemic hypertension", None),
        ("inclusion", "receives treatment for it", None),
        ("exclusion", "An isolated high reading", None),
        ("exclusion", "pulmonary hypertension", None),
        ("exclusion", "a medication used only for another reason", None),
        ("time_window", "Use the history and treatment documented in this summary",
         None)]),
    "obesity": ("ANY", [
        ("inclusion", "a body mass index (BMI) above 30",
         {"metric": "BMI", "op": ">", "value": 30, "unit": "none"}),
        ("inclusion", "bariatric surgery is being considered or is underway", None),
        ("exclusion", "A BMI of exactly 30 alone", None),
        ("exclusion", "a description of the patient as overweight alone", None),
        ("time_window",
         "Use the BMI or surgical assessment recorded in this admission summary",
         None)]),
    "depression": ("ANY", [
        ("inclusion", "documents depression", None),
        ("inclusion",
         "an antidepressant prescription with no other documented indication", None),
        ("exclusion",
         "An antidepressant prescribed solely for another condition cannot "
         "establish depression on its own", None),
        ("time_window", "Use the history and prescriptions recorded in this summary",
         None)]),
    "dementia": ("ALL", [
        ("inclusion", "documents dementia of any cause", None),
        ("exclusion", "An isolated episode of confusion", None),
        ("exclusion", "delirium", None),
        ("exclusion", "dementia in a relative alone", None),
        ("time_window", "An established history or a diagnosis documented by discharge",
         None)]),
    "rheumatoid_arthritis": ("ALL", [
        ("inclusion", "a history of rheumatoid arthritis", None),
        ("inclusion", "describes the disease in this patient", None),
        ("exclusion", "Unspecified arthritis", None),
        ("exclusion", "joint pain alone", None),
        ("exclusion", "an ambiguous use of the abbreviation RA", None),
        ("time_window", "history and disease details in this summary", None)]),
    "sle": ("ANY", [
        ("inclusion", "systemic lupus erythematosus (SLE)", None),
        ("inclusion", "a history explicitly describing systemic lupus", None),
        ("exclusion", "A positive antinuclear antibody (ANA) test alone", None),
        ("exclusion", "family history alone", None),
        ("exclusion", "a mention of lupus as a possibility to investigate", None),
        ("time_window", "documented history in this summary", None)]),
    "alcohol_abuse": ("ANY", [
        ("inclusion", "more than seven drinks per week",
         {"metric": "drinks per week", "op": ">", "value": 7, "unit": "none"}),
        ("inclusion", "a complication attributed to alcohol", None),
        ("exclusion", "Social drinking without a quantity", None),
        ("exclusion", "liver disease with no documented link to alcohol", None),
        ("time_window",
         "Use the weekly pattern or episode recorded in the history or hospital course",
         None)]),
    "metastatic_cancer": ("ANY", [
        ("inclusion", "distant spread from a solid primary tumor", None),
        ("inclusion", "identifies a solid tumor as stage IV", None),
        ("exclusion", "A poor prognosis", None),
        ("exclusion", "localized disease", None),
        ("exclusion", "a blood cancer alone", None),
        ("time_window", "Use cancer status documented in this summary", None)]),
}


def build(cards_path):
    blob = json.loads(pathlib.Path(cards_path).read_text(encoding="utf-8"))
    cards = blob["cards"] if isinstance(blob, dict) else blob
    library = Library(cards)

    phenotypes = {}
    for phenotype, (group, items) in READING.items():
        counts = {}
        criteria = []
        for field, text, threshold in items:
            # id 里带字段首字母:`hfpef.I2`、`hfpef.E1` —— 读报告的人一眼看得出
            # 这一条是纳入、排除还是时间窗,不用回去查 field。
            tag = {"inclusion": "I", "exclusion": "E", "time_window": "T"}[field]
            counts[tag] = counts.get(tag, 0) + 1
            entry = {"id": f"{phenotype}.{tag}{counts[tag]}", "field": field,
                     "text": text}
            if threshold is not None:
                entry["threshold"] = threshold
            criteria.append(entry)
        phenotypes[phenotype] = {"group": group, "criteria": criteria}

    out = {"schema": _criteria.SCHEMA,
           "approved": False,          # 结构读法尚未签核 —— 本脚本不代签
           "cards_sha256": hashlib.sha256(
               pathlib.Path(cards_path).read_bytes()).hexdigest(),
           "phenotypes": phenotypes}
    # **当场自校验。** 写出一份加载不了的条件集,错误会推迟到提交前才出现。
    loaded = _criteria.load(out, library)
    return out, loaded, library


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cards", help="build_cards.py 或 sign_cards.py 的产物")
    ap.add_argument("target", help="写出的条件集(JSON)")
    args = ap.parse_args()

    try:
        blob, loaded, _ = build(args.cards)
    except DataError as err:
        print(f"拒绝:{err}", file=sys.stderr)
        return 1

    pathlib.Path(args.target).write_text(
        json.dumps(blob, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8")
    total = sum(len(v["criteria"]) for v in blob["phenotypes"].values())
    print(f"写出 {len(blob['phenotypes'])} 个表型、{total} 条条件 → {args.target}")
    print(f"criteria_digest={loaded['digest'][:16]} —— 进 run_manifest,"
          "两条臂必须相同")
    print("approved=False;结构读法应与定义卡走同一道两位复核者签核(Z03 同理)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
