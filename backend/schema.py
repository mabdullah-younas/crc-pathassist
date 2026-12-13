"""
schema.py — Pydantic v2 structured output models and CAP JSON schema reference.

Provides runtime validation for Call 1 (morphology), Call 2 (concordance),
merged synoptic reports, and 2-step survival predictions. The legacy
CAP_REPORT_SCHEMA dictionary is preserved for reference/backward compatibility.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _coerce_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "present")
    return False


def _coerce_str(value: object, default: str = "Cannot determine") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text if text else default


class MorphologyAssessment(BaseModel):
    """Validated output schema for Call 1 (images-only morphological extraction)."""

    model_config = ConfigDict(extra="ignore")

    tumour_type: str = "Cannot determine"
    differentiation_grade: str = "Cannot determine"
    morphological_pT_estimate: str = "Cannot determine"
    morphological_pN_note: str = "Cannot determine"
    lymphovascular_invasion: str = "Cannot determine"
    perineural_invasion: str = "Cannot determine"
    tumour_budding: str = "Cannot determine"
    tumour_stroma_ratio: str = "Cannot determine"
    til_density: str = "Cannot determine"
    necrosis: bool = False
    mucinous_component: str = "Cannot determine"
    morphological_reasoning: str = ""
    confidence: Literal["High", "Moderate", "Low"] = "Moderate"

    @field_validator("necrosis", mode="before")
    @classmethod
    def _validate_necrosis(cls, v: object) -> bool:
        return _coerce_bool(v)

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_confidence(cls, v: object) -> str:
        text = str(v or "").strip().capitalize()
        return text if text in ("High", "Moderate", "Low") else "Moderate"

    @field_validator(
        "tumour_type",
        "differentiation_grade",
        "morphological_pT_estimate",
        "morphological_pN_note",
        "lymphovascular_invasion",
        "perineural_invasion",
        "tumour_budding",
        "tumour_stroma_ratio",
        "til_density",
        "mucinous_component",
        mode="before",
    )
    @classmethod
    def _validate_non_empty_str(cls, v: object) -> str:
        return _coerce_str(v, default="Cannot determine")

    @field_validator("morphological_reasoning", mode="before")
    @classmethod
    def _validate_reasoning(cls, v: object) -> str:
        return "" if v is None else str(v).strip()


class ConcordanceAssessment(BaseModel):
    """Validated output schema for Call 2 (text-only staging concordance & biomarkers)."""

    model_config = ConfigDict(extra="ignore")

    pT_comparison: str | None = None
    pN_comparison: str | None = None
    mmr_status: str = "Cannot determine"
    mmr_proteins_lost: list[str] = Field(default_factory=list)
    kras_status: str = "Not tested"
    kras_codon: str = "N/A"
    nras_status: str = "Not tested"
    braf_status: str = "Not tested"
    clinical_summary: str = ""
    flag_for_review: bool = False

    @field_validator("flag_for_review", mode="before")
    @classmethod
    def _validate_flag(cls, v: object) -> bool:
        return _coerce_bool(v)

    @field_validator("mmr_proteins_lost", mode="before")
    @classmethod
    def _validate_proteins(cls, v: object) -> list[str]:
        if isinstance(v, list):
            return [str(item).strip() for item in v if str(item).strip()]
        if isinstance(v, str) and v.strip() and v.strip().lower() != "none":
            return [part.strip() for part in v.split(",") if part.strip()]
        return []


class SmartReportResponse(BaseModel):
    """Merged synoptic pathology report returned by run_smart_report()."""

    model_config = ConfigDict(extra="allow")

    tumour_type: str
    differentiation_grade: str
    morphological_pT_estimate: str
    morphological_pN_note: str
    lymphovascular_invasion: str
    perineural_invasion: str
    tumour_budding: str
    tumour_stroma_ratio: str
    til_density: str
    necrosis: bool
    mucinous_component: str
    morphological_reasoning: str
    pT_comparison: str | None = None
    pN_comparison: str | None = None
    mmr_status: str
    mmr_proteins_lost: list[str]
    kras_status: str
    kras_codon: str
    nras_status: str
    braf_status: str
    clinical_summary: str
    flag_for_review: bool
    risk_tier: Literal["Low", "Intermediate", "High", "Very High"]
    confidence: Literal["High", "Moderate", "Low"]
    pt_consistency_adjusted: bool = False


class SurvivalFeatureScores(BaseModel):
    """Clamped integer morphological feature scores for the LR survival classifier."""

    model_config = ConfigDict(extra="ignore")

    til_score: int = Field(default=1, ge=0, le=2)
    stroma_score: int = Field(default=0, ge=0, le=1)
    budding_score: int = Field(default=0, ge=0, le=3)
    necrosis_score: int = Field(default=0, ge=0, le=1)

    @classmethod
    def from_raw(cls, raw: dict) -> "SurvivalFeatureScores":
        """Parse and clamp raw VLM integer outputs into valid feature bounds."""

        def _clamp(key: str, default: int, lo: int, hi: int) -> int:
            try:
                val = int(round(float(raw.get(key, default))))
            except (TypeError, ValueError):
                val = default
            return max(lo, min(hi, val))

        return cls(
            til_score=_clamp("til_score", 1, 0, 2),
            stroma_score=_clamp("stroma_score", 0, 0, 1),
            budding_score=_clamp("budding_score", 0, 0, 3),
            necrosis_score=_clamp("necrosis_score", 0, 0, 1),
        )


# ── Legacy JSON Schema reference (preserved for backward compatibility) ───────
CAP_REPORT_SCHEMA = {
    "name": "generate_pathology_report",
    "description": "Generate a CAP-protocol-aligned synoptic pathology report for colorectal cancer from H&E patch images and clinical inputs.",
    "parameters": {
        "type": "object",
        "properties": {
            "tumour_type": {
                "type": "string",
                "description": "Histological type, e.g. 'Adenocarcinoma, NOS' or 'Mucinous adenocarcinoma'",
            },
            "differentiation_grade": {
                "type": "string",
                "enum": [
                    "G1 - Well differentiated",
                    "G2 - Moderately differentiated",
                    "G3 - Poorly differentiated",
                    "G4 - Undifferentiated",
                    "Cannot determine",
                ],
                "description": "Histologic grade based on glandular architecture visible in H&E patches",
            },
            "pT_stage": {
                "type": "string",
                "enum": ["pT1", "pT2", "pT3", "pT4a", "pT4b", "pTX", "Cannot determine"],
                "description": "Pathologic T stage per AJCC 8th edition",
            },
            "pN_stage": {
                "type": "string",
                "enum": ["N0", "N1", "N1a", "N1b", "N1c", "N2", "N2a", "N2b", "NX", "Cannot determine"],
            },
            "pM_stage": {
                "type": "string",
                "enum": ["M0", "M1", "M1a", "M1b", "MX", "Cannot determine"],
            },
            "mmr_status": {
                "type": "string",
                "enum": ["Proficient MMR (pMMR)", "Deficient MMR (dMMR)", "Cannot determine"],
                "description": "Mismatch repair status. dMMR = MSI-High.",
            },
            "mmr_proteins_lost": {
                "type": "array",
                "items": {"type": "string", "enum": ["MLH1", "PMS2", "MSH2", "MSH6", "None"]},
                "description": "Which MMR proteins show loss. Empty array if pMMR.",
            },
            "kras_status": {
                "type": "string",
                "enum": ["Mutant", "Wild-type", "Not tested"],
            },
            "kras_codon": {
                "type": "string",
                "description": "Specific mutation if known, e.g. G12D. 'N/A' if wild-type.",
            },
            "nras_status": {
                "type": "string",
                "enum": ["Mutant", "Wild-type", "Not tested"],
            },
            "braf_status": {
                "type": "string",
                "enum": ["Mutant", "Wild-type", "Not tested"],
            },
            "lymphovascular_invasion": {
                "type": "string",
                "enum": ["Present", "Absent", "Cannot determine"],
            },
            "perineural_invasion": {
                "type": "string",
                "enum": ["Present", "Absent", "Cannot determine"],
            },
            "tumour_budding": {
                "type": "string",
                "enum": ["Low (Bd1)", "Intermediate (Bd2)", "High (Bd3)", "Cannot determine"],
            },
            "risk_tier": {
                "type": "string",
                "enum": ["Low", "Intermediate", "High", "Very High"],
                "description": "Overall clinical risk stratification based on all findings",
            },
            "clinical_summary": {
                "type": "string",
                "description": "2-3 sentence narrative summary for the clinician. Mention key actionable findings.",
            },
            "confidence": {
                "type": "string",
                "enum": ["High", "Moderate", "Low"],
                "description": "Model confidence in the overall report based on image quality and available inputs",
            },
        },
        "required": [
            "tumour_type",
            "differentiation_grade",
            "pT_stage",
            "pN_stage",
            "mmr_status",
            "kras_status",
            "nras_status",
            "braf_status",
            "risk_tier",
            "clinical_summary",
            "confidence",
        ],
    },
}
