"""The shared label classifier is conservative: only "unknown" and "missing" are non-answers.

Rules 3.9 and 3.15 may lower the severity of a dropped code only when its label records no
answer. A hedged label ("Yes, doubtful") is an answer and is judged by its row share. A hedging
word makes a label hedged only as the answer itself or after a yes/no opener; anywhere else it is
part of a category ("SOME COLLEGE BUT NO DEGREE"). A non-answer offered as the only qualifier of
an affirmative opener ("Yes, unknown") is a qualified Yes (hedged), not a clean Yes and not a
don't-know. "unknown" naming an attribute of an event that happened ("UNKNOWN STROKE TYPE") is
not a non-answer.

Each label is pinned, and each kind change is driven through the real rule (3.9, 3.17), with a
control showing the rule still fires where it should.

Run: python -m pytest hv-lint/tests/test_label_classifier.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-3"):
    sys.path.insert(0, str(HVLINT / sub))
import _labels  # noqa: E402
import check_status_semantic as css  # noqa: E402
import validate_semantic as vs  # noqa: E402

PHV, PHT = "phv00000001", "pht000001"


# -- the labels ------------------------------------------------------------------------------------

@pytest.mark.parametrize("label, kind", [
    # a hedging word inside a category is not a hedge
    ("SOME COLLEGE BUT NO DEGREE", None),
    ("High school, but no degree", None),
    ("Education Level = High school, but no degree", None),
    ("At least 1 hour, but less than 6 hours", None),
    ("COULD DO IT, BUT DON'T FOR OTHER REASON", None),
    ("Definite CVA at exam 1, but questionable type", None),
    ("DEFINITE NOW, DOUBTFUL FORMERLY", None),
    # ... but it is one as the answer itself, or after a yes/no opener
    ("Possible", "hedged"),
    ("MAYBE", "hedged"),
    ("Questionably present", "hedged"),
    ("Possible MI, date unknown", "hedged"),
    ("YES, DOUBTFUL", "hedged"),
    ("YES, MAYBE", "hedged"),
    ("Yes, but not now", "hedged"),
    ("YES (NOT NOW)", "hedged"),
    ("Present, but not in center", "hedged"),
    ("No, but not sure", "hedged"),
    ("Not per protocol, but acceptable", "hedged"),
    ("No/Yes", "hedged"),
    ("NOT PRESENT NOW, FORMERLY DEFINITE", "hedged"),
    # an affirmative opener whose only qualifier is a non-answer: a qualified Yes
    ("Yes, unknown", "hedged"),
    ("Yes, refused", "hedged"),
    ("YES, NOT CONFIRMED", "hedged"),
    ("YES - NOT CONFIRMED", "hedged"),
    ("YES, INDETERMINATE", "hedged"),
    ("yes, blank", "hedged"),
    ("Present, unknown", "hedged"),
    # ... an alternative offered with "/" or "or" is still a non-answer
    ("Yes/Unknown", "unknown"),
    ("Yes/Unknown or refused", "unknown"),
    ("No, unknown", "unknown"),
    # ... a non-answer that names a detail keeps the clean Yes
    ("Yes, age unknown", "affirmative"),
    ("Yes, Don't know age", "affirmative"),
    ("YES, UNKNOWN NUMBER OF OVARIES REMOVED", "affirmative"),
    ("Present but onset unknown", "affirmative"),
    ("Yes, filled in; otherwise blank", "affirmative"),
    # an event that happened, with an attribute unknown, is not a non-answer
    ("UNKNOWN STROKE TYPE", None),
    ("Unknown Cancer Site", None),
    ("Unknown Cardiovascular", None),
    ("HOSPITALIZED FOR UNKNOWN REASON (B WITH CODE 9 IN COL. 7)", None),
    ("TREATED FOR UNKNOWN REASON", None),
    ("TAKEN FOR AN UNKNOWN PERIOD", None),
    # ... while "unknown" as the answer, or offered with an alternative, still is
    ("Unknown", "unknown"),
    ("UNKNOWN (9)", "unknown"),
    ("Unknown or not applicable", "unknown"),
    ("UNKNOWN WHETHER SMOKES", "unknown"),
    ("Unknown, unknown hospitalization status", "unknown"),
    ("UNKNOWN FOR BOTH GCE AND LVH", "unknown"),
    # labels that record that no answer was collected
    ("DID NOT TAKE EXAM 2", "missing"),
    ("DID NOT TAKEN EXAM 2", "missing"),
    ("DID NOT RESPOND", "missing"),
    ("Did not attend Exam 1", "missing"),
    ("NOT FILLED IN", "missing"),
    ("Not filled in", "missing"),
    ("NO SHOW", "missing"),
    ("NOT ATTEMPTED", "missing"),
    ("NOT ATTEMPTED/DISABLED", "missing"),
    ("Not usable", "missing"),
    ("Not tested", "missing"),
    ("No photo", "missing"),
    ("No responses or contradictory answers", "missing"),
    ("Contradictory answers", "missing"),
    ("Not ascertainable", "missing"),
    ("Not obtainable", "missing"),
    # ... a word that only starts like one is not
    ("No photocoagulation treatment", "negative"),
    ("No", "negative"),
    ("Yes", "affirmative"),
])
def test_label_kind(label, kind):
    assert _labels.classify(label) == kind


def test_only_unknown_and_missing_are_non_answers():
    assert _labels.is_non_answer("Refused") and _labels.is_non_answer("DID NOT TAKE EXAM 2")
    for label in ("Possible", "YES, DOUBTFUL", "Yes, unknown", "SOME COLLEGE BUT NO DEGREE",
                  "UNKNOWN STROKE TYPE", "No", "Yes"):
        assert not _labels.is_non_answer(label), label


# -- through rule 3.9 ------------------------------------------------------------------------------

def _39(slot, cls, mappings, counts, codes):
    block = {"class_derivations": {cls: {"populated_from": PHT, "slot_derivations": {
        slot: {"populated_from": PHV, "value_mappings": mappings}}}}}
    idx = vs.DetailIndex()
    idx.records[PHV] = vs.PhvDetail("X", PHT, "encoded value", None, "X", codes)
    stats = {PHV: css.PhvStats(sum(counts.values()), dict(counts))}
    f = vs.check_value_mappings_completeness(
        block, 0, "X-ingest/x.yaml", idx, stats, css.DetailIndex.from_records(idx.records))
    return {x.message.split("'")[1]: (x.severity, x.message) for x in f if x.check == "3.9"}


EDU = {"1": "High school", "2": "College degree", "4": "SOME COLLEGE BUT NO DEGREE",
       "9": "Unknown"}


def test_39_a_category_holding_but_is_a_lost_category_not_a_skip():
    f = _39("value_enum", "Observation", {"1": "HS", "2": "COLLEGE"},
            {"1": 400, "2": 300, "4": 250, "9": 50}, EDU)
    sev, msg = f["4"]
    assert sev == "WARNING" and "possible data loss" in msg
    # Control: the don't-know beside it is still a likely-intentional skip.
    assert f["9"][0] == "INFO" and "likely intentional skip" in f["9"][1]


STROKE = {"0": "No", "1": "Hemorrhagic", "2": "Ischemic", "9": "UNKNOWN STROKE TYPE",
          "7": "DID NOT TAKE EXAM 2"}


def test_39_an_event_with_an_unknown_attribute_is_judged_by_its_share():
    f = _39("condition_status", "Condition", {"0": "ABSENT", "1": "PRESENT", "2": "PRESENT"},
            {"0": 600, "1": 100, "2": 100, "9": 150, "7": 50}, STROKE)
    sev, msg = f["9"]
    assert sev == "WARNING" and "possible data loss" in msg


def test_39_an_exam_not_taken_is_a_skip_not_a_lost_no():
    f = _39("condition_status", "Condition", {"0": "ABSENT", "1": "PRESENT", "2": "PRESENT"},
            {"0": 600, "1": 100, "2": 100, "9": 150, "7": 50}, STROKE)
    assert f["7"][0] == "INFO" and "likely intentional skip" in f["7"][1]
    # Control: a dropped clean No on the same slot keeps the status floor.
    g = _39("condition_status", "Condition", {"1": "PRESENT", "2": "PRESENT"},
            {"0": 600, "1": 100, "2": 100}, STROKE)
    assert g["0"][0] in ("WARNING", "ERROR")


# -- through rule 3.17a ----------------------------------------------------------------------------

def _317(mappings, codes):
    block = {"class_derivations": {"Condition": {"populated_from": PHT, "slot_derivations": {
        "condition_status": {"populated_from": PHV, "value_mappings": mappings}}}}}
    idx = css.DetailIndex.from_records({PHV: SimpleNamespace(
        name="X", pht=PHT, type="encoded", description="EVER HAD X", codes=codes)})
    return [(x.check, x.severity) for x in
            css.check_status_polarity(block, 0, "x.yaml", idx, None)]


def test_317_a_qualified_yes_is_not_judged_either_way():
    codes = {"0": "No", "1": "YES, NOT CONFIRMED", "2": "Yes"}
    # a qualified Yes is neither a clean Yes (ERROR -> ABSENT) nor a don't-know (ERROR -> PRESENT)
    assert _317({"0": "ABSENT", "1": "ABSENT", "2": "PRESENT"}, codes) == []
    assert _317({"0": "ABSENT", "1": "PRESENT", "2": "PRESENT"}, codes) == []
    # Control: a clean Yes mapped to ABSENT is still an ERROR.
    assert _317({"0": "ABSENT", "1": "PRESENT", "2": "ABSENT"}, codes) == [("3.17", "ERROR")]
