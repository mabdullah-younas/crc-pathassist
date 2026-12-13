# CRC-PathAssist

**Local-first, privacy-preserving colorectal cancer (CRC) pathology research prototype** powered by **Gemma 4 (`gemma4:e4b`)** via local **Ollama**, deterministic Python clinical validation, and a `scikit-learn` morphological risk classifier. No cloud APIs, no API keys, and no patient images leave the local workstation.

> **Research Prototype Only:** CRC-PathAssist is an academic/hackathon research prototype (Gemma 4 Good Hackathon, May 2026) and is **not** a clinically validated or regulatory-approved diagnostic device. See [docs/limitations.md](docs/limitations.md).

---

## Problem Statement & Engineering Objectives

Small vision-language models (VLMs) running on workstation GPUs (6–12 GB VRAM) enable offline histopathology assistance in privacy-sensitive or low-resource environments, but naive single-prompt pipelines suffer from three documented failure modes:
1. **Staging anchoring bias:** Showing clinical staging (`pT`/`pN`) alongside H&E patches causes the VLM to echo the provided stage instead of assessing the pixels independently.
2. **Label–reasoning contradiction:** Small VLMs often describe extramural/pericolorectal fat invasion in prose while still assigning a `pT1`/`pT2` label.
3. **False concordance & LLM-computed risk:** Allowing an LLM to compare `pTX` vs. `"Cannot determine"` produces false `"CONCORDANT"` flags, and delegating CAP/AJCC risk tiering to an LLM introduces stochastic errors.

CRC-PathAssist addresses these with a **two-call decoupled inference architecture** and a **deterministic Python validation layer**.

---

## Architecture

```mermaid
flowchart LR
    A["H&E Patches<br/>(_front / _interface / _centre)"] --> B["Call 1: Ollama Vision<br/>(Images Only, temp=0)"]
    B --> C["Pydantic v2 +<br/>pT Consistency Validator"]
    C --> D["Call 2: Ollama Text<br/>(Concordance + Biomarkers)"]
    D --> E["Indeterminate Nullifier +<br/>Deterministic CAP Risk Tier"]
    A --> F["Survival Feature Encoder<br/>(4 Clamped Scores)"]
    F --> G["L2 Logistic Regression<br/>(Threshold 0.496)"]
    E --> H["React 19 + TS UI<br/>(Escaped PDF Print)"]
    G --> H
```

Detailed design notes:
- [docs/architecture.md](docs/architecture.md) — Two-call decoupling, deterministic validators, privacy/temp-file lifecycle, and 6 GB VRAM budgeting.
- [docs/methodology.md](docs/methodology.md) — 3-tier Sobel tissue-gradient WSI patch sampling, prompt design, and survival feature encoder evaluation.
- [docs/limitations.md](docs/limitations.md) — Clinical disclaimer, small-cohort survival caveats, and VLM/patch-level boundaries.

---

## Key Capabilities & Verified Implementation

| Component | Implementation | File(s) |
|---|---|---|
| **Environment & VRAM Config** | `python-dotenv` settings (`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `N_PATCHES=2`, `PATCH_SIZE=256`, `OLLAMA_TIMEOUT_SECONDS=120`, `temperature=0.0`, `seed=42`) | `backend/config.py`, `backend/.env.example` |
| **Structured Validation** | Pydantic v2 models (`MorphologyAssessment`, `ConcordanceAssessment`, `SmartReportResponse`, `SurvivalFeatureScores`) | `backend/schema.py` |
| **Two-Call VLM Pipeline** | Call 1 (images-only + sanitized patch tier manifest) → `validate_pt_consistency()` → Call 2 (text-only concordance) → `validate_concordance()` → `compute_risk_tier()` | `backend/smart_pipeline.py`, `backend/prompts.py` |
| **Privacy & Security** | Extension/size upload checks, immediate `finally:` deletion of `temp_uploads`, strict `case_id` validation on `/api/pdf/{case_id}`, HTML-escaped client PDF print | `backend/api.py`, `frontend/src/components/SynopticReportTab.tsx` |
| **WSI Patch Sampler** | 3-tier anatomical sampler (50% `_front`, 30% `_interface`, 20% `_centre`) using Gaussian-smoothed Sobel tissue-density gradients | `data_pipeline/patch_extraction.py` |
| **Automated Test Suite** | Unit + FastAPI integration tests covering config, schemas, pT validator, concordance nullifier, risk tiering, upload cleanup, and path-traversal protection | `tests/test_pipeline.py`, `tests/test_api.py` |

---

## Evaluation Summary (SurGen SR386 Research Cohort)

Dataset: **SurGen SR386** (427 colorectal cancer H&E WSIs, 40× CZI, BioImage Archive [`doi:10.6019/S-BIAD1285`](https://doi.org/10.6019/S-BIAD1285)). Raw slides are not bundled in Git.

### Morphological Survival Risk Score (No Clinical Staging)

| Pipeline | Model | Cohort | Accuracy | ROC-AUC | Notes |
|---|---|---|---|---|---|
| End-to-end direct prompt | `gemma4:e4b` | $n = 56$ | 30.4% | 0.409 | Bias toward Poor (`survival_eval_results.json`) |
| End-to-end structured prompt | `gemma4:e4b` | $n = 57$ | 40.4% | 0.500 | Chance-level baseline (`survival_27b_results.json`) |
| VLM features + L2 Logistic Regression | `gemma4:e4b` + LR | $n = 57$ (5-fold CV) | 61.4% | 0.605 | Threshold `0.496` (Youden's $J$); research prototype only |

*Honest methodological note:* The archived `survival_27b_results.json` omitted the `necrosis` field during notebook training, so `lr_survival_model.pkl` assigns zero learned weight to necrosis, and threshold `0.496` was tuned on out-of-fold predictions rather than nested CV. See [docs/limitations.md](docs/limitations.md) for full details.

---

## Project Structure

```text
crc-pathassist/
├── LICENSE                         # Apache 2.0
├── README.md
├── SETUP.md
├── pyproject.toml                  # Project metadata & pytest config
├── requirements.txt                # Core backend + test dependencies
├── run.bat                         # Windows one-click launcher
├── lr_survival_model.pkl           # Pre-trained LR classifier (scikit-learn 1.5.2)
├── backend/
│   ├── api.py                      # FastAPI v2.1 routes + temp-upload cleanup
│   ├── config.py                   # Centralized .env configuration
│   ├── smart_pipeline.py           # Two-call VLM + Python validators + LR scoring
│   ├── prompts.py                  # System/user prompt registry
│   ├── schema.py                   # Pydantic v2 models + CAP JSON schema reference
│   ├── test_startup.py             # Minimal health check smoke script
│   └── .env.example                # Local Ollama & VRAM configuration template
├── frontend/                       # React 19 + TypeScript + Vite 6 + Tailwind v4
│   └── src/components/
├── data_pipeline/                  # WSI CZI patch extraction & SR386 training notebook
├── docs/                           # Architecture, methodology, and limitations
└── tests/                          # Pytest unit & FastAPI integration test suite
```

---

## Installation & Quick Start

Full guide: [SETUP.md](SETUP.md).

### Prerequisites
- Python 3.10–3.13 (`scikit-learn==1.5.2` pickle compatibility)
- Node.js 18+
- [Ollama](https://ollama.ai/) with `gemma4:e4b` pulled (`ollama pull gemma4:e4b && ollama serve`)

### 1. Backend
```bash
# From the repository root
python -m venv env
env\Scripts\activate              # Windows (Linux/macOS: source env/bin/activate)
pip install -r requirements.txt

# Configure local Ollama & GPU VRAM profile (no API keys required)
copy backend\.env.example backend\.env   # Windows (Linux/macOS: cp backend/.env.example backend/.env)

# Start API server
cd backend
python -m uvicorn api:app --reload --port 8000
```

### 2. Frontend
```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000` (API: `http://localhost:8000`, Swagger UI: `http://localhost:8000/docs`).

### 3. Run Automated Tests
```bash
# From repository root (runs completely offline without Ollama)
pytest
```

---

## Hardware / VRAM Profiles

Configure in `backend/.env`:

| GPU VRAM | `N_PATCHES` | `PATCH_SIZE` | Notes |
|---|---|---|---|
| 6 GB (RTX 3060 / 4050) | `2` | `256` | Default — safe headroom alongside ~5.0 GB Q4_K_M weights |
| 8 GB (RTX 3070 / 4060) | `3` | `336` | Balanced detail |
| 12+ GB | `4` | `448` | Maximum patch resolution |

---

## License & Attribution

- **Author:** Muhammad Abdullah Younas ([mabdullah-younas](https://github.com/mabdullah-younas))
- **License:** Apache License 2.0 — see [LICENSE](LICENSE).
- **Dataset Attribution:** SurGen SR386 colorectal cancer cohort via BioImage Archive (`doi:10.6019/S-BIAD1285`). Public patch datasets for local testing: `CRC-VAL-HE-7K` / `NCT-CRC-HE-100K` ([Zenodo 1214456](https://zenodo.org/records/1214456)).
