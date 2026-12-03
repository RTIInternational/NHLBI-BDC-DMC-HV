"""Check 2.12: a required slot that can come out null on a row the block emits.

Each case is a block shape that was on main before the filter_rows work and emitted
records failing BDC-HM validation, or the fixed shape that replaced it.

Run: python -m pytest hv-lint/tests/test_required_nulls.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _required_nulls import find_null_required  # noqa: E402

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
