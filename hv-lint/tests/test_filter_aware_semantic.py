"""Rules 3.9, 3.17 and 3.18 read a code the way linkml-map 0.6.1 does (#894).

* A code the enclosing ``filter_rows`` certainly rejects emits no record: 3.9 says so instead of
  "emit no value", grades it by its label, and leaves it out of the share denominator; 3.17 and
  3.18 have no polarity to judge on it. A filter that cannot be read admits the code.
* ``missing_values`` nulls a code before mapping; ``value_if_unmapped`` gives an unmapped code the
  fallback instead of null.
* 3.9's slot escalation counts each code's rows without re-parsing its own message, so a code
  holding an apostrophe still counts.
* Status slots nested inside a nested class are seen by 3.17.

Every test drives the real rule function on a minimal synthetic block, with a control showing
the finding still fires where it should.

Run: python -m pytest hv-lint/tests/test_filter_aware_semantic.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT))
sys.path.insert(0, str(HVLINT / "phase-3"))
import check_status_semantic as css  # noqa: E402
import validate_semantic as vs  # noqa: E402

PHV, PHT = "phv00000001", "pht000001"


def _block(mappings, filter_rows=None, slot="condition_status", cls="Condition", **extra):
    cls_def = {"populated_from": PHT, "slot_derivations": {
        slot: {"populated_from": PHV, "value_mappings": mappings, **extra}}}
    if filter_rows is not None:
        cls_def["filter_rows"] = filter_rows
    return {"class_derivations": {cls: cls_def}}


def _detail(codes, description="EVER HAD A STROKE"):
    idx = vs.DetailIndex()
    idx.records[PHV] = vs.PhvDetail("X", PHT, "encoded value", None, description, codes)
    return idx


def _39(block, counts, codes=None, description="EVER HAD A STROKE"):
    detail = _detail(codes, description)
    stats = {PHV: css.PhvStats(sum(counts.values()), dict(counts))}
    f = vs.check_value_mappings_completeness(
        block, 0, "X-ingest/x.yaml", detail, stats, css.DetailIndex.from_records(detail.records))
    return [x for x in f if x.check == "3.9"]


YN = {"Y": "Yes", "N": "No", "U": "Unknown"}
ONLY_Y = "str({phv00000001}) in ['Y']"


# -- 3.9: codes the filter excludes ---------------------------------------------------------------

def test_39_filter_excluded_clean_no_on_status_is_a_warning_not_a_drop():
    f = _39(_block({"Y": "PRESENT"}, ONLY_Y), {"Y": 100, "N": 900}, YN)
    assert [x.severity for x in f] == ["WARNING"]
    assert f[0].message == (
        "value_mappings on Condition.condition_status (phv00000001): filter_rows excludes "
        "observed value 'N' (\"No\"): 900 rows emit no record; ABSENT for these rows may be lost")


def test_39_control_without_the_filter_the_no_is_still_an_error_drop():
    f = _39(_block({"Y": "PRESENT"}), {"Y": 100, "N": 900}, YN)
    assert [x.severity for x in f] == ["ERROR"] and "emit no value" in f[0].message


def test_39_filter_excluded_non_answers_are_info():
    codes = {"Y": "Yes", "N": "No/Not reported", "U": "Unknown"}
    f = _39(_block({"Y": "PRESENT"}, ONLY_Y), {"Y": 100, "N": 900, "U": 50}, codes)
    assert sorted((x.severity, x.message.split("'")[1]) for x in f) == [
        ("INFO", "N"), ("INFO", "U")]
    assert all("emit no record" in x.message for x in f)


def test_39_filter_excluded_unlabelled_code_is_a_curator_question_only_when_others_are_labelled():
    labelled = _39(_block({"Y": "PRESENT"}, ONLY_Y), {"Y": 100, "7": 3}, YN)
    assert [(x.severity, "'7'" in x.message) for x in labelled] == [("WARNING", True)]
    unlabelled = _39(_block({"Y": "PRESENT"}, ONLY_Y), {"Y": 100, "7": 3}, None)
    assert [x.severity for x in unlabelled] == ["INFO"]


def test_39_follow_up_wording_alone_does_not_exempt_a_filter_excluded_no():
    """Only a follow-up ``detect_followup`` confirms exempts the "No" (D1): a question worded
    "hospitalized for" but asked of everyone has a "No" that is a real ABSENT."""
    f = _39(_block({"Y": "PRESENT"}, ONLY_Y), {"Y": 100, "N": 900}, YN,
            description="HOSPITALIZED SINCE LAST EXAM FOR STROKE")
    assert [x.severity for x in f] == ["WARNING"] and "ABSENT for these rows" in f[0].message


def _39_followup(slot, filter_rows):
    """3.9 on the MIHOSP59 follow-up (``YR10``), whose "No" a sibling's count confirms."""
    detail = vs.DetailIndex()
    for phv, rec in YR10.items():
        detail.records[phv] = vs.PhvDetail(rec.name, rec.pht, "encoded value", None,
                                           rec.description, rec.codes)
    cls_def = {"populated_from": "pht001474", "filter_rows": filter_rows, "slot_derivations": {
        slot: {"populated_from": FOLLOW, "value_mappings": {"1": "PRESENT"}}}}
    block = {"class_derivations": {"Condition": cls_def}}
    return vs.check_value_mappings_completeness(
        block, 0, "X-ingest/x.yaml", detail, YR10_STATS,
        css.DetailIndex.from_records(detail.records))


def test_39_confirmed_follow_up_no_excluded_by_the_filter_is_not_reported():
    assert css.detect_followup(FOLLOW, css.DetailIndex.from_records(YR10), YR10_STATS)
    assert _39_followup("condition_status", "str({phv00101487}) == '1'") == []


def test_39_confirmed_follow_up_no_on_exposure_status_is_still_a_lost_absent():
    """A drug or procedure follow-up's "No" is a true ABSENT (3.18's rule), so excluding it
    loses ABSENT whatever the follow-up evidence."""
    f = _39_followup("exposure_status", "str({phv00101487}) == '1'")
    assert [(x.severity, "'0'" in x.message) for x in f] == [("WARNING", True)]


def test_39_filter_excluded_no_on_a_non_status_slot_is_info():
    f = _39(_block({"Y": "x"}, ONLY_Y, slot="value_enum", cls="Observation"),
            {"Y": 100, "N": 900}, YN)
    assert [x.severity for x in f] == ["INFO"]


def test_39_unreadable_filter_admits_the_code_and_keeps_the_error():
    """``{other}`` is not bound, so the filter cannot be decided for 'N': fail safe."""
    f = _39(_block({"Y": "PRESENT"}, "str({phv00000001}) in ['Y'] or {phv00000009} == '1'"),
            {"Y": 100, "N": 900}, YN)
    assert [x.severity for x in f] == ["ERROR"] and "emit no value" in f[0].message


def test_39_nested_class_filter_is_read():
    inner = {"Condition": {"populated_from": PHT, "filter_rows": ONLY_Y, "slot_derivations": {
        "condition_status": {"populated_from": PHV, "value_mappings": {"Y": "PRESENT"}}}}}
    block = {"class_derivations": {"ObservationSet": {"populated_from": PHT, "slot_derivations": {
        "observations": {"class_derivations": [inner]}}}}}
    f = _39(block, {"Y": 100, "N": 900}, YN)
    assert [x.severity for x in f] == ["WARNING"] and "filter_rows excludes" in f[0].message


def test_39_share_denominator_is_the_rows_the_filter_admits():
    codes = {"Y": "Yes", "N": "No", "9": "Other"}
    f = _39(_block({"Y": "PRESENT"}, "str({phv00000001}) in ['Y', '9']"),
            {"Y": 100, "9": 60, "N": 900}, codes)
    drop = next(x for x in f if "'9'" in x.message)
    assert drop.severity == "WARNING" and "60 of 160 rows (38%)" in drop.message
    # Control: with no filter the denominator holds every row, and 60 of 1,060 is INFO.
    f = _39(_block({"Y": "PRESENT", "N": "ABSENT"}), {"Y": 100, "9": 60, "N": 900}, codes)
    assert [(x.severity, "60 of 1,060" in x.message) for x in f] == [("INFO", True)]


# -- 3.9: missing_values and value_if_unmapped ---------------------------------------------------

def test_39_missing_values_code_is_not_a_drop():
    codes = {"1": "Yes", "2": "No", "9": "Missing"}
    f = _39(_block({"1": "PRESENT", "2": "ABSENT"}, missing_values=["9"]),
            {"1": 10, "2": 10, "9": 80}, codes)
    assert f == []
    # Control: the same code, not listed, is dropped.
    f = _39(_block({"1": "PRESENT", "2": "ABSENT"}), {"1": 10, "2": 10, "9": 80}, codes)
    assert [x.severity for x in f] == ["INFO"] and "'9'" in f[0].message


def test_39_missing_values_discarding_a_real_answer_is_a_warning():
    codes = {"1": "Yes", "2": "No", "0": "0"}
    f = _39(_block({"1": "PRESENT", "2": "ABSENT"}, missing_values=["2", "0"],
                   value_if_missing="UNKNOWN"), {"1": 10, "2": 10, "0": 5}, codes)
    assert sorted((x.severity, x.message.split("'")[1]) for x in f) == [
        ("WARNING", "0"), ("WARNING", "2")]
    assert all("value_if_missing 'UNKNOWN'" in x.message and "missing_values" in x.message
               for x in f)


def test_39_scalar_missing_values_is_one_code_as_linkml_map_wraps_it():
    """linkml-map's ``coerce_missing_values`` wraps a scalar in a one-item list: ``-9`` nulls
    ``'-9'`` (no crash on an int), and ``'10'`` nulls ``'10'``, not ``'1'`` and ``'0'``."""
    codes = {"1": "Yes", "0": "No", "-9": "Missing", "10": "Other"}
    counts = {"1": 40, "0": 60, "-9": 30, "10": 5}
    mapped = {"1": "PRESENT", "0": "ABSENT", "10": "UNKNOWN"}
    assert _39(_block(mapped, missing_values=-9), counts, codes) == []
    assert _39(_block(mapped, missing_values="-9"), counts, codes) == []
    f = _39(_block(mapped, missing_values="10"), counts, codes)
    by_code = {x.message.split("'")[1]: x.message for x in f}
    assert sorted(by_code) == ["-9", "10"], list(by_code.values())
    assert "missing_values" in by_code["10"] and "missing_values" not in by_code["-9"]


def test_39_value_if_unmapped_substantive_answer_keeps_the_tier():
    codes = {"0": "Rarely or none of the time", "1": "Some", "2": "Most"}
    f = _39(_block({"1": "a", "2": "b"}, slot="value", cls="QuestionnaireResponseValue",
                   value_if_unmapped="Unknown"), {"0": 600, "1": 300, "2": 100}, codes)
    assert [x.severity for x in f] == ["WARNING"]
    assert ("maps observed value '0' (\"Rarely or none of the time\") to value_if_unmapped "
            "'Unknown': 600 of 1,000 rows") in f[0].message
    assert "emit no value" not in f[0].message


def test_39_value_if_unmapped_status_for_a_dont_know_is_an_error():
    codes = {"Y": "Yes", "N": "No", "9": "Don't know"}
    f = _39(_block({"Y": "PRESENT", "N": "ABSENT"}, value_if_unmapped="ABSENT"),
            {"Y": 10, "N": 10, "9": 1}, codes)
    assert [x.severity for x in f] == ["ERROR"] and "value_if_unmapped 'ABSENT'" in f[0].message
    # Control: a non-answer fallback for the same don't-know is fine.
    f = _39(_block({"Y": "PRESENT", "N": "ABSENT"}, value_if_unmapped="UNKNOWN"),
            {"Y": 10, "N": 10, "9": 1}, codes)
    assert [x.severity for x in f] == ["INFO"]


# -- 3.9: the shared label classifier ------------------------------------------------------------

def test_39_observed_text_with_a_code_echo_is_read_as_its_label():
    f = _39(_block({"1. Yes": "a", "2. No": "b"}, slot="value_concept", cls="Quantity"),
            {"1. Yes": 50, "2. No": 30, "3. Do not know": 20})
    assert [(x.severity, "likely intentional skip" in x.message) for x in f] == [("INFO", True)]


def test_39_race_label_containing_na_is_not_a_skip():
    """An unanchored ``N/?A`` matched "American Indian or Alaska Native"."""
    codes = {"1": "White", "2": "American Indian or Alaska Native"}
    f = _39(_block({"1": "WHITE"}, slot="race", cls="Demography"), {"1": 50, "2": 50}, codes)
    assert [x.severity for x in f] == ["ERROR"] and "possible data loss" in f[0].message


def test_39_slot_escalation_counts_a_code_holding_an_apostrophe():
    block = _block({"0": "ABSENT", "1": "PRESENT"})
    f = _39(block, {"0": 500, "1": 500, "x'y": 45, "7": 40, "8": 40})   # 4% each, 11% in all
    raised = [x for x in f if x.severity == "WARNING"]
    assert len(raised) == 1 and "'x'y'" in raised[0].message
    assert "125 of 1,125 rows (11%) are lost" in raised[0].message


# -- 3.17 / 3.18 -----------------------------------------------------------------------------------

def _status_idx(codes, description="EVER HAD A STROKE", phv=PHV, name="X"):
    return css.DetailIndex.from_records({phv: SimpleNamespace(
        name=name, pht=PHT, type="encoded", description=description, codes=codes)})


def test_317_skips_a_code_the_filter_rejects():
    codes = {"0": "No", "1": "Yes"}
    block = _block({"0": "PRESENT", "1": "PRESENT"}, "str({phv00000001}) == '1'")
    assert css.check_status_polarity(block, 0, "x.yaml", _status_idx(codes), None) == []
    # Control: with no filter the "No" -> PRESENT is an error.
    f = css.check_status_polarity(_block({"0": "PRESENT", "1": "PRESENT"}), 0, "x.yaml",
                                  _status_idx(codes), None)
    assert [(x.check, x.severity) for x in f] == [("3.17", "ERROR")]


def test_317_unreadable_filter_keeps_the_finding():
    codes = {"0": "No", "1": "Yes"}
    block = _block({"0": "PRESENT", "1": "PRESENT"}, "some_function({phv00000001})")
    f = css.check_status_polarity(block, 0, "x.yaml", _status_idx(codes), None)
    assert [(x.check, x.severity) for x in f] == [("3.17", "ERROR")]


def test_317_sees_a_status_slot_inside_a_nested_class():
    codes = {"0": "No", "1": "Yes"}
    inner = {"Condition": {"populated_from": PHT, "slot_derivations": {
        "condition_status": {"populated_from": PHV,
                             "value_mappings": {"0": "PRESENT", "1": "PRESENT"}}}}}
    block = {"class_derivations": {"Person": {"populated_from": PHT, "slot_derivations": {
        "conditions": {"class_derivations": [inner]}}}}}
    f = css.check_status_polarity(block, 0, "x.yaml", _status_idx(codes), None)
    assert [(x.check, x.severity) for x in f] == [("3.17", "ERROR")]
    assert [s[:2] for s in css.iter_status_mappings(block)] == [("Condition", "condition_status")]


SCREEN, FOLLOW = "phv00101485", "phv00101487"
YR10 = {
    SCREEN: SimpleNamespace(name="NEWMI59", pht="pht001474", type="encoded",
                            description="NEW MYOCARDIAL INFARCTION",
                            codes={"0": "NO", "1": "YES", "9": "DON'T KNOW"}),
    FOLLOW: SimpleNamespace(name="MIHOSP59", pht="pht001474", type="encoded",
                            description="HOSPITALIZED FOR MI",
                            codes={"0": "NO", "1": "YES", "9": "DON'T KNOW"}),
}
YR10_STATS = {SCREEN: css.PhvStats(3843, {"0": 3805, "1": 38}),
              FOLLOW: css.PhvStats(38, {"1": 37, "0": 1})}


def _followup_block(filter_rows=None):
    cls_def = {"populated_from": "pht001474", "slot_derivations": {"condition_status": {
        "populated_from": FOLLOW, "value_mappings": {"0": "ABSENT", "1": "PRESENT"}}}}
    if filter_rows:
        cls_def["filter_rows"] = filter_rows
    return {"class_derivations": {"Condition": cls_def}}


def test_318_skips_an_absent_code_the_filter_rejects():
    idx = css.DetailIndex.from_records(YR10)
    f = css.check_followup_absent(_followup_block("str({phv00101487}) in ['1']"), 0, "x.yaml",
                                  idx, YR10_STATS)
    assert f == []
    # Control: with no filter the follow-up "No" -> ABSENT is reported.
    f = css.check_followup_absent(_followup_block(), 0, "x.yaml", idx, YR10_STATS)
    assert [(x.check, x.severity) for x in f] == [("3.18", "ERROR")]


def test_classify_label_delegates_to_the_shared_classifier():
    assert css.classify_label("3. Do not know", "3") is None
    assert css.classify_label("2. No", "2") == "negative"
    assert css.classify_label("No/Not reported") is None
    assert css.classify_label("American Indian or Alaska Native") is None
