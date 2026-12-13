"""
smart_pipeline.py — CRC-PathAssist unified inference functions

ARCHITECTURE (v2.1 — anchoring-bias-free + deterministic Python validation):
  run_smart_report uses a TWO-CALL design:
    Call 1 — images ONLY → morphological assessment (no staging in context)
    Validator 1 — deterministic Python pT label–reasoning consistency check
    Call 2 — Call-1 output + clinical staging → concordance flags only
    Validator 2 — deterministic Python indeterminate-concordance nullifier
    Post-processing — deterministic CAP/AJCC risk_tier in Python

  run_survival_prediction — 2-step (VLM morphological feature extraction → LR classifier)
"""

from __future__ import annotations

import base64
import io
import json
import logging
import pickle
import re
import urllib.error
import urllib.request
import warnings
from pathlib import Path

import numpy as np
from PIL import Image

from config import get_settings
from prompts import (
    CONCORDANCE_SYSTEM,
    MORPHOLOGY_SYSTEM,
    MORPHOLOGY_USER_TEMPLATE,
    SURVIVAL_FEATURE_SYSTEM,
)
from schema import (
    ConcordanceAssessment,
    MorphologyAssessment,
    SmartReportResponse,
    SurvivalFeatureScores,
)

logger = logging.getLogger(__name__)

# ── Backward-compatible module-level defaults (read from .env via config.py) ──
_INITIAL_SETTINGS = get_settings()
MODEL = _INITIAL_SETTINGS.ollama_model
N_PATCHES = _INITIAL_SETTINGS.n_patches
PATCH_SIZE = _INITIAL_SETTINGS.patch_size

# ── LR model path ─────────────────────────────────────────────────────────────
_LR_MODEL_PATH = Path(__file__).resolve().parent.parent / "lr_survival_model.pkl"

# ── pT consistency validator patterns ─────────────────────────────────────────
# Phrases indicating tumour extension beyond muscularis propria into pericolorectal
# adipose / subserosal / extramural soft tissue (AJCC pT3+ criterion).
_EXTRAMURAL_POSITIVE_PATTERNS = (
    re.compile(r"\bpericolorectal\s+(?:fat|adipose|soft\s+tissue|connective\s+tissue)\b", re.IGNORECASE),
    re.compile(r"\bsubserosal\s+(?:fat|adipose|tissue|invasion|extension)\b", re.IGNORECASE),
    re.compile(r"\bbeyond\s+(?:the\s+)?(?:outer\s+(?:border|edge)\s+of\s+)?(?:the\s+)?muscularis\s+propria\b", re.IGNORECASE),
    re.compile(r"\bextramural\s+(?:invasion|extension|fat|adipose|tumou?r)\b", re.IGNORECASE),
    re.compile(r"\binva(?:ding|sion|des?)\s+(?:into\s+)?(?:the\s+)?(?:pericolorectal|subserosal|mesenteric)\s+(?:fat|adipose|soft\s+tissue)\b", re.IGNORECASE),
    re.compile(r"\b(?:tumou?r|glands|desmoplastic\s+stroma)\s+(?:within|infiltrating|extending\s+into)\s+(?:pericolorectal\s+)?(?:fat|adipose)\s+lobules\b", re.IGNORECASE),
)

_NEGATION_PREFIX = re.compile(
    r"\b(?:no|not|without|absence\s+of|absent|excludes?|excluding|free\s+of|lacks?|does\s+not\s+extend|no\s+evidence\s+of|no\s+tumou?r(?:\s+cells)?\s+seen)\b",
    re.IGNORECASE,
)


def _load_lr_model():
    """Load the pre-trained logistic regression survival model if present."""
    for candidate in (_LR_MODEL_PATH, Path(__file__).resolve().parent / "lr_survival_model.pkl"):
        if candidate.exists():
            with open(candidate, "rb") as f:
                return pickle.load(f)
    return None


def _get_model_stats(lr_model) -> dict:
    """
    Introspect the LR model for validation metadata stored at training time.
    Falls back to the known SR386 5-fold cross-validation metrics (n=57) if absent.
    """
    if lr_model is None:
        return {
            "model_accuracy": "N/A (model not loaded)",
            "model_auc": "N/A",
            "model_note": "Heuristic fallback active — LR model file not found.",
        }
    acc = getattr(lr_model, "_accuracy", None)
    auc = getattr(lr_model, "_auc", None)
    note = getattr(lr_model, "_note", None)
    return {
        "model_accuracy": f"{acc:.1%}" if isinstance(acc, float) else (str(acc) if acc else "61.4%"),
        "model_auc": f"{auc:.3f}" if isinstance(auc, float) else (str(auc) if auc else "0.605"),
        "model_note": note
        or (
            "5-fold CV on 57 SR386 cases (Youden's J threshold 0.496). "
            "Research prototype only — not validated for clinical prognosis."
        ),
    }


def _build_patch_manifest(patch_paths: list[str]) -> str:
    """Format sanitized patch filenames and inferred anatomical tiers for prompt context."""
    if not patch_paths:
        return ""
    lines = ["Provided patches (in order):"]
    for idx, raw_path in enumerate(patch_paths, start=1):
        name = Path(raw_path).name
        # Strip optional 32-char UUID prefix added by API temp storage
        clean_name = re.sub(r"^[0-9a-f]{32}_", "", name, flags=re.IGNORECASE)
        lower = clean_name.lower()
        if "_front" in lower:
            tier = "Tier 1 — invasive front (prioritise for pT & tumour budding)"
        elif "_interface" in lower:
            tier = "Tier 2 — tumour-stroma interface (prioritise for TILs & stroma ratio)"
        elif "_centre" in lower or "_center" in lower:
            tier = "Tier 3 — tumour centre (grade, necrosis, mucinous component)"
        else:
            tier = "Unspecified region"
        lines.append(f"  {idx}. {clean_name} [{tier}]")
    return "\n".join(lines) + "\n"


def encode_image(path: str, resize_to: int | None = None) -> str:
    """Load an H&E image patch, resize with LANCZOS, and return base64 PNG."""
    target_size = resize_to if resize_to is not None else get_settings().patch_size
    with Image.open(path) as img:
        rgb = img.convert("RGB")
        resized = rgb.resize((target_size, target_size), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        resized.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def _call_ollama(system_prompt: str, user_prompt: str, images_b64: list[str]) -> str:
    """Send a deterministic JSON-mode generation request to local Ollama."""
    settings = get_settings()
    clean_images = [b64.split(",", 1)[1] if "," in b64 else b64 for b64 in images_b64]

    payload = {
        "model": settings.ollama_model,
        "system": system_prompt,
        "prompt": user_prompt,
        "images": clean_images,
        "stream": False,
        "format": "json",
        "options": {
            "temperature": settings.ollama_temperature,
            "seed": settings.ollama_seed,
        },
    }
    req = urllib.request.Request(
        settings.ollama_generate_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=settings.ollama_timeout_seconds) as response:
            res_body = response.read()
            res_json = json.loads(res_body)
            return res_json.get("response", "")
    except urllib.error.HTTPError as e:
        try:
            error_body = e.read().decode("utf-8")
        except Exception:
            error_body = ""
        raise RuntimeError(
            f"Ollama connection failed: HTTP {e.code} - {e.reason}. "
            f"Details: {error_body}. "
            "Ensure Ollama has enough memory and the configured model is pulled."
        ) from e
    except Exception as e:
        raise RuntimeError(
            f"Ollama connection failed: {e}. "
            f"Ensure Ollama is running at {settings.ollama_base_url} and '{settings.ollama_model}' is pulled."
        ) from e


def _parse_json(raw: str) -> dict:
    """Parse JSON directly, falling back to outermost {...} extraction."""
    if not isinstance(raw, str) or not raw.strip():
        return {"error": "Empty response from model", "raw": ""}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
            return parsed[0]
    except Exception:
        pass
    match = re.search(r"\{[\s\S]+\}", raw)
    if match:
        try:
            parsed = json.loads(match.group())
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {"error": "Could not parse JSON from model response", "raw": raw[:500]}


# ─────────────────────────────────────────────────────────────────────────────
# DETERMINISTIC VALIDATOR 1 — pT Label–Reasoning Consistency Check
# ─────────────────────────────────────────────────────────────────────────────

def _sentence_has_positive_extramural_evidence(sentence: str) -> bool:
    """
    Return True if a sentence mentions pericolorectal fat / extramural invasion
    beyond muscularis propria without a preceding negation in the same clause.
    """
    for pattern in _EXTRAMURAL_POSITIVE_PATTERNS:
        for match in pattern.finditer(sentence):
            # Inspect the clause window immediately preceding the match (up to 65 chars)
            window_start = max(0, match.start() - 65)
            preceding = sentence[window_start : match.start()]
            # Reset clause window after contrastive conjunctions ("but", "however", "whereas")
            parts = re.split(r"\b(?:but|however|whereas)\b|[;,]", preceding, flags=re.IGNORECASE)
            active_clause = parts[-1] if parts else preceding
            if not _NEGATION_PREFIX.search(active_clause):
                return True
    return False


def validate_pt_consistency(morphology: dict) -> tuple[dict, bool]:
    """
    Detect and correct label–reasoning contradiction where the VLM labels a case
    pT1 or pT2 while its own morphological_reasoning describes tumour extension
    into pericolorectal adipose/soft tissue beyond the muscularis propria (pT3).

    Returns:
        (updated_morphology_dict, was_adjusted_bool)
    """
    updated = dict(morphology)
    raw_pt = (updated.get("morphological_pT_estimate") or "").strip()
    pt_compact = raw_pt.upper().replace(" ", "")
    reasoning = (updated.get("morphological_reasoning") or "").strip()

    is_low_pt = bool(re.fullmatch(r"P?T[12]", pt_compact))
    if not is_low_pt or not reasoning:
        return updated, False

    sentences = re.split(r"(?<=[.!?])\s+", reasoning)
    for sentence in sentences:
        if _sentence_has_positive_extramural_evidence(sentence):
            audit_note = (
                f"[Automated pT consistency check: upgraded {raw_pt} → pT3 because "
                "morphological reasoning describes extramural/pericolorectal tissue "
                "involvement beyond the muscularis propria.]"
            )
            updated["morphological_pT_estimate"] = "pT3"
            updated["morphological_reasoning"] = f"{reasoning} {audit_note}".strip()
            logger.info("pT consistency validator upgraded %s -> pT3", raw_pt)
            return updated, True

    return updated, False


# ─────────────────────────────────────────────────────────────────────────────
# DETERMINISTIC VALIDATOR 2 — Indeterminate Concordance Nullifier
# ─────────────────────────────────────────────────────────────────────────────

_INDETERMINATE_PT = {"PTX", "TX", "CANNOT DETERMINE", "CANNOT BE DETERMINED", ""}
_INDETERMINATE_PN = {"NX", "PNX", "CANNOT DETERMINE", "CANNOT BE DETERMINED", ""}


def validate_concordance(
    morphology: dict,
    concordance: dict,
    pT_user: str,
    pN_user: str,
) -> dict:
    """
    Force pT_comparison / pN_comparison to None whenever either the VLM estimate
    or the user-supplied surgical record is indeterminate or omitted.
    Prevents false 'CONCORDANT' flags when both sides are unknown (e.g. pTX).
    """
    validated = dict(concordance)
    morph_pt_upper = (morphology.get("morphological_pT_estimate") or "").upper().strip()
    user_pt_upper = (pT_user or "").upper().strip()
    morph_pn_note = (morphology.get("morphological_pN_note") or "").upper().strip()
    user_pn_upper = (pN_user or "").upper().strip()

    pt_model_indeterminate = (
        morph_pt_upper in _INDETERMINATE_PT
        or "CANNOT" in morph_pt_upper
        or "DETERMINE" in morph_pt_upper
    )
    pt_user_indeterminate = (
        user_pt_upper in _INDETERMINATE_PT
        or "PTX" in user_pt_upper
        or not user_pt_upper
    )
    if pt_model_indeterminate or pt_user_indeterminate:
        validated["pT_comparison"] = None

    pn_model_indeterminate = (
        "CANNOT" in morph_pn_note
        or "DETERMINE" in morph_pn_note
        or not morph_pn_note
    )
    pn_user_indeterminate = (
        user_pn_upper in _INDETERMINATE_PN
        or "NX" in user_pn_upper
        or not user_pn_upper
    )
    if pn_model_indeterminate or pn_user_indeterminate:
        validated["pN_comparison"] = None

    return validated


# ─────────────────────────────────────────────────────────────────────────────
# DETERMINISTIC RISK TIER (never delegated to LLM)
# ─────────────────────────────────────────────────────────────────────────────

def compute_risk_tier(
    morphological_pt: str,
    pN_user: str,
    stage_user: str,
    lvi: str,
    mmr: str,
    post_neoadjuvant: bool = False,
    pT_user: str = "",
    tumour_budding: str = "",
    differentiation_grade: str = "",
    til_density: str = "",
    necrosis: bool = False,
    tumour_stroma_ratio: str = "",
) -> str:
    """
    Deterministic risk tier computation aligned with CAP/AJCC guidelines.

    Priority order (clinical staging rules take precedence when provided):
      1. Very High    — pT4b (clinical or morphological) OR Stage IV
      2. High         — Any N+ (pN1/pN2) OR Stage III
      3. Intermediate — Stage II (any risk profile)
      4. Low / Interm — Stage I (Low if pMMR; Intermediate if dMMR flagged)

    Morphology-only composite fallback (when no clinical staging is provided):
      Weighted adverse-feature score across visible morphological features:
        Score >= 4 -> High
        Score 1..3 -> Intermediate
        Score <= 0 -> Low
      (pT4b is caught above as Very High.)
    """
    pt_raw = (pT_user or morphological_pt or "").strip()
    pt = pt_raw.upper().replace(" ", "")
    pn = (pN_user or "").upper().strip()
    stg_raw = re.sub(r"^stage\s*", "", (stage_user or "").strip(), flags=re.IGNORECASE).strip().upper()

    lvi_present = "PRESENT" in (lvi or "").upper()
    mmr_upper = (mmr or "").upper().strip()
    is_no_loss = any(tok in mmr_upper for tok in ("NO LOSS", "NO_LOSS", "PROFICIENT", "PMMR"))
    dmmr = (not is_no_loss) and any(tok in mmr_upper for tok in ("DMMR", "DEFICIENT", "LOSS"))

    def _pt_contains(fragment: str) -> bool:
        return fragment.upper() in pt

    # Rule 1 — Very High
    if _pt_contains("4B") or stg_raw in ("IV", "4"):
        return "Very High"

    # Rule 2 — High (any N+ or Stage III)
    n_positive = pn not in ("", "N0", "PN0", "NX", "PNX", "CANNOT DETERMINE")
    if n_positive or stg_raw in ("III", "3"):
        return "High"

    # Rule 3 — Stage II
    if stg_raw in ("II", "2"):
        return "Intermediate"

    # Rule 4 — Stage I
    if stg_raw in ("I", "1"):
        return "Low" if not dmmr else "Intermediate"

    # Morphology-only composite fallback
    adverse = 0

    if _pt_contains("4A"):
        adverse += 3
    elif _pt_contains("3"):
        adverse += 2
    elif _pt_contains("2"):
        adverse += 0
    elif _pt_contains("1"):
        adverse -= 1

    if lvi_present:
        adverse += 2

    bud = (tumour_budding or "").upper()
    if "BD3" in bud:
        adverse += 2
    elif "BD2" in bud:
        adverse += 1

    grade = (differentiation_grade or "").upper()
    if "G4" in grade or "UNDIFFERENTIATED" in grade:
        adverse += 2
    elif "G3" in grade or "POORLY" in grade:
        adverse += 1
    elif "G1" in grade or "WELL" in grade:
        adverse -= 1

    if "RICH" in (tumour_stroma_ratio or "").upper():
        adverse += 1

    til = (til_density or "").upper()
    if "HIGH" in til:
        adverse -= 1
    elif "LOW" in til:
        adverse += 1

    if necrosis:
        adverse += 1

    if post_neoadjuvant:
        adverse += 1

    if adverse >= 4:
        return "High"
    if adverse >= 1:
        return "Intermediate"
    return "Low"


# ─────────────────────────────────────────────────────────────────────────────
# run_smart_report — Two-call anchoring-bias-free architecture
# ─────────────────────────────────────────────────────────────────────────────

def run_smart_report(patches: list[str], clinical_inputs: dict, molecular_inputs: dict) -> dict:
    """
    Unified smart report: morphological assessment + pT validator + concordance check.

    Args:
        patches: list of H&E patch file paths (capped at settings.n_patches)
        clinical_inputs: dict with keys pT, pN, stage, post_neoadjuvant
        molecular_inputs: dict with keys kras, nras, braf, mmr

    Returns:
        Validated dict conforming to SmartReportResponse
    """
    settings = get_settings()
    patch_paths = patches[: settings.n_patches]
    images_b64 = [encode_image(p, resize_to=settings.patch_size) for p in patch_paths]
    patch_manifest = _build_patch_manifest(patch_paths)

    pT_user = (clinical_inputs.get("pT") or "").strip()
    pN_user = (clinical_inputs.get("pN") or "").strip()
    stage_user = (clinical_inputs.get("stage") or "").strip()
    post_neo = bool(clinical_inputs.get("post_neoadjuvant", False))

    kras = molecular_inputs.get("kras", "NOT TESTED")
    nras = molecular_inputs.get("nras", "NOT TESTED")
    braf = molecular_inputs.get("braf", "NOT TESTED")
    mmr = molecular_inputs.get("mmr", "NO LOSS")

    # CALL 1 — Pure morphology (NO staging context)
    morph_user = MORPHOLOGY_USER_TEMPLATE.format(n=len(images_b64), patch_manifest=patch_manifest)
    morph_raw = _call_ollama(MORPHOLOGY_SYSTEM, morph_user, images_b64)
    morphology_parsed = _parse_json(morph_raw)

    if "error" in morphology_parsed:
        return morphology_parsed

    morphology_model = MorphologyAssessment.model_validate(morphology_parsed)
    morphology, pt_adjusted = validate_pt_consistency(morphology_model.model_dump())

    # CALL 2 — Concordance check (text only, no images)
    if pT_user or pN_user or stage_user:
        staging_block = (
            "CLINICAL STAGING FROM SURGICAL RECORD:\n"
            f"  pT stage    : {pT_user or '[NOT PROVIDED]'}\n"
            f"  pN stage    : {pN_user or '[NOT PROVIDED]'}\n"
            f"  Overall stage: {stage_user or '[NOT PROVIDED]'}"
        )
    else:
        staging_block = "CLINICAL STAGING: NOT PROVIDED by user."

    concordance_user = f"""\
=== MORPHOLOGICAL ASSESSMENT (from Call 1 — image-only analysis) ===
{json.dumps(morphology, indent=2)}

=== {staging_block} ===

MOLECULAR / BIOMARKER RESULTS (lab results — for summary context only):
  KRAS   : {kras}
  NRAS   : {nras}
  BRAF   : {braf}
  MMR/IHC: {mmr}

Compare morphological estimates against clinical staging and fill concordance fields.

Return ONLY this JSON:
{{
  "pT_comparison"  : "CONCORDANT" | "DISCORDANT — model: X, record: Y" | null,
  "pN_comparison"  : "CONCORDANT" | "DISCORDANT — model: X, record: Y" | null,
  "mmr_status"     : "string (Proficient/Deficient based on MMR input)",
  "mmr_proteins_lost": [],
  "kras_status"    : "Mutant" | "Wild-type" | "Not tested",
  "kras_codon"     : "string",
  "nras_status"    : "Mutant" | "Wild-type" | "Not tested",
  "braf_status"    : "Mutant" | "Wild-type" | "Not tested",
  "clinical_summary": "string (3 sentences, discordances first if any)",
  "flag_for_review" : true/false
}}
"""
    concordance_raw = _call_ollama(CONCORDANCE_SYSTEM, concordance_user, [])
    concordance_parsed = _parse_json(concordance_raw)

    concordance_error: str | None = None
    if "error" in concordance_parsed:
        concordance_error = str(concordance_parsed.get("error", "unknown"))
        concordance_dict = {
            "pT_comparison": None,
            "pN_comparison": None,
            "mmr_status": "Cannot determine",
            "mmr_proteins_lost": [],
            "kras_status": "Not tested",
            "kras_codon": "N/A",
            "nras_status": "Not tested",
            "braf_status": "Not tested",
            "clinical_summary": "Concordance assessment could not be completed due to a parsing error.",
            "flag_for_review": True,
        }
    else:
        concordance_dict = ConcordanceAssessment.model_validate(concordance_parsed).model_dump()

    concordance_validated = validate_concordance(morphology, concordance_dict, pT_user, pN_user)

    risk_tier = compute_risk_tier(
        morphological_pt=morphology["morphological_pT_estimate"],
        pN_user=pN_user,
        stage_user=stage_user,
        lvi=morphology["lymphovascular_invasion"],
        mmr=mmr,
        post_neoadjuvant=post_neo,
        pT_user=pT_user,
        tumour_budding=morphology["tumour_budding"],
        differentiation_grade=morphology["differentiation_grade"],
        til_density=morphology["til_density"],
        necrosis=bool(morphology["necrosis"]),
        tumour_stroma_ratio=morphology["tumour_stroma_ratio"],
    )

    merged = SmartReportResponse(
        **morphology,
        **concordance_validated,
        risk_tier=risk_tier,
        pt_consistency_adjusted=pt_adjusted,
    ).model_dump()

    if concordance_error is not None:
        merged["_concordance_error"] = concordance_error
    return merged


# ─────────────────────────────────────────────────────────────────────────────
# SURVIVAL PREDICTION — images-only feature extraction + LR classifier
# ─────────────────────────────────────────────────────────────────────────────

def run_survival_prediction(patches: list[str]) -> dict:
    """
    2-step morphological survival risk score:
      Step 1: Local VLM extracts 4 integer morphological scores (images only).
      Step 2: Pre-trained LogisticRegression predicts Good/Poor probability using
              the validated Youden's J threshold (default 0.496).
    """
    settings = get_settings()
    patch_paths = patches[: settings.n_patches]
    images_b64 = [encode_image(p, resize_to=settings.patch_size) for p in patch_paths]
    patch_manifest = _build_patch_manifest(patch_paths)

    user_text = (
        f"You are viewing {len(images_b64)} H&E patch(es) from a colorectal cancer resection specimen.\n"
        f"{patch_manifest}"
        "Extract the 4 prognostic morphological feature scores as specified.\n"
        "Return ONLY the JSON object with the 4 integer scores."
    )

    try:
        raw = _call_ollama(SURVIVAL_FEATURE_SYSTEM, user_text, images_b64)
        features_raw = _parse_json(raw)
        if "error" in features_raw:
            raise ValueError(f"Could not parse feature JSON: {raw[:300]}")
    except Exception as e:
        return {"error": f"Feature extraction failed: {e}"}

    scores = SurvivalFeatureScores.from_raw(features_raw)
    til_score = scores.til_score
    stroma_score = scores.stroma_score
    budding_score = scores.budding_score
    necrosis_score = scores.necrosis_score

    lr_model = _load_lr_model()
    feature_vector = np.array([[til_score, stroma_score, budding_score, necrosis_score]])
    fallback_used = False

    if lr_model is not None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                proba = lr_model.predict_proba(feature_vector)[0]
                if hasattr(lr_model, "classes_"):
                    classes = list(lr_model.classes_)
                    good_idx = classes.index(1) if 1 in classes else 1
                    prob_good = float(proba[good_idx])
                else:
                    prob_good = float(proba[1]) if len(proba) > 1 else float(proba[0])

                is_good = prob_good >= settings.survival_threshold
                survival_prediction = (
                    "Good (>5 year survival likely)"
                    if is_good
                    else "Poor (<5 year survival likely)"
                )
                probability = round(prob_good, 3)
            except Exception as exc:
                logger.warning("LR survival model inference failed; using heuristic fallback: %s", exc)
                fallback_used = True
                adverse_score = stroma_score + int(budding_score > 1) + necrosis_score - int(til_score > 0)
                prob_good = max(0.15, min(0.85, 0.60 - adverse_score * 0.12))
                probability = round(prob_good, 3)
                survival_prediction = (
                    "Good (>5 year survival likely)"
                    if prob_good >= settings.survival_threshold
                    else "Poor (<5 year survival likely)"
                )
    else:
        fallback_used = True
        adverse_score = stroma_score + int(budding_score > 1) + necrosis_score - int(til_score > 0)
        prob_good = max(0.15, min(0.85, 0.60 - adverse_score * 0.12))
        probability = round(prob_good, 3)
        survival_prediction = (
            "Good (>5 year survival likely)"
            if prob_good >= settings.survival_threshold
            else "Poor (<5 year survival likely)"
        )

    til_label = {0: "Low", 1: "Moderate", 2: "High"}.get(til_score, "Unknown")
    stroma_label = {0: "Stroma-poor", 1: "Stroma-rich"}.get(stroma_score, "Unknown")
    budding_label = {0: "Cannot determine", 1: "Bd1", 2: "Bd2", 3: "Bd3"}.get(budding_score, "Unknown")
    necrosis_bool = necrosis_score == 1

    reasoning_parts = []
    if til_score == 2:
        reasoning_parts.append(
            "High TIL density suggests active anti-tumour immune response, "
            "often associated with MSI-H status and better prognosis."
        )
    elif til_score == 0:
        reasoning_parts.append(
            "Low TIL density indicates limited immune infiltration at the "
            "tumour-stroma border, associated with less favourable immune microenvironment."
        )
    else:
        reasoning_parts.append("Moderate TIL density is observed at the tumour-stroma interface.")

    if stroma_score == 1:
        reasoning_parts.append(
            "Stroma-rich tumour architecture (>50% stromal area) is an independent adverse prognostic feature."
        )
    else:
        reasoning_parts.append(
            "Stroma-poor morphology (<50% stromal area) is associated with more favourable outcomes."
        )

    if budding_score >= 2:
        reasoning_parts.append(
            f"Tumour budding grade {budding_label} at the invasive front is a significant "
            "independent poor prognostic factor per ITBCC guidelines."
        )
    elif budding_score == 0:
        reasoning_parts.append("Tumour budding could not be reliably assessed from the available patches.")
    else:
        reasoning_parts.append("Low tumour budding (Bd1) is identified, indicating a favourable budding profile.")

    if necrosis_bool:
        reasoning_parts.append(
            "Intratumoral necrosis is present, which correlates with aggressive tumour biology and poor prognosis."
        )

    feature_reasoning = " ".join(reasoning_parts[:3])
    stats = _get_model_stats(lr_model)

    return {
        "survival_prediction": survival_prediction,
        "probability": probability,
        "decision_threshold": settings.survival_threshold,
        "features_extracted": {
            "til_density": til_label,
            "stromal_ratio": stroma_label,
            "tumour_budding": budding_label,
            "necrosis": necrosis_bool,
        },
        "raw_scores": {
            "til_score": til_score,
            "stroma_score": stroma_score,
            "budding_score": budding_score,
            "necrosis_score": necrosis_score,
        },
        "model_accuracy": stats["model_accuracy"],
        "model_auc": stats["model_auc"],
        "model_note": stats["model_note"],
        "feature_reasoning": feature_reasoning,
        "_fallback_used": fallback_used,
    }
