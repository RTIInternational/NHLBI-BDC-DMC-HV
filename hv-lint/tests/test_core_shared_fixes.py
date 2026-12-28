"""The shared helpers behind every phase: the 2.10 guard, fingerprints under a ``*-ingest``
checkout, the known-issues file shape and prune count, the ``X#k`` ordinal, a ``null``
baseline, and the one source-key precedence table.

Each fix is driven through its consumer (the phase-2 walk, ``finalize``, ``load_entries``,
``apply_staged_prune``, ``silencing_summary.added``), with a control.

Run: python -m pytest hv-lint/tests/test_core_shared_fixes.py
"""

import inspect
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-2"):
    sys.path.insert(0, str(HVLINT / sub))
import _derivations  # noqa: E402
import _known_issues as K  # noqa: E402
import silencing_summary as S  # noqa: E402
import validate_model_conformance as vmc  # noqa: E402

PHV, PHT = "phv00000001", "pht000001"


@dataclass
class F:
    file: str
    block: int
    check: str
    severity: str
    message: str


# -- 2.10: an ABSENT code that may get the age is not guarded -----------------------------------

def _210(age_expr: str, mappings: dict) -> list:
    cd = {"Condition": {"populated_from": PHT, "slot_derivations": {
        "condition_status": {"populated_from": PHV, "value_mappings": mappings},
        "age_at_condition_start": {"expr": age_expr}}}}
    return [f.severity for f in vmc.validate_class_derivations(cd, 0, "X-ingest/x.yaml",
                                                               vmc.ValidationContext())
            if f.check == "2.10"]


AGE = "{phv00000002} * 365"


def test_210_an_absent_code_that_certainly_gets_the_age_is_not_guarded():
    # 8 -> ABSENT gets the age; 1 -> PRESENT cannot be decided (reads another variable)
    expr = f"None if {{{PHV}}} == 0 or ({{{PHV}}} == 1 and {{phv00000009}} == 1) else {AGE}"
    vm = {"0": "ABSENT", "8": "ABSENT", "1": "PRESENT"}
    assert _210(expr, vm) == ["WARNING"]
    # Control: None on both ABSENT codes, the PRESENT code still undecidable: guarded.
    expr = f"None if str({{{PHV}}}) in ('0', '8') or (str({{{PHV}}}) == '1' and " \
           f"{{phv00000009}} == 1) else {AGE}"
    assert _210(expr, vm) == []


def test_210_an_absent_code_the_guard_cannot_decide_is_not_guarded():
    expr = f"None if {{{PHV}}} == 0 and {{phv00000009}} == 1 else {AGE}"
    assert _210(expr, {"0": "ABSENT", "1": "PRESENT"}) == ["WARNING"]
    # Control: decided on the ABSENT code: guarded.
    assert _210(f"None if {{{PHV}}} == 0 else {AGE}", {"0": "ABSENT", "1": "PRESENT"}) == []


# -- fingerprints of a checkout that lives under a *-ingest directory ---------------------------

def _cond_block(phv: str) -> dict:
    return {"class_derivations": {"Condition": {"populated_from": "pht000012", "slot_derivations": {
        "condition_status": {"populated_from": phv,
                             "value_mappings": {"0": "ABSENT", "1": "PRESENT"}}}}}}


@pytest.fixture
def wrapped(tmp_path, monkeypatch):
    """A spec file in ``wrap-ingest/hv/priority_variables_transform/FHS-ingest/``."""
    hv = tmp_path / "wrap-ingest" / "hv"
    d = hv / "priority_variables_transform" / "FHS-ingest"
    d.mkdir(parents=True)
    spec = d / "afib.yaml"
    spec.write_text(yaml.safe_dump([_cond_block("phv00000001")]), encoding="utf-8")
    ki, bl = tmp_path / "ki.yaml", tmp_path / "bl.json"
    ki.write_text("", encoding="utf-8")
    monkeypatch.setenv("HVLINT_KNOWN_ISSUES", str(ki))
    monkeypatch.setenv("HVLINT_WARNING_BASELINE", str(bl))
    for v in ("HVLINT_PRUNE", "HVLINT_UPDATE_BASELINE", "HVLINT_RUN_ALL", "HVLINT_PRUNE_STAGE"):
        monkeypatch.delenv(v, raising=False)
    return {"hv": hv, "spec": spec, "ki": ki, "bl": bl}


@pytest.mark.parametrize("hv_root_set", [False, True])
def test_a_checkout_under_an_ingest_directory_keeps_its_fingerprints(wrapped, monkeypatch,
                                                                     hv_root_set):
    if hv_root_set:
        monkeypatch.setenv("HV_ROOT", str(wrapped["hv"]))
    ident = K.file_identities([_cond_block("phv00000001")])[0]
    wrapped["ki"].write_text(K.entry_line(K.Key("3.9", "FHS-ingest/afib.yaml", ident, "m"),
                                          882, "defect") + "\n", encoding="utf-8")
    f = F(str(wrapped["spec"]), 0, "3.9", "ERROR", "m")
    extra = K.finalize([f], checks=("3.9",), scanned_files=[wrapped["spec"]], make_finding=F)
    assert K.cohort_relative(f.file) == "FHS-ingest/afib.yaml"
    assert f.severity == "INFO" and "#882" in f.message
    assert not [x for x in extra if x.severity == "ERROR"]
    # Control: another finding in the same file is not silenced by that entry.
    g = F(str(wrapped["spec"]), 0, "3.9", "ERROR", "other")
    K.finalize([g], checks=("3.9",), scanned_files=[wrapped["spec"]], make_finding=F)
    assert g.severity == "ERROR"


def test_cohort_relative_reads_the_study_directory_below_the_transform_root():
    assert K.cohort_relative("/x/wrap-ingest/hv/priority_variables_transform/FHS-ingest/a.yaml") \
        == "FHS-ingest/a.yaml"
    assert K.cohort_relative(r"C:\x\wrap-ingest\hv\priority_variables_transform\MESA-ingest") \
        == "MESA-ingest/"
    assert K.cohort_relative("priority_variables_transform/notes.yaml") is None


# -- the known-issues file: only block lists of one-line, column-0 entries -------------------------

E1 = '{rule: "3.9", file: X-ingest/a.yaml, block: "b1", message: "m1", issue: 5, status: pending}'
E2 = '{rule: "3.9", file: X-ingest/a.yaml, block: "b2", message: "m2", issue: 5, status: pending}'


@pytest.mark.parametrize("text, match", [
    (f"[{E1}, {E2}]\n", "block list"),                  # a one-line flow sequence
    (f"  - {E1}\n  - {E2}\n", "column 0"),              # indented items
])
def test_entries_the_prune_could_not_delete_are_rejected(wrapped, text, match):
    wrapped["ki"].write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=match):
        K.load_entries()
    f = F(str(wrapped["spec"]), 0, "3.9", "ERROR", "m1")
    with pytest.raises(ValueError, match=match):
        K.finalize([f], checks=("3.9",), scanned_files=[wrapped["spec"]], make_finding=F)
    # Control: the same entries one per column-0 line load.
    wrapped["ki"].write_text(f"- {E1}\n- {E2}\n", encoding="utf-8")
    assert len(K.load_entries()) == 2


def test_prune_entries_returns_what_it_deleted(wrapped):
    wrapped["ki"].write_text(f"# X-ingest/a.yaml\n- {E1}\n- {E2}\n", encoding="utf-8")
    entries = K.load_entries()
    assert K.prune_entries(entries[:1]) == 1
    assert [e.block for e in K.load_entries()] == ["b2"]


def _stage(tmp_path, *blocks) -> Path:
    stage = tmp_path / "stage.jsonl"
    stage.write_text(json.dumps({"entries": [["3.9", "X-ingest/a.yaml", b, f"m{b[1]}"]
                                             for b in blocks],
                                 "rows": [], "removed": [], "removed_records": []}) + "\n",
                     encoding="utf-8")
    return stage


def test_apply_staged_prune_reports_the_count_deleted(wrapped, tmp_path):
    wrapped["ki"].write_text(f"- {E1}\n- {E2}\n", encoding="utf-8")
    assert K.apply_staged_prune(_stage(tmp_path, "b1", "b2")) == (2, 0, [])
    assert K.load_entries() == []


def test_apply_staged_prune_raises_on_a_shortfall_and_writes_nothing(wrapped, tmp_path,
                                                                     monkeypatch):
    text = f"- {E1}\n- {E2}\n"
    wrapped["ki"].write_text(text, encoding="utf-8")
    real = K.load_entries
    # an entry the loader returns but no line of the file holds
    ghost = K.Entry(rule="3.9", file="X-ingest/a.yaml", block="b3", message="m3", issue=5,
                    status="pending")
    monkeypatch.setattr(K, "load_entries", lambda path=None: [*real(path), ghost])
    with pytest.raises(ValueError, match="1 of 2 entries to prune"):
        K.apply_staged_prune(_stage(tmp_path, "b1", "b3"))
    assert wrapped["ki"].read_text(encoding="utf-8") == text


# -- the k-th of k identical blocks, with a filter added to one ---------------------------------

def test_adding_a_filter_to_one_of_two_identical_blocks_is_a_fix_not_a_removal():
    two = [_cond_block(PHV), _cond_block(PHV)]
    ids = K.file_identities(two)
    assert ids[1].endswith("#2")
    filtered = _cond_block(PHV)
    filtered["class_derivations"]["Condition"]["filter_rows"] = "{phv00000002} == 1"
    fixed = K.file_identities([filtered, _cond_block(PHV)])
    assert "~filter:" in fixed[0]
    assert K.block_removed_why("X-ingest/a.yaml", ids[1], fixed, {PHV, "phv00000002"}) is None
    # Control: deleting one of the two still reads as a removal.
    one = K.file_identities(two[:1])
    assert "one was deleted" in K.block_removed_why("X-ingest/a.yaml", ids[1], one, {PHV})


# -- a baseline file holding null ------------------------------------------------------------------

def test_a_null_baseline_has_no_rows(wrapped):
    wrapped["bl"].write_text("null\n", encoding="utf-8")
    assert K.load_baseline() == {}
    f = F(str(wrapped["spec"]), 0, "3.9", "WARNING", "w")
    extra = K.finalize([f], checks=("3.9",), scanned_files=[wrapped["spec"]], make_finding=F)
    assert any(x.check == "RATCHET" for x in extra), "a new WARNING still fails the ratchet"
    assert S.added({"warning_baseline.json": "null"},
                   {"warning_baseline.json": "null"})["warning_baseline.json"] == []


def test_silencing_summary_reads_the_default_severity_from_known_issues():
    assert S.DEFAULT_ENTRY_SEVERITY is K.DEFAULT_ENTRY_SEVERITY
    base = {"known_issues.yaml": f"- {E1}\n"}
    head = {"known_issues.yaml": f"- {E1[:-1]}, severity: {K.DEFAULT_ENTRY_SEVERITY}}}\n"}
    assert S.added(base, head)["known_issues.yaml"] == []


# -- the one source-key precedence table -----------------------------------------------------------

def test_shared_precedence_table_matches_linkml_map_derive_slot():
    """``_derivations.SOURCE_KEYS`` follows the dispatch chain of the installed linkml-map's
    ``ObjectTransformer._derive_slot``."""
    ot = pytest.importorskip("linkml_map.transformer.object_transformer")
    src = inspect.getsource(ot.ObjectTransformer._derive_slot)
    first = re.search(r"^( *)if slot_derivation\.value is not None:", src, re.M)
    assert first, "linkml-map's _derive_slot no longer starts with the value branch"
    chain = re.findall(rf"^{first.group(1)}(?:if|elif) slot_derivation\.(\w+)", src, re.M)
    expected = [keys[0] for keys in _derivations.SOURCE_KEYS]
    assert chain[:len(expected)] == expected
    # value counts when not None, the rest when truthy
    assert _derivations.winning_source({"value": 0, "expr": "{x}"}) == "value"
    assert _derivations.winning_source({"expr": "", "populated_from": PHV}) == "populated_from"
    assert _derivations.winning_source({}) == _derivations.IMPLICIT_SOURCE


def test_empty_model_blocks_and_an_empty_sentinel_are_set_as_linkml_map_loads_them():
    """An empty ``unit_conversion`` loads as a model object, which is truthy, so it wins over
    ``expr``; ``missing_values: ""`` is wrapped as ``[""]``, which is set."""
    tm = pytest.importorskip("linkml_map.datamodel.transformer_model")
    assert bool(tm.SlotDerivation(name="a", unit_conversion={}).unit_conversion)
    assert tm.SlotDerivation(name="a", missing_values="").missing_values == [""]
    assert _derivations.winning_source({"unit_conversion": {}, "expr": "{x}"}) == "unit_conversion"
    assert _derivations.key_is_set({"missing_values": ""}, "missing_values")
    assert not _derivations.key_is_set({"missing_values": []}, "missing_values")


# -- nested class derivations in every form linkml-map loads ----------------------------------------

def test_iter_nested_class_derivs_reads_a_slot_level_mapping():
    q = {"slot_derivations": {"value_decimal": {"populated_from": PHV}}}
    assert list(_derivations.iter_nested_class_derivs({"class_derivations": {"Quantity": q}})) == [
        ("Quantity", q)]
    assert list(_derivations.iter_nested_class_derivs({"class_derivations": [{"Quantity": q}]})) == [
        ("Quantity", q)]
    # walked to the slot inside it
    block = {"class_derivations": {"MeasurementObservation": {"slot_derivations": {
        "value_quantity": {"class_derivations": {"Quantity": q}}}}}}
    assert "MeasurementObservation.value_quantity>Quantity.value_decimal" in [
        s.path for s in _derivations.walk_slot_derivations(block)]


@pytest.mark.parametrize("item", [{"Quantity": "pht1"}, {"Quantity": ["a"]}, {"Quantity": 1}])
def test_class_body_neither_mapping_nor_null_is_unrecognized(item):
    assert _derivations.classify_derivation_item(item)[0] is None
    assert list(_derivations.iter_class_derivations([item])) == []
    assert list(_derivations.iter_class_derivations(dict(item))) == []
    # a null body is a class with no slots
    assert _derivations.classify_derivation_item({"Quantity": None}) == ("Quantity", {})
    assert list(_derivations.iter_class_derivations({"Quantity": None})) == [("Quantity", {})]


@pytest.mark.parametrize("mv, codes", [
    (None, set()), ([], set()), (9, {"9"}), ("99", {"99"}), (0, {"0"}), ([9, "M"], {"9", "M"})])
def test_missing_values_of_reads_a_scalar_as_one_code(mv, codes):
    assert _derivations.missing_values_of({"missing_values": mv}) == codes
    assert _derivations.missing_values_of(None) == set()


def test_missing_values_of_matches_linkml_map_coercion():
    tm = pytest.importorskip("linkml_map.datamodel.transformer_model")
    for mv in (9, "99", [9, "M"]):
        sd = tm.SlotDerivation(name="s", missing_values=mv)
        assert {str(m) for m in sd.missing_values} == _derivations.missing_values_of(
            {"missing_values": mv})
