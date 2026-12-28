"""Phase 3 reads key spellings and "No" answers from the data, and skips settings files.

- 3.9 / 3.15: a ``value_mappings`` key maps a code when it equals the code, its declared label,
  or the var_report's observed spelling. Whatever style a study's data uses ("2. No", "2 = No",
  "2: No", "2) No") works when the var_report observes it; no spelling is synthesized.
- ``negative_answer``: an unlabelled 'N' / '0' reads as "No" only beside its observed
  affirmative counterpart.
- Every Phase 3 component skips ``_``-prefixed settings files (``_ids.yaml``).

Run: python -m pytest hv-lint/tests/test_phase3_observed_spellings.py
"""

import copy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT / "tests"))
sys.path.insert(0, str(HVLINT / "phase-3"))
import _e2e as E  # noqa: E402
import validate_semantic as vs  # noqa: E402

PHV = "phv00000001"
DECLARED = {"1": "Yes", "2": "No", "3": "Do not know"}
STYLES = ["{c}. {lbl}", "{c} = {lbl}", "{c}: {lbl}", "{c}) {lbl}", "{c} - {lbl}", "{c}", "{lbl}"]


def _case(observed: dict[str, int], keys: list[str], declared=DECLARED, slot="value_concept"):
    idx = vs.DetailIndex({PHV: vs.PhvDetail(
        "Q1", "pht000001", "encoded", None, "Ever told high blood pressure?", declared)})
    st = {PHV: SimpleNamespace(counts=observed)} if observed is not None else {}
    block = {"class_derivations": {"Observation": {"slot_derivations": {slot: {
        "populated_from": PHV, "value_mappings": {k: "x" for k in keys}}}}}}
    return block, idx, st


def _spelled(style: str) -> dict[str, str]:
    return {c: style.format(c=c, lbl=lbl) for c, lbl in DECLARED.items()}


@pytest.mark.parametrize("style", STYLES)
def test_observed_spelling_of_any_style_is_mapped(style):
    """The data spells its codes in ``style``; keys written the same way map every row."""
    sp = _spelled(style)
    observed = {sp["1"]: 40, sp["2"]: 55, sp["3"]: 5}
    block, idx, st = _case(observed, [sp["1"], sp["2"], sp["3"]])
    assert vs.check_value_mappings_completeness(block, 0, "X-ingest/x.yaml", idx, st) == []
    # 3.15: every key is observed and spells a declared code, so none is undocumented.
    assert vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st) == []


@pytest.mark.parametrize("style", [s for s in STYLES if s not in ("{c}", "{lbl}")])
def test_a_spelling_the_data_does_not_hold_is_never_synthesized(style):
    """The data holds bare codes; keys spelled in ``style`` never match a row."""
    sp = _spelled(style)
    block, idx, st = _case({"1": 40, "2": 55, "3": 5}, [sp["1"], sp["2"]])
    f39 = vs.check_value_mappings_completeness(block, 0, "X-ingest/x.yaml", idx, st)
    lost = {x.message.split("value '")[1].split("'")[0] for x in f39
            if x.severity in ("WARNING", "ERROR")}
    assert lost == {"1", "2"}
    f315 = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st)
    assert len(f315) == 1 and f315[0].severity == "ERROR" and "no key matches" in f315[0].message


@pytest.mark.parametrize("style", [s for s in STYLES if s not in ("{c}", "{lbl}")])
def test_without_observed_values_only_the_code_or_label_maps_a_declared_code(style):
    """No var_report counts: a key in ``style`` is not taken as the data's spelling."""
    sp = _spelled(style)
    block, idx, st = _case(None, [sp["1"], "2"])
    f39 = vs.check_value_mappings_completeness(block, 0, "X-ingest/x.yaml", idx, st)
    assert [x.severity for x in f39 if "code '1'" in x.message] == ["WARNING"]
    assert not [x for x in f39 if "code '2'" in x.message]
    f315 = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st)
    assert [(x.severity, sp["1"] in x.message) for x in f315] == [("WARNING", True)]
    # Control: the label is a declared form.
    block, idx, st = _case(None, ["Yes", "2", "3"])
    assert vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st) == []


def test_observed_key_that_spells_no_declared_code_is_still_undocumented():
    """Control for 3.15's undocumented-key INFO: an observed 'N' the dictionary does not declare.
    An observed "2 = Maybe", whose text after code 2 is not its label, is numbered with that code
    and contradicts it: an ERROR, not an undocumented key (test_phase3_numbered_contradiction)."""
    observed = {"1 = Yes": 40, "2 = Maybe": 10, "N": 50}
    block, idx, st = _case(observed, ["1 = Yes", "2 = Maybe", "N"])
    f = vs.check_phantom_codes(block, 0, "X-ingest/x.yaml", idx, st)
    undocumented = sorted(x.message.split("key '")[1].split("'")[0] for x in f
                          if "not in the data dictionary" in x.message)
    assert undocumented == ["N"]
    assert [x.severity for x in f if "'2 = Maybe' contradicts its code" in x.message] == ["ERROR"]


# -- B10: settings files are not specs ---------------------------------------------------------

COMPONENTS = ["validate_dbgap_crossref.py", "validate_semantic.py", "check_value_semantic.py",
              "check_status_semantic.py"]


def _ifia06a(vm: dict) -> dict:
    b = copy.deepcopy(E.fixture_block("aric_hist_my_inf_ifia06a.yaml"))
    b["class_derivations"]["Condition"]["slot_derivations"]["condition_status"][
        "value_mappings"] = vm
    return b


def _bad_block() -> dict:
    """A block every component would report: an unknown phv, a 3.18 follow-up mapped to ABSENT."""
    bad = _ifia06a({"N": "ABSENT", "Y": "HISTORICAL", "U": "UNKNOWN"})
    bad["class_derivations"]["Condition"]["slot_derivations"]["condition_concept"] = {
        "populated_from": "phv99999999"}
    return bad


def test_every_phase3_component_skips_a_settings_file_through_main(tmp_path):
    """A ``_`` file with no ``class_derivations`` (``_ids.yaml``: mint_ids, class_defaults) is a
    cohort settings file: no component reads it as a spec."""
    t = E.Tree(tmp_path / "skip", "ARIC")
    t.write("hist_my_inf.yaml", [_ifia06a({"Y": "HISTORICAL"})])
    (t.dir / "_ids.yaml").write_text(
        "mint_ids:\n  Condition: {prefix: X}\nclass_defaults:\n  Condition: {}\n",
        encoding="utf-8")
    for script in COMPONENTS:
        res = E.phase3(t, script)
        assert res.returncode == 0, (script, res.stdout[-1500:])
        assert "Found 1 YAML files" in res.stdout, script
        assert "_ids.yaml" not in res.stdout, script


def test_every_phase3_component_reads_every_file_linkml_map_translates(tmp_path):
    """linkml-map reads every ``*.yaml`` and ``*.yml`` under the ingest directory, recursively,
    ``_`` files included when they carry derivations (``_paths.spec_files``): each is linted."""
    for name in ("_extra.yaml", "more.yml", "sub/nested.yaml"):
        t = E.Tree(tmp_path / name.replace("/", "_"), "ARIC")
        t.write("hist_my_inf.yaml", [_ifia06a({"Y": "HISTORICAL"})])
        (t.dir / name).parent.mkdir(parents=True, exist_ok=True)
        t.write(name, [_bad_block()])
        for script in ("validate_dbgap_crossref.py", "check_status_semantic.py"):
            res = E.phase3(t, script)
            assert "Found 2 YAML files" in res.stdout, (name, script, res.stdout[-1500:])
            assert res.returncode == 1, (name, script, res.stdout[-1500:])
    # Control: the same failing block in an ordinary spec (``ids.yaml``) fails the same way.
    c = E.Tree(tmp_path / "control", "ARIC")
    c.write("hist_my_inf.yaml", [_ifia06a({"Y": "HISTORICAL"})])
    c.write("ids.yaml", [_bad_block()])
    assert E.phase3(c, "validate_dbgap_crossref.py").returncode == 1
    assert E.phase3(c, "check_status_semantic.py").returncode == 1
    # Control: the clean spec alone passes.
    ok = E.Tree(tmp_path / "clean", "ARIC")
    ok.write("hist_my_inf.yaml", [_ifia06a({"Y": "HISTORICAL"})])
    assert E.phase3(ok, "check_status_semantic.py").returncode == 0


# -- 3.18 on a variable with no code labels ----------------------------------------------------

def test_318_counts_any_absent_code_of_an_unlabelled_follow_up_through_main(tmp_path):
    """IFIA06A publishes no labels: whatever code is mapped to ABSENT emits ABSENT for a
    follow-up's respondents, so 3.18 reads it without assuming 'N' means "No"."""
    t = E.Tree(tmp_path / "u", "ARIC")
    t.write("hist_my_inf.yaml", [_ifia06a({"U": "ABSENT", "Y": "HISTORICAL"})])
    res = E.phase3(t, "check_status_semantic.py")
    lines = t.suggested(res)
    assert res.returncode == 1 and len(lines) == 1 and '"3.18"' in lines[0], res.stdout[-1500:]
    assert "maps 'U' -> ABSENT" in res.stdout
    # Control: nothing mapped to ABSENT, nothing to report.
    c = E.Tree(tmp_path / "c", "ARIC")
    c.write("hist_my_inf.yaml", [_ifia06a({"U": "UNKNOWN", "Y": "HISTORICAL"})])
    assert E.phase3(c, "check_status_semantic.py").returncode == 0


def test_39_ifia06a_no_is_still_excused_and_a_common_third_code_is_not(tmp_path):
    """3.9 through main: IFIA06A (N 291 / Y 52 / U 12, no labels) reads 'N' as the follow-up's
    "No" and does not ask for it. The same variable with 'U' as common as an answer does not:
    the pair is not read, and the dropped 'N' is reported."""
    t = E.Tree(tmp_path / "ok", "ARIC")
    t.write("hist_my_inf.yaml", [_ifia06a({"Y": "HISTORICAL", "U": "UNKNOWN"})])
    res = E.phase3(t, "validate_semantic.py")
    assert "drops observed value 'N'" not in res.stdout, res.stdout[-1500:]

    import check_status_semantic as css
    assert css.negative_answer("N", {}, {"N": 291, "Y": 52, "U": 12})
    assert not css.negative_answer("N", {}, {"N": 2332, "Y": 2933, "U": 3425})
