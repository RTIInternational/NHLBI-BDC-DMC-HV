"""Phase 5: a (True, ...) arm is a fallback only for codes the expression does not name (5.2),
Visit blocks are found in any spec file (5.0 / 5.1 / 5.2), every did-not-run finding is marked
unrun (5.0, the release check, the missing value-count and detail indexes), the linkml-map
source precedence of id slots in the registry and in ``_id_sites``, ``_emits``' single-certain-id
rule, and a label naming two phases in 5.8. Each fix is driven through its rule function or
``main()`` on a minimal synthetic spec, with a negative control that shows the finding still
fires.

Run: python -m pytest hv-lint/tests/test_phase5_named_fallbacks_and_visit_files.py
"""

import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-5", "tests"):
    sys.path.insert(0, str(HVLINT / sub) if sub else str(HVLINT))

import _e2e as E  # noqa: E402
import _visit_ids  # noqa: E402
import validate_visit_structure as vvs  # noqa: E402

NS = "https://w3id.org/bdchm/Visit"
P, S, Q = "phv00000001", "phv00000002", "phv00000003"


def checks(findings, check=None):
    return [(f.check, f.severity) for f in findings if check is None or f.check == check]


def u(case):
    return f'uuid5("{NS}", str({{{P}}}) + ":" + {case})'


def vb(pht, expr, flt=None):
    cd = {"populated_from": pht, "slot_derivations": {"id": {"expr": expr}}}
    if flt:
        cd["filter_rows"] = flt
    return {"class_derivations": {"Visit": cd}}


def ent(pht, visit_slot, cls="MeasurementObservation"):
    if isinstance(visit_slot, str):
        visit_slot = {"expr": visit_slot}
    return {"class_derivations": {cls: {"populated_from": pht, "slot_derivations": {
        "associated_visit": visit_slot, "value_decimal": {"populated_from": "phv00000009"}}}}}


def setup(tmp_path, visits, ents):
    d = tmp_path / "priority_variables_transform" / "STUDY-ingest"
    d.mkdir(parents=True)
    (d / "visit.yaml").write_text(yaml.safe_dump(visits), encoding="utf-8")
    f = d / "x.yaml"
    f.write_text(yaml.safe_dump(ents), encoding="utf-8")
    return vvs.build_visit_registry(d / "visit.yaml", tmp_path), f


def run_52(tmp_path, visits, ents, counts):
    """5.2 as main() runs it: the label half and the fallback half."""
    reg, f = setup(tmp_path, visits, ents)
    refs, _ = vvs.scan_transform_file(f, tmp_path)
    return (vvs.check_5_2_referential_integrity(reg, refs, counts.get)
            + vvs.check_5_12_id_coverage([f], tmp_path, reg, counts.get))


# -- 5.2: a (True, ...) arm reached by a code the expression names is not a fallback ------------

def guarded(inner_true_arm):
    """The FHS blood_pressure shape: a guard naming codes 1 and 7, and an inner case() whose last
    arm takes the 7 rows."""
    return (f"case(({{{S}}} == '1' or {{{S}}} == '7', uuid5(\"{NS}\", str({{{P}}}) + \":\" + "
            f"case(({{{S}}} == '1', 'S OFFSPRING'), {inner_true_arm}) + ' EXAM 6')), "
            f"(True, None))")


NAMED_TRUE = guarded("(True, 'S OMNI 1')")
RESPELLED = guarded(f"({{{S}}} == '7', 'S OMNI 1')")
COUNTS = {S: {"0": 5, "1": 10, "7": 490}}
# The Visit definitions live on another table, as FHS's exam-6 Visit does.
DEFINED = [vb("pht000002", u(f"case(({{{S}}} == 1, 'S OFFSPRING'), ({{{S}}} == 7, 'S OMNI 1'), "
                             f"(True, 'S UNKNOWN')) + ' EXAM 6'"))]
UNDEFINED = [vb("pht000002", u(f"case(({{{S}}} == 1, 'S OFFSPRING'), (True, 'S UNKNOWN')) "
                               f"+ ' EXAM 6'"))]


def test_true_arm_reached_by_a_named_code_is_not_a_fallback(tmp_path):
    """Code 7 is named by the enclosing guard, so the (True, 'S OMNI 1') arm is its intended
    arm: the label is checked as a label, and the cohort defines it -- no 5.2."""
    assert run_52(tmp_path, DEFINED, [ent("pht000001", NAMED_TRUE)], COUNTS) == []


def test_respelling_the_arm_gives_the_same_result(tmp_path):
    """``(True, X)`` and ``({S} == '7', X)`` are the same expression on the rows that reach them,
    defined or not."""
    for i, visits in enumerate((DEFINED, UNDEFINED)):
        a = run_52(tmp_path / f"a{i}", visits, [ent("pht000001", NAMED_TRUE)], COUNTS)
        b = run_52(tmp_path / f"b{i}", visits, [ent("pht000001", RESPELLED)], COUNTS)
        assert [(f.check, f.severity, f.message) for f in a] == \
            [(f.check, f.severity, f.message) for f in b]
    # With the label undefined both spellings report it, as a label the cohort lacks.
    assert checks(a) == [("5.2", "WARNING")]
    assert "label 'S OMNI 1 EXAM 6' not found" in a[0].message


def test_enumerator_yields_the_named_true_arm_as_a_label():
    values = _visit_ids.enumerate_ids(NAMED_TRUE)
    assert "S OMNI 1 EXAM 6" in _visit_ids.labels(values)
    assert _visit_ids.fallback_ids(NAMED_TRUE, COUNTS.get) == (S, {})


def test_a_real_catch_all_under_a_guard_is_still_a_fallback(tmp_path):
    """Negative control (#894 D3): code 9 is named by no condition, so it reaches the (True, ...)
    arm as a fallback, and another table's label does not define it."""
    expr = (f"case(({{{S}}} != '3', uuid5(\"{NS}\", str({{{P}}}) + \":\" + "
            f"case(({{{S}}} == '1', 'S OFFSPRING'), (True, 'S OMNI 1')) + ' EXAM 6')), "
            f"(True, None))")
    out = run_52(tmp_path, DEFINED, [ent("pht000001", expr)], {S: {"1": 10, "9": 4}})
    assert checks(out) == [("5.2", "WARNING")]
    assert "fallback label 'S OMNI 1 EXAM 6'" in out[0].message and "'9' (4 rows)" in \
        out[0].message


def test_a_flat_catch_all_is_still_a_fallback(tmp_path):
    """Negative control: the plain ``(True, 'UNKNOWN')`` default of a flat case()."""
    expr = u(f"case(({{{S}}} == '1', 'S A'), (True, 'S DEFAULT'))")
    out = run_52(tmp_path, [vb("pht000002", expr)], [ent("pht000001", expr)],
                 {S: {"1": 10, "5": 2}})
    assert checks(out) == [("5.2", "WARNING")]
    assert "fallback label 'S DEFAULT'" in out[0].message and "'5' (2 rows)" in out[0].message


def test_a_named_code_on_an_undecidable_path_stays_a_fallback(tmp_path):
    """Fail safe: the earlier arm also tests Q, which is unknown, so code 7 may reach the
    (True, ...) arm without the author routing it there -- it stays a fallback."""
    expr = u(f"case(({{{S}}} == '7' and {{{Q}}} == '1', 'S A'), (True, 'S B'))")
    assert "S B" not in _visit_ids.labels(_visit_ids.enumerate_ids(expr))


# -- 5.0 / 5.2: Visit blocks in any spec file ----------------------------------------------------

FHS_PHT, FHS_SEED = "pht003099", "phv00177926"


def _entity(label, pht=FHS_PHT):
    return {"class_derivations": {"MeasurementObservation": {
        "populated_from": pht, "slot_derivations": {"associated_visit": {
            "expr": f'uuid5("{NS}", str({{{FHS_SEED}}}) + ":{label}")'}}}}}


def _dump(t):
    dump = t.tmp / "dump.jsonl"
    dump.unlink(missing_ok=True)
    res = E.phase5(t, extra_env={"HVLINT_DUMP_FINDINGS": str(dump)})
    rows = ([json.loads(x) for x in dump.read_text(encoding="utf-8").splitlines()]
            if dump.is_file() else [])
    return res, rows


@pytest.mark.parametrize("where", ["visit.yml", "visits/exams.yaml"])
def test_visits_outside_visit_yaml_are_found(tmp_path, where):
    t = E.Tree(tmp_path, "FHS")
    vf = t.dir / where
    vf.parent.mkdir(parents=True, exist_ok=True)
    vf.write_text(yaml.safe_dump([E.visit_block(FHS_PHT, FHS_SEED, "FHS EXAM 1")]),
                  encoding="utf-8")
    t.write("bp.yaml", [_entity("FHS EXAM 1"), _entity("FHS EXAM 2")])
    res, rows = _dump(t)
    assert "Visit blocks: 1" in res.stdout, res.stdout[-2000:]
    assert not [r for r in rows if r["check"] == "5.0"]
    r52 = [r for r in rows if r["check"] == "5.2"]
    assert [r["message"] for r in r52] == [
        f"MeasurementObservation.associated_visit label 'FHS EXAM 2' not found in "
        f"priority_variables_transform/FHS-ingest/{where}"]


def test_a_cohort_with_no_visit_block_does_not_run(tmp_path):
    """Negative control: a file named visit.yaml without a Visit block defines no Visit."""
    t = E.Tree(tmp_path, "FHS")
    t.write("visit.yaml", [_entity("FHS EXAM 1")])
    res, rows = _dump(t)
    assert res.returncode == 1
    assert [r["message"] for r in rows if r["check"] == "5.0"] == [
        "No Visit block found in any spec file for cohort FHS, so Phase 5 DID NOT RUN for it"]


def test_a_sub_visit_yaml_that_is_not_the_registry_is_checked_by_52(tmp_path):
    t = E.Tree(tmp_path, "FHS")
    t.write("visit.yaml", [E.visit_block(FHS_PHT, FHS_SEED, "FHS EXAM 1")])
    (t.dir / "sub").mkdir()
    (t.dir / "sub" / "visit.yaml").write_text(
        yaml.safe_dump([_entity("FHS EXAM 9")]), encoding="utf-8")
    res, rows = _dump(t)
    r52 = [r for r in rows if r["check"] == "5.2"]
    assert [(r["file"], r["severity"]) for r in r52] == [("FHS-ingest/sub/visit.yaml", "WARNING")]
    assert "'FHS EXAM 9' not found" in r52[0]["message"]


def test_visit_blocks_in_two_files_form_one_registry(tmp_path):
    """A duplicate across files is the same-table 5.1 ERROR, naming the other file."""
    d = tmp_path / "priority_variables_transform" / "STUDY-ingest"
    d.mkdir(parents=True)
    a, b = d / "visit.yaml", d / "more.yml"
    a.write_text(yaml.safe_dump([vb("pht000001", u("'V1'"))]), encoding="utf-8")
    b.write_text(yaml.safe_dump([vb("pht000001", u("'V1'"))]), encoding="utf-8")
    reg = vvs.build_visit_registry(vvs.visit_files([a, b]), tmp_path)
    assert {x.file for x in reg.blocks} == {
        "priority_variables_transform/STUDY-ingest/visit.yaml",
        "priority_variables_transform/STUDY-ingest/more.yml"}
    out = vvs.check_5_1_uniqueness(reg)
    assert checks(out) == [("5.1", "ERROR")]
    assert " of priority_variables_transform/STUDY-ingest/" in out[0].message


# -- 5.0: every did-not-run finding is marked unrun ---------------------------------------------

def _fhs_ok(tmp_path):
    t = E.Tree(tmp_path, "FHS")
    t.write("visit.yaml", [E.visit_block(FHS_PHT, FHS_SEED, "FHS EXAM 1")])
    t.write("bp.yaml", [_entity("FHS EXAM 1")])
    return t


def test_an_update_with_a_broken_spec_refuses(tmp_path):
    t = _fhs_ok(tmp_path)
    (t.dir / "broken.yaml").write_text("- x: [unclosed\n", encoding="utf-8")
    t.baseline.write_text("{}\n", encoding="utf-8")
    res = t.run("phase-5/validate_visit_structure.py", "--cohort", "FHS", "--cache-dir",
                str(E.CACHE), mode="update")
    assert res.returncode == 1
    assert "refusing to update" in res.stdout and "did not run" in res.stdout, \
        res.stdout[-3000:]
    assert t.baseline.read_text(encoding="utf-8") == "{}\n"


def test_an_update_without_a_broken_spec_is_not_refused(tmp_path):
    """Negative control: the same tree with every check run updates."""
    t = _fhs_ok(tmp_path)
    res = t.run("phase-5/validate_visit_structure.py", "--cohort", "FHS", "--cache-dir",
                str(E.CACHE), mode="update")
    assert "refusing to update" not in res.stdout, res.stdout[-3000:]


def test_a_listed_parse_failure_still_fails_at_critical(tmp_path):
    t = _fhs_ok(tmp_path)
    (t.dir / "broken.yaml").write_text("- x: [unclosed\n", encoding="utf-8")
    first = E.phase5(t)
    lines = [x for x in t.list_as_known(first, 882) if "broken.yaml" in x]
    assert lines, first.stdout[-3000:]
    t.ki.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res = t.run("phase-5/validate_visit_structure.py", "--cohort", "FHS", "--cache-dir",
                str(E.CACHE), "--fail-on", "critical")
    assert res.returncode == 1
    assert "a did-not-run finding cannot be listed as a known issue" in res.stdout


@pytest.mark.parametrize("missing", ["_stats", "_detail"])
def test_a_missing_index_is_a_did_not_run_finding(tmp_path, missing):
    t = _fhs_ok(tmp_path)
    cache = tmp_path / "cache"
    shutil.copytree(E.CACHE, cache)
    key = next(p.name[: -len(f"{missing}.json.gz")] for p in cache.glob(f"phs000007*{missing}"
                                                                         f".json.gz"))
    (cache / f"{key}{missing}.json.gz").unlink()
    res = t.run("phase-5/validate_visit_structure.py", "--cohort", "FHS", "--cache-dir",
                str(cache), mode="update")
    assert "refusing to update" in res.stdout, res.stdout[-3000:]
    assert "check(s) did not run" in res.stdout
    if missing == "_stats":
        assert "fallback-reachability halves of checks 5.1 and 5.2" in res.stdout


# -- linkml-map source precedence through the registry and _id_sites ---------------------------

def test_registry_reads_value_before_expr(tmp_path):
    """``value`` outranks ``expr``: the Visit id is the static value, so 5.9 reports it."""
    expr = u("'FROM EXPR'")
    for sub, slot, static in (("a", {"value": "V STATIC", "expr": expr}, True),
                              ("b", {"value": None, "expr": expr}, False)):
        d = tmp_path / sub / "priority_variables_transform" / "STUDY-ingest"
        d.mkdir(parents=True)
        f = d / "visit.yaml"
        f.write_text(yaml.safe_dump([{"class_derivations": {"Visit": {
            "populated_from": "pht000001", "slot_derivations": {"id": slot}}}}]),
            encoding="utf-8")
        reg = vvs.build_visit_registry(f, tmp_path / sub)
        out = vvs.check_5_9_uuid5_format(reg, [])
        if static:
            assert reg.static_ids == {"V STATIC"} and reg.blocks[0].id_expr is None
            assert checks(out) == [("5.9", "ERROR")]
        else:
            assert reg.all_labels == {"FROM EXPR"} and out == []


def test_id_sites_read_value_before_expr(tmp_path):
    """A set ``value`` makes the associated_visit ``expr`` dead, so 5.12 does not parse it."""
    bad = "case(({x} ==, 'oops'))"
    for sub, slot, expect in (("a", {"value": "V1", "expr": bad}, []),
                              ("b", {"expr": bad}, [("5.12", "WARNING")])):
        reg, f = setup(tmp_path / sub, [vb("pht000001", u("'V1'"))], [ent("pht000001", slot)])
        assert checks(vvs.check_5_12_id_coverage([f], tmp_path / sub, reg, {}.get)) == expect
        assert len(list(vvs._id_sites(yaml.safe_load(f.read_text(encoding="utf-8"))[0]))) == \
            (0 if "value" in slot else 1)


# -- _emits: a peer defines a fallback only with one certain id ---------------------------------

ENTITY_FALLBACK = u(f"case(({{{S}}} == 4, 'V 6M'), (True, 'V INITIAL'))")
OTHER_FALLBACK = u(f"case(({{{S}}} == 4, 'V 6M'), (True, 'V OTHER'))")
# On code 1 the peer emits 'V INITIAL' when Q == 1 and 'V OTHER' otherwise: two ids, no None.
TWO_WAY_PEER = vb("pht000001", u(f"case(({{{S}}} == 4, 'V 6M'), "
                                 f"({{{S}}} == 1 and {{{Q}}} == 1, 'V INITIAL'), "
                                 f"({{{S}}} == 1, 'V OTHER'))"))


@pytest.mark.parametrize("entity", [ENTITY_FALLBACK, OTHER_FALLBACK], ids=["initial", "other"])
def test_a_peer_whose_arm_tests_a_second_variable_does_not_define_the_fallback(tmp_path, entity):
    """Neither id is certain on code 1, so neither fallback is defined -- whichever of the two
    the peer's id set happens to list first."""
    out = run_52(tmp_path, [TWO_WAY_PEER], [ent("pht000001", entity)], {S: {"1": 100, "4": 2}})
    assert checks(out) == [("5.2", "WARNING")]


def test_a_peer_with_one_certain_id_defines_the_fallback(tmp_path):
    """Negative control: the same peer without the second test emits one id on code 1."""
    certain = vb("pht000001", u(f"case(({{{S}}} == 4, 'V 6M'), ({{{S}}} == 1, 'V INITIAL'))"))
    assert run_52(tmp_path, [certain], [ent("pht000001", ENTITY_FALLBACK)],
                  {S: {"1": 100, "4": 2}}) == []


# -- 5.8: a label naming two phases is not judged ------------------------------------------------

def test_58_label_with_two_phase_words_is_not_applicable(tmp_path):
    det = {"phv00000009": {"name": "X", "pht": "pht000001", "coll_interval": "Collected in: V1"},
           "phv00000099": {"name": "Y", "pht": "pht000001", "coll_interval": "Collected in: V1 V2"}}
    d = tmp_path / "priority_variables_transform" / "NEW-ingest"
    d.mkdir(parents=True)
    f = d / "x.yaml"
    f.write_text(yaml.safe_dump([ent("pht000001", u(f"case(({{{S}}} == 1, 'V1 V2 BRIDGE'))"))]),
                 encoding="utf-8")
    out = vvs.check_5_8_collection_interval([f], tmp_path, det)
    assert checks(out) == [("5.8", "INFO")]
    assert "not applicable to 1 visit label(s) of cohort NEW" in out[0].message


# -- detect_cohort: the innermost ingest directory ---------------------------------------------

def test_detect_cohort_reads_the_innermost_ingest_directory(tmp_path):
    p = tmp_path / "outer-ingest" / "hv" / "priority_variables_transform" / "FHS-ingest" / "x.yaml"
    assert vvs.detect_cohort(p) == "FHS"
    assert vvs.detect_cohort(tmp_path / "x.yaml") == "UNKNOWN"


# -- 5.1 / 5.2 compare the exact id linkml-map hashes, not the display label -------------------

def _seeded(suffix):
    return f'uuid5("{NS}", str({{{P}}}) + "{suffix}")'


@pytest.mark.parametrize("suffix", [": ZZZ EXAM 1 ", "ZZZ EXAM 1", ":ZZZ EXAM 1 "])
def test_52_reference_whose_seed_differs_only_in_spacing_points_at_no_visit(tmp_path, suffix):
    """linkml-map hashes the seed as written, so ``': ZZZ EXAM 1 '`` is another id than the Visit
    block's ``':ZZZ EXAM 1'`` although both display as label ``ZZZ EXAM 1``."""
    out = run_52(tmp_path, [vb("pht000001", _seeded(":ZZZ EXAM 1"))],
                 [ent("pht000001", _seeded(suffix))], {})
    assert checks(out) == [("5.2", "WARNING")]
    assert "label 'ZZZ EXAM 1' emits" in out[0].message
    assert repr("{id}" + suffix) in out[0].message and "'{id}:ZZZ EXAM 1'" in out[0].message


def test_52_reference_with_the_exact_seed_resolves(tmp_path):
    out = run_52(tmp_path, [vb("pht000001", _seeded(":ZZZ EXAM 1"))],
                 [ent("pht000002", f'uuid5("{NS}", str({{{Q}}}) + ":ZZZ EXAM 1")')], {})
    assert out == []


def test_52_reference_in_another_namespace_points_at_no_visit(tmp_path):
    other = 'uuid5("https://w3id.org/bdchm/visit", str({phv00000001}) + ":ZZZ EXAM 1")'
    out = run_52(tmp_path, [vb("pht000001", _seeded(":ZZZ EXAM 1"))],
                 [ent("pht000001", other)], {})
    assert checks(out) == [("5.2", "WARNING")]


def test_52_static_reference_does_not_resolve_to_a_uuid5_visit(tmp_path):
    out = run_52(tmp_path, [vb("pht000001", _seeded(":ZZZ EXAM 1"))],
                 [ent("pht000001", {"value": "ZZZ EXAM 1"})], {})
    assert checks(out) == [("5.2", "ERROR")]


def test_51_blocks_whose_seeds_differ_only_in_spacing_are_two_ids(tmp_path):
    reg, _ = setup(tmp_path, [vb("pht000001", _seeded(":E1")), vb("pht000001", _seeded(": E1"))],
                   [])
    assert vvs.check_5_1_uniqueness(reg) == []
    reg2, _ = setup(tmp_path / "b", [vb("pht000001", _seeded(":E1")),
                                     vb("pht000001", _seeded(":E1"))], [])
    assert checks(vvs.check_5_1_uniqueness(reg2)) == [("5.1", "ERROR")]
