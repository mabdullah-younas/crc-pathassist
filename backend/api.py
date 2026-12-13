import logging
import re
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from config import get_settings

logger = logging.getLogger(__name__)

# ── Backend paths & constants ─────────────────────────────────────────────────
BACKEND_DIR = Path(__file__).resolve().parent
TEMP_DIR = BACKEND_DIR / "temp_uploads"
TEMP_DIR.mkdir(exist_ok=True)

_ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}
_SAFE_CASE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def str_to_bool(value: str) -> bool:
    """Accept True/False/true/false/1/0/yes from HTML form data."""
    return str(value).strip().lower() in ("true", "1", "yes")


def _sanitize_filename(raw_name: str | None) -> str:
    """Strip directory components and unsafe characters from an uploaded filename."""
    base = Path(raw_name or "patch.png").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return cleaned or "patch.png"


# ── Import real pipeline (falls back to mock on import error) ─────────────────
try:
    from smart_pipeline import run_smart_report, run_survival_prediction

    _SMART_PIPELINE_AVAILABLE = True
except Exception as _e2:
    _SMART_PIPELINE_AVAILABLE = False
    logger.warning("Smart pipeline import failed; mock fallback active: %s", _e2)


# ── Mock fallbacks (used only when no files uploaded or pipeline unavailable) ─
def _mock_smart_report(case: dict) -> dict:
    pT_user = case.get("pT", "").strip()
    pN_user = case.get("pN", "").strip()
    return {
        "tumour_type": "Adenocarcinoma (NOS)",
        "differentiation_grade": "Moderately differentiated (G2)",
        "morphological_pT_estimate": "pT3",
        "pT_comparison": (
            "CONCORDANT"
            if pT_user == "pT3"
            else (f"DISCORDANT — model: pT3, record: {pT_user}" if pT_user else None)
        ),
        "morphological_pN_note": "No regional lymph node involvement visible in available patches",
        "pN_comparison": (
            "CONCORDANT"
            if pN_user in ["N0", ""]
            else (f"DISCORDANT — model: N0, record: {pN_user}" if pN_user else None)
        ),
        "lymphovascular_invasion": "Not identified",
        "perineural_invasion": "Not identified",
        "tumour_budding": "Low (Bd1)",
        "tumour_stroma_ratio": "Stroma-poor (<50%)",
        "til_density": "Moderate",
        "necrosis": False,
        "mucinous_component": "<10% (Non-mucinous)",
        "mmr_status": "Proficient (pMMR)",
        "mmr_proteins_lost": [],
        "kras_status": "Wild-type",
        "kras_codon": "—",
        "nras_status": "Wild-type",
        "braf_status": "Not tested",
        "risk_tier": "Intermediate",
        "clinical_summary": (
            "This case demonstrates a moderately differentiated colorectal adenocarcinoma with pT3 invasion depth. "
            "No lymphovascular or perineural invasion is identified on the available patches. "
            "MMR proficiency is preserved and KRAS/NRAS wild-type status may confer eligibility for anti-EGFR therapy."
        ),
        "confidence": "Moderate",
        "flag_for_review": False,
        "morphological_reasoning": (
            "The tumour shows predominantly glandular architecture consistent with G2 differentiation. "
            "Invasion into pericolorectal fat is suggested by the morphological appearance, consistent with pT3. "
            "No lymphovascular spaces are identified. TIL density is moderate, consistent with pMMR status."
        ),
        "pt_consistency_adjusted": False,
        "_mock": True,
    }


def _mock_survival() -> dict:
    return {
        "survival_prediction": "Good (>5 year survival likely)",
        "probability": 0.62,
        "decision_threshold": get_settings().survival_threshold,
        "features_extracted": {
            "til_density": "Moderate",
            "stromal_ratio": "Stroma-poor",
            "tumour_budding": "Bd1",
            "necrosis": False,
        },
        "raw_scores": {"til_score": 1, "stroma_score": 0, "budding_score": 1, "necrosis_score": 0},
        "model_accuracy": "61.4%",
        "model_auc": "0.605",
        "model_note": (
            "5-fold CV on 57 SR386 cases (Youden's J threshold 0.496). "
            "Research prototype only — not validated for clinical prognosis."
        ),
        "feature_reasoning": (
            "Moderate TIL density is observed at the tumour-stroma interface. "
            "Stroma-poor morphology (<50% stromal area) is associated with more favourable outcomes. "
            "Low tumour budding (Bd1) indicates a favourable budding profile."
        ),
        "_mock": True,
    }


# ── App ────────────────────────────────────────────────────────────────────────
_settings = get_settings()
app = FastAPI(title="CRC-PathAssist API", version="2.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(_settings.cors_origins),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health_check():
    cfg = get_settings()
    return {
        "status": "ok",
        "service": "CRC-PathAssist API v2.1",
        "smart_pipeline": _SMART_PIPELINE_AVAILABLE,
        "model": cfg.ollama_model,
        "n_patches": cfg.n_patches,
        "patch_size": cfg.patch_size,
    }


async def _save_uploads(files: list[UploadFile]) -> list[str]:
    """
    Validate and save uploaded image patches to TEMP_DIR with a UUID prefix.
    Callers MUST invoke _cleanup_uploads() in a finally block so patient patches
    are deleted immediately after inference.
    """
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    saved: list[str] = []
    try:
        for f in files:
            safe_base = _sanitize_filename(f.filename)
            ext = Path(safe_base).suffix.lower()
            if ext not in _ALLOWED_IMAGE_EXTENSIONS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unsupported file extension '{ext}'. Allowed: {sorted(_ALLOWED_IMAGE_EXTENSIONS)}",
                )
            content = await f.read()
            if len(content) > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"Uploaded file '{safe_base}' exceeds maximum size of {get_settings().max_upload_mb} MB.",
                )
            dest = TEMP_DIR / f"{uuid.uuid4().hex}_{safe_base}"
            dest.write_bytes(content)
            saved.append(str(dest))
    except Exception:
        _cleanup_uploads(saved)
        raise
    return saved


def _cleanup_uploads(paths: list[str]) -> None:
    """Remove temporary uploaded patch files after inference completes."""
    for raw_path in paths:
        try:
            path = Path(raw_path)
            if path.exists() and path.resolve().parent == TEMP_DIR.resolve():
                path.unlink()
        except OSError as exc:
            logger.warning("Failed to remove temp upload %s: %s", raw_path, exc)


# ─────────────────────────────────────────────────────────────────────────────
# /api/generate — runs smart report + survival sequentially to protect VRAM
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/api/generate")
async def api_generate(
    files: list[UploadFile] = File(default=[]),
    case_id: str = Form("DEMO_001"),
    pT: str = Form(""),
    pN: str = Form(""),
    stage: str = Form(""),
    kras: str = Form("NOT TESTED"),
    nras: str = Form("NOT TESTED"),
    braf: str = Form("NOT TESTED"),
    mmr: str = Form("NO LOSS"),
    post_neo: str = Form("False"),
):
    """
    Runs smart report + survival prediction and returns both results in one response.
    Executes sequentially against local Ollama so 6 GB VRAM GPUs do not contend
    on concurrent vision-projection allocations.
    """
    saved_paths: list[str] = []
    try:
        saved_paths = await _save_uploads(files)

        clinical_inputs = {
            "pT": pT,
            "pN": pN,
            "stage": stage,
            "post_neoadjuvant": str_to_bool(post_neo),
        }
        molecular_inputs = {"kras": kras, "nras": nras, "braf": braf, "mmr": mmr}

        if _SMART_PIPELINE_AVAILABLE and saved_paths:
            report_result = await run_in_threadpool(
                run_smart_report, saved_paths, clinical_inputs, molecular_inputs
            )
            survival_result = await run_in_threadpool(run_survival_prediction, saved_paths)
        else:
            case = {"pT": pT, "pN": pN, "stage": stage}
            report_result = _mock_smart_report(case)
            survival_result = _mock_survival()

        if "error" in report_result:
            raise HTTPException(status_code=500, detail=f"Smart report error: {report_result['error']}")
        if "error" in survival_result:
            raise HTTPException(status_code=500, detail=f"Survival prediction error: {survival_result['error']}")

        return {
            "case_id": case_id,
            "report": report_result,
            "survival": survival_result,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unhandled error in /api/generate")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        _cleanup_uploads(saved_paths)


# ─────────────────────────────────────────────────────────────────────────────
# /api/smart-report — standalone
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/api/smart-report")
async def api_smart_report(
    files: list[UploadFile] = File(default=[]),
    case_id: str = Form("DEMO_001"),
    pT: str = Form(""),
    pN: str = Form(""),
    stage: str = Form(""),
    kras: str = Form("NOT TESTED"),
    nras: str = Form("NOT TESTED"),
    braf: str = Form("NOT TESTED"),
    mmr: str = Form("NO LOSS"),
    post_neo: str = Form("False"),
):
    saved_paths: list[str] = []
    try:
        saved_paths = await _save_uploads(files)
        clinical_inputs = {
            "pT": pT,
            "pN": pN,
            "stage": stage,
            "post_neoadjuvant": str_to_bool(post_neo),
        }
        molecular_inputs = {"kras": kras, "nras": nras, "braf": braf, "mmr": mmr}

        if _SMART_PIPELINE_AVAILABLE and saved_paths:
            result = await run_in_threadpool(
                run_smart_report, saved_paths, clinical_inputs, molecular_inputs
            )
        else:
            result = _mock_smart_report({"pT": pT, "pN": pN})

        if "error" in result:
            raise HTTPException(status_code=500, detail=result["error"])
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unhandled error in /api/smart-report")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        _cleanup_uploads(saved_paths)


# ─────────────────────────────────────────────────────────────────────────────
# /api/survival-prediction — standalone
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/api/survival-prediction")
async def api_survival_prediction(
    files: list[UploadFile] = File(default=[]),
    case_id: str = Form("DEMO_001"),
):
    saved_paths: list[str] = []
    try:
        saved_paths = await _save_uploads(files)

        if _SMART_PIPELINE_AVAILABLE and saved_paths:
            result = await run_in_threadpool(run_survival_prediction, saved_paths)
        else:
            result = _mock_survival()

        if "error" in result:
            raise HTTPException(status_code=500, detail=result["error"])
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unhandled error in /api/survival-prediction")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        _cleanup_uploads(saved_paths)


# ─────────────────────────────────────────────────────────────────────────────
# LEGACY endpoints kept for backward compatibility
# ─────────────────────────────────────────────────────────────────────────────

@app.post("/api/report")
async def api_report(
    files: list[UploadFile] = File(default=[]),
    case_id: str = Form("DEMO_001"),
    pT: str = Form("pT3"),
    pN: str = Form("N0"),
    stage: str = Form("2"),
    kras: str = Form("WT"),
    nras: str = Form("WT"),
    braf: str = Form("not_tested"),
    mmr: str = Form("NO LOSS"),
    post_neo: str = Form("False"),
):
    saved_paths: list[str] = []
    try:
        saved_paths = await _save_uploads(files)
        clinical_inputs = {
            "pT": pT,
            "pN": pN,
            "stage": stage,
            "post_neoadjuvant": str_to_bool(post_neo),
        }
        molecular_inputs = {"kras": kras, "nras": nras, "braf": braf, "mmr": mmr}
        if _SMART_PIPELINE_AVAILABLE and saved_paths:
            report = await run_in_threadpool(
                run_smart_report, saved_paths, clinical_inputs, molecular_inputs
            )
        else:
            report = _mock_smart_report({"pT": pT, "pN": pN, "stage": stage})
        if "error" in report:
            raise HTTPException(status_code=500, detail=str(report))
        return report
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unhandled error in /api/report")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        _cleanup_uploads(saved_paths)


@app.post("/api/qa")
async def api_qa(
    files: list[UploadFile] = File(default=[]),
    case_id: str = Form("DEMO_001"),
    pT: str = Form("pT3"),
    pN: str = Form("N0"),
    stage: str = Form("2"),
    kras: str = Form("WT"),
    nras: str = Form("WT"),
    braf: str = Form("not_tested"),
    mmr: str = Form("NO LOSS"),
    post_neo: str = Form("False"),
):
    saved_paths: list[str] = []
    try:
        saved_paths = await _save_uploads(files)
        clinical_inputs = {
            "pT": pT,
            "pN": pN,
            "stage": stage,
            "post_neoadjuvant": str_to_bool(post_neo),
        }
        molecular_inputs = {"kras": kras, "nras": nras, "braf": braf, "mmr": mmr}
        if _SMART_PIPELINE_AVAILABLE and saved_paths:
            report = await run_in_threadpool(
                run_smart_report, saved_paths, clinical_inputs, molecular_inputs
            )
            til = (report.get("til_density") or "").lower()
            mmr_status = (report.get("mmr_status") or "").lower()
            til_mmr_concordant = not (til == "high" and "proficient" in mmr_status)

            discordances = []
            if "DISCORDANT" in (report.get("pT_comparison") or ""):
                discordances.append(report["pT_comparison"])
            if "DISCORDANT" in (report.get("pN_comparison") or ""):
                discordances.append(report["pN_comparison"])
            if not til_mmr_concordant:
                discordances.append(
                    f"TIL/MMR discordance: High TIL density with {report.get('mmr_status', 'pMMR')} — "
                    "consider repeat MMR IHC."
                )

            qa = {
                "morphological_pt_estimate": report.get("morphological_pT_estimate", pT),
                "provided_pt": pT,
                "pt_concordant": "CONCORDANT" in (report.get("pT_comparison") or ""),
                "differentiation_estimate": report.get("differentiation_grade", "Moderately differentiated (G2)"),
                "tumour_stroma_ratio": report.get("tumour_stroma_ratio", "Low stroma (<50%)"),
                "til_density": report.get("til_density", "Moderate"),
                "til_mmr_concordant": til_mmr_concordant,
                "budding_estimate": report.get("tumour_budding", "Low (Bd1)"),
                "mucinous_component": report.get("mucinous_component", "<10% — Non-mucinous"),
                "overall_discordance": len(discordances) > 0,
                "discordance_details": discordances,
                "flag_for_review": report.get("flag_for_review", False) or not til_mmr_concordant,
                "confidence": report.get("confidence", "Moderate"),
                "qa_summary": (
                    "Morphological features match provided staging."
                    if len(discordances) == 0
                    else f"{len(discordances)} discordance(s) detected: " + " | ".join(discordances)
                ),
            }
        else:
            qa = {
                "morphological_pt_estimate": pT,
                "provided_pt": pT,
                "pt_concordant": True,
                "differentiation_estimate": "Moderately differentiated (G2)",
                "tumour_stroma_ratio": "Low stroma (<50%)",
                "til_density": "Moderate",
                "til_mmr_concordant": True,
                "budding_estimate": "Low (Bd1)",
                "mucinous_component": "<10% — Non-mucinous",
                "overall_discordance": False,
                "discordance_details": [],
                "flag_for_review": False,
                "confidence": "High",
                "qa_summary": "Morphological features are concordant with provided staging.",
            }
        if "error" in qa:
            raise HTTPException(status_code=500, detail=str(qa))
        return qa
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Unhandled error in /api/qa")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        _cleanup_uploads(saved_paths)


@app.get("/api/pdf/{case_id}")
async def download_pdf(case_id: str):
    """Serve a pre-generated report PDF if present, enforcing strict case_id sanitization."""
    if not _SAFE_CASE_ID_RE.fullmatch(case_id):
        raise HTTPException(
            status_code=400,
            detail="Invalid case_id. Only alphanumeric characters, hyphens, and underscores are permitted.",
        )
    pdf_path = (BACKEND_DIR / f"report_{case_id}.pdf").resolve()
    if pdf_path.parent != BACKEND_DIR or not pdf_path.exists():
        raise HTTPException(status_code=404, detail=f"No PDF found for case {case_id}")
    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        filename=f"report_{case_id}.pdf",
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("api:app", host="127.0.0.1", port=8000, reload=True)
