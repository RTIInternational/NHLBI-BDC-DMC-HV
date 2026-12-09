"""Phase 5 checks 5.3, 5.4, 5.6, 5.8, 5.9 and 5.10, each through the real ``main()``.

A unit test of a rule function proves the rule; only a run of the component proves ``main()``
calls it. Each test writes a minimal spec tree that makes one rule fire and asserts its rule id
and a fragment of its message in the component's own output, beside a control tree on which that
rule is silent.

Run: python -m pytest hv-lint/tests/test_phase5_checks_through_main.py
"""

import sys
from pathlib import Path

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT / "tests"))
import _e2e as E  # noqa: E402

FHS_PHT, FHS_SEED, FHS_LABEL = "pht000012", "phv00001559", "FHS ORIGINAL EXAM 10"


def _fhs_tree(tmp_path: Path, **slots) -> E.Tree:
    """An FHS tree holding one Visit block, its slot derivations overridden by ``slots``."""
    t = E.Tree(tmp_path, "FHS")
    block = E.visit_block(FHS_PHT, FHS_SEED, FHS_LABEL)
    block["class_derivations"]["Visit"]["slot_derivations"].update(slots)
    t.write("visit.yaml", [block])
    return t


def _clean(tmp_path: Path, fragment: str) -> None:
    """The control: the unmodified FHS tree's output does not contain ``fragment``."""
    res = E.phase5(_fhs_tree(tmp_path / "control"))
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert fragment not in res.stdout, res.stdout[-2000:]


def _run(t: E.Tree):
    res = E.phase5(t)
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    return res


def test_53_visit_table_absent_from_the_release_through_main(tmp_path):
    _clean(tmp_path, "[5.3]")
    t = E.Tree(tmp_path / "t", "FHS")
    t.write("visit.yaml", [E.visit_block("pht999999", FHS_SEED, FHS_LABEL)])
    res = _run(t)
    assert res.returncode == 1, res.stdout[-2000:]
    assert ("[5.3] Visit 'FHS ORIGINAL EXAM 10' references PHT 'pht999999' which is not in the "
            "dbGaP PHV index for FHS") in res.stdout, res.stdout[-2000:]


def test_54_age_formula_through_main(tmp_path):
    _clean(tmp_path, "[5.4] Visit 'FHS ORIGINAL EXAM 10' age")
    t = _fhs_tree(tmp_path / "t",
                  age_at_visit_start={"expr": "{phv99999999} * 365"},
                  age_at_visit_end={"expr": "{phv00001559}"})
    res = _run(t)
    assert res.returncode == 1, res.stdout[-2000:]
    assert ("[5.4] Visit 'FHS ORIGINAL EXAM 10' age expression references unknown PHV "
            "'phv99999999'") in res.stdout, res.stdout[-2000:]
    assert ("[5.4] Visit 'FHS ORIGINAL EXAM 10' age_at_visit_end does not contain '* 365' "
            "conversion") in res.stdout, res.stdout[-2000:]


def test_56_visit_no_spec_references_through_main(tmp_path):
    t = _fhs_tree(tmp_path)
    res = _run(t)
    assert ("[5.6] Visit block (labels include 'FHS ORIGINAL EXAM 10') -- no labels referenced "
            "by any transform file") in res.stdout, res.stdout[-2000:]
    # A spec whose associated_visit names the label silences it.
    ref = {"class_derivations": {"MeasurementObservation": {
        "populated_from": FHS_PHT, "slot_derivations": {
            "associated_visit": {"expr": f'uuid5("https://w3id.org/bdchm/Visit", '
                                         f'str({{{FHS_SEED}}}) + ":{FHS_LABEL}")'},
            "value_decimal": {"populated_from": FHS_SEED}}}}}
    t.write("measure.yaml", [ref])
    res = _run(t)
    assert "[5.6]" not in res.stdout, res.stdout[-2000:]


def test_58_phase_the_variable_was_not_collected_at_through_main(tmp_path):
    """COPDGene phv00568929 (currmedhighbp) is "Collected in: P3"; a case routing its rows to P2
    makes NaN rows there."""
    def visit_expr(arms: str) -> str:
        return f'uuid5("https://w3id.org/bdchm/Visit", str({{phv00159568}}) + ":" + case({arms}))'

    def tree(sub: str, phase: str) -> E.Tree:
        t = E.Tree(tmp_path / sub, "COPDGene")
        arm = f"({{phv00568798}} == '{phase}', 'COPDGene {phase}')"
        t.write("visit.yaml", [{"class_derivations": {"Visit": {
            "populated_from": "pht002239", "slot_derivations": {
                "id": {"expr": visit_expr(arm)},
                "associated_participant": {"expr": 'uuid5("https://w3id.org/bdchm/Participant", '
                                                   'str({phv00159568}) + ":COPDGene")'},
                "age_at_visit_start": {"expr": "{phv00568808} * 365"}}}}}])
        t.write("drug.yaml", [{"class_derivations": {"DrugExposure": {
            "populated_from": "pht002239", "slot_derivations": {
                "associated_visit": {"expr": visit_expr(arm)},
                "value_string": {"populated_from": "phv00568929"}}}}}])
        return t

    covered = _run(tree("p3", "P3"))
    assert "is only collected at" not in covered.stdout, covered.stdout[-2000:]
    res = _run(tree("p2", "P2"))
    assert res.returncode == 1, res.stdout[-2000:]
    assert ("[5.8] DrugExposure visit case includes phases [P2] but phv00568929 (currmedhighbp) "
            "is only collected at [P3]") in res.stdout, res.stdout[-2000:]


def test_59_visit_id_as_a_plain_value_through_main(tmp_path):
    _clean(tmp_path, "[5.9]")
    t = _fhs_tree(tmp_path / "t", id={"value": FHS_LABEL})
    res = _run(t)
    assert res.returncode == 1, res.stdout[-2000:]
    assert "[5.9] Visit.id uses plain value: 'FHS ORIGINAL EXAM 10'" in res.stdout, (
        res.stdout[-2000:])


def test_510_visit_id_under_another_namespace_through_main(tmp_path):
    _clean(tmp_path, "[5.10]")
    t = _fhs_tree(tmp_path / "t", id={
        "expr": f'uuid5("https://w3id.org/bdchm/VisitX", str({{{FHS_SEED}}}) + ":{FHS_LABEL}")'})
    res = _run(t)
    assert res.returncode == 1, res.stdout[-2000:]
    assert ("[5.10] Visit.id uuid5 uses non-canonical namespace -- must use "
            "'https://w3id.org/bdchm/Visit'") in res.stdout, res.stdout[-2000:]
