"""Phase 5: fallback ids in 5.1 and 5.2, the 5.2 wording-free WARNING, same-table-only fallback
definition (#894 D3), 5.8's interval vocabulary and its strict null evaluation, and the linkml-map
source precedence of id slots. Each is driven through the rule function on a minimal synthetic
spec, with a negative control that shows the finding still fires.

Run: python -m pytest hv-lint/tests/test_phase5_fallbacks_and_precedence.py
"""

import sys
from pathlib import Path

import yaml

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-5"):
    sys.path.insert(0, str(HVLINT / sub) if sub else str(HVLINT))

import _visit_ids  # noqa: E402
import validate_visit_structure as vvs  # noqa: E402

NS = "https://w3id.org/bdchm/Visit"
P, S, Q = "phv00000001", "phv00000002", "phv00000003"


def checks(findings, check=None):
    return [(f.check, f.severity) for f in findings if check is None or f.check == check]


def u(case):
    return f'uuid5("{NS}", str({{{P}}}) + ":" + {case})'


def vb(pht, expr, flt=None, age=None):
    cd = {"populated_from": pht, "slot_derivations": {"id": {"expr": expr}}}
    if age:
        cd["slot_derivations"]["age_at_visit_start"] = {"expr": age}
    if flt:
        cd["filter_rows"] = flt
    return {"class_derivations": {"Visit": cd}}


def ent(pht, expr, flt=None, cls="MeasurementObservation"):
    cd = {"populated_from": pht, "slot_derivations": {
        "associated_visit": {"expr": expr},
        "value_decimal": {"populated_from": "phv00000009"}}}
    if flt:
        cd["filter_rows"] = flt
    return {"class_derivations": {cls: cd}}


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


# -- P5-2 (a): 5.1 compares the fallback ids of Visit blocks on one table -------------------------

TWO_DEFAULTS = [
    vb("pht000001", u(f"case(({{{S}}} == 4, 'V 6M'), (True, 'V INITIAL'))")),
    vb("pht000001", u(f"case(({{{S}}} == 5, 'V 12M'), (True, 'V INITIAL'))")),
]


def test_default_arm_same_table_duplicate(tmp_path):
    """Code 1 reaches the (True, ...) arm of both blocks: two Visit rows with one id."""
    reg, _ = setup(tmp_path, TWO_DEFAULTS, [])
    out = vvs.check_5_1_uniqueness(reg, {S: {"1": 100, "4": 20, "5": 10}}.get)
    assert checks(out) == [("5.1", "ERROR")]
    assert out[0].message.startswith("Duplicate visit label 'V INITIAL' -- also in block ")
    assert "from the same table pht000001" in out[0].message
    assert "fallback arm" in out[0].message and f"{S} '1'" in out[0].message


def test_default_arm_without_a_common_code_is_not_a_duplicate(tmp_path):
    """Negative control: each block reaches its fallback only on the code the other one labels,
    so no row gets the fallback id from both."""
    reg, _ = setup(tmp_path, TWO_DEFAULTS, [])
    assert vvs.check_5_1_uniqueness(reg, {S: {"4": 20, "5": 10}}.get) == []


def test_default_arm_duplicate_that_cannot_be_evaluated_is_reported(tmp_path):
    """No value counts: whether a row reaches both arms cannot be told, so the shared id stays
    the same-table ERROR (fail safe)."""
    reg, _ = setup(tmp_path, TWO_DEFAULTS, [])
    out = vvs.check_5_1_uniqueness(reg)
    assert checks(out) == [("5.1", "ERROR")]
    assert "cannot be evaluated" in out[0].message


def test_default_arm_equal_to_another_blocks_label_is_a_duplicate(tmp_path):
    """A fallback id equal to a static label of another block of the table is the same defect."""
    reg, _ = setup(tmp_path, [
        vb("pht000001", u(f"case(({{{S}}} == 4, 'V 6M'), (True, 'V INITIAL'))")),
        vb("pht000001", u("'V INITIAL'"), flt=f"{{{S}}} == 1"),
    ], [])
    assert checks(vvs.check_5_1_uniqueness(reg, {S: {"1": 100, "4": 20}}.get)) == [
        ("5.1", "ERROR")]
    # The static block's filter admits only code 1; with code 1 unobserved nothing collides.
    assert vvs.check_5_1_uniqueness(reg, {S: {"4": 20, "7": 3}}.get) == []


def test_default_arms_on_different_tables_are_not_the_same_table_error(tmp_path):
    reg, _ = setup(tmp_path, [TWO_DEFAULTS[0], vb("pht000002", TWO_DEFAULTS[1][
        "class_derivations"]["Visit"]["slot_derivations"]["id"]["expr"])], [])
    assert vvs.check_5_1_uniqueness(reg, {S: {"1": 100}}.get) == []


# -- P5-2 (b): a reached Visit fallback is a defined label ----------------------------------------

def test_reached_visit_fallback_defines_a_label(tmp_path):
    visits = [vb("pht000001", u(f"case(({{{S}}} == 4, 'V 6M'), (True, 'V INITIAL'))"))]
    ents = [ent("pht000002", u(f"case(({{{S}}} == 1, 'V INITIAL'), ({{{S}}} == 4, 'V 6M'))"))]
    assert run_52(tmp_path / "a", visits, ents, {S: {"1": 100, "4": 20}}) == []
    # Negative controls: no observed code reaches the fallback, or the Visit block's own filter
    # rejects the one that does -- then no Visit 'V INITIAL' is emitted.
    out = run_52(tmp_path / "b", visits, ents, {S: {"4": 20}})
    assert checks(out) == [("5.2", "WARNING")] and "'V INITIAL' not found" in out[0].message
    filtered = [vb("pht000001", visits[0]["class_derivations"]["Visit"]["slot_derivations"]["id"][
        "expr"], flt=f"{{{S}}} == 4")]
    assert checks(run_52(tmp_path / "c", filtered, ents, {S: {"1": 100, "4": 20}})) == [
        ("5.2", "WARNING")]


# -- P5-3: no wording downgrade in 5.2 ----------------------------------------------------------

def test_keyword_info_on_real_arm(tmp_path):
    """A non-fallback label missing from visit.yaml is a WARNING whatever it says."""
    out = run_52(tmp_path, [vb("pht000001", u("'V1'"))],
                 [ent("pht000001", u(f"case(({{{S}}} == 9, 'V UNKNOWN'), ({{{S}}} == 1, 'V1'), "
                                     f"({{{S}}} == 2, 'GRANDMOTHER INTERVIEW'))"))],
                 {S: {"1": 10, "2": 5, "9": 3}})
    assert checks(out) == [("5.2", "WARNING"), ("5.2", "WARNING")]
    assert {m.message.split("'")[1] for m in out} == {"GRANDMOTHER INTERVIEW", "V UNKNOWN"}
    assert not any("catch-all" in m.message for m in out)


# -- P5-4 (D3): only a same-table Visit block defines an entity fallback --------------------------

ENTITY_FALLBACK = u(f"case(({{{S}}} == 4, 'V 6M'), (True, 'V INITIAL'))")


def test_fallback_hidden_by_other_table_label(tmp_path):
    out = run_52(tmp_path, [vb("pht000001", u(f"case(({{{S}}} == 4, 'V 6M'))")),
                            vb("pht000002", u("'V INITIAL'"), flt=f"{{{S}}} == 99")],
                 [ent("pht000001", ENTITY_FALLBACK)], {S: {"1": 100, "4": 20}})
    assert checks(out) == [("5.2", "WARNING")]
    assert "fallback label 'V INITIAL'" in out[0].message and "'1' (100 rows)" in out[0].message


def test_unfiltered_other_table_label_does_not_define_a_fallback(tmp_path):
    out = run_52(tmp_path, [vb("pht000001", u(f"case(({{{S}}} == 4, 'V 6M'))")),
                            vb("pht000002", u("'V INITIAL'"))],
                 [ent("pht000001", ENTITY_FALLBACK)], {S: {"1": 100, "4": 20}})
    assert checks(out) == [("5.2", "WARNING")]


def test_same_table_label_defines_a_fallback(tmp_path):
    """Negative control: a same-table Visit block that certainly emits the id defines it."""
    assert run_52(tmp_path, [vb("pht000001", u(f"case(({{{S}}} == 4, 'V 6M'))")),
                             vb("pht000001", u("'V INITIAL'"))],
                  [ent("pht000001", ENTITY_FALLBACK)], {S: {"1": 100, "4": 20}}) == []


# -- P5-6: _emits needs one certain id ----------------------------------------------------------

def test_peer_arm_on_a_second_variable_does_not_define_a_fallback(tmp_path):
    """The peer emits 'V INITIAL' on code 1 only when Q == 1 too, so it is not certain: the
    fallback stays undefined."""
    peer = vb("pht000001", u(f"case(({{{S}}} == 4, 'V 6M'), "
                             f"({{{S}}} == 1 and {{{Q}}} == 1, 'V INITIAL'))"))
    out = run_52(tmp_path / "a", [peer], [ent("pht000001", ENTITY_FALLBACK)],
                 {S: {"1": 100, "4": 20}})
    assert checks(out) == [("5.2", "WARNING")]
    # Negative control: the same peer without the second test defines it.
    certain = vb("pht000001", u(f"case(({{{S}}} == 4, 'V 6M'), ({{{S}}} == 1, 'V INITIAL'))"))
    assert run_52(tmp_path / "b", [certain], [ent("pht000001", ENTITY_FALLBACK)],
                  {S: {"1": 100, "4": 20}}) == []


# -- P5-5: 5.8 reads a label as a phase only through the cohort's interval vocabulary -------------

def _run_58(tmp_path, labels, detail, cohort="NEW"):
    d = tmp_path / "priority_variables_transform" / f"{cohort}-ingest"
    d.mkdir(parents=True)
    arms = ", ".join(f"({{{S}}} == {i}, '{lab}')" for i, lab in enumerate(labels, 1))
    f = d / "x.yaml"
    f.write_text(yaml.safe_dump([ent("pht000001", u(f"case({arms})"))]), encoding="utf-8")
    return vvs.check_5_8_collection_interval([f], tmp_path, detail)


def test_58_label_convention(tmp_path):
    """Labels whose words are not phases of the cohort's intervals are not judged: INFO."""
    det = {"phv00000009": {"name": "X", "pht": "pht000001", "coll_interval": "Collected in: V1 V2"}}
    out = _run_58(tmp_path, ["NEW VISIT 1", "NEW VISIT 2"], det)
    assert checks(out) == [("5.8", "INFO")]
    assert "not applicable to 2 visit label(s) of cohort NEW" in out[0].message


def test_58_phase_word_anywhere_in_the_label_is_judged(tmp_path):
    """Negative control: a label word in the vocabulary is the phase, wherever it stands."""
    det = {"phv00000009": {"name": "X", "pht": "pht000001", "coll_interval": "Collected in: V1"},
           "phv00000099": {"name": "Y", "pht": "pht000001", "coll_interval": "Collected in: V1 V2"}}
    out = _run_58(tmp_path, ["V1 BASELINE", "V2 FOLLOW UP"], det)
    assert checks(out) == [("5.8", "ERROR")]
    assert "includes phases [V2]" in out[0].message


# -- P5-1: 5.8 evaluates the status expr as dm-bip does (strict, NULL bound) ----------------------

CASE = u(f"case(({{{S}}} == 1, 'COPDGene P2'), ({{{S}}} == 2, 'COPDGene P3'))")
DETAIL = {
    "phv00000009": {"coll_interval": "Collected in: P3", "name": "x"},
    "phv00000012": {"coll_interval": "Collected in: P2 P3", "name": "z"},
}


def _run_status(tmp_path, expr):
    d = tmp_path / "priority_variables_transform" / "COPDGene-ingest"
    d.mkdir(parents=True)
    f = d / "x.yaml"
    f.write_text(yaml.safe_dump([{"class_derivations": {"Condition": {
        "populated_from": "pht000001", "slot_derivations": {
            "associated_visit": {"expr": CASE}, "condition_status": {"expr": expr}}}}}]),
        encoding="utf-8")
    return vvs.check_5_8_collection_interval([f], tmp_path, DETAIL)


def test_58_bare_collected_variable_is_unknown(tmp_path):
    """A bare (unbraced) name linkml-map binds to the column: phv00000012 is collected at P2, so
    the status cannot be told and stays CRITICAL -- not 'comes out null'."""
    out = _run_status(tmp_path, "case(({phv00000009} == 1, 'PRESENT'), "
                                "(phv00000012 == 1, 'ABSENT'))")
    assert checks(out) == [("5.8", "CRITICAL")]
    assert "does not come from a collected answer" in out[0].message


def test_58_bare_null_variable_is_bound_null(tmp_path):
    out = _run_status(tmp_path, "case((phv00000009 == 1, 'PRESENT'), (True, 'ABSENT'))")
    assert checks(out) == [("5.8", "CRITICAL")]
    assert "comes out 'ABSENT'" in out[0].message


def test_58_null_name_is_bound(tmp_path):
    """``NULL`` is None in dm-bip's evaluation, so a NULL arm comes out null: a WARNING."""
    out = _run_status(tmp_path, "case(({phv00000009} == 1, 'PRESENT'), (True, NULL))")
    assert checks(out) == [("5.8", "WARNING")]
    assert "comes out null" in out[0].message


def test_58_empty_string_result_is_unknown(tmp_path):
    out = _run_status(tmp_path, "case(({phv00000009} == 1, 'PRESENT'), (True, ''))")
    assert checks(out) == [("5.8", "CRITICAL")]
    assert "does not come from a collected answer" in out[0].message


def test_58_unbound_other_name_is_unknown(tmp_path):
    """A bare name that is no PHV of the detail index is never bound: strict evaluation fails."""
    out = _run_status(tmp_path, "case(({phv00000009} == 1, 'PRESENT'), (True, other_col))")
    assert checks(out) == [("5.8", "CRITICAL")]
    assert "does not come from a collected answer" in out[0].message


# -- P1-6: id slots read the source linkml-map evaluates ------------------------------------------

def test_slot_ids_follow_linkml_map_precedence():
    expr = u("'FROM EXPR'")
    assert _visit_ids.labels(_visit_ids.slot_ids({"value": "STATIC", "expr": expr})) == {"STATIC"}
    assert _visit_ids.labels(_visit_ids.slot_ids({"value": None, "expr": expr})) == {"FROM EXPR"}
    assert _visit_ids.slot_ids({"value": "", "expr": expr}) == []
    assert _visit_ids.slot_ids({"expr": expr, "populated_from": S})[0].namespace == NS
    assert _visit_ids.slot_ids({"populated_from": S})[0].seeds == (_visit_ids.Seed(S),)
    assert _visit_ids.winning_source({"value": 0, "expr": expr}) == "value"
    assert _visit_ids.winning_source({"expr": "", "populated_from": S}) == "populated_from"


def test_511_reads_the_winning_source(tmp_path):
    """A set ``value`` outranks ``expr``, so a bad seed in the dead expr is not 5.11's."""
    detail = {P: {"name": "subjid", "pht": "pht000001"},
              Q: {"name": "idtype", "pht": "pht000001", "description": "cohort identifier"}}
    ids = vvs.ParticipantIds("subjid", frozenset({"pht000001"}))
    bad = f'uuid5("{NS}", str({{{Q}}}) + ":V1")'

    def run(sub, slot):
        d = tmp_path / sub / "priority_variables_transform" / "STUDY-ingest"
        d.mkdir(parents=True)
        f = d / "visit.yaml"
        f.write_text(yaml.safe_dump([{"class_derivations": {"Visit": {
            "populated_from": "pht000001", "slot_derivations": {"id": slot}}}}]),
            encoding="utf-8")
        return vvs.check_5_11_participant_seed([f], tmp_path / sub, detail, ids)

    assert run("a", {"value": "V1", "expr": bad}) == []
    assert checks(run("b", {"value": None, "expr": bad})) == [("5.11", "ERROR")]
