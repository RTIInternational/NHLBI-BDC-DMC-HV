"""The shared three-valued filter evaluation (``_expr.holds`` / ``filter_admits``) and the shared
label classifier (``_labels``): the two helpers rules 3.9, 3.17, 3.18, 5.2, 5.8 and 1.12 read.

The filter evaluation is checked against linkml-map's own evaluator: for every filter and
code below, under every way the loader may type the column, a definite answer from ``holds``
must equal linkml-map's. None ("cannot tell") is always allowed; a wrong definite answer is not.

Run: python -m pytest hv-lint/tests/test_shared_eval.py
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _expr  # noqa: E402
import _labels  # noqa: E402

FILTERS = [
    "{x} == 1", "{x} == '1'", "{x} == 1.0", "{x} != 1", "{x} == 'Y'",
    "str({x}) in ['1', '2']", "str({x}) == 'Y'", "str({x}) in ['Y']",
    "{x} in [1, 2]", "{x} in ['1', '2']", "int({x}) in (1, 2)", "float({x}) > 1.5",
    "{x} > 2", "{x} <= 2", "not {x} == 1", "{x} is None", "{x} is not None",
    "{x} == 'Y' and {y} == 2", "{x} == 'Y' or {y} == 2",
    "({x} == 1 and {y} == 1) or ({x} == 1 and {y} == 0)",
    # right-hand forms linkml-map does not compare element by element: a string after `in` is
    # a substring test, a set literal raises, `== (1,)` compares with the tuple itself
    "{x} in '12'", "{x} not in '12'", "str({x}) in ('1')", "str({x}) in 'Y'",
    "{x} in {'1', '2'}", "{x} in {1, 2}", "{x} == (1,)", "{x} == ('1',)", "{x} == [1]",
    "{x} != ('1',)", "str({x}) == ['Y']", "{x} not in ('1', '2')", "{x} not in ['1', '2']",
]
CODES = ["1", "2", "3", "Y", "N", "1.0", "Z", "7"]
OTHER = [None, 0, 1, 2, "2"]


def _readings(code):
    out = [code]
    for t in (int, float):
        try:
            out.append(t(code))
            break
        except ValueError:
            continue
    return out


def test_definite_answers_agree_with_linkml_map():
    eval_utils = pytest.importorskip("linkml_map.utils.eval_utils")
    wrong = []
    for f in FILTERS:
        for code in CODES:
            mine = _expr.filter_admits(f, {"x": code})
            if mine is None:
                continue
            for value in _readings(code):
                for y in OTHER:
                    try:
                        truth = eval_utils.eval_expr_with_mapping(f, {"x": value, "y": y})
                    except Exception:  # noqa: BLE001 - a raise is a row error; skip it
                        continue
                    if bool(truth) != mine:
                        wrong.append((f, code, value, y, truth, mine))
    assert wrong == []


@pytest.mark.parametrize("flt, bindings, expected", [
    # the 3.9 case: a positive-only filter certainly rejects the other codes
    ("str({phv1}) in ['Y']", {"phv1": "N"}, False),
    ("str({phv1}) in ['Y']", {"phv1": "Y"}, True),
    # one False conjunct decides an `and` without the other variable
    ("{phv1} == 'Y' and {phv2} == '2'", {"phv1": "N"}, False),
    ("{phv1} == 'Y' and {phv2} == '2'", {"phv1": "Y"}, None),
    # every disjunct False decides an `or`; the 5.2 hypert_trt shape
    ("({a} == 1 and {b} == 1) or ({a} == 1 and {b} == 0)", {"a": "7"}, False),
    ("({a} == 1 and {b} == 1) or ({a} == 1 and {b} == 0)", {"a": "1"}, None),
    # no filter admits everything; an unreadable one is unknown
    (None, {"phv1": "N"}, True),
    ("len({phv1}) > 2", {"phv1": "N"}, None),
    # a bare `in` on a numeric code depends on how the column is typed
    ("{x} in [1, 2]", {"x": "1"}, None),
    ("{x} in [1, 2]", {"x": "Y"}, False),
    # `in` takes only a tuple or list; every other operator only one constant
    ("{x} in '12'", {"x": "1"}, None),
    ("str({x}) in ('1')", {"x": "Y"}, None),
    ("{x} in {'1', '2'}", {"x": "1"}, None),
    ("{x} == (1,)", {"x": "1"}, None),
    ("{x} == ['1']", {"x": "Y"}, None),
    ("str({x}) in ('Y',)", {"x": "Y"}, True),
    ("str({x}) not in ['Y']", {"x": "N"}, True),
])
def test_filter_admits(flt, bindings, expected):
    assert _expr.filter_admits(flt, bindings) is expected


@pytest.mark.parametrize("expr", [
    "case(({phv00120947} != None, '{USD}'))",
    'case(({pht000001.phv00000001} != None, "{USD}"))',
])
def test_a_brace_inside_a_string_literal_is_not_a_ref(expr):
    assert _expr.case_result_literals(expr) == ["{USD}"]
    eval_utils = pytest.importorskip("linkml_map.utils.eval_utils")
    assert eval_utils.eval_expr(expr.replace("pht000001.", ""), phv00120947=1,
                                phv00000001=1) == "{USD}"


@pytest.mark.parametrize("label, code, kind", [
    ("Don't know", "", "unknown"),
    ("3. Do not know", "3", "unknown"),
    ("Refused", "", "unknown"),
    ("Decline to answer", "", "unknown"),
    ("Missing", "", "missing"),
    ("Not applicable", "", "missing"),
    ("N/A", "", "missing"),
    ("No/Not reported", "", "missing"),
    ("No/Not Recorded", "", "missing"),
    ("Missing response / cannot be determined / no visit", "", "missing"),
    ("Possible", "", "hedged"),
    ("Yes, but not now", "", "hedged"),
    ("No/Yes", "", "hedged"),
    ("No", "", "negative"),
    ("2 = No", "2", "negative"),
    ("Never", "", "negative"),
    ("Yes", "", "affirmative"),
    ("1: Yes", "1", "affirmative"),
    # labels the old unanchored N/?A pattern took for a skip
    ("American Indian or Alaska Native", "", None),
    ("Native Hawaiian or Other Pacific Islander", "", None),
    ("Angina", "", None),
    ("Unstable angina", "", None),
    ("Financial strain", "", None),
    ("White", "", None),
    # a non-answer word that qualifies an answer is a detail, not the answer
    ("Yes, age unknown", "", "affirmative"),
    ("Yes, Don't know age", "", "affirmative"),
    ("TOOK, TIME NOT RECORDED", "", "affirmative"),
    ("Present but onset unknown", "", "affirmative"),
    ("Yes, skipped doses", "", "affirmative"),
    ("ASTHMA, AGE OF ONSET UNKNOWN", "", None),
    ("HEART DISEASE OF OTHER OR UNKNOWN ETIOLOGY", "", None),
    ("ISCHEMIC STROKE OF UNKNOWN CAUSE", "", None),
    ("Definite MI, date not available", "", None),
    ("AS A CHILD (AGE UNKNOWN)", "", None),
    ("Possible MI, date unknown", "", "hedged"),
    # ... but a non-answer offered as an alternative is still one (D2)
    ("No/Unknown", "", "unknown"),
    ("No/DK", "", "unknown"),
    ("Fully paced or Unknown", "", "unknown"),
    ("Fully paced, unknown", "", "unknown"),
    ("Fully paced, Complete LBBB or Unknown", "", "unknown"),
    ("No, meets no referral criteria, or unknown if meets referral criteria", "", "unknown"),
    ("Eye absent, or gonioscopy not done", "", "missing"),
    ("Yes/Unknown or refused", "", "unknown"),
    ("Invalid data or other (missing data)", "", "missing"),
    ("No best FEV selected (PFV46 is not equal to 1) and FEV1 cannot be determined", "",
     "missing"),
    ("Unknown or Form A not administered", "", "unknown"),
    ("Participant refused", "", "unknown"),
    ("Exam not done", "", "missing"),
    # can't-recall and unstated answers are unknown, never a clean No
    ("Do not remember", "", "unknown"),
    ("Don't remember", "", "unknown"),
    ("Not known", "", "unknown"),
    ("Not stated", "", "unknown"),
    ("Not specified", "", "unknown"),
    ("Indeterminate", "", "unknown"),
    ("Indeterminate atrial rhythm", "", None),
])
def test_label_kinds(label, code, kind):
    assert _labels.classify(label, code) == kind


def test_a_qualified_answer_is_not_a_non_answer():
    for label in ("Yes, age unknown", "ASTHMA, AGE OF ONSET UNKNOWN", "Yes, skipped doses",
                  "TOOK, TIME NOT RECORDED", "ISCHEMIC STROKE OF UNKNOWN CAUSE"):
        assert not _labels.is_non_answer(label), label
    assert _labels.is_non_answer("No/Unknown") and _labels.is_non_answer("Do not remember")


def test_non_answer_is_unknown_or_missing():
    assert _labels.is_non_answer("Refused")
    assert _labels.is_non_answer("No/Not reported")
    assert not _labels.is_non_answer("Possible")        # hedged: an answer, judged by share
    assert not _labels.is_non_answer("No")
    assert not _labels.is_non_answer("American Indian or Alaska Native")
