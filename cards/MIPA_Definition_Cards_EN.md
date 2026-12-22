# MIPA phenotype definition cards

**English review draft · 16 phenotypes · binary labels · no mention = 0**

Use one discharge summary and one phenotype at a time. Count only evidence about the patient. Apply the study definitions as written, including the numeric thresholds. These cards are for research annotation.

## Shared decision rules

- **1** — The summary supports the positive rule for this patient within the stated time window.

- **0** — Every other case, including weak, conflicting or insufficient evidence.

- **No mention** — 0 for all 16 cards: if the summary never mentions the target, the label is 0.

Keep synthetic examples, review questions and source notes out of zero-shot prompts. An example under “Insufficient alone” illustrates a limit on the evidence. It carries no automatic label.

## Definition cards

### 01 · Active venous thromboembolism (`vte_complication`)

Does the patient have an active clot during this admission?

- **Positive rule** — The note confirms active deep vein thrombosis (DVT) or pulmonary embolism (PE) at admission or later in the stay.
- **Insufficient alone** — A resolved clot, preventive treatment alone, or a suspected event that was ruled out.
- **Time window** — From arrival through discharge. An active event at arrival counts.

### 02 · Prior venous thromboembolism (`vte_past`)

Did the patient have a separate earlier clot?

- **Positive rule** — The note documents a previous deep vein thrombosis (DVT) or pulmonary embolism (PE). An earlier event can coexist with a current one.
- **Insufficient alone** — Anticoagulation, preventive treatment, or the current episode alone.
- **Time window** — Before this admission. A negative test now does not erase a prior event.

### 03 · Active C. difficile infection (`c_diff_complication`)

Was C. difficile infection active during this admission?

- **Positive rule** — The patient had active C. difficile infection (CDI) on arrival or developed it during this stay.
- **Insufficient alone** — A resolved infection, a test order alone, or explicit colonization alone.
- **Time window** — From arrival through discharge. Infection present on arrival counts.

### 04 · Prior C. difficile infection (`c_diff_past`)

Did the patient have an earlier episode of C. difficile infection?

- **Positive rule** — The note documents a prior episode of C. difficile infection (CDI). A current recurrence can coexist with a documented earlier episode.
- **Insufficient alone** — The current infection alone cannot establish a separate prior episode.
- **Time window** — Before this admission. Look for evidence of a distinct earlier episode.

### 05 · Type 1 diabetes (`diabetes_type_1`)

Does the record document both type 1 diabetes and insulin treatment?

- **Positive rule** — The summary identifies type 1 diabetes and documents insulin therapy for the patient.
- **Insufficient alone** — Insulin use alone, diabetes of unspecified type, or type 2 diabetes alone.
- **Time window** — Use the history and treatment documented in this summary.

### 06 · Type 2 diabetes (`diabetes_type_2`)

Does the record document treated type 2 diabetes?

- **Positive rule** — The note identifies type 2 diabetes and documents treatment with an oral glucose-lowering drug, insulin, or both.
- **Insufficient alone** — Insulin use without an identified type 2 diabetes diagnosis, or medication prescribed solely for another condition.
- **Time window** — Use the history and treatment documented in this summary.

### 07 · Heart failure with LVEF above 40% (`hfpef`)

Does the patient meet the study’s higher ejection fraction criterion?

- **Positive rule** — The note documents heart failure and a left ventricular ejection fraction (LVEF) greater than 40%.
- **Insufficient alone** — An ejection fraction alone, or only values at or below 40%.
- **Time window** — Use heart failure history and measurements in this note.

### 08 · Heart failure with LVEF at or below 40% (`hfref`)

Does the patient meet the study’s lower ejection fraction criterion?

- **Positive rule** — The note documents heart failure and a left ventricular ejection fraction (LVEF) of 40% or less. Exactly 40% qualifies.
- **Insufficient alone** — A low ejection fraction alone, without documented heart failure.
- **Time window** — Use heart failure history and measurements in this note.

### 09 · Treated systemic hypertension (`hypertension`)

Does the note document treated essential hypertension?

- **Positive rule** — The patient has a history of essential systemic hypertension and receives treatment for it.
- **Insufficient alone** — An isolated high reading, pulmonary hypertension, or a medication used only for another reason.
- **Time window** — Use the history and treatment documented in this summary.

### 10 · Obesity (`obesity`)

Does the patient meet either study criterion for obesity?

- **Positive rule** — The note records a body mass index (BMI) above 30 or documents that bariatric surgery is being considered or is underway.
- **Insufficient alone** — A BMI of exactly 30 alone or a description of the patient as overweight alone.
- **Time window** — Use the BMI or surgical assessment recorded in this admission summary.

### 11 · Depression (`depression`)

Does the patient have a history of depression or a qualifying prescription?

- **Positive rule** — The note documents depression or an antidepressant prescription with no other documented indication.
- **Insufficient alone** — An antidepressant prescribed solely for another condition cannot establish depression on its own.
- **Time window** — Use the history and prescriptions recorded in this summary.

### 12 · Dementia (`dementia`)

Does the note establish dementia in this patient?

- **Positive rule** — The note documents dementia of any cause, including dementia related to Alzheimer’s disease or alcohol use.
- **Insufficient alone** — An isolated episode of confusion, delirium, or dementia in a relative alone.
- **Time window** — An established history or a diagnosis documented by discharge.

### 13 · Rheumatoid arthritis (`rheumatoid_arthritis`)

Does the note describe the patient’s rheumatoid arthritis?

- **Positive rule** — The note gives a history of rheumatoid arthritis and describes the disease in this patient.
- **Insufficient alone** — Unspecified arthritis, joint pain alone, or an ambiguous use of the abbreviation RA.
- **Time window** — Use the patient’s history and disease details in this summary.

### 14 · Systemic lupus erythematosus (`sle`)

Does the note establish systemic lupus in this patient?

- **Positive rule** — The note documents systemic lupus erythematosus (SLE) or a history explicitly describing systemic lupus.
- **Insufficient alone** — A positive antinuclear antibody (ANA) test alone, family history alone, or a mention of lupus as a possibility to investigate.
- **Time window** — Use the patient’s documented history in this summary.

### 15 · Alcohol use or alcohol-related harm (`alcohol_abuse`)

Does the patient meet either study criterion for alcohol use or harm?

- **Positive rule** — The patient reports more than seven drinks per week or has a complication attributed to alcohol, such as withdrawal, intoxication, or alcoholic hepatitis.
- **Insufficient alone** — Social drinking without a quantity, or liver disease with no documented link to alcohol.
- **Time window** — Use the weekly pattern or episode recorded in the history or hospital course.

### 16 · Metastatic solid cancer (`metastatic_cancer`)

Does the note establish metastatic or stage IV solid cancer?

- **Positive rule** — The note documents distant spread from a solid primary tumor or identifies a solid tumor as stage IV.
- **Insufficient alone** — A poor prognosis, localized disease, or a blood cancer alone.
- **Time window** — Use cancer status documented in this summary.

---

## Reviewer notes only

Keep synthetic examples, review questions and source notes out of zero-shot prompts. An example under “Insufficient alone” illustrates a limit on the evidence. It carries no automatic label.

The supplied draft uses the MIPA data card for six definitions and provisionally follows Table 1 of the preprint for ten. The thresholds and medication rules are specific to this study. Clinical links provide background only.

[MIPA data card](https://github.com/open-health-data-lab/MIPA-datacard#dataset-composition) · [Yamga et al., preprint, Table 1](https://doi.org/10.64898/2026.04.16.26350888)

### 01 · Active venous thromboembolism

- **Synthetic support** — Admitted for acute pulmonary embolism.
- **Insufficient alone** — DVT prophylaxis only.
- **Review question** — How should we handle a chronic residual clot, a catheter-related event, or an unconfirmed suspicion?
- **Rule source** — MIPA data card · [Clinical background](https://www.cdc.gov/blood-clots/about/index.html)

### 02 · Prior venous thromboembolism

- **Synthetic support** — Remote DVT in 2017, now resolved.
- **Insufficient alone** — First ever PE developed today.
- **Review question** — What distinguishes a recurrence from continued treatment of the same event?
- **Rule source** — MIPA data card · [Clinical background](https://www.cdc.gov/blood-clots/about/index.html)

### 03 · Active C. difficile infection

- **Synthetic support** — Admitted with active C. difficile colitis.
- **Insufficient alone** — CDI resolved two years ago.
- **Review question** — How should a positive test be handled if symptoms are undocumented?
- **Rule source** — MIPA data card · [Clinical background](https://www.cdc.gov/c-diff/hcp/clinical-overview/)

### 04 · Prior C. difficile infection

- **Synthetic support** — Prior C. difficile infection in 2018, resolved.
- **Insufficient alone** — First episode of CDI began on hospital day three.
- **Review question** — Does an infection that began before admission and is still being treated count as prior?
- **Rule source** — MIPA data card · [Clinical background](https://www.cdc.gov/c-diff/hcp/clinical-overview/)

### 05 · Type 1 diabetes

- **Synthetic support** — Type 1 diabetes on basal insulin.
- **Insufficient alone** — Type 2 diabetes treated with insulin.
- **Review question** — How should we handle insulin pumps, inpatient-only insulin, and conflicting diabetes types?
- **Rule source** — Table 1 (provisional) · [Clinical background](https://www.niddk.nih.gov/health-information/diabetes/overview/tests-diagnosis)

### 06 · Type 2 diabetes

- **Synthetic support** — Type 2 diabetes managed with metformin.
- **Insufficient alone** — Hyperglycemia treated with sliding scale insulin, type unclear.
- **Review question** — Confirm the medication requirement. Do diet control or non-insulin injections alone qualify?
- **Rule source** — Table 1 (provisional) · [Clinical background](https://www.niddk.nih.gov/health-information/diabetes/overview/tests-diagnosis)

### 07 · Heart failure with LVEF above 40%

- **Synthetic support** — Known CHF with LVEF 45%.
- **Insufficient alone** — LVEF 55% without documented heart failure.
- **Review question** — Confirm the 45% example and how to handle recovered function, multiple values, or a diagnosis without a value.
- **Rule source** — Table 1 (provisional) · [Clinical background](https://www.acc.org/latest-in-cardiology/ten-points-to-remember/2022/03/29/19/53/2022-aha-acc-hfsa-heart-failure-guideline-gl-hf)

### 08 · Heart failure with LVEF at or below 40%

- **Synthetic support** — Chronic CHF with LVEF 40%.
- **Insufficient alone** — CHF with LVEF 45% only.
- **Review question** — Which value governs if measurements cross 40%? Should the lowest historical value count?
- **Rule source** — Table 1 (provisional) · [Clinical background](https://www.acc.org/latest-in-cardiology/ten-points-to-remember/2022/03/29/19/53/2022-aha-acc-hfsa-heart-failure-guideline-gl-hf)

### 09 · Treated systemic hypertension

- **Synthetic support** — Known HTN on lisinopril for hypertension.
- **Insufficient alone** — Pulmonary hypertension only.
- **Review question** — How should we handle discontinued drugs, as-needed treatment, and hypertension of unspecified cause?
- **Rule source** — Table 1 (provisional) · [Clinical background](https://www.heart.org/en/health-topics/high-blood-pressure/understanding-blood-pressure-readings)

### 10 · Obesity

- **Synthetic support** — BMI 31.2.
- **Insufficient alone** — BMI 30.0, no surgery discussion.
- **Review question** — Confirm the strict cutoff. Does a diagnosis without a BMI or a past operation qualify?
- **Rule source** — Table 1 (provisional) · [Clinical background](https://www.cdc.gov/bmi/adult-calculator/bmi-categories.html)

### 11 · Depression

- **Synthetic support** — History of depression.
- **Insufficient alone** — Amitriptyline prescribed solely for neuropathic pain.
- **Review question** — How should we handle prescriptions for sleep or pain, multiple indications, and discontinued treatment?
- **Rule source** — MIPA data card · [Clinical background](https://www.nimh.nih.gov/health/publications/depression)

### 12 · Dementia

- **Synthetic support** — Known vascular dementia.
- **Insufficient alone** — Acute postoperative confusion only.
- **Review question** — How should we handle Alzheimer’s disease without mention of dementia, mild cognitive impairment, or suspected dementia?
- **Rule source** — Table 1 (provisional) · [Clinical background](https://www.nia.nih.gov/alzheimers/publication/understanding-alzheimers-disease/introduction)

### 13 · Rheumatoid arthritis

- **Synthetic support** — History of rheumatoid arthritis with symmetric inflammatory hand synovitis.
- **Insufficient alone** — RA means room air in this respiratory entry.
- **Review question** — What counts as a disease description? Is a medication name or abbreviation enough?
- **Rule source** — Table 1 (provisional) · [Clinical background](https://rheumatology.org/Portals/0/Files/Rheumatoid-Arthritis-Fact-Sheet.pdf)

### 14 · Systemic lupus erythematosus

- **Synthetic support** — Established systemic lupus erythematosus.
- **Insufficient alone** — Positive ANA, evaluation pending.
- **Review question** — Does unspecified lupus or disease limited to the skin qualify?
- **Rule source** — Table 1 (provisional) · [Clinical background](https://rheumatology.org/patients/antinuclear-antibodies-ana)

### 15 · Alcohol use or alcohol-related harm

- **Synthetic support** — Reports ten drinks per week.
- **Insufficient alone** — Social drinker, amount unspecified.
- **Review question** — How far back should we count past complications or drinking that has since stopped?
- **Rule source** — Table 1 (provisional) · [Clinical background](https://www.niaaa.nih.gov/publications/brochures-and-fact-sheets/alcohol-use-disorder-comparison-between-dsm)

### 16 · Metastatic solid cancer

- **Synthetic support** — Stage IV colon cancer with liver metastases.
- **Insufficient alone** — Localized tumor with poor prognosis.
- **Review question** — How should we handle remission, regional lymph nodes alone, or a concurrent blood cancer?
- **Rule source** — MIPA data card · [Clinical background](https://www.cancer.gov/types/metastatic-cancer)
