"""Unit tests for CRC-PathAssist backend configuration, schemas, validators, and pipeline."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import config
import schema
import smart_pipeline


def _make_patch(tmp_path: Path, name: str) -> str:
    img_path = tmp_path / name
    Image.new("RGB", (64, 64), color=(180, 120, 160)).save(img_path, format="PNG")
    return str(img_path)


# ── Config tests ──────────────────────────────────────────────────────────────

def test_settings_env_overrides(monkeypatch):
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11435/")
    monkeypatch.setenv("OLLAMA_MODEL", "gemma4:e4b-custom")
    monkeypatch.setenv("N_PATCHES", "3")
    monkeypatch.setenv("PATCH_SIZE", "336")
    monkeypatch.setenv("SURVIVAL_THRESHOLD", "0.52")

    s = config.get_settings()
    assert s.ollama_generate_url == "http://127.0.0.1:11435/api/generate"
    assert s.ollama_model == "gemma4:e4b-custom"
    assert s.n_patches == 3
    assert s.patch_size == 336
    assert s.survival_threshold == 0.52


# ── Schema tests ──────────────────────────────────────────────────────────────

def test_morphology_assessment_coercion_and_defaults():
    m = schema.MorphologyAssessment.model_validate(
        {
            "tumour_type": "Adenocarcinoma, NOS",
            "necrosis": "present",
            "confidence": "HIGH",
            "morphological_pT_estimate": None,
        }
    )
    assert m.necrosis is True
    assert m.confidence == "High"
    assert m.morphological_pT_estimate == "Cannot determine"


def test_survival_feature_scores_clamping():
    scores = schema.SurvivalFeatureScores.from_raw(
        {"til_score": 9, "stroma_score": -2, "budding_score": 2.6, "necrosis_score": "invalid"}
    )
    assert scores.til_score == 2
    assert scores.stroma_score == 0
    assert scores.budding_score == 3
    assert scores.necrosis_score == 0


# ── JSON parsing tests ────────────────────────────────────────────────────────

def test_parse_json_variants():
    assert smart_pipeline._parse_json('{"a": 1}') == {"a": 1}
    assert smart_pipeline._parse_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert smart_pipeline._parse_json('[{"a": 3}]') == {"a": 3}
    assert "error" in smart_pipeline._parse_json("not json at all")
    assert "error" in smart_pipeline._parse_json("")


# ── Patch manifest tests ──────────────────────────────────────────────────────

def test_patch_manifest_strips_uuid_and_labels_tiers():
    manifest = smart_pipeline._build_patch_manifest(
        [
            "/tmp/0123456789abcdef0123456789abcdef_case1_front.png",
            "/tmp/case1_interface.png",
            "/tmp/case1_centre.png",
        ]
    )
    assert "case1_front.png" in manifest
    assert "0123456789abcdef" not in manifest
    assert "Tier 1" in manifest
    assert "Tier 2" in manifest
    assert "Tier 3" in manifest


# ── pT consistency validator tests ────────────────────────────────────────────

def test_pt_validator_upgrades_pt2_when_pericolorectal_fat_described():
    morph = {
        "morphological_pT_estimate": "pT2",
        "morphological_reasoning": (
            "Moderately differentiated adenocarcinoma. "
            "Tumour glands clearly infiltrate pericolorectal adipose tissue beyond the muscularis propria. "
            "Moderate tumour budding is noted."
        ),
    }
    updated, adjusted = smart_pipeline.validate_pt_consistency(morph)
    assert adjusted is True
    assert updated["morphological_pT_estimate"] == "pT3"
    assert "Automated pT consistency check" in updated["morphological_reasoning"]


def test_pt_validator_respects_negated_fat_involvement():
    morph = {
        "morphological_pT_estimate": "pT2",
        "morphological_reasoning": (
            "Moderately differentiated adenocarcinoma invading muscularis propria. "
            "There is no pericolorectal fat involvement and no extension beyond the muscularis propria. "
            "No LVI seen."
        ),
    }
    updated, adjusted = smart_pipeline.validate_pt_consistency(morph)
    assert adjusted is False
    assert updated["morphological_pT_estimate"] == "pT2"


def test_pt_validator_leaves_pt3_and_indeterminate_untouched():
    for label in ("pT3", "pT4a", "Cannot determine"):
        morph = {
            "morphological_pT_estimate": label,
            "morphological_reasoning": "Tumour invades pericolorectal fat.",
        }
        updated, adjusted = smart_pipeline.validate_pt_consistency(morph)
        assert adjusted is False
        assert updated["morphological_pT_estimate"] == label


# ── Concordance validator tests ───────────────────────────────────────────────

def test_concordance_validator_nullifies_indeterminate():
    morph = {
        "morphological_pT_estimate": "Cannot determine",
        "morphological_pN_note": "Cannot determine from patches — no lymph node tissue visible.",
    }
    conc = {"pT_comparison": "CONCORDANT", "pN_comparison": "CONCORDANT"}
    out = smart_pipeline.validate_concordance(morph, conc, pT_user="pTX", pN_user="NX")
    assert out["pT_comparison"] is None
    assert out["pN_comparison"] is None


def test_concordance_validator_preserves_valid_comparison():
    morph = {
        "morphological_pT_estimate": "pT3",
        "morphological_pN_note": "Metastatic carcinoma in 1 regional lymph node.",
    }
    conc = {"pT_comparison": "DISCORDANT — model: pT3, record: pT2", "pN_comparison": "CONCORDANT"}
    out = smart_pipeline.validate_concordance(morph, conc, pT_user="pT2", pN_user="N1")
    assert out["pT_comparison"] == "DISCORDANT — model: pT3, record: pT2"
    assert out["pN_comparison"] == "CONCORDANT"


# ── Deterministic risk tier tests ─────────────────────────────────────────────

def test_compute_risk_tier_staging_rules():
    assert smart_pipeline.compute_risk_tier("pT4b", "N0", "II", "Absent", "NO LOSS") == "Very High"
    assert smart_pipeline.compute_risk_tier("pT3", "N0", "Stage IV", "Absent", "NO LOSS") == "Very High"
    assert smart_pipeline.compute_risk_tier("pT3", "N1", "II", "Absent", "NO LOSS") == "High"
    assert smart_pipeline.compute_risk_tier("pT3", "N0", "Stage III", "Absent", "NO LOSS") == "High"
    assert smart_pipeline.compute_risk_tier("pT3", "N0", "Stage II", "Present", "NO LOSS") == "Intermediate"
    assert smart_pipeline.compute_risk_tier("pT1", "N0", "Stage I", "Absent", "NO LOSS") == "Low"
    assert smart_pipeline.compute_risk_tier("pT1", "N0", "Stage I", "Absent", "LOSS (dMMR)") == "Intermediate"


def test_compute_risk_tier_morphology_only_fallback():
    # High-risk morphology: pT3 (+2) + LVI (+2) + Bd3 (+2) = 6 >= 4 -> High
    assert (
        smart_pipeline.compute_risk_tier(
            morphological_pt="pT3",
            pN_user="",
            stage_user="",
            lvi="Present",
            mmr="NO LOSS",
            tumour_budding="High (Bd3)",
        )
        == "High"
    )
    # Low-risk morphology: pT1 (-1) + G1 (-1) + High TIL (-1) = -3 <= 0 -> Low
    assert (
        smart_pipeline.compute_risk_tier(
            morphological_pt="pT1",
            pN_user="",
            stage_user="",
            lvi="Absent",
            mmr="NO LOSS",
            differentiation_grade="G1 - Well differentiated",
            til_density="High",
        )
        == "Low"
    )


# ── End-to-end mocked pipeline tests ──────────────────────────────────────────

def test_run_smart_report_two_call_with_pt_upgrade(tmp_path):
    patch_file = _make_patch(tmp_path, "SR386_001_front.png")

    call1_json = json.dumps(
        {
            "tumour_type": "Adenocarcinoma, NOS",
            "differentiation_grade": "G2 - Moderately differentiated",
            "morphological_pT_estimate": "pT2",
            "morphological_pN_note": "Cannot determine from patches — no lymph node tissue visible.",
            "lymphovascular_invasion": "Absent",
            "perineural_invasion": "Absent",
            "tumour_budding": "Low (Bd1)",
            "tumour_stroma_ratio": "Stroma-poor (<50%)",
            "til_density": "Moderate",
            "necrosis": False,
            "mucinous_component": "<10%",
            "morphological_reasoning": (
                "Glandular G2 tumour architecture. "
                "Tumour glands extend into pericolorectal adipose tissue beyond muscularis propria. "
                "Low budding at the invasive front. No LVI or PNI. Moderate TILs."
            ),
            "confidence": "High",
        }
    )
    call2_json = json.dumps(
        {
            "pT_comparison": "DISCORDANT — model: pT3, record: pT2",
            "pN_comparison": "CONCORDANT",
            "mmr_status": "Proficient (pMMR)",
            "mmr_proteins_lost": [],
            "kras_status": "Wild-type",
            "kras_codon": "N/A",
            "nras_status": "Wild-type",
            "braf_status": "Not tested",
            "clinical_summary": "Discordant pT staging detected. Recommend slide review. Anti-EGFR eligible.",
            "flag_for_review": True,
        }
    )

    with patch.object(smart_pipeline, "_call_ollama", side_effect=[call1_json, call2_json]) as mock_ollama:
        result = smart_pipeline.run_smart_report(
            patches=[patch_file],
            clinical_inputs={"pT": "pT2", "pN": "N0", "stage": "Stage II", "post_neoadjuvant": False},
            molecular_inputs={"kras": "WT", "nras": "WT", "braf": "NOT TESTED", "mmr": "NO LOSS"},
        )

    assert mock_ollama.call_count == 2
    # Call 1 received patch filename in user prompt and images
    _, call1_user_prompt, call1_images = mock_ollama.call_args_list[0].args
    assert "SR386_001_front.png" in call1_user_prompt
    assert len(call1_images) == 1
    # Call 2 received no images and upgraded pT3
    _, call2_user_prompt, call2_images = mock_ollama.call_args_list[1].args
    assert call2_images == []
    assert '"morphological_pT_estimate": "pT3"' in call2_user_prompt
    # Validator results
    assert result["morphological_pT_estimate"] == "pT3"
    assert result["pt_consistency_adjusted"] is True
    assert result["pN_comparison"] is None  # nullified because pN note is indeterminate
    assert result["risk_tier"] == "Intermediate"


def test_run_survival_prediction_with_mocked_ollama(tmp_path):
    patch_file = _make_patch(tmp_path, "SR386_001_front.png")
    features_json = json.dumps(
        {"til_score": 2, "stroma_score": 0, "budding_score": 1, "necrosis_score": 0}
    )

    with patch.object(smart_pipeline, "_call_ollama", return_value=features_json):
        result = smart_pipeline.run_survival_prediction([patch_file])

    assert "error" not in result
    assert result["raw_scores"] == {
        "til_score": 2,
        "stroma_score": 0,
        "budding_score": 1,
        "necrosis_score": 0,
    }
    assert result["features_extracted"]["til_density"] == "High"
    assert 0.0 <= result["probability"] <= 1.0
    assert result["decision_threshold"] == config.get_settings().survival_threshold
