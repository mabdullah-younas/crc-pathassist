# Limitations & Clinical Safety Disclosure (`crc-pathassist`)

> **RESEARCH PROTOTYPE ONLY — NOT FOR CLINICAL DIAGNOSIS OR TREATMENT DECISIONS.**  
> CRC-PathAssist has not undergone clinical validation, regulatory review (FDA/CE/IVDR), or multi-institutional external testing. It must never be used to guide patient care or replace review by a board-certified pathologist.

---

## 1. Vision-Language Model & Patch-Level Pathology Limitations

- **Limited Field of View:** Evaluating 2–4 patches at 256–448 px cannot replace whole-slide microscopic examination. Key CAP synoptic elements — especially **regional lymph node status (`pN`)**, circumferential resection margin (CRM), and focal lymphovascular/perineural invasion — are frequently absent from sampled tumour patches.
- **Sobel Gradient Heuristic:** The 3-tier WSI sampler detects *any* high-gradient tissue-to-background boundary (including normal mucosa edges, tissue folds, or slide borders), not strictly the true histopathological tumour invasive front.
- **VLM Hallucination Risk:** Even with `temperature=0.0`, two-call decoupling, and Pydantic validation, 4B-class vision-language models can misread histological mimics (e.g., retraction artifact mistaken for lymphovascular invasion).

---

## 2. Survival Model Methodological Limitations

The pre-trained survival classifier (`lr_survival_model.pkl`) is an exploratory research baseline and carries **four documented methodological caveats**:

1. **Small Sample Size ($n = 57$) & Modest Discrimination:** A 5-fold CV ROC-AUC of `0.605` (accuracy `61.4%`) on 57 cases has wide confidence intervals and is far below clinical utility.
2. **Zero-Variance `necrosis_score` During Training:** In `data_pipeline/survival_morphology.ipynb`, the archived JSON file (`survival_27b_results.json`) omitted the `necrosis` field when saved, resulting in an all-zero `necrosis_score` column during LR fitting. Consequently, `lr_survival_model.pkl` assigns zero learned weight to necrosis even though necrosis is extracted at inference time.
3. **Out-of-Fold Threshold Selection Optimism:** The Youden's $J$ decision threshold (`0.496`) was selected on the 57 out-of-fold predictions rather than via nested cross-validation, which can slightly overstate apparent accuracy.
4. **Right-Censoring Simplification:** In `data_pipeline/check_labels.py`, patients marked `"alive"` were labeled `"good"` (>5-year survival) without censoring patients with <5 years of follow-up, rather than using time-to-event survival analysis (e.g., Cox proportional hazards or Kaplan-Meier).

---

## 3. Engineering & Reproducibility Constraints

- **Offline Hardware Constraints:** Default settings (`N_PATCHES=2`, `PATCH_SIZE=256`) are tuned for 6 GB VRAM GPUs. Increasing patch count/resolution requires 8–12+ GB VRAM.
- **Pickle Compatibility:** `lr_survival_model.pkl` is serialized with `scikit-learn==1.5.2` (Python 3.10–3.13). If the pickle fails to load under a different environment, `smart_pipeline.py` logs a warning and falls back to an explicit deterministic heuristic (`_fallback_used: true`).
- **WSI Pipeline Dependencies:** Raw CZI whole-slide processing (`data_pipeline/patch_extraction.py`) requires optional heavy libraries (`pylibCZIrw`, `scipy`, `tqdm`) and local access to SurGen SR386 `.czi` files not bundled in this repository.
