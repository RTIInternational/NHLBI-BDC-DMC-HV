"""Slot-value rules new in #885 part 3, each pinned on a known case (fixtures copied from main
731984f5): 2.14 (a bare None; numbered 2.12 before #977 took that id), 2.7 (None not reported twice), 3.10 (a source type the target
slot cannot hold), 3.16 (a measured value with no unit, at any depth) and 1.13 (populated_from
beside expr). Rule 5.11 from the same part is in test_participant_ids.py.

Run: python -m pytest hv-lint/tests/test_slot_value_rules.py
"""

import sys
from pathlib import Path

import pytest
import yaml

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-1", "phase-2", "phase-3"):
    sys.path.insert(0, str(HVLINT / sub) if sub else str(HVLINT))

import validate_model_conformance as vmc  # noqa: E402
import validate_semantic as vs  # noqa: E402
import validate_yaml_structure as vys  # noqa: E402

FIX = HVLINT / "tests" / "fixtures" / "known_cases"
CACHE = HVLINT / "dbgap-cache"


def case(name: str) -> dict:
    return yaml.safe_load((FIX / f"{name}.yaml").read_text(encoding="utf-8"))


# -- 2.14 bare None ------------------------------------------------------------------------------

def _214(block):
    f = vmc.validate_class_derivations(block["class_derivations"], 0, "x.yaml",
                                       vmc.ValidationContext())
    return [x for x in f if x.check == "2.14"]


def test_214_bare_none_top_level():
    f = _214(case("fhs_cig_smok_b0"))
    assert f and all(x.severity == "ERROR" for x in f)


def test_214_bare_none_nested_value_concept():
    f = _214(case("whi_fam_income_b0"))
    assert f and "Quantity" in f[0].message


def test_27_does_not_report_none_twice():
    ctx = vmc.ValidationContext(
        slot_enums={"Condition": {"condition_status": "StatusEnum"}},
        enum_raw_values={"StatusEnum": frozenset({"PRESENT"})},
        slot_enum_values={"Condition": {"condition_status": frozenset({"PRESENT"})}},
        enum_keys={"StatusEnum": frozenset({"PRESENT"})},
        enum_indexes={"StatusEnum": None})
    label, judge = vmc._enum_judge(ctx, "Condition", "condition_status", None)
    vm = {"value_mappings": {"0": "None", "1": "PRESENT"}}
    assert vmc.check_enum_membership(vm, "Condition", label, 0, "x.yaml", "", judge) == []


# -- 3.10 ----------------------------------------------------------------------------------------

def _310(name, release):
    idx = vs.load_detail_index(CACHE, release)
    return [x for x in vs.check_phv_type_compatibility(case(name), 0, "x.yaml", idx)]


def test_310_category_codes_into_a_numeric_slot():
    f = _310("whi_sleep_duration_daily_b0", "phs000200.v12")
    assert [(x.check, x.severity) for x in f] == [("3.10", "ERROR")]
    assert "category codes" in f[0].message


def test_310_age_into_a_status_slot():
    f = _310("aric_carotid_plaque_b0", "phs000280.v8")
    assert len(f) == 1 and "V1AGE01" in f[0].message and "condition_status" in f[0].message


def test_310_correct_measurement_is_quiet():
    assert _310("fhs_albumin_bld_b0", "phs000007.v35") == []


# -- 3.16 ----------------------------------------------------------------------------------------

def _quantity(unit: bool) -> dict:
    q = {"value_decimal": {"populated_from": "phv00000001"}}
    if unit:
        q["unit"] = {"value": "mg/dL"}
    mo = {"MeasurementObservation": {"slot_derivations": {
        "observation_type": {"value": "OMOP:1"},
        "value_quantity": {"class_derivations": [{"Quantity": {"slot_derivations": q}}]}}}}
    return {"class_derivations": {"MeasurementObservationSet": {"slot_derivations": {
        "observations": {"class_derivations": [mo]}}}}}


def test_316_measured_value_without_unit_at_any_depth():
    f = vs.check_quantity_missing_unit(_quantity(unit=False), 0, "x.yaml")
    assert [(x.check, x.severity) for x in f] == [("3.16", "ERROR")]
    assert vs.check_quantity_missing_unit(_quantity(unit=True), 0, "x.yaml") == []


@pytest.mark.parametrize("named", [False, True])
def test_316_reads_a_list_form_top_level_class_derivations(named):
    """``- MeasurementObservationSet: {...}`` / ``- name: MeasurementObservationSet`` load as the
    mapping form does, so the rule enters them."""
    def listed(unit):
        (cls, body), = _quantity(unit)["class_derivations"].items()
        return {"class_derivations": [dict(name=cls, **body) if named else {cls: body}]}
    f = vs.check_quantity_missing_unit(listed(unit=False), 0, "x.yaml")
    assert [(x.check, x.severity) for x in f] == [("3.16", "ERROR")]
    assert vs.check_quantity_missing_unit(listed(unit=True), 0, "x.yaml") == []


@pytest.mark.parametrize("unit", [None, {}, {"value": None}, {"expr": ""}])
def test_316_unit_slot_with_no_source_is_no_unit(unit):
    """linkml-map reads a ``unit`` slot with no set source from the same-name column, which no
    dbGaP table has, so the Quantity carries no unit."""
    block = _quantity(unit=True)
    q = (block["class_derivations"]["MeasurementObservationSet"]["slot_derivations"]
         ["observations"]["class_derivations"][0]["MeasurementObservation"]["slot_derivations"]
         ["value_quantity"]["class_derivations"][0]["Quantity"]["slot_derivations"])
    q["unit"] = unit
    f = vs.check_quantity_missing_unit(block, 0, "x.yaml")
    assert [(x.check, x.severity) for x in f] == [("3.16", "ERROR")]
    assert "unit slot with no source" in f[0].message
    q["unit"] = {"populated_from": "phv00000002"}
    assert vs.check_quantity_missing_unit(block, 0, "x.yaml") == []


# -- 1.13 ----------------------------------------------------------------------------------------

def test_113_populated_from_and_expr():
    block = {"class_derivations": {"Quantity": {"slot_derivations": {
        "value_decimal": {"populated_from": "phv00118957",
                          "expr": "None if str({phv00118957}) == 'M' else float({phv00118957})"}}}}}
    f = vys.check_expr_with_value_mappings(block, 0, "x.yaml")
    assert [(x.check, x.severity) for x in f] == [("1.13", "INFO")]


# -- a required slot written as case(): 2.12's, not 2.4's ---------------------------------------

def _required_case(expr: str, filter_rows: str | None = None) -> list:
    cond = {"populated_from": "pht000001", "slot_derivations": {"condition_status": {"expr": expr}}}
    if filter_rows:
        cond["filter_rows"] = filter_rows
    ctx = vmc.ValidationContext(required_slots={"Condition": {"condition_status"}})
    f = vmc.validate_class_derivations({"Condition": cond}, 0, "x.yaml", ctx)
    return sorted((x.check, x.severity) for x in f if x.check in ("2.4", "2.12"))


def test_case_gap_is_not_a_24_finding():
    """2.4 cannot see filter_rows; its structural WARNING contradicted 2.12 on correct blocks."""
    assert _required_case("case(({phv00000001} == 1, 'PRESENT'))",
                          "{phv00000001} == 1") == []
    assert _required_case("case(({phv00000001} == 1, 'PRESENT'), (True, None))",
                          "{phv00000001} == 1") == []


def test_case_gap_a_row_can_reach_is_a_212_error():
    pytest.importorskip("linkml_map")
    assert _required_case("case(({phv00000001} == 1, 'PRESENT'))") == [("2.12", "ERROR")]
    assert _required_case("case(({phv00000001} == 1, 'PRESENT'), (True, None))") == [
        ("2.12", "ERROR")]


def test_case_gap_closed_by_filter_rows_is_clean():
    """CHS asthma b0's shape: the filter admits only codes an arm maps."""
    pytest.importorskip("linkml_map")
    assert _required_case(
        "case(({phv00000001} == 0, 'ABSENT'), ({phv00000001} == 9, 'UNKNOWN'), "
        "({phv00000001} == 1, 'PRESENT'))",
        "{phv00000001} == 0 or {phv00000001} == 1 or {phv00000001} == 9") == []
