# System Architecture (`crc-pathassist`)

## Overview

CRC-PathAssist is a local-first, offline-capable research prototype for colorectal cancer (CRC) histopathology review. It combines a locally hosted Vision-Language Model (`gemma4:e4b` via Ollama) with deterministic Python validation rules, Pydantic v2 structured output enforcement, and a classical `scikit-learn` Logistic Regression risk classifier.

```mermaid
flowchart TD
    A["H&E Patch Uploads (PNG/JPG/TIFF)"] --> B["FastAPI /api/generate<br/>Extension + size check + UUID temp storage"]
    B --> C["Call 1: Local Ollama (Images Only)<br/>MORPHOLOGY_SYSTEM + patch tier manifest"]
    C --> D["Pydantic v2 MorphologyAssessment<br/>Type normalization & schema enforcement"]
    D --> E["Deterministic Validator 1<br/>validate_pt_consistency()"]
    E --> F["Call 2: Local Ollama (Text Only)<br/>CONCORDANCE_SYSTEM + surgical/molecular inputs"]
    F --> G["Pydantic v2 ConcordanceAssessment +<br/>Deterministic Validator 2 (validate_concordance)"]
    G --> H["Deterministic CAP/AJCC Risk Tier<br/>compute_risk_tier()"]
    H --> I["Step 2: Survival Feature Extraction (Images Only)<br/>4 clamped integer scores → LR Classifier"]
    I --> J["finally: _cleanup_uploads()<br/>Immediate temp-file deletion"]
    J --> K["React 19 + TypeScript UI<br/>Synoptic Report, Survival Score, Escaped PDF Print"]
```

---

## Why Two-Call Decoupling + Deterministic Python Validators?

### 1. Eliminating Staging Anchoring Bias (Two-Call Design)
When a VLM receives both H&E patches and the surgical staging record (`pT`, `pN`, overall stage) in a single prompt, it exhibits strong anchoring bias: it tends to echo the clinical stage rather than reporting what is actually visible in the pixels.
- **Call 1 (Images Only):** Receives only the H&E patches and their sanitized anatomical tier filenames (`*_front`, `*_interface`, `*_centre`). Zero staging or biomarker context is provided.
- **Call 2 (Text Only):** Receives Call 1's validated JSON output alongside user-provided surgical staging and molecular results (`KRAS`, `NRAS`, `BRAF`, `MMR`). Its scope is strictly narrowed to concordance comparison, molecular reformatting, and a 3-sentence clinical summary.

### 2. Deterministic Python Validation Layer
Small VLMs (4B-class) still exhibit two predictable structured-output failure modes that deterministic Python code handles reliably:
- **Validator 1 (`validate_pt_consistency`):** Scans Call 1's `morphological_reasoning` when the label is `pT1` or `pT2`. If non-negated extramural or pericolorectal adipose/soft-tissue invasion beyond the muscularis propria is described, the label is upgraded to `pT3` and an explicit audit trail note is appended to `morphological_reasoning`. Negated clauses (e.g., *"no pericolorectal fat involvement"*) are explicitly respected.
- **Validator 2 (`validate_concordance`):** Forces `pT_comparison` and `pN_comparison` to `None` whenever either the VLM estimate or the surgical record is indeterminate (`pTX`, `NX`, `Cannot determine`, or blank), preventing false `CONCORDANT` flags on missing data.
- **Deterministic Risk Tiering (`compute_risk_tier`):** Computes CAP/AJCC risk tiers (`Low`, `Intermediate`, `High`, `Very High`) purely in Python using staging rules first and a weighted morphological composite score fallback (`adverse >= 4 -> High`, `1..3 -> Intermediate`, `<= 0 -> Low`) when clinical staging is omitted.

---

## Privacy, Security & VRAM Design

- **Zero External Network Calls:** All inference targets `OLLAMA_BASE_URL` (default `http://localhost:11434`) with explicit HTTP timeouts (`OLLAMA_TIMEOUT_SECONDS`) and deterministic decoding (`temperature=0.0`, `seed=42`).
- **Ephemeral Patch Storage:** Uploaded patches are validated by extension and size, saved with a UUID prefix to prevent filename collisions, and deleted inside `finally:` blocks immediately after inference.
- **XSS & Path Traversal Hardening:** Client-side HTML-to-print PDF export escapes all user and LLM-generated fields via `escapeHtml()`. The legacy `GET /api/pdf/{case_id}` route enforces `^[A-Za-z0-9_-]{1,64}$` and verifies resolved parent directory containment.
- **6 GB VRAM Budgeting:** Default `.env` settings (`N_PATCHES=2`, `PATCH_SIZE=256`) fit within 6 GB VRAM alongside `gemma4:e4b` (Q4_K_M ~5.0 GB). `/api/generate` executes the synoptic report and survival feature extraction sequentially against local Ollama to avoid concurrent vision-projection OOM contention on consumer GPUs.
