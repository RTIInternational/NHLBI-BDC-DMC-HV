"""Phase 3 reads a value_mappings key one way, and grades a lost status answer by what it is.

* ``_value_keys.resolve_key`` is the one key-to-label resolver of rules 3.9, 3.11, 3.15, 3.17
  and 3.18: a key spelled as its label ('No', '1. Yes', as JHS releases them) is judged like its
  code.
* 3.9: on a status slot a dropped Yes is an ERROR and a dropped No a WARNING whatever its
  share, and a Yes nulled by ``missing_values`` is graded the same way; on a category slot a dropped documented category is a WARNING; a filter-excluded
  unlabelled N the data reads as No is a lost ABSENT.
* 3.17: a key whose meaning is don't-know or missing, mapped to PRESENT or HISTORICAL, is an
  ERROR.
* 3.15: a variable whose only declared codes are non-answers, with non-null rows and no coded
  value, is uncoded: its keys are not checked against the codes.
* A status slot is decided by its range (``_value_keys.STATUS_SLOTS``), so ``vital_status`` gets
  no status floor, no polarity check and no follow-up logic.
* A key's own text keeps any word it opens with ("NO-MI", "Yes - date unknown"); only a number,
  a single character or a declared code is stripped as a code echo.

Every test drives the real rule function on a minimal synthetic block, with a control.

Run: python -m pytest hv-lint/tests/test_phase3_keys_and_floors.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT))
sys.path.insert(0, str(HVLINT / "phase-3"))
import _value_keys  # noqa: E402
import check_status_semantic as css  # noqa: E402
import check_value_semantic as cvs  # noqa: E402
import validate_semantic as vs  # noqa: E402

PHV, PHT = "phv00000001", "pht000001"
YN01 = {"0": "No", "1": "Yes"}


def _block(mappings, slot="condition_status", cls="Condition", filter_rows=None, **extra):
    cls_def = {"populated_from": PHT, "slot_derivations": {
        slot: {"populated_from": PHV, "value_mappings": mappings, **extra}}}
    if filter_rows is not None:
        cls_def["filter_rows"] = filter_rows
    return {"class_derivations": {cls: cls_def}}


def _detail(codes, description="EVER HAD A STROKE"):
    idx = vs.DetailIndex()
    idx.records[PHV] = vs.PhvDetail("X", PHT, "encoded value", None, description, codes)
    return idx


def _39(block, counts, codes=None):
    detail = _detail(codes)
    stats = {PHV: css.PhvStats(sum(counts.values()), dict(counts))}
    return [x for x in vs.check_value_mappings_completeness(
        block, 0, "X-ingest/x.yaml", detail, stats, css.DetailIndex.from_records(detail.records))
        if x.check == "3.9"]


def _317(block, codes, counts=None):
    idx = css.DetailIndex.from_records({PHV: SimpleNamespace(
        name="X", pht=PHT, type="encoded", description="EVER HAD A STROKE", codes=codes)})
    stats = {PHV: css.PhvStats(sum(counts.values()), dict(counts))} if counts else None
    return [x for x in css.check_status_polarity(block, 0, "x.yaml", idx, stats)
            if x.check == "3.17"]


# -- the shared resolver ---------------------------------------------------------------------------

def test_resolver_reads_a_code_a_label_a_prefixed_label_and_plain_text():
    codes = {"1": "Yes", "2": "No", "7": "Do not know"}
    assert _value_keys.resolve_key("2", codes) == _value_keys.KeyLabel("2", "No", "code")
    assert _value_keys.resolve_key("No", codes) == _value_keys.KeyLabel("2", "No", "label")
    assert _value_keys.resolve_key("1. Yes", codes) == _value_keys.KeyLabel("1", "Yes", "prefix")
    text = _value_keys.resolve_key("8. Refused", codes)
    assert (text.via, text.label, text.kind, text.documented) == (
        "text", "8. Refused", "unknown", False)
    # A key the data does not hold and no code names has nothing to judge.
    assert _value_keys.resolve_key("Maybe", codes, {"1": 5, "2": 5}) is None
    assert _value_keys.resolve_key("Maybe", codes, None).via == "text"


def test_a_declared_code_with_no_label_is_not_documented():
    res = _value_keys.resolve_key("9", {"1": "Yes", "9": ""})
    assert (res.code, res.label, res.documented) == ("9", "9", False)
    # 3.9 reads it as an undocumented code of a labelled variable: a curator question.
    f = _39(_block({"1": "PRESENT"}, filter_rows="str({phv00000001}) in ['1']"),
            {"1": 100, "9": 5}, {"1": "Yes", "9": ""})
    assert [x.severity for x in f] == ["WARNING"]
    # Control: the same code with a label is documented.
    assert _value_keys.resolve_key("9", {"1": "Yes", "9": "Other"}).documented


# -- 3.9: status floors -----------------------------------------------------------------------------

def test_39_dropped_yes_on_a_status_slot_is_an_error_at_any_share():
    f = _39(_block({"0": "ABSENT"}), {"0": 990, "1": 10}, YN01)
    assert [(x.severity, "'1'" in x.message) for x in f] == [("ERROR", True)]
    assert "10 of 1,000 rows (1%)" in f[0].message


def test_39_dropped_no_on_a_status_slot_is_a_warning_at_any_share():
    f = _39(_block({"1": "PRESENT"}), {"0": 10, "1": 990}, YN01)
    assert [(x.severity, "'0'" in x.message) for x in f] == [("WARNING", True)]


def test_39_dropped_unlabelled_no_the_data_reads_as_no_is_a_warning():
    f = _39(_block({"Y": "PRESENT"}), {"Y": 990, "N": 10})
    assert [(x.severity, "'N'" in x.message) for x in f] == [("WARNING", True)]


def test_39_control_rare_category_on_a_non_status_slot_keeps_the_share_tier():
    f = _39(_block({"0": "a"}, slot="value_concept", cls="Quantity"), {"0": 990, "1": 10}, YN01)
    assert [x.severity for x in f] == ["INFO"]


def test_39_control_rare_undocumented_value_on_a_status_slot_keeps_the_share_tier():
    f = _39(_block({"0": "ABSENT", "1": "PRESENT"}), {"0": 500, "1": 490, "3": 10}, YN01)
    assert [(x.severity, "'3'" in x.message) for x in f] == [("INFO", True)]


def test_39_status_fallback_that_contradicts_the_answer_is_an_error():
    f = _39(_block({"0": "ABSENT"}, value_if_unmapped="ABSENT"), {"0": 990, "1": 10}, YN01)
    assert [x.severity for x in f] == ["ERROR"] and "value_if_unmapped 'ABSENT'" in f[0].message
    # Control: a fallback that agrees with the answer loses nothing.
    f = _39(_block({"0": "ABSENT"}, value_if_unmapped="PRESENT"), {"0": 990, "1": 10}, YN01)
    assert [x.severity for x in f] == ["INFO"]


def test_39_status_fallback_unknown_for_a_yes_loses_it_like_a_drop():
    f = _39(_block({"0": "ABSENT"}, value_if_unmapped="UNKNOWN"), {"0": 990, "1": 10}, YN01)
    assert [x.severity for x in f] == ["ERROR"]


# -- 3.9: category floor ----------------------------------------------------------------------------

def test_39_dropped_documented_category_on_a_category_slot_is_a_warning():
    codes = {"1": "White", "2": "Black", "3": "Asian"}
    f = _39(_block({"1": "WHITE", "2": "BLACK"}, slot="race", cls="Demography"),
            {"1": 600, "2": 395, "3": 5}, codes)
    assert [(x.severity, "'3'" in x.message) for x in f] == [("WARNING", True)]
    # Control: an undocumented value at the same share keeps the share tier.
    f = _39(_block({"1": "WHITE", "2": "BLACK"}, slot="race", cls="Demography"),
            {"1": 600, "2": 395, "O": 5}, codes)
    assert [(x.severity, "'O'" in x.message) for x in f] == [("INFO", True)]


# -- 3.9: filter-excluded data-driven negative ------------------------------------------------------

def test_39_filter_excluded_unlabelled_n_read_as_no_is_a_lost_absent():
    f = _39(_block({"Y": "PRESENT"}, filter_rows="str({phv00000001}) in ['Y']"),
            {"Y": 100, "N": 900})
    assert [x.severity for x in f] == ["WARNING"]
    assert f[0].message.endswith("; ABSENT for these rows may be lost")
    # Control: a third code as common as an answer means 'N' is not read as No.
    f = _39(_block({"Y": "PRESENT"}, filter_rows="str({phv00000001}) in ['Y']"),
            {"Y": 100, "N": 900, "U": 950})
    assert {x.severity for x in f} == {"INFO"}


def test_39_label_spelled_no_of_a_confirmed_follow_up_is_excused():
    """JHS releases the label as the value: the follow-up's observed 'No' reads as negative."""
    screen, follow = "phv00101485", "phv00101487"
    codes = {"0": "No", "1": "Yes"}
    detail = vs.DetailIndex()
    detail.records[screen] = vs.PhvDetail("NEWMI", "pht9", "encoded", None,
                                          "NEW MYOCARDIAL INFARCTION", codes)
    detail.records[follow] = vs.PhvDetail("MIHOSP", "pht9", "encoded", None,
                                          "HOSPITALIZED FOR MI", codes)
    stats = {screen: css.PhvStats(3843, {"No": 3805, "Yes": 38}),
             follow: css.PhvStats(38, {"Yes": 30, "No": 8})}
    block = {"class_derivations": {"Condition": {"populated_from": "pht9", "slot_derivations": {
        "condition_status": {"populated_from": follow, "value_mappings": {"Yes": "PRESENT"}}}}}}
    fu = css.DetailIndex.from_records(detail.records)
    assert vs.check_value_mappings_completeness(block, 0, "x.yaml", detail, stats, fu) == []
    # Control: the same drop on a variable that is not a follow-up is reported.
    stats[follow] = css.PhvStats(3800, {"Yes": 3700, "No": 100})
    f = vs.check_value_mappings_completeness(block, 0, "x.yaml", detail, stats, fu)
    assert [(x.severity, "'No'" in x.message) for x in f] == [("WARNING", True)]


# -- 3.17: label-spelled keys and non-answers ------------------------------------------------------

def test_317_reads_label_spelled_keys():
    f = _317(_block({"No": "PRESENT", "Yes": "ABSENT"}), YN01, {"No": 60, "Yes": 40})
    assert sorted(x.message.split("; ")[1] for x in f) == [
        "a negative answer must not emit PRESENT", "an affirmative answer must not emit ABSENT"]
    assert all(x.severity == "ERROR" for x in f)
    # Control: the right polarity is silent.
    assert _317(_block({"No": "ABSENT", "Yes": "PRESENT"}), YN01, {"No": 60, "Yes": 40}) == []


def test_317_reads_a_code_prefixed_label_key():
    f = _317(_block({"1. Yes": "ABSENT", "0. No": "ABSENT"}), YN01, {"1. Yes": 4, "0. No": 6})
    assert [(x.severity, "'1. Yes'" in x.message) for x in f] == [("ERROR", True)]


def test_317_dont_know_or_missing_mapped_to_present_is_an_error():
    codes = {"1": "Yes", "2": "No", "8": "Don't know", "9": "Missing"}
    f = _317(_block({"1": "PRESENT", "2": "ABSENT", "8": "PRESENT", "9": "HISTORICAL"}), codes)
    assert sorted((x.severity, x.message.split("'")[1]) for x in f) == [
        ("ERROR", "8"), ("ERROR", "9")]
    assert "a don't-know or missing answer must not emit" in f[0].message
    # Control: the same non-answers mapped to ABSENT or UNKNOWN are not judged here.
    assert _317(_block({"1": "PRESENT", "8": "ABSENT", "9": "UNKNOWN"}), codes) == []


def test_317_follow_up_excuse_does_not_cover_exposure_status():
    """A follow-up's "No" on exposure status is a true ABSENT, so "No" -> PRESENT is wrong."""
    screen, follow = "phv00101485", "phv00101487"
    recs = {
        screen: SimpleNamespace(name="NEWMI", pht="pht9", type="e",
                                description="NEW MYOCARDIAL INFARCTION",
                                codes={"0": "NO", "1": "YES"}),
        follow: SimpleNamespace(name="MIHOSP", pht="pht9", type="e",
                                description="HOSPITALIZED FOR MI", codes={"0": "NO", "1": "YES"}),
    }
    stats = {screen: css.PhvStats(3843, {"0": 3805, "1": 38}),
             follow: css.PhvStats(38, {"1": 37, "0": 1})}
    idx = css.DetailIndex.from_records(recs)

    def block(slot):
        return {"class_derivations": {"C": {"populated_from": "pht9", "slot_derivations": {
            slot: {"populated_from": follow, "value_mappings": {"0": "PRESENT", "1": "PRESENT"}}}}}}
    assert css.check_status_polarity(block("condition_status"), 0, "x.yaml", idx, stats) == []
    f = css.check_status_polarity(block("exposure_status"), 0, "x.yaml", idx, stats)
    assert [(x.check, x.severity) for x in f] == [("3.17", "ERROR")]


# -- 3.18 and 3.11 read the same keys ---------------------------------------------------------------

def test_318_reads_a_label_spelled_no():
    screen, follow = "phv00101485", "phv00101487"
    codes = {"0": "NO", "1": "YES"}
    recs = {screen: SimpleNamespace(name="NEWMI", pht="pht9", type="e",
                                    description="NEW MYOCARDIAL INFARCTION", codes=codes),
            follow: SimpleNamespace(name="MIHOSP", pht="pht9", type="e",
                                    description="HOSPITALIZED FOR MI", codes=codes)}
    stats = {screen: css.PhvStats(3843, {"NO": 3805, "YES": 38}),
             follow: css.PhvStats(38, {"YES": 37, "NO": 1})}
    idx = css.DetailIndex.from_records(recs)

    def block(vm):
        return {"class_derivations": {"Condition": {"populated_from": "pht9", "slot_derivations": {
            "condition_status": {"populated_from": follow, "value_mappings": vm}}}}}
    f = css.check_followup_absent(block({"NO": "ABSENT", "YES": "PRESENT"}), 0, "x.yaml", idx,
                                  stats)
    assert [(x.check, "maps 'NO'" in x.message) for x in f] == [("3.18", True)]
    # Control: nothing negative mapped to ABSENT.
    assert css.check_followup_absent(block({"YES": "PRESENT"}), 0, "x.yaml", idx, stats) == []


def test_311_reads_a_label_spelled_key():
    idx = cvs.DetailIndex({PHV: cvs.PhvDetail("X", PHT, "e", None, "Q", YN01)})
    block = _block({"Yes": "OMOP:4188540", "No": "OMOP:4188540"}, slot="value_concept",
                   cls="Observation")
    f = cvs.check_value_semantic_alignment(block, 0, "x.yaml", idx, cvs.EMBEDDED_CONCEPT_NAMES)
    assert [(x.check, "code 'Yes'" in x.message) for x in f] == [("3.11", True)]


# -- 3.15: an uncoded variable whose only codes are sentinels --------------------------------------

def test_315_uncoded_variable_with_only_non_answer_codes_is_not_checked_against_them():
    idx = _detail({".": "UNKNOWN"})
    block = _block({"0": 0, "10": 10}, slot="value_decimal", cls="Quantity")
    f = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, {}, {PHV: 3569})
    assert [(x.severity, "keys unverifiable" in x.message) for x in f] == [("INFO", True)]
    # Control: with no non-null rows nothing says the keys could fire.
    f = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, {}, {PHV: 0})
    assert [x.severity for x in f] == ["WARNING", "WARNING"]
    # Control: a real declared code keeps the declared reference.
    f = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", _detail({".": "UNKNOWN", "1": "Yes"}),
                               {}, {PHV: 3569})
    assert [x.severity for x in f] == ["WARNING", "WARNING"]


# -- 3.9 / 3.15: the no-severity labels ------------------------------------------------------------

def test_no_severity_re_still_reads_a_disease_named_none():
    assert vs._NO_SEVERITY_RE.match("No COPD") and vs._NO_SEVERITY_RE.match("None")
    assert not vs._NO_SEVERITY_RE.match("Yes, severe")


# -- 3.9 / 3.17: a key's own text keeps the word it opens with --------------------------------------

def test_own_text_keeps_a_label_the_classifier_reads():
    for value in ("Yes - date unknown", "No.", "Yes.", "NO-MI", "REFUSED - SCARED",
                  "Unknown-Yes"):
        assert _value_keys.own_text(value, YN01) == value
    # Controls: a number, a single character or a declared code is stripped as a code echo.
    assert _value_keys.own_text("3. Other") == "Other"
    assert _value_keys.own_text("A) Other") == "Other"
    assert _value_keys.own_text("MI - other", {"MI": "x"}) == "other"
    assert _value_keys.own_text("MI - other") == "MI - other"


def test_317_reads_an_undocumented_key_by_its_whole_text():
    counts = {"1": 50, "0": 40}
    for key, target, tail in (
            ("No.", "PRESENT", "a negative answer must not emit PRESENT"),
            ("NO-MI", "PRESENT", "a negative answer must not emit PRESENT"),
            ("Yes.", "ABSENT", "an affirmative answer must not emit ABSENT"),
            ("REFUSED - SCARED", "PRESENT", "a don't-know or missing answer must not emit"),
            ("Unknown-Yes", "PRESENT", "a don't-know or missing answer must not emit")):
        f = _317(_block({"1": "PRESENT", "0": "ABSENT", key: target}), YN01,
                 {**counts, key: 10})
        assert [(x.severity, f"'{key}' (\"{key}\")" in x.message, tail in x.message)
                for x in f] == [("ERROR", True, True)], key
    # Control: an answer with an unknown detail is still a Yes, so PRESENT is right.
    assert _317(_block({"1": "PRESENT", "0": "ABSENT", "Yes - date unknown": "PRESENT"}), YN01,
                {**counts, "Yes - date unknown": 10}) == []


def test_39_dropped_undocumented_yes_on_a_status_slot_gets_the_floor():
    f = _39(_block({"No.": "ABSENT"}), {"No.": 950, "Yes.": 50}, YN01)
    assert [(x.severity, "'Yes.'" in x.message) for x in f] == [("ERROR", True)]
    # Control: an undocumented non-answer, dropped, stays an intentional skip.
    f = _39(_block({"No.": "ABSENT", "Yes.": "PRESENT"}), {"No.": 900, "Yes.": 50,
                                                          "REFUSED - SCARED": 50}, YN01)
    assert [(x.severity, "likely intentional skip" in x.message) for x in f] == [("INFO", True)]


# -- 3.9: missing_values reads what the value means --------------------------------------------------

def test_39_yes_in_missing_values_on_a_status_slot_is_an_error():
    for vm, mv, counts in (
            ({"0": "ABSENT", "1": "PRESENT"}, "1", {"0": 900, "1": 100}),
            ({"No": "ABSENT", "Yes": "PRESENT"}, "Yes", {"No": 900, "Yes": 100}),
            ({"0. No": "ABSENT", "1. Yes": "PRESENT"}, "1. Yes", {"0. No": 900, "1. Yes": 100})):
        f = _39(_block(vm, missing_values=[mv]), counts, YN01)
        assert [(x.severity, "a real answer is discarded" in x.message) for x in f] == [
            ("ERROR", True)], mv


def test_39_missing_values_floor_reads_value_if_missing():
    vm, counts = {"0": "ABSENT", "1": "PRESENT"}, {"0": 900, "1": 100}
    # An agreeing fill loses no fact: the share-free WARNING only.
    f = _39(_block(vm, missing_values=["1"], value_if_missing="PRESENT"), counts, YN01)
    assert [x.severity for x in f] == ["WARNING"]
    # A contradicting fill is an ERROR, a No with no fill a WARNING.
    f = _39(_block(vm, missing_values=["1"], value_if_missing="ABSENT"), counts, YN01)
    assert [x.severity for x in f] == ["ERROR"]
    f = _39(_block(vm, missing_values=["0"]), counts, YN01)
    assert [x.severity for x in f] == ["WARNING"]
    # Control: a non-answer in missing_values is what missing_values is for.
    codes = {**YN01, "9": "Missing"}
    f = _39(_block(vm, missing_values=["9"]), {**counts, "9": 50}, codes)
    assert f == []
    # Control: off a status slot a substantive answer keeps the WARNING.
    f = _39(_block({"0": "a", "1": "b"}, slot="value_concept", cls="Quantity",
                   missing_values=["1"]), counts, YN01)
    assert [x.severity for x in f] == ["WARNING"]


def test_39_severity_skip_reads_a_label_spelled_none():
    codes = {"0": "None", "1": "Mild", "2": "Severe"}
    vm = {"1. Mild": "MILD", "2. Severe": "SEVERE"}
    f = _39(_block(vm, slot="condition_severity"),
            {"0. None": 900, "1. Mild": 50, "2. Severe": 50}, codes)
    assert f == []
    # Control: a dropped grade is still reported.
    f = _39(_block({"0. None": "NONE", "1. Mild": "MILD"}, slot="condition_severity"),
            {"0. None": 900, "1. Mild": 50, "2. Severe": 50}, codes)
    assert [(x.severity, "'2. Severe'" in x.message) for x in f] == [("INFO", True)]


# -- status slots are decided by their range ---------------------------------------------------------

def test_status_slots_are_the_status_enum_slots():
    assert _value_keys.STATUS_SLOTS == {"condition_status", "exposure_status", "procedure_status"}
    for slot in ("vital_status", "smoking_status", "marital_status"):
        assert not _value_keys.is_status_slot(slot)
    assert [s for s in ("condition_status", "exposure_status", "procedure_status", "vital_status")
            if css.followup_no_is_not_absent(s)] == ["condition_status"]


def test_vital_status_gets_no_status_floor():
    vm, counts = {"0": "OMOP:4230556"}, {"0": 950, "1": 50}
    f = _39(_block(vm, slot="vital_status", cls="Person"), counts, YN01)
    assert [x.severity for x in f] == ["INFO"]
    f = _39(_block(vm, slot="vital_status", cls="Person", value_if_unmapped="OMOP:434489"),
            counts, YN01)
    assert [x.severity for x in f] == ["INFO"]
    # Control: the same drop on condition_status is a lost Yes.
    f = _39(_block({"0": "ABSENT"}), counts, YN01)
    assert [x.severity for x in f] == ["ERROR"]


def test_vital_status_is_not_judged_for_status_polarity():
    vm = {"1": "ABSENT", "0": "PRESENT"}
    assert _317(_block(vm, slot="vital_status", cls="Person"), YN01) == []
    assert len(_317(_block(vm), YN01)) == 2


def test_vital_status_is_not_a_follow_up_slot():
    screen, follow = "phv00101485", "phv00101487"
    codes = {"0": "NO", "1": "YES"}
    recs = {screen: SimpleNamespace(name="NEWMI", pht="pht9", type="e",
                                    description="NEW MYOCARDIAL INFARCTION", codes=codes),
            follow: SimpleNamespace(name="MIHOSP", pht="pht9", type="e",
                                    description="HOSPITALIZED FOR MI", codes=codes)}
    stats = {screen: css.PhvStats(3843, {"0": 3805, "1": 38}),
             follow: css.PhvStats(38, {"1": 37, "0": 1})}
    idx = css.DetailIndex.from_records(recs)

    def block(slot):
        return {"class_derivations": {"C": {"populated_from": "pht9", "slot_derivations": {
            slot: {"populated_from": follow, "value_mappings": {"0": "ABSENT", "1": "PRESENT"}}}}}}
    assert css.check_followup_absent(block("vital_status"), 0, "x.yaml", idx, stats) == []
    assert [x.check for x in css.check_followup_absent(block("condition_status"), 0, "x.yaml",
                                                       idx, stats)] == ["3.18"]


def test_311_judges_vital_status():
    idx = cvs.DetailIndex({PHV: cvs.PhvDetail("X", PHT, "e", None, "Q", YN01)})
    block = _block({"1": "OMOP:4188540"}, slot="vital_status", cls="Person")
    f = cvs.check_value_semantic_alignment(block, 0, "x.yaml", idx, cvs.EMBEDDED_CONCEPT_NAMES)
    assert [x.check for x in f] == ["3.11"]
    # Control: a status slot is 3.17's, not 3.11's.
    block = _block({"1": "OMOP:4188540"})
    assert cvs.check_value_semantic_alignment(block, 0, "x.yaml", idx,
                                              cvs.EMBEDDED_CONCEPT_NAMES) == []


# -- detect_cohort reads the innermost ingest directory below the transform dir ---------------------

def test_detect_cohort_uses_the_innermost_ingest_directory(tmp_path):
    import validate_dbgap_crossref as vdc
    base = tmp_path / "old-ingest" / "priority_variables_transform"
    spec = base / "ARIC-ingest" / "x.yaml"
    for mod in (vs, css, cvs, vdc):
        assert mod.detect_cohort(spec, base) == "ARIC"
        # A checkout that itself sits under a "*-ingest" directory is not a cohort.
        assert mod.detect_cohort(base / "x.yaml", base) == "UNKNOWN"
