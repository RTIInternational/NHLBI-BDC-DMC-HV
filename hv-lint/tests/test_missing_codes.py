"""Per-cohort missing codes (hv-lint/baselines/missing_codes.yaml) read by rule 3.9.

A listed code, on a variable whose dbGaP codes do not label it, is a labelled missing code: a
spec that drops or filters it out is INFO; a ``value_if_unmapped`` of PRESENT / ABSENT /
HISTORICAL for it is the ERROR a labelled missing code already gets. A dbGaP label always
wins. The committed file loads, and a malformed one raises.

Run: python -m pytest hv-lint/tests/test_missing_codes.py
"""

import sys
from pathlib import Path

import pytest

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT))
sys.path.insert(0, str(HVLINT / "phase-3"))
import _missing_codes  # noqa: E402
import check_status_semantic as css  # noqa: E402
import validate_semantic as vs  # noqa: E402

PHV, PHT = "phv00000001", "pht000001"
YN = {"1": "No", "2": "Yes"}


def _39(mappings, counts, codes=YN, missing=frozenset(), filter_rows=None, **slot):
    cls_def = {"populated_from": PHT, "slot_derivations": {
        "condition_status": {"populated_from": PHV, "value_mappings": mappings, **slot}}}
    if filter_rows:
        cls_def["filter_rows"] = filter_rows
    detail = vs.DetailIndex()
    detail.records[PHV] = vs.PhvDetail("X", PHT, "encoded value", None, "EVER HAD ASTHMA", codes)
    stats = {PHV: css.PhvStats(sum(counts.values()), dict(counts))}
    f = vs.check_value_mappings_completeness(
        {"class_derivations": {"Condition": cls_def}}, 0, "CARDIA-ingest/x.yaml", detail, stats,
        css.DetailIndex.from_records(detail.records), missing)
    return [(x.severity, x.message) for x in f if x.check == "3.9"
            and ("'M'" in x.message or "'T'" in x.message)]


COUNTS = {"2": 168, "1": 164, "M": 3}
YES_ONLY = "str({phv00000001}) in ['2']"


def test_a_filtered_out_listed_code_is_info():
    assert [s for s, _ in _39({"2": "PRESENT"}, COUNTS, filter_rows=YES_ONLY)] == ["WARNING"]
    assert [s for s, _ in _39({"2": "PRESENT"}, COUNTS, filter_rows=YES_ONLY,
                              missing=frozenset({"M"}))] == ["INFO"]


def test_a_dropped_listed_code_is_an_intentional_skip():
    ((sev, msg),) = _39({"1": "ABSENT", "2": "PRESENT"}, COUNTS, missing=frozenset({"M"}))
    assert sev == "INFO" and "intentional skip" in msg


def test_a_listed_code_given_a_status_fallback_is_an_error():
    ((sev, msg),) = _39({"2": "PRESENT"}, COUNTS, missing=frozenset({"M"}),
                        value_if_unmapped="ABSENT")
    assert sev == "ERROR" and "missing answer must not emit" in msg


def test_a_dbgap_label_wins_over_the_list():
    """A variable that labels M (ARIC labels T 'today' in four) is read by its own label."""
    codes = {**YN, "M": "No, never"}
    listed = _39({"2": "PRESENT"}, COUNTS, codes=codes, filter_rows=YES_ONLY,
                 missing=frozenset({"M"}))
    assert listed == _39({"2": "PRESENT"}, COUNTS, codes=codes, filter_rows=YES_ONLY)
    assert [s for s, _ in listed] == ["WARNING"]


def test_the_committed_file_loads_with_the_approved_codes():
    table = _missing_codes.load()
    assert _missing_codes.for_cohort(table, "CARDIA") == {"M"}
    assert _missing_codes.for_cohort(table, "ARIC") == {"T"}
    assert _missing_codes.for_cohort(table, "MESA") == frozenset()


@pytest.mark.parametrize("text", [
    "CARDIA:\n  - code: M\n",                                   # no evidence / ruling
    "CARDIA:\n  - {code: M, evidence: x, ruling: ''}\n",        # empty ruling
    "CARDIA: []\n",                                             # no entries
    "- M\n",                                                    # not a mapping
])
def test_a_malformed_file_raises(tmp_path, text):
    p = tmp_path / "missing_codes.yaml"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        _missing_codes.load(p)


def test_an_absent_file_raises(tmp_path):
    with pytest.raises(ValueError, match="not found"):
        _missing_codes.load(tmp_path / "none.yaml")


def test_a_cohort_listed_twice_raises(tmp_path):
    p = tmp_path / "missing_codes.yaml"
    entry = "  - {code: M, evidence: x, ruling: y}\n"
    p.write_text("CARDIA:\n" + entry + "cardia:\n" + entry, encoding="utf-8")
    with pytest.raises(ValueError, match="twice"):
        _missing_codes.load(p)


def test_an_uncoded_variable_is_never_overridden():
    """ARIC holds T/F (True/False) in 149 uncoded variables: a dropped T there is real data."""
    tf = {"T": 33, "F": 19}
    listed = _39({"F": "ABSENT"}, tf, codes={}, missing=frozenset({"T"}))
    assert listed == _39({"F": "ABSENT"}, tf, codes={})
