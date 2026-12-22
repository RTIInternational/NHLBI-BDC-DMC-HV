"""Rules 5.2 / 5.12 (fallback ids), 5.8, 5.10 and 1.8, each driven through its rule function on a
minimal synthetic spec, with a negative control that shows the finding still fires.

Run: python -m pytest hv-lint/tests/test_visit_fallbacks_and_intervals.py
"""

import sys
from pathlib import Path

import yaml

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-1", "phase-5"):
    sys.path.insert(0, str(HVLINT / sub) if sub else str(HVLINT))

import _visit_ids  # noqa: E402
import check_cross_file_pht_consistency as c18  # noqa: E402
import validate_visit_structure as vvs  # noqa: E402

NS = "https://w3id.org/bdchm/Visit"
SEED, SWITCH = "phv00000001", "phv00000002"
COUNTS = {SWITCH: {"1": 100, "4": 20, "7": 5}}
FALLBACK_EXPR = (f'uuid5("{NS}", str({{{SEED}}}) + ":" + case(({{{SWITCH}}} == 4, '
                 f"'STUDY VISIT 6 MONTHS'), (True, 'STUDY VISIT INITIAL')))")


def checks(findings, check=None):
    return [(f.check, f.severity) for f in findings if check is None or f.check == check]


def _tree(tmp_path, cohort="STUDY"):
    d = tmp_path / "priority_variables_transform" / f"{cohort}-ingest"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _visit_block(pht, expr, filter_rows=None):
    cd = {"populated_from": pht, "slot_derivations": {"id": {"expr": expr}}}
    if filter_rows:
        cd["filter_rows"] = filter_rows
    return {"class_derivations": {"Visit": cd}}


def _entity(pht, visit_expr, filter_rows=None, cls="MeasurementObservation"):
    cd = {"populated_from": pht, "slot_derivations": {
        "associated_visit": {"expr": visit_expr},
        "value_decimal": {"populated_from": "phv00000009"}}}
    if filter_rows:
        cd["filter_rows"] = filter_rows
    return {"class_derivations": {cls: cd}}


def _run_512(tmp_path, visit_blocks, entity_blocks, counts=COUNTS):
    d = _tree(tmp_path)
    (d / "visit.yaml").write_text(yaml.safe_dump(visit_blocks), encoding="utf-8")
    f = d / "x.yaml"
    f.write_text(yaml.safe_dump(entity_blocks), encoding="utf-8")
    reg = vvs.build_visit_registry(d / "visit.yaml", tmp_path)
    return vvs.check_5_12_id_coverage([f], tmp_path, reg, counts.get)


# -- 5.2: a fallback id a Visit block on the same table defines ----------------------------------

def test_52_same_table_visit_block_with_the_same_fallback_defines_it(tmp_path):
    assert _run_512(tmp_path, [_visit_block("pht000001", FALLBACK_EXPR)],
                    [_entity("pht000001", FALLBACK_EXPR)]) == []


def test_52_same_expression_up_to_whitespace_and_quotes_defines_it(tmp_path):
    respaced = FALLBACK_EXPR.replace(" + ", "+").replace("'", '"')
    assert _run_512(tmp_path, [_visit_block("pht000001", respaced)],
                    [_entity("pht000001", FALLBACK_EXPR)]) == []


def test_52_same_fallback_on_a_different_table_still_reports(tmp_path):
    """Negative control: fallback labels are not a cohort-wide set."""
    f = _run_512(tmp_path, [_visit_block("pht000002", FALLBACK_EXPR)],
                 [_entity("pht000001", FALLBACK_EXPR)])
    assert checks(f) == [("5.2", "WARNING")]
    assert "'STUDY VISIT INITIAL'" in f[0].message and "'1' (100 rows)" in f[0].message


def test_52_visit_block_with_another_filter_does_not_define_it(tmp_path):
    visit = _visit_block("pht000001", FALLBACK_EXPR, filter_rows=f"{{{SWITCH}}} == 4")
    assert checks(_run_512(tmp_path, [visit], [_entity("pht000001", FALLBACK_EXPR)])) == [
        ("5.2", "WARNING")]
    same = _visit_block("pht000001", FALLBACK_EXPR, filter_rows=f"{{{SWITCH}}} != 9")
    assert _run_512(tmp_path / "b", [same],
                    [_entity("pht000001", FALLBACK_EXPR, filter_rows=f"{{{SWITCH}}}  !=  9")]) == []


def test_52_same_namespace_and_parts_on_every_reaching_code_defines_it(tmp_path):
    """A Visit block written differently emits the entity's fallback id as its own fallback.
    Its label is not in the cohort-wide set (fallbacks never are), so only the per-code
    comparison on the same table can define it: codes 1 and 7 both get the same id."""
    def visit(arm):
        return (f'uuid5("{NS}", str({{{SEED}}}) + ":" + case(({{{SWITCH}}} == 4, '
                f"'STUDY VISIT 6 MONTHS'), {arm}, (True, 'STUDY VISIT INITIAL')))")
    same = visit(f"({{{SWITCH}}} == 9, 'STUDY VISIT NEVER')")
    assert _run_512(tmp_path, [_visit_block("pht000001", same)],
                    [_entity("pht000001", FALLBACK_EXPR)]) == []
    # Negative control: on code 7 this Visit block emits a different id, so 7 stays undefined.
    differs = visit(f"({{{SWITCH}}} == 7, 'STUDY VISIT OTHER')")
    f = _run_512(tmp_path / "b", [_visit_block("pht000001", differs)],
                 [_entity("pht000001", FALLBACK_EXPR)])
    assert checks(f) == [("5.2", "WARNING")] and "'7' (5 rows)" in f[0].message
    assert "'1' (100 rows)" not in f[0].message


def test_52_codes_the_block_filter_rejects_do_not_reach_the_fallback(tmp_path):
    expr = (f'uuid5("{NS}", str({{{SEED}}}) + ":" + case(({{{SWITCH}}} == \'1\', '
            f"'STUDY EXAM 1'), (True, 'STUDY UNKNOWN VISIT')))")
    visit = _visit_block("pht000001", f'uuid5("{NS}", str({{{SEED}}}) + ":STUDY EXAM 1")')
    filtered = _entity("pht000001", expr, filter_rows=f"{{{SWITCH}}} == 1")
    assert _run_512(tmp_path, [visit], [filtered]) == []
    # Negative control: the same block with no filter_rows reports the codes that reach it.
    f = _run_512(tmp_path / "b", [visit], [_entity("pht000001", expr)])
    assert checks(f) == [("5.2", "WARNING")]
    assert "'4' (20 rows), '7' (5 rows)" in f[0].message


def test_52_a_filter_that_cannot_be_evaluated_keeps_the_code(tmp_path):
    expr = (f'uuid5("{NS}", str({{{SEED}}}) + ":" + case(({{{SWITCH}}} == \'1\', '
            f"'STUDY EXAM 1'), (True, 'STUDY UNKNOWN VISIT')))")
    visit = _visit_block("pht000001", f'uuid5("{NS}", str({{{SEED}}}) + ":STUDY EXAM 1")')
    f = _run_512(tmp_path, [visit], [_entity("pht000001", expr,
                                             filter_rows="{phv00000005} == 1")])
    assert checks(f) == [("5.2", "WARNING")]


def test_fallback_reach_uses_the_shared_comparison_semantics():
    """``in`` does not coerce in linkml-map: a column read as a number may miss ``in ['1']`` and
    take the fallback, so that code counts as reaching it (the evaluator cannot tell)."""
    expr = f"case(({{{SWITCH}}} in ['1'], 'A'), (True, 'B'))"
    assert _visit_ids.fallback_reach(expr, COUNTS.get) == (
        SWITCH, {"B": {"1": 100, "4": 20, "7": 5}})
    # `==` coerces a numeric string, so '1' == 1 holds on either reading.
    expr = f"case(({{{SWITCH}}} == 1, 'A'), (True, 'B'))"
    assert _visit_ids.fallback_reach(expr, COUNTS.get) == (SWITCH, {"B": {"4": 20, "7": 5}})


# -- 5.8 ------------------------------------------------------------------------------------------

COPD_CASE = ("uuid5(\"https://w3id.org/bdchm/Visit\", str({phv00000001}) + \":\" + "
             "case(({phv00000002} == 1, 'COPDGene P2'), ({phv00000002} == 2, 'COPDGene P3')))")
# phv00000099 stands for the rest of the cohort: its interval names every phase the labels use.
DETAIL = {"phv00000009": {"coll_interval": "Collected in: P3", "name": "x"},
          "phv00000099": {"coll_interval": "Collected in: P1 P2 P3", "name": "other"}}


def _run_58(tmp_path, block, cohort="COPDGene"):
    f = _tree(tmp_path, cohort) / "x.yaml"
    f.write_text(yaml.safe_dump([block]), encoding="utf-8")
    return vvs.check_5_8_collection_interval([f], tmp_path, DETAIL)


def _condition(filter_rows=None, value_if_missing=None):
    status = {"populated_from": "phv00000009", "value_mappings": {"1": "PRESENT"}}
    if value_if_missing:
        status["value_if_missing"] = value_if_missing
    cd = {"populated_from": "pht000001", "slot_derivations": {
        "associated_visit": {"expr": COPD_CASE}, "condition_status": status}}
    if filter_rows:
        cd["filter_rows"] = filter_rows
    return {"class_derivations": {"Condition": cd}}


def test_58_condition_message_says_null_status_is_emitted_null(tmp_path):
    """A null status is 2.12's defect; the visit mismatch behind it is a WARNING here (B12)."""
    f = _run_58(tmp_path, _condition())
    assert checks(f) == [("5.8", "WARNING")]
    assert "skips value_mappings and no value_if_missing is set" in f[0].message
    assert "default to ABSENT" not in f[0].message


def test_58_condition_message_names_value_if_missing(tmp_path):
    f = _run_58(tmp_path, _condition(value_if_missing="ABSENT"))
    assert checks(f) == [("5.8", "CRITICAL")]
    assert "value_if_missing 'ABSENT'" in f[0].message


def test_58_an_arm_the_filter_rejects_is_skipped(tmp_path):
    assert _run_58(tmp_path, _condition(filter_rows="{phv00000002} == 2")) == []
    # Negative controls: no filter, and a filter that cannot be evaluated, keep the P2 arm.
    assert checks(_run_58(tmp_path / "b", _condition())) == [("5.8", "WARNING")]
    assert checks(_run_58(tmp_path / "c", _condition(filter_rows="{phv00000077} == 2"))) == [
        ("5.8", "WARNING")]


def test_58_reads_a_nested_associated_visit(tmp_path):
    nested = {"populated_from": "pht000001", "slot_derivations": {
        "associated_visit": {"expr": COPD_CASE},
        "value_quantity": {"class_derivations": [{"Quantity": {"slot_derivations": {
            "value_decimal": {"populated_from": "phv00000009"}}}}]}}}
    block = {"class_derivations": {"MeasurementObservationSet": {
        "populated_from": "pht000001", "slot_derivations": {
            "observations": {"class_derivations": [{"MeasurementObservation": nested}]}}}}}
    f = _run_58(tmp_path, block)
    assert checks(f) == [("5.8", "ERROR")]
    assert f[0].message.startswith("MeasurementObservation visit case includes phases [P2]")


def test_58_sub_phase_map_is_per_cohort(tmp_path):
    p3b = {"class_derivations": {"MeasurementObservation": {
        "populated_from": "pht000001", "slot_derivations": {
            "associated_visit": {"expr": COPD_CASE.replace("'COPDGene P2'", "'COPDGene P3B'")},
            "value_decimal": {"populated_from": "phv00000009"}}}}}
    assert _run_58(tmp_path, p3b) == []
    # A cohort that declares no sub-phases gets no P3 -> P3B roll-up, and P3B is no phase of its
    # intervals, so 5.8 does not judge the label: an INFO, not a pass and not an ERROR.
    other = _run_58(tmp_path / "b", p3b, cohort="OTHER")
    assert checks(other) == [("5.8", "INFO")]
    assert "not applicable to 1 visit label(s) of cohort OTHER" in other[0].message
    assert "'COPDGene P3B'" in other[0].message
    assert _visit_ids.expand_ci_phases({"P3"}, _visit_ids.sub_phases("OTHER")) == {"P3"}
    assert _visit_ids.expand_ci_phases({"P3"}, None) == {"P3"}
    assert _visit_ids.sub_phases(None) == {}


# -- 5.10 -----------------------------------------------------------------------------------------

def _run_510(tmp_path, visit_ns, entity_ns, nested=False):
    d = _tree(tmp_path)
    vexpr = f'uuid5("{visit_ns}", str({{{SEED}}}) + ":STUDY EXAM 1")'
    (d / "visit.yaml").write_text(yaml.safe_dump([_visit_block("pht000001", vexpr)]),
                                  encoding="utf-8")
    eexpr = f'uuid5("{entity_ns}", str({{{SEED}}}) + ":STUDY EXAM 1")'
    block = _entity("pht000001", eexpr)
    if nested:
        inner = block["class_derivations"]["MeasurementObservation"]
        block = {"class_derivations": {"MeasurementObservationSet": {
            "populated_from": "pht000001", "slot_derivations": {
                "observations": {"class_derivations": [{"MeasurementObservation": inner}]}}}}}
    f = d / "x.yaml"
    f.write_text(yaml.safe_dump([block]), encoding="utf-8")
    reg = vvs.build_visit_registry(d / "visit.yaml", tmp_path)
    return vvs.check_5_10_uuid5_namespace(reg, [], [d / "visit.yaml", f], tmp_path)


def test_510_namespace_must_equal_the_canonical_url(tmp_path):
    assert _run_510(tmp_path, NS, NS) == []
    f = _run_510(tmp_path / "b", NS + "X", NS + "/")
    assert [(x.file.rsplit("/", 1)[-1], x.severity) for x in f] == [
        ("visit.yaml", "CRITICAL"), ("x.yaml", "CRITICAL")]


def test_510_reads_a_nested_associated_visit(tmp_path):
    assert _run_510(tmp_path, NS, NS, nested=True) == []
    f = _run_510(tmp_path / "b", NS, "https://example.org/Visit", nested=True)
    assert checks(f) == [("5.10", "CRITICAL")]
    assert f[0].message.startswith("MeasurementObservation.associated_visit")


# -- 1.8 -----------------------------------------------------------------------------------------

def _ref(file, labels, phvs, pht="pht002239"):
    return c18.PhtVisitRef(pht, frozenset(labels), file, 0, "Condition", frozenset(phvs))


INTERVALS = {"phv1": "Collected in: P1 P2", "phv2": "Collected in: P2 P3",
             "phv3": "Collected in: P2 P3 P4"}


def test_18_overlap_justified_by_collection_intervals_on_both_sides_is_silent():
    a = _ref("COPDGene-ingest/a.yaml", {"COPDGene P1", "COPDGene P2"}, {"phv1"})
    b = _ref("COPDGene-ingest/b.yaml", {"COPDGene P2", "COPDGene P3", "COPDGene P3B"}, {"phv2"})
    assert c18.check_cross_file_pht_consistency([a, b], None, INTERVALS) == []
    # Without the intervals, the same pair is the WARNING it always was.
    assert checks(c18.check_cross_file_pht_consistency([a, b])) == [("1.8", "WARNING")]


def test_18_a_label_set_omitting_a_collected_phase_still_warns():
    a = _ref("COPDGene-ingest/a.yaml", {"COPDGene P1", "COPDGene P2"}, {"phv1"})
    b = _ref("COPDGene-ingest/b.yaml", {"COPDGene P2", "COPDGene P3"}, {"phv3"})  # omits P4
    assert checks(c18.check_cross_file_pht_consistency([a, b], None, INTERVALS)) == [
        ("1.8", "WARNING")]
    # A label phase the variable was not collected at is not justified either.
    c = _ref("COPDGene-ingest/c.yaml", {"COPDGene P2", "COPDGene P3", "COPDGene P5"}, {"phv2"})
    assert checks(c18.check_cross_file_pht_consistency([a, c], None, INTERVALS)) == [
        ("1.8", "WARNING")]


def test_18_sub_phase_alias_is_read_only_for_the_cohort_that_declares_it():
    a = _ref("OTHER-ingest/a.yaml", {"OTHER P1", "OTHER P2"}, {"phv1"})
    b = _ref("OTHER-ingest/b.yaml", {"OTHER P2", "OTHER P3", "OTHER P3B"}, {"phv2"})
    assert checks(c18.check_cross_file_pht_consistency([a, b], None, INTERVALS)) == [
        ("1.8", "WARNING")]


def test_18_fhs_table_name_rule_runs_only_for_a_table_name_cohort():
    tables = {"pht000500": {"name": "ex1_5s", "description": ""}}
    other = _ref("NEWSTUDY-ingest/a.yaml", {"NEWSTUDY VISIT 2"}, set(), pht="pht000500")
    assert c18.check_cross_file_pht_consistency([other], tables) == []
    fhs = _ref("FHS-ingest/a.yaml", {"FHS OFFSPRING EXAM 4"}, set(), pht="pht000500")
    assert checks(c18.check_cross_file_pht_consistency([fhs], tables)) == [("1.8", "ERROR")]


_V1, _V2, _F = "phv00000011", "phv00000012", "phv00000019"   # real-format ids: blocks are parsed


def _copd_block(labels, value_phv, filter_phv=None):
    arms = ", ".join(f'(eq({{phv00000099}}, {i}), "{lab}")' for i, lab in enumerate(sorted(labels)))
    cls = {"populated_from": "pht002239", "slot_derivations": {
        "associated_visit": {"expr": f"case({arms})"},
        "condition_status": {"populated_from": value_phv}}}
    if filter_phv:
        cls["filter_rows"] = f"str({{{filter_phv}}}) in ['1', '2']"
    return {"class_derivations": {"Condition": cls}}


def test_18_a_variable_read_only_in_filter_rows_does_not_unjustify_an_overlap():
    """COPDGene P1/P2 history blocks filter on phase_study (collected P1-P3): the filter picks
    rows, so the block is justified by its value variable alone, through the real extractor."""
    intervals = {_V1: INTERVALS['phv1'], _V2: INTERVALS['phv2'], _F: "Collected in: P1 P2 P3"}
    (a,) = c18._extract_visit_refs(
        _copd_block({"COPDGene P1", "COPDGene P2"}, _V1, _F), 0, "COPDGene-ingest/a.yaml")
    (b,) = c18._extract_visit_refs(
        _copd_block({"COPDGene P2", "COPDGene P3", "COPDGene P3B"}, _V2), 0,
        "COPDGene-ingest/b.yaml")
    assert a.filter_only_phvs == {_F}
    assert c18.check_cross_file_pht_consistency([a, b], None, intervals) == []


def test_18_a_filter_variable_that_is_also_a_value_still_counts():
    intervals = {_V1: INTERVALS['phv1'], _V2: INTERVALS['phv2'], _F: "Collected in: P1 P2 P3"}
    (a,) = c18._extract_visit_refs(
        _copd_block({"COPDGene P1", "COPDGene P2"}, _F, _F), 0, "COPDGene-ingest/a.yaml")
    (b,) = c18._extract_visit_refs(
        _copd_block({"COPDGene P2", "COPDGene P3", "COPDGene P3B"}, _V2), 0,
        "COPDGene-ingest/b.yaml")
    assert a.filter_only_phvs == frozenset()
    assert checks(c18.check_cross_file_pht_consistency([a, b], None, intervals)) == [
        ("1.8", "WARNING")]


def test_18_a_block_that_reads_only_filter_variables_is_not_justified():
    intervals = {_V1: INTERVALS['phv1'], _V2: INTERVALS['phv2'], _F: "Collected in: P1 P2"}
    a = c18.PhtVisitRef("pht002239", frozenset({"COPDGene P1", "COPDGene P2"}),
                        "COPDGene-ingest/a.yaml", 0, "Condition", frozenset({_F}), "",
                        frozenset({_F}))
    assert not c18._justified(a, intervals)
