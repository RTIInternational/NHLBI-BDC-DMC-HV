"""Regression tests for Phase 5 check 5.8 (Collection Interval Mismatch).

9a2f9637 removed checks 5.5/5.7 (correctly -- both validated against a regex-guessed visit
cache) but swept up ``_COLLECTED_IN_RE`` and ``_PHASE_SUB_ALIASES`` in the same deletion, even
though both belong to check 5.8, an unrelated and still-active check. Nothing in the existing
suite called ``parse_coll_interval_phases``/``expand_ci_phases``/``check_5_8_collection_interval``,
so the resulting ``NameError`` shipped silently: Phase 5 runs as advisory in
``.github/workflows/hv_lint.yml`` (``exit 0``), so a crash there looked identical to a clean run.
Reproduced directly against COPDGene and FHS before the fix; both crashed.

These tests call the 5.8 code path directly so a future edit that touches these two names (or
anything else check 5.8 depends on) fails the suite instead of only failing silently on CI.

Run: python -m pytest hv-lint/tests/test_visit_structure_5_8.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "phase-5"))
import validate_visit_structure as vvs  # noqa: E402

# -- parse_coll_interval_phases / expand_ci_phases ----------------------------
# The two functions that reference _COLLECTED_IN_RE and _PHASE_SUB_ALIASES directly.
# A NameError here is exactly the crash this file guards against.


def test_parse_coll_interval_phases_reads_a_structured_string():
    assert vvs.parse_coll_interval_phases("Collected in: P1 P2 P3") == {"P1", "P2", "P3"}


def test_parse_coll_interval_phases_returns_none_for_unstructured_text():
    # FHS-style free-text date ranges are not "Collected in: ..." -- skip, don't guess.
    assert vvs.parse_coll_interval_phases("1971-1975") is None
    assert vvs.parse_coll_interval_phases("") is None


def test_expand_ci_phases_adds_the_copdgene_p3b_alias():
    # COPDGene's Phase 3B is a sub-visit dbGaP rolls into "Collected in: P3".
    copd = vvs._visit_ids.sub_phases("COPDGene")
    assert vvs.expand_ci_phases({"P3"}, copd) == {"P3", "P3B"}
    assert vvs.expand_ci_phases({"P1", "P2"}, copd) == {"P1", "P2"}


def test_expand_ci_phases_requires_the_cohort_map():
    """No merged map: ``sub`` is required, and None means no sub-phases."""
    import inspect
    import pytest
    assert inspect.signature(vvs.expand_ci_phases).parameters["sub"].default is \
        inspect.Parameter.empty
    with pytest.raises(TypeError):
        vvs.expand_ci_phases({"P3"})  # type: ignore[call-arg]
    assert vvs.expand_ci_phases({"P3"}, None) == {"P3"}
    with pytest.raises(TypeError):
        vvs._visit_ids.sub_phases()  # type: ignore[call-arg]


# -- check_5_8_collection_interval --------------------------------------------

# The rest of the cohort's detail index: its interval names every phase the labels use.
VOCAB = {"phv00000099": {"coll_interval": "Collected in: P1 P2 P3", "name": "other"}}
# End-to-end through the function CI actually calls, closest to the real crash.


def _write_transform_file(hv_root: Path, cohort: str, class_name: str, phv: str,
                           case_expr: str) -> Path:
    ingest = hv_root / "priority_variables_transform" / f"{cohort}-ingest"
    ingest.mkdir(parents=True, exist_ok=True)
    f = ingest / "drug.yaml"
    f.write_text(f"""\
- class_derivations:
    {class_name}:
      populated_from: pht000001
      slot_derivations:
        associated_visit:
          expr: '{case_expr}'
        value_string:
          populated_from: {phv}
""", encoding="utf-8")
    return f


def test_flags_a_visit_phase_the_phv_was_not_collected_at(tmp_path):
    phv = "phv00568929"
    case_expr = 'case((eq({phv00000002}, 1), "COPDGene P2"))'
    yaml_file = _write_transform_file(tmp_path, "COPDGene", "DrugExposure", phv, case_expr)
    detail_index = {phv: {"coll_interval": "Collected in: P3", "name": "currmedhighbp"}, **VOCAB}

    findings = vvs.check_5_8_collection_interval([yaml_file], tmp_path, detail_index)

    assert len(findings) == 1
    assert findings[0].check == "5.8"
    assert findings[0].severity == "ERROR"  # DrugExposure is not a Condition class
    assert "P2" in findings[0].message
    assert "P3" in findings[0].message


def test_condition_class_mismatch_off_the_status_is_a_warning(tmp_path):
    # The PHV feeds value_string, not condition_status: no status is written from the null.
    phv = "phv00568929"
    case_expr = 'case((eq({phv00000002}, 1), "COPDGene P2"))'
    yaml_file = _write_transform_file(tmp_path, "COPDGene", "Condition", phv, case_expr)
    detail_index = {phv: {"coll_interval": "Collected in: P3", "name": "currmedhighbp"}, **VOCAB}

    findings = vvs.check_5_8_collection_interval([yaml_file], tmp_path, detail_index)

    assert len(findings) == 1
    assert findings[0].severity == "WARNING"
    assert "condition_status does not read phv00568929" in findings[0].message


def test_no_finding_when_the_phase_is_covered_directly(tmp_path):
    phv = "phv00568929"
    case_expr = 'case((eq({phv00000002}, 1), "COPDGene P3"))'
    yaml_file = _write_transform_file(tmp_path, "COPDGene", "DrugExposure", phv, case_expr)
    detail_index = {phv: {"coll_interval": "Collected in: P3", "name": "currmedhighbp"}, **VOCAB}

    assert vvs.check_5_8_collection_interval([yaml_file], tmp_path, detail_index) == []


def test_no_finding_when_the_phase_is_covered_via_the_sub_phase_alias(tmp_path):
    # This is what the P3B alias exists for: dbGaP records COPDGene's P3B sub-visit
    # under the parent phase's "Collected in: P3".
    phv = "phv00568929"
    case_expr = 'case((eq({phv00000002}, 1), "COPDGene P3B"))'
    yaml_file = _write_transform_file(tmp_path, "COPDGene", "DrugExposure", phv, case_expr)
    detail_index = {phv: {"coll_interval": "Collected in: P3", "name": "currmedhighbp"}, **VOCAB}

    assert vvs.check_5_8_collection_interval([yaml_file], tmp_path, detail_index) == []


# -- a variable with a value on every row (dbGaP "Collected in" narrower than the data) ----------
# COPDGene days_since_baseline (phv00568802) reads "Collected in: P2 P3" but its n equals the
# table's rows: 5.8 reports it at INFO. The row count is the participant ID's n, never the
# largest n of any variable, so a table whose every column has gaps exempts nothing.

_IDS = vvs.ParticipantIds("sid", frozenset({"pht000001"}))


def _every_row(tmp_path, nonnull, *, table_phases="Collected in: P1 P2 P3",
               cls="MeasurementObservation", slot="value_string"):
    phv = "phv00568802"
    case_expr = 'case((eq({phv00000002}, 1), "COPDGene P1"))'
    yaml_file = _write_transform_file(tmp_path, "COPDGene", cls, phv, case_expr)
    yaml_file.write_text(yaml_file.read_text(encoding="utf-8").replace(
        "value_string:", f"{slot}:"), encoding="utf-8")
    detail_index = {
        phv: {"coll_interval": "Collected in: P2 P3", "name": "days_since_baseline",
              "pht": "pht000001"},
        "phv00000001": {"name": "sid", "pht": "pht000001", "description": "Subject ID"},
        "phv00000003": {"name": "phase_study", "pht": "pht000001",
                        "coll_interval": table_phases},
        **VOCAB,
    }
    return vvs.check_5_8_collection_interval([yaml_file], tmp_path, detail_index, nonnull, _IDS)


def test_a_variable_with_a_value_on_every_row_is_info_not_error(tmp_path):
    (f,) = _every_row(tmp_path, {"phv00568802": 22022, "phv00000001": 22022})
    assert (f.check, f.severity) == ("5.8", "INFO")
    assert "has a value on every row" in f.message and "not a fill" in f.message


def test_a_variable_with_fewer_values_than_rows_is_still_an_error(tmp_path):
    (f,) = _every_row(tmp_path, {"phv00568802": 11303, "phv00000001": 22022})
    assert f.severity == "ERROR"


def test_the_row_count_is_the_participant_id_not_the_largest_column(tmp_path):
    """No participant-ID n: the variable is the table's largest column, yet nothing proves it
    complete, so it stays an ERROR."""
    (f,) = _every_row(tmp_path, {"phv00568802": 22022})
    assert f.severity == "ERROR"


def test_table_rows_reads_the_participant_id_n():
    detail = {"phv1": {"name": "sid", "pht": "pht1"}, "phv2": {"name": "x", "pht": "pht1"},
              "phv3": {"name": "y", "pht": "pht2"}}
    ids = vvs.ParticipantIds("sid", frozenset({"pht1"}))
    assert vvs._table_rows(detail, {"phv1": 10, "phv2": 12, "phv3": 50}, ids) == {"pht1": 10}


def test_a_complete_variable_on_a_table_without_rows_at_the_phase_stays_an_error(tmp_path):
    """A single-phase (P2/P3) table read under a P1 label is the wrong-label defect itself."""
    (f,) = _every_row(tmp_path, {"phv00568802": 22022, "phv00000001": 22022},
                      table_phases="Collected in: P2 P3")
    assert f.severity == "ERROR"


def test_a_complete_variable_feeding_a_condition_status_keeps_its_severity(tmp_path):
    """The Condition severities judge a fill reaching the status; the every-row test does not."""
    (f,) = _every_row(tmp_path, {"phv00568802": 22022, "phv00000001": 22022}, cls="Condition",
                      slot="condition_status")
    assert f.severity != "INFO"
    # the same variable on a Condition slot other than the status is exempted
    (g,) = _every_row(tmp_path / "b", {"phv00568802": 22022, "phv00000001": 22022},
                      cls="Condition")
    assert g.severity == "INFO"
