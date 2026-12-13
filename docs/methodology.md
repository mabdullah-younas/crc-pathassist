# Methodology & Experimental Design (`crc-pathassist`)

## 1. Whole-Slide Image (WSI) Patch Extraction (`data_pipeline/patch_extraction.py`)

Colorectal cancer resection slides from the open-access **SurGen SR386** cohort (427 H&E WSIs, Zeiss CZI format, 40× / 0.1112 MPP, BioImage Archive [`doi:10.6019/S-BIAD1285`](https://doi.org/10.6019/S-BIAD1285)) are too large for direct VLM ingestion. `patch_extraction.py` implements a **3-tier anatomical sampler** targeting ~0.5 MPP (20× effective magnification):

| Tier | Suffix | Allocation | Target Tissue Region | Primary Diagnostic Purpose |
|---|---|---|---|---|
| Tier 1 | `*_front` | 50% | High-gradient tissue boundary (density 0.15–0.65) | Invasion depth (`pT`), tumour budding, LVI, PNI |
| Tier 2 | `*_interface` | 30% | Tumour-stroma transition zone | TIL density, tumour-stroma ratio |
| Tier 3 | `*_centre` | 20% | Dense tumour core | Histologic grade, necrosis, mucinous component |

An overview tissue-density map is smoothed with a Gaussian kernel ($\sigma = 1.5$) and differentiated via Sobel filters ($\sqrt{G_x^2 + G_y^2}$). Candidate patch centres are selected with minimum spatial-distance suppression (`select_spaced`) to avoid redundant overlapping crops. Sanitized patch filenames (preserving `_front`, `_interface`, and `_centre`) are passed in the Call 1 prompt manifest so the VLM prioritizes invasive-front patches for `pT` and tumour budding.

---

## 2. Synoptic Pathology Prompting & Structured Validation

- **Commit Rule:** Prompts instruct the VLM to reserve `"Cannot determine"` exclusively for absent anatomical structures (e.g., no lymph node tissue in patch crops) rather than as a default hedge.
- **Forced 5-Sentence Reasoning:** Sentence 2 of `morphological_reasoning` explicitly requires confirming or excluding pericolorectal adipose/soft-tissue extension beyond the muscularis propria, making label–reasoning contradictions auditable by `validate_pt_consistency()`.
- **Pydantic v2 Enforcement:** `backend/schema.py` validates every Call 1 and Call 2 JSON payload (`MorphologyAssessment`, `ConcordanceAssessment`, `SmartReportResponse`), coercing malformed booleans/strings safely before downstream consumption.

---

## 3. Two-Step Morphological Survival Risk Score

Direct end-to-end 5-year survival prediction by small VLMs from H&E patches alone performs near or below random chance. To test whether structured morphological feature extraction improves discrimination, CRC-PathAssist separates the task into two steps:

1. **VLM Feature Encoder (`SURVIVAL_FEATURE_SYSTEM`):** Extracts 4 bounded integer scores from H&E patches alone (no staging or molecular context):
   - `til_score` $\in \{0, 1, 2\}$ (Low / Moderate / High)
   - `stroma_score` $\in \{0, 1\}$ (Stroma-poor / Stroma-rich)
   - `budding_score` $\in \{0, 1, 2, 3\}$ (Cannot assess / Bd1 / Bd2 / Bd3)
   - `necrosis_score` $\in \{0, 1\}$ (Absent / Present)
2. **Regularized Linear Classifier (`lr_survival_model.pkl`):** `LogisticRegression(class_weight="balanced", C=0.5, penalty="l2", random_state=42)` evaluated via 5-fold `StratifiedKFold` on $n = 57$ SR386 cases (`data_pipeline/survival_morphology.ipynb`), with decision threshold `0.496` selected via Youden's $J = \text{Sensitivity} + \text{Specificity} - 1$.

### Internal Evaluation Summary (SR386 Research Cohort)

| Pipeline | Model | Cohort | Accuracy | ROC-AUC | Notes |
|---|---|---|---|---|---|
| End-to-end direct prompt | `gemma4:e4b` | $n = 56$ | 30.4% | 0.409 | Severe bias toward predicting Poor (`survival_eval_results.json`) |
| End-to-end structured prompt | `gemma4:e4b` | $n = 57$ | 40.4% | 0.500 | Chance-level discrimination (`survival_27b_results.json`) |
| VLM features + L2 Logistic Regression | `gemma4:e4b` + LR | $n = 57$ (5-fold CV) | 61.4% | 0.605 | Modest lift over chance; research prototype only (threshold `0.496`) |

*Note:* The filename `data_pipeline/survival_27b_results.json` is a legacy artifact name from early experiments; the JSON header itself records `"model": "gemma4:e4b"`, which is what the table above accurately reports.
