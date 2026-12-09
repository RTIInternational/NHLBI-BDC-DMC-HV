"""Rule edges the #885 review round 1 (B 7) found unpinned: each test fails if the guarded line
is removed.

3.9 severity by share (per code and over the slot), the race / ethnicity sibling suppression,
3.4 on a wrong table qualifier, the 3.5 nested-table exemption, and 2.7 at ERROR in all three
assignment forms. The component main() paths are in test_known_issues_e2e.py.

Run: python -m pytest hv-lint/tests/test_rule_edges.py
"""

import sys
from pathlib import Path

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-2", "phase-3"):
    sys.path.insert(0, str(HVLINT / sub))
import check_status_semantic as css  # noqa: E402
import validate_dbgap_crossref as xref  # noqa: E402
import validate_model_conformance as vmc  # noqa: E402
import validate_semantic as vs  # noqa: E402

PHV, PHT = "phv00000001", "pht000001"


def _status_block(mappings: dict) -> dict:
    return {"class_derivations": {"Condition": {"populated_from": PHT, "slot_derivations": {
        "condition_status": {"populated_from": PHV, "value_mappings": mappings}}}}}


def _detail(codes: dict, phv=PHV, name="X") -> vs.DetailIndex:
    idx = vs.DetailIndex()
    idx.records[phv] = vs.PhvDetail(name, PHT, "encoded value", None, name, codes)
    return idx


def _39(block, counts: dict, codes=None):
    stats = {PHV: css.PhvStats(sum(counts.values()), {k: v for k, v in counts.items()})}
    f = vs.check_value_mappings_completeness(block, 0, "X-ingest/x.yaml",
                                             _detail(codes or {}), stats)
    return sorted((x.severity, x.message.split("'")[1]) for x in f if x.check == "3.9")


# -- 3.9 ---------------------------------------------------------------------------------------

def test_39_one_code_losing_half_a_high_impact_slot_is_an_error():
    block = _status_block({"0": "ABSENT", "1": "PRESENT"})
    assert _39(block, {"0": 100, "1": 100, "7": 200}) == [("ERROR", "7")]
    assert _39(block, {"0": 100, "1": 100, "7": 199}) == [("WARNING", "7")]   # 49.9%


def test_39_several_codes_adding_up_to_half_the_slot_raise_the_largest_to_error():
    block = _status_block({"0": "ABSENT", "1": "PRESENT"})
    f = _39(block, {"0": 100, "1": 100, "7": 60, "8": 70, "9": 70})   # 15-17.5% each, 50% in all
    assert f == [("ERROR", "9"), ("WARNING", "7"), ("WARNING", "8")]


def test_39_small_codes_adding_up_to_a_tenth_raise_the_largest_to_warning():
    block = _status_block({"0": "ABSENT", "1": "PRESENT"})
    f = _39(block, {"0": 500, "1": 500, "7": 40, "8": 40, "9": 41})   # 3.6% each, 10.8% in all
    assert f == [("INFO", "7"), ("INFO", "8"), ("WARNING", "9")]


def test_39_sees_a_questionnaire_answer_nested_two_class_derivations_deep():
    """#980 nests each answer as QuestionnaireResponse > items > QuestionnaireResponseItem >
    response_value > QuestionnaireResponseValue.value. The HCHS CES-D shift on main (keys 1-4,
    observed codes 0-3) must stay visible in that shape."""
    def nested(vm):
        value = {"QuestionnaireResponseValue": {"populated_from": PHT, "slot_derivations": {
            "value": {"populated_from": PHV, "value_mappings": vm}}}}
        item = {"QuestionnaireResponseItem": {"populated_from": PHT, "slot_derivations": {
            "response_value": {"class_derivations": [value]}}}}
        return {"class_derivations": {"QuestionnaireResponse": {
            "populated_from": PHT, "slot_derivations": {"items": {"class_derivations": [item]}}}}}
    counts = {"0": 400, "1": 300, "2": 200, "3": 100}
    assert _39(nested({"1": "a", "2": "b", "3": "c", "4": "d"}), counts) == [("WARNING", "0")]
    assert _39(nested({"0": "a", "1": "b", "2": "c", "3": "d"}), counts) == []


def test_39_race_code_mapped_by_the_ethnicity_sibling_is_not_dropped():
    block = {"class_derivations": {"Demography": {"populated_from": PHT, "slot_derivations": {
        "race": {"populated_from": PHV, "value_mappings": {"1": "OMOP:8527"}},
        "ethnicity": {"populated_from": PHV, "value_mappings": {"2": "OMOP:38003563"}},
    }}}}
    f = _39(block, {"1": 50, "2": 50})
    assert ("ERROR", "2") not in f and ("WARNING", "2") not in f
    del block["class_derivations"]["Demography"]["slot_derivations"]["ethnicity"]
    assert ("ERROR", "2") in _39(block, {"1": 50, "2": 50})


# -- 3.4 / 3.5 ---------------------------------------------------------------------------------

def _index(**phv_pht) -> xref.DbGaPIndex:
    return xref.DbGaPIndex(phv_to_pht=dict(phv_pht), valid_phts=set(phv_pht.values()))


def _measure(value_slot: dict, nested_pht: str | None = None, top_slots=None) -> dict:
    quantity = {"slot_derivations": {"value_decimal": value_slot}}
    if nested_pht:
        quantity["populated_from"] = nested_pht
    slots = {"value_quantity": {"class_derivations": [{"Quantity": quantity}]}}
    slots.update(top_slots or {})
    return {"class_derivations": {"MeasurementObservation": {"populated_from": PHT,
                                                             "slot_derivations": slots}}}


def _xr(block, idx):
    return sorted((x.check, x.severity) for x in xref.check_block(block, 0, "X-ingest/x.yaml", idx)
                  if x.check in ("3.4", "3.5"))


def test_34_qualifier_naming_the_wrong_table_is_an_error():
    idx = _index(phv00000001=PHT, phv00000002="pht000002")
    wrong = _measure({"populated_from": "phv00000001"},
                     top_slots={"age_at_observation": {"expr": "{pht000003.phv00000002} * 365"}})
    assert _xr(wrong, idx) == [("3.4", "ERROR")]
    right = _measure({"populated_from": "phv00000001"},
                     top_slots={"age_at_observation": {"expr": "{pht000002.phv00000002} * 365"}})
    assert _xr(right, idx) == []


def _listed(block: dict) -> dict:
    return {"class_derivations": [{c: d} for c, d in block["class_derivations"].items()]}


def test_34_and_accession_scan_read_a_list_form_top_level_class_derivations():
    idx = _index(phv00000001=PHT, phv00000002="pht000002")
    wrong = _listed(_measure({"populated_from": "phv00000001"}, top_slots={
        "age_at_observation": {"expr": "{pht000003.phv00000002} * 365"}}))
    assert _xr(wrong, idx) == [("3.4", "ERROR")]
    assert ("pht000001", "populated_from on MeasurementObservation") in (
        xref._collect_accession_strings(wrong))


def test_enclosing_filters_read_a_list_form_top_level_class_derivations():
    block = _listed(_status_block({"1": "PRESENT"}))
    block["class_derivations"][0]["Condition"]["filter_rows"] = "{phv00000009} == 1"
    assert list(css.enclosing_filters(block).values()) == [["{phv00000009} == 1"]]


def test_35_nested_populated_from_makes_its_table_reachable():
    idx = _index(phv00000001=PHT, phv00000002="pht000002")
    assert _xr(_measure({"populated_from": "phv00000002"}, nested_pht="pht000002"), idx) == []
    assert _xr(_measure({"populated_from": "phv00000002"}), idx) == [("3.5", "ERROR")]


def test_35_a_nested_class_reads_its_own_and_its_enclosing_tables_bare():
    """A nested row is the parent's merged with the nested table's (``_merge_rows``), and a
    production source schema declares every column as a global slot, so a bare column of the
    enclosing table resolves inside a nested class on another table. A third table's does not."""
    idx = _index(phv00000001=PHT, phv00000002="pht000002", phv00000003="pht000003")
    for read in ({"populated_from": "phv00000001"}, {"expr": "{phv00000001} * 2"}):
        assert _xr(_measure(read, nested_pht="pht000002"), idx) == [], read   # enclosing
        assert _xr(_measure(read), idx) == [], read                    # inherits pht000001
        assert _xr(_measure(read, nested_pht=PHT), idx) == [], read    # same table
    for read in ({"populated_from": "phv00000003"}, {"expr": "{phv00000003} * 2"}):
        assert _xr(_measure(read, nested_pht="pht000002"), idx) == [("3.5", "ERROR")], read
    # A nested class's filter_rows reads by the same rule.
    block = _measure({"populated_from": "phv00000002"}, nested_pht="pht000002")
    quantity = block["class_derivations"]["MeasurementObservation"]["slot_derivations"][
        "value_quantity"]["class_derivations"][0]["Quantity"]
    quantity["filter_rows"] = "{phv00000001} == 1"
    assert _xr(block, idx) == []
    quantity["filter_rows"] = "{phv00000003} == 1"
    assert _xr(block, idx) == [("3.5", "ERROR")]


def test_35_declared_join_makes_no_bare_column_readable():
    """A ``joins`` entry is read only through ``{pht.phv}``: bare, an ``expr`` gets None and a
    ``populated_from`` raises."""
    idx = _index(phv00000001=PHT, phv00000002="pht000002")
    for read in ({"populated_from": "phv00000002"}, {"expr": "{phv00000002} * 365"}):
        block = _measure({"populated_from": "phv00000001"},
                         top_slots={"age_at_observation": read})
        block["class_derivations"]["MeasurementObservation"]["joins"] = {
            "pht000002": {"source_key": "dbGaP_Subject_ID", "lookup_key": "dbGaP_Subject_ID"}}
        assert _xr(block, idx) == [("3.5", "ERROR")], read
    block["class_derivations"]["MeasurementObservation"]["slot_derivations"][
        "age_at_observation"] = {"expr": "{pht000002.phv00000002} * 365"}
    assert _xr(block, idx) == []


def test_35_nested_class_rejoining_an_outer_table_makes_its_columns_ambiguous():
    """Outer A > middle B > inner A: the inner merge finds A's columns already in the row, so a
    bare A column there raises "ambiguous" even though A is the inner class's own table."""
    idx = _index(phv00000001=PHT, phv00000002="pht000002")

    def chain(inner_pht, read):
        quantity = {"populated_from": inner_pht, "slot_derivations": {"value_decimal": read}}
        obs = {"populated_from": "pht000002", "slot_derivations": {
            "value_quantity": {"class_derivations": [{"Quantity": quantity}]}}}
        return {"class_derivations": {"MeasurementObservationSet": {
            "populated_from": PHT, "slot_derivations": {
                "observations": {"class_derivations": [{"MeasurementObservation": obs}]}}}}}

    assert _xr(chain(PHT, {"populated_from": "phv00000001"}), idx) == [("3.5", "ERROR")]
    assert _xr(chain(PHT, {"expr": "{pht000001.phv00000001}"}), idx) == []
    assert _xr(chain("pht000002", {"populated_from": "phv00000002"}), idx) == []


def _all_xr(block, idx):
    return sorted((x.check, x.message.split("'")[1])
                  for x in xref.check_block(block, 0, "X-ingest/x.yaml", idx))


def test_filter_rows_and_expression_mappings_references_are_cross_referenced():
    """linkml-map evaluates ``filter_rows`` (at any depth) and ``expression_mappings`` values with
    the slot bindings: a bare cross-table ``{phv}`` there is None on every row."""
    idx = _index(phv00000001=PHT, phv00000002="pht000002")
    block = _measure({"populated_from": "phv00000001"}, top_slots={"value_text": {
        "populated_from": "phv00000001",
        "expression_mappings": {"1": "{phv00000002} + {phv00000077}"}}})
    mo = block["class_derivations"]["MeasurementObservation"]
    mo["filter_rows"] = "{phv00000002} == 1 and {pht000002.phv00000001} == 2"
    quantity = mo["slot_derivations"]["value_quantity"]["class_derivations"][0]["Quantity"]
    quantity["filter_rows"] = "{phv00000088} == 1"
    assert _all_xr(block, idx) == [
        ("3.3", "phv00000077"), ("3.3", "phv00000088"),
        ("3.4", "{pht000002.phv00000001}"),
        ("3.5", "phv00000002"), ("3.5", "phv00000002")]
    # Control: the same references on the block's own table, or qualified, are quiet.
    mo["filter_rows"] = "{phv00000001} == 1 and {pht000002.phv00000002} == 2"
    quantity["filter_rows"] = "{phv00000001} == 1"
    mo["slot_derivations"]["value_text"]["expression_mappings"] = {"1": "{phv00000001}"}
    assert _all_xr(block, idx) == []


def test_expression_to_value_mappings_keys_are_read_with_their_qualifier():
    """An ``expression_to_value_mappings`` key is an expression: a qualified ``{pht.phv}`` on
    another table is a join reference (3.4), not a bare cross-table read (3.5)."""
    idx = _index(phv00000001=PHT, phv00000002="pht000002")
    block = _measure({"populated_from": "phv00000001"}, top_slots={"value_text": {
        "populated_from": "phv00000001",
        "expression_to_value_mappings": {"{pht000002.phv00000002} == 1": "X"}}})
    assert ("3.5", "phv00000002") not in _all_xr(block, idx)
    block["class_derivations"]["MeasurementObservation"]["slot_derivations"]["value_text"][
        "expression_to_value_mappings"] = {"{phv00000002} == 1": "X"}
    assert ("3.5", "phv00000002") in _all_xr(block, idx)


def test_32_and_31_read_nested_tables_filters_and_mapping_expressions():
    idx = _index(phv00000001=PHT)
    block = _measure({"populated_from": "phv00000001"}, nested_pht="pht000999")
    mo = block["class_derivations"]["MeasurementObservation"]
    mo["filter_rows"] = "{phv0000001} == 1"
    mo["slot_derivations"]["value_text"] = {"populated_from": "phv00000001",
                                            "expression_mappings": {"1": "{phv123}"}}
    # The Quantity on pht000999 reads the enclosing table's phv00000001 bare, which resolves.
    assert [x.check for x in xref.check_block(block, 0, "x", idx)] == ["3.2"]
    assert "pht000999" in xref.check_block(block, 0, "x", idx)[0].message
    assert sorted(x.message.split("'")[1] for x in xref.check_accession_format(block, 0, "x")) \
        == ["phv0000001", "phv123"]


# -- 2.7 ---------------------------------------------------------------------------------------

def test_27_every_assignment_form_reports_at_error():
    ctx = vmc.ValidationContext(
        slot_enums={"Condition": {"condition_status": "StatusEnum"}},
        enum_raw_values={"StatusEnum": frozenset({"PRESENT", "ABSENT"})},
        slot_enum_values={"Condition": {"condition_status": frozenset({"PRESENT", "ABSENT"})}},
        enum_keys={"StatusEnum": frozenset({"PRESENT", "ABSENT"})},
        enum_indexes={"StatusEnum": None})
    label, judge = vmc._enum_judge(ctx, "Condition", "condition_status", None)
    for slot in ({"value": "YES"},
                 {"populated_from": PHV, "value_mappings": {"1": "YES"}},
                 {"expr": "case(({phv00000001} == '1', 'YES'), (True, 'ABSENT'))"}):
        f = vmc.check_enum_membership(slot, "Condition", label, 0, "x.yaml", "", judge)
        assert [(x.check, x.severity) for x in f] == [("2.7", "ERROR")], slot


_ENUM_SCHEMA = """\
id: https://example.org/t
name: t
prefixes:
  linkml: https://w3id.org/linkml/
  OMOP: https://athena.ohdsi.org/search-terms/terms/
default_prefix: t
imports: [linkml:types]
classes:
  Person:
    attributes:
      relation: {range: RelEnum}
      shared: {range: SharedEnum}
      child: {range: ChildEnum}
enums:
  RelEnum:
    permissible_values:
      "OMOP:45884467": {title: ONESELF, meaning: "OMOP:45884467", aliases: [SELF]}
      "OMOP:4029630": {title: NATURAL_PARENT, meaning: "OMOP:4029630"}
  SharedEnum:
    permissible_values:
      A: {title: same}
      B: {title: same}
  ChildEnum:
    inherits: [RelEnum]
    permissible_values:
      EXTRA: {title: EXTRA_TITLE}
"""


def test_27_accepts_the_spellings_linkml_map_resolves_and_no_others(tmp_path):
    """linkml-map 0.6.1 writes a title or alias as its key on a closed enum, so the ~1,840
    ONESELF / NATURAL_MOTHER / race UNKNOWN findings on main were false. A title shared by two
    keys does not resolve, and an enum with `inherits` is not resolved at all."""
    schema = tmp_path / "s.yaml"
    schema.write_text(_ENUM_SCHEMA, encoding="utf-8")
    ctx = vmc.load_bdchm_schema("unused", str(schema))
    valid = ctx.slot_enum_values["Person"]
    assert {"ONESELF", "SELF", "NATURAL_PARENT", "OMOP:45884467"} <= valid["relation"]
    assert "same" not in valid["shared"]
    assert "EXTRA_TITLE" not in valid["child"] and "ONESELF" not in valid["child"]
    assert "EXTRA" in valid["child"] and "OMOP:45884467" in valid["child"]

    # The same answers from linkml-map itself, so the rule cannot drift from the resolver.
    enum_index = __import__("pytest").importorskip("linkml_map.utils.enum_index")
    from linkml_runtime import SchemaView
    sv = SchemaView(str(schema))
    rel = enum_index.enum_index(sv, "RelEnum")
    assert rel.resolve("ONESELF")[0] == rel.resolve("SELF")[0] == "OMOP:45884467"
    assert enum_index.enum_index(sv, "SharedEnum").resolve("same")[0] is None
    assert enum_index.enum_index(sv, "ChildEnum") is None


def test_39_presence_answer_on_a_severity_slot_is_not_a_lost_grade():
    """WHI TTELVH (lvh_ekg b1): '5' "Present" has no grade; #883a deleting its bare None
    raised a 3.9 WARNING that 2.14's own advice caused (review round 1 B 9a)."""
    block = {"class_derivations": {"Condition": {"populated_from": PHT, "slot_derivations": {
        "condition_severity": {"populated_from": PHV, "value_mappings": {
            "1": "OMOP:4116992", "2": "OMOP:3272197", "3": "OMOP:4087703"}}}}}}
    codes = {"1": "Mild", "2": "Moderate", "3": "Severe", "4": "None", "5": "Present",
             "6": "Not Recorded"}
    f = _39(block, {"6": 1118, "4": 894, "1": 806, "5": 412, "2": 297, "3": 81}, codes)
    assert [s for s, code in f if code in ("4", "5")] == []
    # Control: on a status slot a dropped "Present" is a lost Yes, an ERROR at any share (P3-1).
    assert ("ERROR", "5") in _39(_status_block({"0": "ABSENT"}),
                                 {"0": 100, "5": 50}, {"0": "No", "5": "Present"})


# -- 2.10's guard when the codes cannot be evaluated (review round 2 B F4) ----------------------

def test_210_unevaluable_guard_falls_back_to_the_structural_form():
    import _expr
    phv, age = "phv00000001", "{phv00000002} * 365"
    # a test the evaluator cannot read on an ABSENT code is not a guard: the age may reach it
    for expr in (f"None if len(str({{{phv}}})) > 1 else {age}",
                 f"{age} if len(str({{{phv}}})) > 1 else None"):
        assert _expr.guarded_by(expr, phv, absent_codes=("1",), present_codes=("3",)) is False
    # None on every ABSENT code, a PRESENT code undecidable: the structural form decides
    expr = f"None if {{{phv}}} == 1 or len(str({{{phv}}})) > 5 else {age}"
    assert _expr.guarded_by(expr, phv, absent_codes=("1",), present_codes=("3",)) is True
    # `in` on a bare numeric code depends on the loader's typing: guarded only as a number, so
    # an age reaches ABSENT rows when the column loads as text
    assert _expr.guarded_by(f"None if {{{phv}}} in (1, 2) else {age}", phv, ("1",), ("3",))         is False
    assert _expr.guarded_by(f"None if str({{{phv}}}) in ('1', '2') else {age}", phv, ("1",),
                            ("3",)) is True
    # a test on another variable is not this status's guard, evaluable or not
    assert _expr.guarded_by(f"None if {{phv00000009}} > 1 else {age}", phv, ("0",), ("1",)) is False
    # evaluable and reversed: None on PRESENT
    assert _expr.guarded_by(f"None if {{{phv}}} == 1 else {age}", phv, ("0",), ("1",)) is False
    # evaluable: an ordering test reads the codes as linkml-map does, and here gives the age to
    # ABSENT (0 > 1 is False)
    assert _expr.guarded_by(f"None if {{{phv}}} > 1 else {age}", phv, ("0",), ("1",)) is False


def _210(age_expr: str) -> list:
    """2.10 through the real phase-2 walk on one Condition block."""
    cd = {"Condition": {"populated_from": PHT, "slot_derivations": {
        "condition_status": {"populated_from": PHV,
                             "value_mappings": {"0": "ABSENT", "1": "PRESENT"}},
        "age_at_condition_start": {"expr": age_expr}}}}
    return [f.severity for f in vmc.validate_class_derivations(cd, 0, "X-ingest/x.yaml",
                                                               vmc.ValidationContext())
            if f.check == "2.10"]


def test_210_reads_the_guard_with_the_shared_evaluator():
    age = "{phv00000002} * 365"
    assert _210(f"None if {{{PHV}}} == 0 else {age}") == []                  # guarded
    assert _210(f"None if str({{{PHV}}}) != '1' else {age}") == []           # guarded
    assert _210(age) == ["WARNING"]                                          # unconditional
    assert _210(f"None if {{{PHV}}} == 1 else {age}") == ["WARNING"]         # reversed
    # '0' never equals '0.0' in linkml-map (text, or the number 0): the age reaches ABSENT
    assert _210(f"None if {{{PHV}}} == '0.0' else {age}") == ["WARNING"]


# -- the presence exemption reads the whole label (review round 2 B F5) ------------------------

def test_39_a_graded_label_that_starts_with_yes_is_still_a_lost_grade():
    block = {"class_derivations": {"Condition": {"populated_from": PHT, "slot_derivations": {
        "condition_severity": {"populated_from": PHV, "value_mappings": {
            "1": "OMOP:4116992"}}}}}}
    codes = {"1": "Mild", "5": "Yes, severe", "6": "Positive, 2+", "7": "Present"}
    f = _39(block, {"1": 100, "5": 50, "6": 50, "7": 50}, codes)
    assert sorted(code for _, code in f) == ["5", "6"]
