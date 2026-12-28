"""A numbered key ("1. No") is judged against its code's label, never trusted on its prefix.

The rule is the AI pipeline's (``answer_publication.numbered_answer``): a value written
``"<code>. <text>"``, ``"<code>) <text>"``, ``"<code> = <text>"`` or ``"<code>: <text>"``
contradicts its code when the text is another code's label, takes another stance than its own
code's label (a negation, a hedge or a nonresponse word only one says), shares no word but function
words with it, or follows a code declared with an empty label. The prefix is judged before any
exact match to another code's label. A spelling of the
label ("Doctor's office" for "Doctor office", "1 hr a wk" for "1 hour a week") still agrees. A
contradiction resolves to no code and no answer kind, and 3.15 reports it as an ERROR. The case
table below is the shared contract: the AI side's tests hold the same cases.

Run: python -m pytest hv-lint/tests/test_phase3_numbered_contradiction.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT / "tests"))
sys.path.insert(0, str(HVLINT / "phase-3"))
import _e2e as E  # noqa: E402
import _value_keys as K  # noqa: E402
import check_status_semantic as cs  # noqa: E402
import validate_semantic as vs  # noqa: E402

PHV = "phv00000001"
YES_NO = {"1": "Yes", "2": "No", "7": "Do not know"}
PLACE = {"1": "Walk-in clinic", "2": "Doctor office", "4": "Neighborhood health center"}
HOURS = {"1": "Less than 1 hour a week", "2": "At least 1 hour a week but less than 7 hours"}
UNLABELLED = {"1": "Yes", "2": "No", "9": ""}
SMOKING = {"1": "Current smoker", "2": "Former smoker"}
STROKE = {"1": "Stroke present", "2": "Stroke absent"}

# (key, codebook, code it resolves to, contradicts): the shared contract cases.
CASES = [
    ("1. No", YES_NO, "", "1"),                       # another code's label
    ("2) Yes", YES_NO, "", "2"),                      # ")" numbers a value too
    ("1. Double vision", YES_NO, "", "1"),            # JHS SSFB19I: no word in common
    ("1. Yes", YES_NO, "1", ""),
    ("1. yes", YES_NO, "1", ""),                      # case only
    ("7. Don't know", YES_NO, "7", ""),               # contraction expanded
    ("2. Doctor's office", PLACE, "2", ""),           # JHS HCAA2A spelling
    ("4. Neighbourhood health center", PLACE, "4", ""),
    ("1. Less than 1 hr a wk", HOURS, "1", ""),       # JHS PACB5 abbreviation
    ("1 = No", YES_NO, "", "1"),                      # "=" numbers a value
    ("2: Yes", YES_NO, "", "2"),                      # ":" numbers a value
    ("1 = Yes", YES_NO, "1", ""),
    ("7: Dont know", YES_NO, "7", ""),
    ("2 = Doctor's office", PLACE, "2", ""),
    ("9. Other", UNLABELLED, "", "9"),                # a code declared with an empty label
    ("9 = Refused", UNLABELLED, "", "9"),
    ("9: No", UNLABELLED, "", "9"),
    # A negation, a hedge or a nonresponse word only one side says contradicts, whatever words
    # the two share (``stance``); the AI side's ``test_numbered_answers_judge_stance_before_words``
    # holds the same seven cases.
    ("1: Not current smoker", SMOKING, "", "1"),
    ("1. Stroke not present", STROKE, "", "1"),
    ("1. Non-smoker", {"1": "Smoker", "2": "Former smoker"}, "", "1"),
    ("1. Possible MI", {"1": "Definite MI", "2": "No MI"}, "", "1"),
    ("1. MI, unknown", {"1": "MI", "2": "No MI"}, "", "1"),
    ("1. Never a smoker", {"1": "Never smoker", "2": "Current smoker"}, "1", ""),
    ("1: Current smoker", SMOKING, "1", ""),
]


@pytest.mark.parametrize(("key", "codebook", "code", "contradicts"), CASES)
def test_a_numbered_key_is_judged_against_its_codes_label(key, codebook, code, contradicts):
    res = K.resolve_key(key, codebook)
    assert (res.code, res.contradicts) == (code, contradicts), res
    if contradicts:
        assert res.via == K.CONTRADICTION and res.kind is None and not res.documented
    else:
        assert res.via == "prefix" and res.documented and res.label == codebook[code]


@pytest.mark.parametrize("key", ["1-2 times", "1 - No", "1.5", "1:30", "1=No", "3. Other",
                                 "10. No", "3 = No"])
def test_only_a_numbered_value_with_a_declared_code_is_judged(key):
    """A range, a "-" echo, a decimal, a time, a separator with no space after it, and a number
    that is no declared code are not numbered values of this codebook."""
    res = K.resolve_key(key, YES_NO)
    assert res is not None and res.via != K.CONTRADICTION


@pytest.mark.parametrize("codebook", [{"1": "Yes", "2": "1. No"}, {"1": "", "2": "1. No"}])
def test_a_numbered_key_is_judged_by_its_prefix_before_another_codes_exact_label(codebook):
    """R3-8-02: with 2 declared as "1. No", the key "1. No" names code 1 and contradicts its label
    (or the empty label 1 has); that it equals code 2's label never resolves it to 2. The AI side
    (``answer_publication.numbered_answer``) reads it the same way."""
    res = K.resolve_key("1. No", codebook)
    assert (res.code, res.via, res.contradicts) == ("", K.CONTRADICTION, "1")


def test_315_reports_a_key_equal_to_another_codes_label_as_a_contradiction():
    """Pinned at the diagnostic, not only the resolver: the spec keys "1. No" against 1 = Yes,
    2 = "1. No"; 3.15 reports it as an ERROR instead of documenting it as code 2."""
    block, idx, st = _case({"1. No": 30, "2": 50}, ["1. No", "2"],
                           declared={"1": "Yes", "2": "1. No"})
    findings = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st)
    assert _contradictions(findings) == ["1. No"]


def test_315_reports_a_negated_spelling_of_its_codes_label():
    """R3-8-01 at the diagnostic: "1: Not current smoker" shares every content word with
    1 = Current smoker and is its opposite. 3.15 reports it; the agreeing spelling is silent."""
    block, idx, st = _case({"1: Not current smoker": 30, "2: Former smoker": 50},
                           ["1: Not current smoker", "2: Former smoker"], declared=SMOKING)
    findings = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st)
    assert _contradictions(findings) == ["1: Not current smoker"]
    assert not [f for f in findings if "Former smoker" in f.message]


def test_a_code_with_an_empty_label_written_alone_is_still_undocumented():
    """Only a numbered key is judged: "9" alone keeps its code, read as its own text."""
    res = K.resolve_key("9", UNLABELLED)
    assert (res.code, res.via, res.documented) == ("9", "text", False)


def _case(observed, keys, declared=YES_NO, slot="value_concept", targets=None):
    idx = vs.DetailIndex({PHV: vs.PhvDetail(
        "Q1", "pht000001", "encoded", None, "Ever told high blood pressure?", declared)})
    st = {PHV: SimpleNamespace(counts=observed)} if observed is not None else {}
    vm = {k: (targets or {}).get(k, "x") for k in keys}
    block = {"class_derivations": {"Condition": {"slot_derivations": {slot: {
        "populated_from": PHV, "value_mappings": vm}}}}}
    return block, idx, st


def _contradictions(findings):
    return sorted(f.message.split("key '")[1].split("'")[0] for f in findings
                  if f.check == "3.15" and "contradicts its code" in f.message
                  and f.severity == "ERROR")


def test_315_reports_an_observed_contradiction_as_an_error():
    """The data publishes "1. No" for 1 = Yes and the spec keys it: whatever it is mapped to, the
    rows' answer is unknown. The agreeing "2. No" is documented and reported by nothing."""
    block, idx, st = _case({"1. No": 30, "2. No": 50}, ["1. No", "2. No"])
    findings = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st)
    assert _contradictions(findings) == ["1. No"]
    assert not [f for f in findings if "2. No" in f.message]
    # Reported once: not also as an undocumented observed key.
    assert len([f for f in findings if "1. No" in f.message]) == 1


def test_315_reports_a_contradiction_without_var_report_counts():
    block, idx, st = _case(None, ["1. No", "2"])
    findings = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st)
    assert _contradictions(findings) == ["1. No"]
    assert [f.severity for f in findings] == ["ERROR"]


def test_315_reports_text_after_an_unlabelled_code_as_a_contradiction():
    """The dictionary declares 9 with no label and the data publishes "9. Other": the key says what
    the dictionary does not, an ERROR -- not the INFO an undocumented code gets."""
    block, idx, st = _case({"1": 10, "9. Other": 5}, ["1", "9. Other"], declared=UNLABELLED)
    findings = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st)
    assert [(f.severity, "no label" in f.message) for f in findings] == [("ERROR", True)]
    assert _contradictions(findings) == ["9. Other"]


def test_315_reports_an_equals_contradiction_once():
    block, idx, st = _case({"1 = No": 30, "2 = No": 50}, ["1 = No", "2 = No"])
    findings = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st)
    assert _contradictions(findings) == ["1 = No"]
    assert len(findings) == 1


def test_315_documents_an_agreeing_spelling():
    """ "2. Doctor's office" for 2 = "Doctor office" spells the code: no undocumented-key INFO."""
    block, idx, st = _case({"1": 10, "2. Doctor's office": 20}, ["1", "2. Doctor's office"],
                           declared=PLACE)
    assert vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st) == []


def test_a_contradiction_mapped_absent_is_no_longer_trusted_as_a_no():
    """Read as its text, "1. No" -> ABSENT looked right to every rule while the dictionary says
    code 1 is Yes. Neither 3.17 nor 3.18 reads a polarity from it now; 3.15 reports it."""
    block, idx, st = _case({"1. No": 30, "2. No": 50}, ["1. No", "2. No"],
                           slot="condition_status",
                           targets={"1. No": "ABSENT", "2. No": "ABSENT"})
    assert K.resolve_key("1. No", YES_NO, {"1. No": 30}).kind is None
    assert cs.check_status_polarity(block, 0, "X-ingest/x.yaml", idx, st) == []
    assert _contradictions(vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st)) == \
        ["1. No"]


SSFB19I = "phv00403951"  # JHS: 1=Yes 2=No 7=Do not know; publishes "1. Double vision" and two more


def test_315_contradictions_through_main_on_jhs_ssfb19i(tmp_path):
    """Through ``validate_semantic.py`` on the JHS cache: SSFB19I publishes three values whose
    text names a symptom, not the Yes / No / Do not know its codes declare."""
    published = ["1. Double vision", "2. Vision loss in right eye only",
                 "7. Trouble in both eyes seeing to both sides or..."]
    t = E.Tree(tmp_path / "jhs", "JHS")
    t.write("vision.yaml", [{"class_derivations": {"Observation": {
        "populated_from": "pht008785", "slot_derivations": {"value_concept": {
            "populated_from": SSFB19I,
            "value_mappings": {v: "OMOP:4012905" for v in published}}}}}}])
    res = E.phase3(t, "validate_semantic.py")
    for value in published:
        assert f"key '{value}' contradicts its code" in res.stdout, res.stdout[-2000:]
    assert res.returncode == 1
