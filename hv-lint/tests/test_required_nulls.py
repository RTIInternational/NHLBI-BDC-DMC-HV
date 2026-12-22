"""Check 2.12: a required slot that can come out null on a row the block emits.

Each case is a block shape that was on main before the filter_rows work and emitted
records failing BDC-HM validation, or the fixed shape that replaced it.

Run: python -m pytest hv-lint/tests/test_required_nulls.py
"""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _required_nulls import find_issues, find_null_required  # noqa: E402

VALIDATOR = Path(__file__).resolve().parent.parent / "phase-2" / "validate_model_conformance.py"
REQUIRED = {"Person": [], "CauseOfDeath": ["cause", "order"], "Condition": ["condition_status"],
            "MeasurementObservation": [], "Quantity": []}

STATUS = {"populated_from": "phv1", "value_mappings": {"0": "ABSENT", "1": "PRESENT"}}
CASE = "case(({phv1} == 5, 'HISTORICAL'), ({phv2} == 2, 'PRESENT'))"


def slots(class_def, required=("condition_status", "condition_concept")):
    return [s for s, _ in find_null_required(class_def, list(required))]


def block(filter_rows=None, **slot_derivations):
    cd = {"populated_from": "pht1", "slot_derivations": slot_derivations}
    if filter_rows:
        cd["filter_rows"] = filter_rows
    return cd


def test_mapped_status_with_no_filter_is_flagged():
    assert slots(block(condition_status=STATUS)) == ["condition_status"]


def test_mapped_status_with_matching_allow_list_is_clean():
    assert slots(block("str({phv1}) in ['0', '1']", condition_status=STATUS)) == []


def test_allow_list_wider_than_the_mapping_is_flagged():
    assert slots(block("str({phv1}) in ['0', '1', '9']", condition_status=STATUS)) == ["condition_status"]


def test_not_blank_filter_still_lets_an_unmapped_code_through():
    assert slots(block("{phv1} != None", condition_status=STATUS)) == ["condition_status"]


def test_fallbacks_for_missing_and_unmapped_are_clean():
    sd = dict(STATUS, value_if_missing="UNKNOWN", value_if_unmapped="UNKNOWN")
    assert slots(block(condition_status=sd)) == []


def test_fallback_for_missing_only_leaves_unmapped_codes():
    assert slots(block(condition_status=dict(STATUS, value_if_missing="UNKNOWN"))) == ["condition_status"]


def test_case_with_no_catch_all_is_flagged():
    assert slots(block(condition_status={"expr": CASE})) == ["condition_status"]


def test_case_with_a_filter_of_its_own_conditions_is_clean():
    assert slots(block("{phv1} == 5 or {phv2} == 2", condition_status={"expr": CASE})) == []


def test_case_with_a_real_catch_all_is_clean():
    expr = "case(({phv1} == 0, 'ABSENT'), (True, 'PRESENT'))"
    assert slots(block(condition_status={"expr": expr})) == []


def test_case_whose_catch_all_is_none_is_flagged():
    expr = "case(({phv1} == 0, 'ABSENT'), (True, None))"
    assert slots(block(condition_status={"expr": expr})) == ["condition_status"]


def test_conditional_expression_is_flagged_until_filtered():
    sd = {"expr": "None if str({phv1}).strip() == 'M' else 'PRESENT'"}
    assert slots(block(condition_status=sd)) == ["condition_status"]
    assert slots(block("{phv1} != None and str({phv1}).strip() != 'M'", condition_status=sd)) == []


def test_concept_from_a_second_variable_is_flagged_even_when_status_is_filtered():
    concept = {"expr": "case(({phv2} == 1, 'RxCUI:1'), ({phv2} == 2, 'RxCUI:2'))"}
    cd = block("str({phv1}) in ['0', '1']", condition_status=STATUS, condition_concept=concept)
    assert slots(cd) == ["condition_concept"]
    cd["filter_rows"] = "(str({phv1}) in ['0', '1']) and ({phv2} == 1 or {phv2} == 2)"
    assert slots(cd) == []


def test_interval_absent_filter_with_arithmetic_is_clean():
    status = {"populated_from": "phv1", "value_mappings": {"N": "ABSENT", "Y": "PRESENT"}}
    flt = "str({phv1}) == 'Y' or (str({phv1}) == 'N' and ({phv2} * 365) != None)"
    assert slots(block(flt, condition_status=status)) == []


def test_joined_column_is_handled():
    sd = {"expr": "case(({pht9.phv2} == 1, 'PRESENT'))"}
    assert slots(block(condition_status=sd)) == ["condition_status"]
    assert slots(block("{pht9.phv2} == 1", condition_status=sd)) == []


def test_constant_and_unmodelled_expressions_are_not_judged():
    cd = block(
        condition_status={"value": "PRESENT"},
        condition_concept={"expr": 'uuid5("https://example.org", str({phv1}))'},
    )
    assert slots(cd) == []


def test_example_row_names_the_source_variable():
    (slot, example), = find_null_required(block(condition_status=STATUS), ["condition_status"])
    assert slot == "condition_status" and "phv1" in example


# -- linkml-map's evaluator: coercion, null handling, eager case() --------------------


def test_text_allow_list_with_a_numeric_comparison_is_clean():
    # linkml-map compares "0" with 0 as equal, so this filter does cover the case()
    sd = {"expr": "case(({phv1} == 0, 'ABSENT'), ({phv1} == 1, 'PRESENT'))"}
    assert slots(block("str({phv1}) in ['0', '1']", condition_status=sd)) == []


def test_ordering_comparison_on_a_blank_gives_null_not_a_skipped_row():
    sd = {"expr": "case(({phv1} >= 1, 'PRESENT'))"}
    assert slots(block(condition_status=sd)) == ["condition_status"]


def test_mapping_key_whose_value_is_null_counts_as_null():
    sd = {"populated_from": "phv1", "value_mappings": {"0": "ABSENT", "1": None}}
    assert slots(block("str({phv1}) in ['0', '1']", condition_status=sd)) == ["condition_status"]


def issues(class_name, class_def):
    return [(i.kind, i.path + i.class_name + "." + i.slot, i.stray_only) for i in find_issues(class_name, class_def, REQUIRED)]


def test_raise_on_a_value_the_spec_names_is_reported():
    # CARDIA carotid_plaque before its fix: case() evaluates every arm, so float('M') raises
    sd = {"expr": "case((str({phv1}) == 'M', 'UNKNOWN'), (float({phv1}) == 0, 'ABSENT'), (True, 'PRESENT'))"}
    assert ("raises", "Condition.condition_status", False) in issues("Condition", block(condition_status=sd))


def test_raise_on_a_stray_value_only_is_marked_stray():
    sd = {"expr": "case((float({phv1}) == 0, 'ABSENT'), (True, 'PRESENT'))"}
    found = issues("Condition", block("{phv1} != None", condition_status=sd))
    assert found == [("raises", "Condition.condition_status", True)]


def test_filter_no_invented_row_passes_is_reported_as_not_evaluated():
    found = issues("Condition", block("{phv1} == 1 and {phv1} == 2", condition_status=STATUS))
    assert found == [("not_evaluated", "Condition.filter_rows", False)]


def test_threshold_filter_gets_a_row_that_passes():
    # 150 passes "{phv1} > 100"; without a value past the literal the block went unchecked
    sd = {"expr": "case(({phv1} == 101, 'PRESENT'))"}
    found = issues("Condition", block("{phv1} > 100", condition_status=sd))
    assert ("null", "Condition.condition_status", False) in found
    assert not any(kind == "not_evaluated" for kind, _, _ in found)


def test_raise_in_an_optional_top_level_slot_is_reported():
    age = {"expr": "case((str({phv1}) == 'M', None), (True, float({phv1}) * 365))"}
    found = issues("Condition", block("str({phv1}) in ['0', '1', 'M']", condition_status=STATUS, age_at_condition_start=age))
    assert ("raises", "Condition.age_at_condition_start", False) in found


def test_null_in_an_optional_top_level_slot_is_not_reported():
    age = {"expr": "case(({phv1} == 1, 3650))"}
    assert issues("Condition", block("str({phv1}) in ['0', '1']", condition_status=STATUS, age_at_condition_start=age)) == []


def test_joined_column_in_populated_from_is_read():
    sd = {"populated_from": "pht2.phv2", "value_mappings": {"0": "ABSENT", "1": "PRESENT"}}
    cd = {"populated_from": "pht1", "filter_rows": "str({pht2.phv2}) in ['0', '1']",
          "slot_derivations": {"condition_status": sd}}
    assert issues("Condition", cd) == []


# -- nested objects ---------------------------------------------------------------------


def person(cause_expr, order_expr):
    nested = {"CauseOfDeath": {"populated_from": "pht1", "slot_derivations": {
        "cause": {"expr": cause_expr}, "order": {"expr": order_expr}}}}
    return {"populated_from": "pht1", "joins": {"pht2": {"source_key": "id", "lookup_key": "id"}},
            "slot_derivations": {"identity": {"expr": "str({phv9})"},
                                 "cause_of_death": {"class_derivations": [nested]}}}


CAUSE = "case(({pht2.phv2} == 1, 'ICD10CM:C50'), ({pht2.phv2} == 2, 'ICD10CM:C56'), (True, None))"


def test_nested_object_with_order_but_no_cause_is_flagged():
    # WHI person.yaml before its fix: a death with an unmapped cause code kept its order
    found = issues("Person", person(CAUSE, "case(({pht2.phv1} == 1, 1), (True, None))"))
    assert ("null", "Person.cause_of_death -> CauseOfDeath.cause", False) in found


def test_nested_object_dropped_whole_is_clean():
    dead = "{pht2.phv1} == 1 and ({pht2.phv2} == 1 or {pht2.phv2} == 2)"
    cause = "case(({pht2.phv1} != 1, None), ({pht2.phv2} == 1, 'ICD10CM:C50'), ({pht2.phv2} == 2, 'ICD10CM:C56'), (True, None))"
    assert issues("Person", person(cause, f"case(({dead}, 1), (True, None))")) == []


def test_nested_filter_rows_drops_the_object():
    cd = {"populated_from": "pht1", "slot_derivations": {"value_quantity": {"class_derivations": [
        {"Quantity": {"populated_from": "pht1", "filter_rows": "is_numeric({phv1})",
                      "slot_derivations": {"value_decimal": {"expr": "{phv1}"}, "unit": {"value": "ng/mL"}}}}]}}}
    assert issues("MeasurementObservation", cd) == []


# -- the command line, as CI runs it ----------------------------------------------------

SCHEMA = """
id: https://example.org/t
name: t
prefixes: {linkml: https://w3id.org/linkml/}
imports: [linkml:types]
default_range: string
classes:
  Condition:
    attributes:
      condition_status: {required: true}
      condition_concept: {}
"""
SPEC = """
- class_derivations:
    Condition:
      populated_from: pht000001
%s      slot_derivations:
        condition_status:
          populated_from: phv00000001
          value_mappings: {'0': ABSENT, '1': PRESENT}
"""


def run_cli(tmp_path, filter_line, *extra):
    (tmp_path / "schema.yaml").write_text(SCHEMA)
    spec = tmp_path / "spec.yaml"
    spec.write_text(SPEC % filter_line)
    return subprocess.run(
        [sys.executable, str(VALIDATOR), "--bdchm-schema", str(tmp_path / "schema.yaml"), "--file", str(spec),
         "--check", "2.12", "--check", "2.4", "--fail-on", "error", *extra],
        capture_output=True, text=True,
    )


def test_cli_gate_fails_on_a_required_null(tmp_path):
    r = run_cli(tmp_path, "")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "[2.12]" in r.stdout


def test_cli_gate_passes_once_filtered(tmp_path):
    r = run_cli(tmp_path, "      filter_rows: \"str({phv00000001}) in ['0', '1']\"\n")
    assert r.returncode == 0, r.stdout + r.stderr


def test_cli_rejects_an_unknown_check_id(tmp_path):
    r = run_cli(tmp_path, "", "--check", "2.99")
    assert r.returncode == 2 and "unknown check ID" in r.stderr


# -- a slot with no source, and scalar missing_values ------------------------------------------


def test_slot_with_no_source_is_null_like_value_null():
    """linkml-map reads the same-name column for each body, and a dbGaP table has none."""
    for body in (None, {}, {"value": None}, {"expr": ""}, {"populated_from": ""},
                 {"missing_values": ["9"]}):
        assert slots(block(condition_status=body)) == ["condition_status"], body


def test_scalar_missing_values_is_one_code():
    """linkml-map wraps a scalar missing_values in a one-item list and compares str() of it."""
    for mv in (9, "9"):
        sd = {"populated_from": "phv1", "missing_values": mv, "value_if_missing": "ABSENT",
              "value_mappings": {"1": "PRESENT", "9": "PRESENT"}}
        # 9 is nulled and filled, never mapped; every other code maps or falls back to null
        assert slots(block("str({phv1}) in ['1', '9']", condition_status=sd)) == [], mv
    # a string is one code, not its characters: "19" does not null "1" or "9"
    sd = {"populated_from": "phv1", "missing_values": "19",
          "value_mappings": {"1": "PRESENT", "9": "ABSENT"}}
    assert slots(block("str({phv1}) in ['1', '9']", condition_status=sd)) == []
