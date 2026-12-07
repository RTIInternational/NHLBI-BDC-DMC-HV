"""Phase 1: settings files, the 1.12 / 1.2 block identity, and the 1.11 / 1.13 dead-key check.

- B10: ``_ids.yaml`` (``mint_ids`` + ``class_defaults``) is not read by the block rules, and is
  still linted as text.
- B7 / C-5: the identity carries the concept slot's own value_mappings and a normalized
  ``filter_rows``; a message never says "identical" when the filters differ.
- B8 / C-6: one table-driven check follows linkml-map 0.6.1's source precedence.

Run: python -m pytest hv-lint/tests/test_phase1_identity_and_dead_keys.py
"""

import copy
import inspect
import json
import re
import sys
from pathlib import Path

import pytest

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT))
sys.path.insert(0, str(HVLINT / "tests"))
sys.path.insert(0, str(HVLINT / "phase-1"))
import _e2e as E  # noqa: E402
import check_cross_file_duplicates as xfd  # noqa: E402
import validate_yaml_structure as vys  # noqa: E402

IDS = "mint_ids: true\nclass_defaults:\n  Participant: {mint_ids: false}\n  Visit: {mint_ids: false}\n"
VISIT = 'uuid5("https://w3id.org/bdchm/Visit", str({phv00002000}) + ":EXAM 1")'


def cond(phv="phv00204706", filter_rows=None, concept=None, provenance=None):
    concept = concept or {"value": "MONDO:0005010"}
    cls = {"populated_from": "pht004063", "slot_derivations": {
        "associated_visit": {"expr": VISIT},
        "condition_concept": concept,
        "condition_status": {"populated_from": phv,
                             "value_mappings": {"0": "ABSENT", "1": "PRESENT"}},
    }}
    if filter_rows is not None:
        cls["filter_rows"] = filter_rows
    if provenance:
        cls["slot_derivations"]["condition_provenance"] = {"value": provenance}
    return {"class_derivations": {"Condition": cls}}


def xfile(a, b):
    refs = [(xfd.BlockRef("ARIC-ingest/a.yaml", 0), a), (xfd.BlockRef("ARIC-ingest/b.yaml", 0), b)]
    return xfd.find_cross_file_duplicates({"ARIC-ingest": refs})


def dumped(t, script, *args):
    out = t.tmp / f"dump-{Path(script).stem}.jsonl"
    res = t.run(script, *args, extra_env={"HVLINT_DUMP_FINDINGS": str(out)})
    rows = ([json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
            if out.exists() else [])
    return res, rows


# -- B10: settings files ---------------------------------------------------------------------

BLOCK_SCRIPTS = [
    "phase-1/validate_yaml_structure.py",
    "phase-1/check_cross_block_consistency.py",
    "phase-1/check_cross_file_duplicates.py",
    "phase-1/check_cross_file_pht_consistency.py",
]


@pytest.mark.parametrize("script", BLOCK_SCRIPTS)
def test_settings_file_is_not_read_by_block_rules(tmp_path, script):
    t = E.Tree(tmp_path, "ARIC")
    t.write("hist_cvd.yaml", [cond()])
    (t.dir / "_ids.yaml").write_text(IDS, encoding="utf-8")
    res, rows = dumped(t, script)
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert re.search(r"Files checked:\s+1\b", res.stdout), res.stdout[-1500:]
    assert [r for r in rows if r["file"].endswith("_ids.yaml")] == []


def test_settings_file_is_still_linted_as_text(tmp_path):
    """Control: the raw-text checks still read _ids.yaml (here 1.3, an inline comment)."""
    t = E.Tree(tmp_path, "ARIC")
    t.write("hist_cvd.yaml", [cond()])
    (t.dir / "_ids.yaml").write_text(IDS.replace("mint_ids: true", "mint_ids: true  # on"),
                                     encoding="utf-8")
    _res, rows = dumped(t, "phase-1/validate_yaml_structure.py")
    assert [(r["check"], r["file"]) for r in rows if r["file"].endswith("_ids.yaml")] == [
        ("1.3", "ARIC-ingest/_ids.yaml")]


def test_settings_file_predicate(tmp_path):
    assert xfd.find_yaml_files.__module__ == "check_cross_file_duplicates"
    import _paths
    d = tmp_path / "ARIC-ingest"
    d.mkdir()
    (d / "_ids.yaml").write_text(IDS, encoding="utf-8")
    (d / "_extra.yaml").write_text(json.dumps([cond()]), encoding="utf-8")
    (d / "hist_cvd.yaml").write_text(json.dumps([cond()]), encoding="utf-8")
    assert not _paths.is_spec_file(d / "_ids.yaml")
    assert _paths.is_spec_file(d / "_extra.yaml")
    assert _paths.is_spec_file(d / "hist_cvd.yaml")


# -- B7 (a): the concept slot's value_mappings ----------------------------------------------

def test_same_concept_phv_mapped_to_different_concepts_is_not_a_duplicate():
    a = cond(concept={"populated_from": "phv00204707", "value_mappings": {"1": "MONDO:0005010"}})
    b = cond(concept={"populated_from": "phv00204707", "value_mappings": {"1": "MONDO:0005068"}})
    assert xfile(a, b) == []
    assert xfd.block_identities(a) != xfd.block_identities(b)


def test_same_concept_phv_and_same_concept_mapping_is_a_duplicate():
    a = cond(concept={"populated_from": "phv00204707", "value_mappings": {"1": "MONDO:0005010"}})
    assert [x.check for x in xfile(a, copy.deepcopy(a))] == ["1.12"]


# -- B7 (b): filter_rows in the identity ----------------------------------------------------

def test_filters_differing_only_in_list_order_are_still_duplicates():
    a = cond(filter_rows="str({phv00204706}) in ['0', '1']", provenance="STUDY_RECORD")
    b = cond(filter_rows="str({phv00204706}) in ['1', '0']", provenance="PATIENT_SELF_REPORT")
    f = xfile(a, b)
    assert [(x.check, x.severity) for x in f] == [("1.12", "ERROR")]
    assert "Identical" not in f[0].message and "identical" not in f[0].message
    assert f[0].message.startswith("Same records as ARIC-ingest/a.yaml block 0")
    assert "differs only in condition_provenance, filter_rows wording" in f[0].message


def test_cast_around_a_variable_is_part_of_the_filter():
    """1.12: a cast changes what linkml-map compares (a float-typed column reads ``1.0``, so
    ``str({p}) == '1'`` fails where ``{p} == '1'`` holds), so filter_sig keeps every cast."""
    a = cond(filter_rows="str({phv00204706}) == '1'")
    b = cond(filter_rows="{phv00204706} == '1'")
    assert xfile(a, b) == []
    for op in ("==", "!=", "<"):
        for cast in ("str", "int", "float"):
            assert xfd.filter_sig(f"{cast}({{phv00204706}}) {op} '9'") != xfd.filter_sig(
                f"{{phv00204706}} {op} '9'"), (cast, op)
    # control: the same cast on both sides still matches
    assert len(xfile(a, cond(filter_rows="str({phv00204706}) == '1'"))) == 1


def test_cast_inside_membership_is_kept_and_both_cast_sides_still_match():
    """P1-4: membership does not coerce, so the cast is part of the filter. Two filters that
    both cast (the ARIC list-order pairs) still match when only the list order differs."""
    a = cond(filter_rows="str({phv00204706}) in ['0', '1']")
    b = cond(filter_rows="str({phv00204706}) in ['1', '0']")
    assert len(xfile(a, b)) == 1
    assert xfile(a, cond(filter_rows="{phv00204706} in ('1', '0')")) == []


def test_genuinely_different_filters_are_not_duplicates():
    a = cond(filter_rows="{phv00204706} == 1")
    b = cond(filter_rows="{phv00204706} == 2")
    assert xfile(a, b) == []
    # a numeric comparison keeps its cast: int({p}) == 1 is not {p} == 1
    assert xfd.filter_sig("int({phv00204706}) == 1") != xfd.filter_sig("{phv00204706} == 1")
    # a cast inside `in` is kept (linkml-map: int('1') in ['1', '2'] is False, '1' in it True)
    for cast in ("int", "float", "str"):
        a = cond(filter_rows=f"{cast}({{phv00204706}}) in ['1', '2']")
        b = cond(filter_rows="{phv00204706} in ['1', '2']")
        assert xfile(a, b) == [], cast
        assert xfd.filter_sig(f"{cast}({{phv00204706}}) not in ['1']") != xfd.filter_sig(
            "{phv00204706} not in ['1']")


def test_filter_against_no_filter_is_not_a_duplicate():
    assert xfile(cond(filter_rows="{phv00204706} == 1"), cond()) == []


def test_unparsable_filter_is_compared_verbatim():
    assert xfd.filter_sig("{phv00204706} in [") == "{phv00204706} in ["
    assert len(xfile(cond(filter_rows="{p} in ["), cond(filter_rows="{p} in ["))) == 1
    assert xfile(cond(filter_rows="{p} in ["), cond(filter_rows="{p} in [ ")) == []


def test_equal_filters_keep_the_identical_message():
    """Control: the 'Identical to' wording, and its fingerprint, stand when the filters match."""
    a = cond(filter_rows="str({phv00204706}) in ['0', '1']")
    f = xfile(a, copy.deepcopy(a))
    assert f[0].message.startswith("Identical to ARIC-ingest/a.yaml block 0")
    assert "identical apart from `range:` annotations" in f[0].message


def test_rule_12_in_one_file_names_a_rewritten_filter():
    a = cond(filter_rows="str({phv00204706}) in ['0', '1']")
    b = cond(filter_rows="str({phv00204706}) in ['1', '0']")
    f = vys.check_duplicates([a, b], "x.yaml")
    assert [(x.check, x.block) for x in f] == [("1.2", 1)]
    assert "byte-identical" not in f[0].message and "filter_rows wording" in f[0].message
    assert vys.check_duplicates([cond(filter_rows="{phv00204706} == 1"),
                                 cond(filter_rows="{phv00204706} == 2")], "x.yaml") == []


def test_rule_112_filter_through_main(tmp_path):
    t = E.Tree(tmp_path, "ARIC")
    t.write("hist_cvd.yaml", [cond(filter_rows="str({phv00204706}) in ['0', '1']"),
                              cond(phv="phv00204707", filter_rows="{phv00204707} == 1")])
    t.write("hist_hrtdis.yaml", [cond(filter_rows="str({phv00204706}) in ['1', '0']"),
                                 cond(phv="phv00204707", filter_rows="{phv00204707} == 2")])
    res, rows = dumped(t, "phase-1/check_cross_file_duplicates.py")
    assert res.returncode == 1
    hits = [r for r in rows if r["check"] == "1.12"]
    assert [(r["file"], r["block"]) for r in hits] == [("ARIC-ingest/hist_hrtdis.yaml", 0)]
    assert "filter_rows wording" in hits[0]["message"]


# -- B8: dead slot keys ----------------------------------------------------------------------

def slot_block(slot: dict, nested: bool = False) -> dict:
    if nested:
        return {"class_derivations": {"MeasurementObservation": {
            "populated_from": "pht001781", "slot_derivations": {
                "value_quantity": {"class_derivations": [{"Quantity": {"slot_derivations": {
                    "value_decimal": slot}}}]}}}}}
    return {"class_derivations": {"Condition": {"slot_derivations": {"condition_status": slot}}}}


def dead(slot: dict) -> list[tuple[str, str]]:
    return sorted((f.check, f.severity)
                  for f in vys.check_dead_slot_keys(slot_block(slot), 0, "x.yaml"))


VM = {"0": "ABSENT", "1": "PRESENT"}
UC = {"target_unit": "cm"}


@pytest.mark.parametrize("slot,expected", [
    # 1.11: a modifier never applied
    ({"expr": "e", "value_mappings": VM}, [("1.11", "CRITICAL")]),
    ({"value": "PRESENT", "value_mappings": VM}, [("1.11", "CRITICAL")]),
    ({"unit_conversion": UC, "populated_from": "p", "value_mappings": VM}, [("1.11", "CRITICAL")]),
    ({"expr": "e", "missing_values": [-9]}, [("1.11", "CRITICAL")]),
    ({"expr": "e", "value_if_missing": "UNKNOWN"}, [("1.11", "CRITICAL")]),
    ({"value_mappings": VM}, [("1.11", "CRITICAL")]),
    # 1.13: a dead source
    ({"expr": "e", "populated_from": "p"}, [("1.13", "INFO")]),
    ({"value": "v", "populated_from": "p"}, [("1.13", "INFO")]),
    ({"value": "v", "expr": "e"}, [("1.13", "WARNING")]),
    ({"populated_from": "p", "class_derivations": [{"Quantity": {}}]}, [("1.13", "WARNING")]),
    ({"expr": "e", "populated_from": "p", "value_mappings": VM},
     [("1.11", "CRITICAL"), ("1.13", "INFO")]),
    # live: the populated_from branch and its modifiers
    ({"populated_from": "p", "value_mappings": VM, "missing_values": [-9],
      "value_if_missing": "UNKNOWN", "value_if_unmapped": "UNKNOWN"}, []),
    # live: unit_conversion reads populated_from
    ({"unit_conversion": UC, "populated_from": "p"}, []),
    # live: missing_values on the implicit same-name column
    ({"missing_values": [-9]}, []),
    # truthiness: value None does not win; an empty expr does not win
    ({"value": None, "expr": "e"}, []),
    ({"expr": "", "populated_from": "p", "value_mappings": VM}, []),
    # value 0 / False is a value
    ({"value": 0, "populated_from": "p"}, [("1.13", "INFO")]),
    # both set: linkml-map's spec scan raises SpecificationError (P1-3)
    ({"class_derivations": [{"Quantity": {}}], "object_derivations": [{}]},
     [("1.11", "CRITICAL")]),
    # one of them empty: no conflict, the other one runs
    ({"class_derivations": [], "object_derivations": [{"class_derivations": {"Quantity": {}}}]},
     []),
    ({"class_derivations": [{"Quantity": {}}], "object_derivations": []}, []),
])
def test_dead_key_table(slot, expected):
    assert dead(slot) == expected


def test_dead_populated_from_message_is_unchanged_at_depth():
    """The 10 CARDIA value_decimal INFO findings keep their text, so their fingerprints stand."""
    slot = {"populated_from": "phv00118957",
            "expr": "None if str({phv00118957}) == 'M' else float({phv00118957})"}
    f = vys.check_dead_slot_keys(slot_block(slot, nested=True), 0, "x.yaml")
    assert [x.message for x in f] == [
        "populated_from and expr both set on MeasurementObservation.value_quantity.Quantity."
        "value_decimal -- linkml-map evaluates the expr and ignores populated_from"]


def test_dead_value_mappings_message_under_expr_is_unchanged():
    f = vys.check_dead_slot_keys(slot_block({"expr": "e", "value_mappings": VM}), 0, "x.yaml")
    assert [x.message for x in f] == [
        "expr and value_mappings both set on Condition.condition_status -- "
        "linkml-map evaluates the expr and silently ignores the mappings"]


def test_dead_keys_through_main(tmp_path):
    t = E.Tree(tmp_path, "CARDIA")
    t.write("a.yaml", [slot_block({"expr": "e", "value_mappings": VM}),
                       slot_block({"unit_conversion": UC, "populated_from": "phv00118957"},
                                  nested=True)])
    res, rows = dumped(t, "phase-1/validate_yaml_structure.py")
    assert res.returncode == 1
    assert sorted((r["check"], r["severity"], r["block"]) for r in rows
                  if r["check"] in ("1.11", "1.13")) == [("1.11", "CRITICAL", 0)]


def test_precedence_matches_linkml_map_source():
    """SOURCE_KEYS follows the dispatch chain of the installed linkml-map, and the
    unit_conversion exception follows perform_unit_conversion."""
    ot = pytest.importorskip("linkml_map.transformer.object_transformer")
    uc = pytest.importorskip("linkml_map.functions.unit_conversion")
    src = inspect.getsource(ot.ObjectTransformer._derive_slot)
    # the dispatch chain is the if / elif run at the indentation of its first `if`
    first = re.search(r"^( *)if slot_derivation\.value is not None:", src, re.M)
    assert first, "linkml-map's _derive_slot no longer starts with the value branch"
    indent = first.group(1)
    chain = re.findall(rf"^{indent}(?:if|elif) slot_derivation\.(\w+)", src, re.M)
    expected = [keys[0] for keys in xfd.SOURCE_KEYS]
    assert chain[:len(expected)] == expected
    assert "slot_derivation.populated_from" in inspect.getsource(uc.perform_unit_conversion)
