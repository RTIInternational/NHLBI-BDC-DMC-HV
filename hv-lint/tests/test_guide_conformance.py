"""Phase 6 study-guide conformance (6.1-6.6): each rule fires on a wrong fixture and stays quiet
on a right one, an unreadable value is skipped and counted, and a finding's fingerprint does not
move when another block is inserted.

Run: python -m pytest hv-lint/tests/test_guide_conformance.py
"""

import json
import re
import sys
from collections import Counter
from pathlib import Path

import pytest
import yaml

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT))
sys.path.insert(0, str(HVLINT / "phase-6"))

import validate_guide_conformance as V  # noqa: E402

PIN = re.search(r'^BDCHM_REF = "([^"]+)"$',
                (HVLINT / "phase-2" / "validate_model_conformance.py").read_text(encoding="utf-8"),
                re.M).group(1)


def _tsv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    path.write_text("\n".join("\t".join(r) for r in [header, *rows]) + "\n", encoding="utf-8")


def make_guide(root: Path, bdchm_ref: str = PIN) -> Path:
    g = root / "study_guide_VT"
    g.mkdir(parents=True)
    _tsv(g / "Condition Concepts.tsv",
         ["concept_id", "concept", "curie", "output_file", "lifecycle", "status_class"],
         [["myocardial_infarction", "MI", "MONDO:0005068", "hist_my_inf", "active", "permanent"],
          ["asthma", "Asthma", "MONDO:0004979", "asthma", "active", "episodic"],
          ["old_mi", "Old MI", "MONDO:0000001", "hist_my_inf", "retired", "permanent"]])
    _tsv(g / "MeasurementObservation Concepts.tsv",
         ["concept_id", "concept", "curie", "output_file", "lifecycle", "target_unit",
          "observation_set"],
         [["systolic_blood_pressure", "SBP", "", "blood_pressure", "active", "mm[Hg]",
           "blood_pressure"],
          ["diastolic_blood_pressure", "DBP", "", "blood_pressure", "active", "mm[Hg]",
           "blood_pressure"],
          ["hdl", "HDL", "", "hdl", "active", "mg/dL", ""]])
    _tsv(g / "Codes.tsv", ["concept_id", "curie", "role", "qualifier", "is_default"],
         [["systolic_blood_pressure", "OMOP:4152194", "observation_type", "", "yes"],
          ["diastolic_blood_pressure", "OMOP:4154790", "observation_type", "", "yes"],
          ["hdl", "OBA:VT0000184", "observation_type", "", "yes"]])
    _tsv(g / "manifest.tsv", ["key", "value"], [["bdchm_ref", bdchm_ref]])
    return g


@pytest.fixture
def guide(tmp_path):
    return V.load_guide(make_guide(tmp_path))


def condition(concept: dict, status: dict) -> dict:
    return {"class_derivations": {"Condition": {"populated_from": "pht000001", "slot_derivations": {
        "condition_concept": concept, "condition_status": status}}}}


def measurement(code: str, unit: dict | None = None, phv: str = "phv00000001") -> dict:
    q = {"value_decimal": {"populated_from": phv}}
    if unit is not None:
        q["unit"] = unit
    return {"observation_type": {"value": code},
            "value_quantity": {"class_derivations": [{"Quantity": {"slot_derivations": q}}]}}


def mo_block(code: str, unit: dict | None = None, phv: str = "phv00000001") -> dict:
    return {"class_derivations": {"MeasurementObservation": {
        "populated_from": "pht000001", "slot_derivations": measurement(code, unit, phv)}}}


def set_block(*codes: str) -> dict:
    return {"class_derivations": {"MeasurementObservationSet": {
        "populated_from": "pht000001", "slot_derivations": {"observations": {
            "class_derivations": [{"MeasurementObservation": {"slot_derivations": measurement(
                c, {"value": "mm[Hg]"}, f"phv0000000{i}")}} for i, c in enumerate(codes)]}}}}}


def run(guide, block, stem: str, skipped: Counter | None = None) -> list[tuple[str, str]]:
    found = V.check_block(block, 0, f"priority_variables_transform/X-ingest/{stem}.yaml", stem,
                          guide, Counter() if skipped is None else skipped)
    return sorted((f.check, f.code) for f in found)


# -- 6.1 --------------------------------------------------------------------------------------

def test_61_code_not_in_the_guide(guide):
    block = condition({"value": "MONDO:9999999"}, {"value": "PRESENT"})
    assert run(guide, block, "hist_my_inf") == [("6.1", "MONDO:9999999")]


def test_61_reads_value_mappings_expr_and_nested_set_members(guide):
    mapped = condition({"populated_from": "phv00000001",
                        "value_mappings": {"1": "MONDO:0005068", "2": "HP:0000001"}},
                       {"value": "PRESENT"})
    assert run(guide, mapped, "hist_my_inf") == [("6.1", "HP:0000001")]
    expr = condition({"expr": "case(({phv00000001} == 1, 'MONDO:0005068'), "
                              "(True, \"HP:0000002\"))"}, {"value": "PRESENT"})
    assert run(guide, expr, "hist_my_inf") == [("6.1", "HP:0000002")]
    assert run(guide, set_block("OMOP:4152194", "OMOP:0000009"), "blood_pressure") == [
        ("6.1", "OMOP:0000009")]


def test_61_a_retired_concept_does_not_count(guide):
    found = V.check_block(condition({"value": "MONDO:0000001"}, {"value": "PRESENT"}), 0,
                          "f.yaml", "hist_my_inf", guide, Counter())
    assert [(f.check, f.code) for f in found] == [("6.1", "MONDO:0000001")]
    assert "only retired guide concept(s) 'old_mi'" in found[0].message


def test_61_quiet_on_guide_codes(guide):
    assert run(guide, condition({"value": "MONDO:0005068"}, {"value": "PRESENT"}),
               "hist_my_inf") == []
    assert run(guide, mo_block("OBA:VT0000184", {"value": "mg/dL"}), "hdl") == []


# -- 6.2 --------------------------------------------------------------------------------------

def test_62_code_of_another_output_file(guide):
    found = V.check_block(condition({"value": "MONDO:0004979"}, {"value": "PRESENT"}), 0,
                          "f.yaml", "hist_my_inf", guide, Counter())
    assert [(f.check, f.code) for f in found] == [("6.2", "MONDO:0004979")]
    assert "output_file is 'asthma', not 'hist_my_inf'" in found[0].message
    assert run(guide, condition({"value": "MONDO:0004979"}, {"value": "PRESENT"}), "asthma") == []


# -- 6.3 --------------------------------------------------------------------------------------

def test_63_unit_not_the_target_unit(guide):
    assert run(guide, mo_block("OBA:VT0000184", {"value": "mg/dl"}), "hdl") == [("6.3", "mg/dl")]
    vm = {"populated_from": "phv00000002", "value_mappings": {"1": "mg/dL", "2": "mmol/L"}}
    assert run(guide, mo_block("OBA:VT0000184", vm), "hdl") == [("6.3", "mmol/L")]
    assert run(guide, mo_block("OBA:VT0000184", {"value": "mg/dL"}), "hdl") == []


def test_63_unresolvable_unit_is_skipped_and_counted(guide):
    skipped: Counter = Counter()
    unit = {"expr": "case(({phv00000002} == 1, 'mg/dL'), (True, {phv00000003}))"}
    assert run(guide, mo_block("OBA:VT0000184", unit), "hdl", skipped) == []
    assert skipped["unit not statically known (6.3)"] == 1
    skipped.clear()
    assert run(guide, mo_block("OBA:VT0000184", {"populated_from": "phv00000002"}), "hdl",
               skipped) == []
    assert skipped["unit not statically known (6.3)"] == 1
    skipped.clear()
    dynamic = mo_block("OBA:VT0000184", {"value": "mmol/L"})
    dynamic["class_derivations"]["MeasurementObservation"]["slot_derivations"][
        "observation_type"] = {"populated_from": "phv00000009"}
    assert run(guide, dynamic, "hdl", skipped) == []
    assert skipped["unit: observation_type not statically known (6.3)"] == 1
    assert skipped["observation_type not statically known (6.1/6.2)"] == 1


# -- 6.4 --------------------------------------------------------------------------------------

def test_64_historical_on_a_permanent_concept(guide):
    status = {"populated_from": "phv00000002",
              "value_mappings": {"1": "PRESENT", "2": "HISTORICAL", "0": "ABSENT"}}
    assert run(guide, condition({"value": "MONDO:0005068"}, status), "hist_my_inf") == [
        ("6.4", "MONDO:0005068")]
    expr = {"expr": "case(({phv00000002} == 1, 'PRESENT'), (True, \"HISTORICAL\"))"}
    assert run(guide, condition({"value": "MONDO:0005068"}, expr), "hist_my_inf") == [
        ("6.4", "MONDO:0005068")]


def test_64_quiet_on_episodic_or_without_historical(guide):
    status = {"populated_from": "phv00000002", "value_mappings": {"2": "HISTORICAL"}}
    assert run(guide, condition({"value": "MONDO:0004979"}, status), "asthma") == []
    assert run(guide, condition({"value": "MONDO:0005068"}, {"value": "PRESENT"}),
               "hist_my_inf") == []


# -- 6.5 --------------------------------------------------------------------------------------

def test_65_set_member_of_another_set(guide):
    found = V.check_block(set_block("OMOP:4152194", "OBA:VT0000184"), 0, "f.yaml",
                          "blood_pressure", guide, Counter())
    assert sorted((f.check, f.code) for f in found) == [("6.2", "OBA:VT0000184"),
                                                        ("6.3", "mm[Hg]"),
                                                        ("6.5", "OBA:VT0000184")]
    msg = next(f.message for f in found if f.check == "6.5")
    assert "set 'blood_pressure' has member observation_type 'OBA:VT0000184'" in msg
    assert "no observation_set" in msg
    assert run(guide, set_block("OMOP:4152194", "OMOP:4154790"), "blood_pressure") == []


def test_65_set_concept_written_outside_a_set(guide):
    assert run(guide, mo_block("OMOP:4152194", {"value": "mm[Hg]"}), "blood_pressure") == [
        ("6.5", "OMOP:4152194")]


def test_65_a_set_its_file_name_does_not_identify_is_skipped_and_counted(guide):
    skipped: Counter = Counter()
    found = run(guide, set_block("OMOP:4152194"), "blood_pressure_x", skipped)
    assert found == [("6.2", "OMOP:4152194")]
    assert skipped["set member: set not identified by its file name (6.5)"] == 1


# -- 6.6 --------------------------------------------------------------------------------------

def test_66_guide_pins_another_bdchm(tmp_path):
    g = make_guide(tmp_path, bdchm_ref="0" * 40)
    found = V.check_bdchm_ref(V.load_guide(g), g, tmp_path)
    assert [(f.check, f.file) for f in found] == [("6.6", "study_guide_VT/manifest.tsv")]
    assert f"BDCHM_REF '{PIN}'" in found[0].message


def test_66_quiet_when_the_pins_agree(guide, tmp_path):
    assert V.check_bdchm_ref(guide, tmp_path / "study_guide_VT", tmp_path) == []


# -- through main: fingerprints and the unrun guide ---------------------------------------------

def _tree(root: Path, blocks: list) -> Path:
    make_guide(root)
    d = root / "priority_variables_transform" / "FHS-ingest"
    d.mkdir(parents=True)
    (d / "hdl.yaml").write_text(yaml.safe_dump(blocks, sort_keys=False), encoding="utf-8")
    return root


def _keys(monkeypatch, root: Path) -> tuple[int, list[dict]]:
    dump = root / "dump.jsonl"
    dump.unlink(missing_ok=True)
    monkeypatch.setenv("HV_ROOT", str(root))
    monkeypatch.setenv("HVLINT_DUMP_FINDINGS", str(dump))
    rc = V.main(["--cohort", "all"])
    rows = [json.loads(x) for x in dump.read_text(encoding="utf-8").splitlines()]
    return rc, [r for r in rows if r["check"].startswith("6.")]


def test_fingerprint_survives_inserting_another_block(tmp_path, monkeypatch):
    wrong = mo_block("OBA:VT0000184", {"value": "mg/dl"}, phv="phv00000007")
    rc, before = _keys(monkeypatch, _tree(tmp_path / "a", [wrong]))
    assert rc == 1
    assert [(r["check"], r["block"]) for r in before] == [("6.3", 0)]
    other = mo_block("OBA:VT0000184", {"value": "mg/dL"}, phv="phv00000008")
    rc, after = _keys(monkeypatch, _tree(tmp_path / "b", [other, wrong]))
    assert [(r["check"], r["block"]) for r in after] == [("6.3", 1)]
    assert before[0]["key"] == after[0]["key"]
    assert "MeasurementObservation@pht000001:phv00000007" in after[0]["key"]


def test_a_missing_guide_did_not_run(tmp_path, monkeypatch, capsys):
    root = _tree(tmp_path, [mo_block("OBA:VT0000184", {"value": "mg/dL"})])
    monkeypatch.setenv("HV_ROOT", str(root))
    assert V.main(["--guides-dir", str(tmp_path / "nope")]) == 1
    out = capsys.readouterr().out
    assert "[6.0] study guide not read, so Phase 6 DID NOT RUN" in out
    assert "check(s) did not run" in out


@pytest.mark.parametrize("folder, token", [("MESA-ingest", "MESA"),
                                           ("phs001119.v1", "phs001119.v1")])
def test_a_named_study_folder_with_no_spec_did_not_run(tmp_path, monkeypatch, capsys, folder,
                                                       token):
    """Review round 2 (R2-10-21): a named study folder that selects no spec file read as a clean
    Phase 6 run having checked nothing."""
    root = _tree(tmp_path, [mo_block("OBA:VT0000184", {"value": "mg/dL"})])
    d = root / "priority_variables_transform" / folder
    d.mkdir()
    (d / "_ids.yaml").write_text("mint_ids: true\n", encoding="utf-8")  # settings only
    monkeypatch.setenv("HV_ROOT", str(root))
    assert V.main(["--cohort", token]) == 1
    out = capsys.readouterr().out
    assert (f"No spec file selected for cohort '{token}' in "
            f"priority_variables_transform/{folder}/, so Phase 6 DID NOT RUN") in out
    # Control: the cohort that holds a spec still passes.
    assert V.main(["--cohort", "FHS"]) == 0, capsys.readouterr().out


def test_clean_tree_passes_through_main(tmp_path, monkeypatch, capsys):
    root = _tree(tmp_path, [mo_block("OBA:VT0000184", {"value": "mg/dL"})])
    monkeypatch.setenv("HV_ROOT", str(root))
    assert V.main([]) == 0, capsys.readouterr().out
