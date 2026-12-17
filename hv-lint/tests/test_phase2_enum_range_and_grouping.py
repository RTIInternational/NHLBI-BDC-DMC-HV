"""Phase 2: rule 2.7 judged the way linkml-map writes the value (a spec-level ``range:`` naming a
closed enum, keys-only for a value written unchanged, one finding per written spelling), 2.14 on
a ``case()`` arm returning ``'None'``, 2.15 deciding from a derivation's own ``mint_ids``, the
cohort read from the path, and 2.12 reading the source linkml-map reads.

2.7 is cross-checked against linkml-map itself: every (slot, range override, value) of a small
schema is mapped by ``ObjectTransformer(strict=True)``, and the rule must flag exactly the cases
that raise or write a value that is not a key of the slot's enum.

Run: python -m pytest hv-lint/tests/test_phase2_enum_range_and_grouping.py
"""

import sys
from pathlib import Path

import pytest

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-2"):
    sys.path.insert(0, str(HVLINT / sub))
import _known_issues as K  # noqa: E402
import validate_model_conformance as vmc  # noqa: E402

pytest.importorskip("linkml_runtime")

TARGET = """\
id: http://ex.org/tgt
name: tgt
prefixes:
  linkml: https://w3id.org/linkml/
  ex: http://ex.org/
default_prefix: ex
imports: [linkml:types]
default_range: string
enums:
  E1:
    permissible_values:
      A: {meaning: "ex:a", title: Alpha, aliases: [alf]}
      B: {meaning: "ex:b", title: Beta, aliases: [bee]}
  E2:
    permissible_values:
      A: {meaning: "ex:a2", title: AlphaTwo, aliases: [a2]}
      Z: {meaning: "ex:z", title: Zed, aliases: [zz]}
  E3:
    permissible_values:
      Q: {title: Queue}
  EO:
    inherits: [E3]
    permissible_values:
      A: {meaning: "ex:a", title: Alpha, aliases: [alf]}
      B: {meaning: "ex:b", title: Beta, aliases: [bee]}
classes:
  C:
    attributes:
      id: {identifier: true}
      s1: {range: E1}
      s2: {range: EO}
      s3: {range: string}
"""

SOURCE = """\
id: http://ex.org/src
name: src
prefixes: {linkml: https://w3id.org/linkml/}
imports: [linkml:types]
default_range: string
classes:
  T:
    attributes:
      a: {}
"""

# the keys BDC-HM validation accepts in each slot; None = free text
KEYS = {"s1": {"A", "B"}, "s2": {"A", "B", "Q"}, "s3": None}
VALUES = ["A", "ex:a", "http://ex.org/a", "Alpha", "alf", "Q", "Queue", "AlphaTwo", "a2",
          "ex:a2", "Z", "Zed", "garbage"]
OVERRIDES = [None, "E1", "E2", "EO", "E3", "string", "NoSuch"]


@pytest.fixture(scope="module")
def paths(tmp_path_factory):
    d = tmp_path_factory.mktemp("schemas")
    (d / "tgt.yaml").write_text(TARGET, encoding="utf-8")
    (d / "src.yaml").write_text(SOURCE, encoding="utf-8")
    return d / "src.yaml", d / "tgt.yaml"


@pytest.fixture(scope="module")
def ctx(paths):
    return vmc.load_bdchm_schema("", str(paths[1]))


def _slot(slot, sd):
    return {"C": {"populated_from": "T", "slot_derivations": {"id": {"value": "x"}, slot: sd}}}


def _found(cds, ctx, check="2.7", settings=None):
    return [f for f in vmc.validate_class_derivations(cds, 0, "CHS-ingest/x.yaml", ctx,
                                                      id_settings=settings)
            if f.check == check]


def _linkml_map_rejects(paths, slot, sd) -> bool:
    from linkml_map.transformer.object_transformer import ObjectTransformer
    from linkml_runtime.utils.schemaview import SchemaView
    tr = ObjectTransformer(strict=True)
    tr.source_schemaview = SchemaView(str(paths[0]))
    tr.target_schemaview = SchemaView(str(paths[1]))
    tr.create_transformer_specification({"class_derivations": _slot(slot, sd)})
    try:
        out = tr.map_object({"a": "1"}, source_type="T", target_type="C")
    except Exception:  # noqa: BLE001 - strict linkml-map raises on an unresolved value
        return True
    return KEYS[slot] is not None and out.get(slot) not in KEYS[slot]


# -- 2.7 against linkml-map ----------------------------------------------------------------------

def test_27_matrix_agrees_with_linkml_map(paths, ctx):
    pytest.importorskip("linkml_map")
    wrong = []
    for slot in KEYS:
        for override in OVERRIDES:
            for val in VALUES:
                sd = {"value": val}
                if override:
                    sd["range"] = override
                flagged = bool(_found(_slot(slot, sd), ctx))
                if flagged != _linkml_map_rejects(paths, slot, sd):
                    wrong.append((slot, override, val, flagged))
    assert wrong == []


def test_27_closed_range_on_a_string_slot_is_judged_by_its_index(ctx):
    # s3 is a string slot: a range naming a closed enum still resolves the value, and strict
    # linkml-map raises on one it cannot resolve
    (f,) = _found(_slot("s3", {"value": "Q", "range": "E1"}), ctx)
    assert f.severity == "ERROR" and "does not resolve in E1" in f.message
    assert "C.s3 (range E1)" in f.message
    # negative controls: a value E1 resolves is fine whatever key it resolves to, and with no
    # range the string slot takes anything
    assert _found(_slot("s3", {"value": "Alpha", "range": "E1"}), ctx) == []
    assert _found(_slot("s3", {"value": "AlphaTwo", "range": "E2"}), ctx) == []
    assert _found(_slot("s3", {"value": "garbage"}), ctx) == []


def test_27_closed_range_on_a_dynamic_schema_enum_requires_a_schema_key(ctx):
    # s2's enum inherits (linkml-map does not index it) but its keys are known: Z resolves in
    # E2 and is written as Z, which is not a key of EO
    (f,) = _found(_slot("s2", {"value": "Zed", "range": "E2"}), ctx)
    assert "linkml-map writes 'Z'" in f.message and "not a key of EO" in f.message
    assert _found(_slot("s2", {"value": "Queue", "range": "E3"}), ctx) == []


def test_27_value_written_unchanged_must_be_a_key_not_a_meaning(ctx):
    # EO is not indexed, so the meaning ex:a is written as the text 'ex:a'
    (f,) = _found(_slot("s2", {"value": "ex:a"}), ctx)
    assert "a meaning of EO and not one of its keys; write 'A'" in f.message
    # a range that is not an enum writes it unchanged too
    (f,) = _found(_slot("s1", {"value": "ex:a", "range": "string"}), ctx)
    assert "range string is not an enum" in f.message and "write 'A'" in f.message
    # negative controls: the key itself, and the meaning through the closed schema enum's index
    assert _found(_slot("s2", {"value": "A"}), ctx) == []
    assert _found(_slot("s1", {"value": "ex:a"}), ctx) == []


# -- 2.7: one finding per written spelling -------------------------------------------------------

def test_27_one_finding_per_target_spelling(ctx):
    sd = {"populated_from": "a", "value_mappings": {
        "1": "garbage", "2": "garbage", "3": "garbage", "4": "Zed", "5": "A"},
        "value_if_unmapped": "garbage"}
    found = _found(_slot("s1", sd), ctx)
    assert [f.message.split(" is not")[0] for f in found] == [
        "value_mappings target 'garbage'", "value_mappings target 'Zed'"]
    assert found[0].message.endswith(
        "[example: from source '1', '2', '3'; also value_if_unmapped]")
    # the source codes are outside the fingerprint: another code mapped to the same target
    # keeps the finding's key
    sd["value_mappings"]["6"] = "garbage"
    again = _found(_slot("s1", sd), ctx)
    assert [K.message_key(f.message) for f in again] == [K.message_key(f.message) for f in found]
    assert "'6'" in again[0].message


def test_27_single_form_message_is_unchanged(ctx):
    (f,) = _found(_slot("s1", {"value": "garbage"}), ctx)
    assert f.message.startswith("Value 'garbage' is not a valid member of the enum for C.s1")
    assert "[example:" not in f.message


# -- 2.14: case() arm returning 'None' -----------------------------------------------------------

def test_214_case_none_on_a_slot_2_7_does_not_judge(ctx):
    expr = "case(({a} == '1', 'None'), (True, 'A'))"
    (f,) = _found(_slot("s3", {"expr": expr}), ctx, "2.14")
    assert f.severity == "ERROR" and "case() result 'None' on C.s3" in f.message
    # where 2.7 runs it reports the arm, and 2.14 stays quiet: one defect, one finding
    assert _found(_slot("s1", {"expr": expr}), ctx, "2.14") == []
    (f,) = _found(_slot("s1", {"expr": expr}), ctx, "2.7")
    assert "case() result 'None'" in f.message
    # negative control: an unquoted None writes null
    assert _found(_slot("s3", {"expr": "case(({a} == '1', None), (True, 'x'))"}), ctx,
                  "2.14") == []


# -- 2.15: a derivation's own mint_ids decides alone ---------------------------------------------

def _no_id():
    return {"C": {"populated_from": "T", "slot_derivations": {"s3": {"value": "x"}}}}


def test_215_own_mint_ids_decides_even_when_settings_are_unknown(ctx, tmp_path):
    st = vmc.IdSettings(tmp_path, known=False)
    cds = _no_id()
    cds["C"]["mint_ids"] = True
    assert _found(cds, ctx, "2.15", st) == []
    cds["C"]["mint_ids"] = False
    (f,) = _found(cds, ctx, "2.15", st)
    assert "its own mint_ids is false" in f.message and "set its own mint_ids true" in f.message


def test_215_own_false_beats_a_minting_specification(ctx, tmp_path):
    st = vmc.IdSettings(tmp_path, spec_mint_ids=True, class_defaults={"C": True})
    cds = _no_id()
    cds["C"]["mint_ids"] = False
    (f,) = _found(cds, ctx, "2.15", st)
    assert "its own mint_ids is false" in f.message
    # negative control: without its own setting the specification mints
    del cds["C"]["mint_ids"]
    assert _found(cds, ctx, "2.15", st) == []
    # an unknown cohort setting with no own setting still decides nothing (cohort ERROR stands)
    assert _found(cds, ctx, "2.15", vmc.IdSettings(tmp_path, known=False)) == []


# -- cohort from the path ------------------------------------------------------------------------

def test_cohort_dir_is_the_innermost_ingest_directory(tmp_path):
    spec = tmp_path / "OLD-ingest" / "checkout" / "CHS-ingest" / "sub" / "a.yaml"
    assert vmc.cohort_dir_of(spec) == tmp_path / "OLD-ingest" / "checkout" / "CHS-ingest"
    assert vmc.cohort_dir_of(tmp_path / "plain" / "a.yaml") is None


def test_phv_dedup_cohort_uses_the_shared_helper(tmp_path, monkeypatch):
    # by path: the HV root has its own check_phv_dedup.py, which another test may have imported
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "hvlint_phase2_check_phv_dedup", HVLINT / "phase-2" / "check_phv_dedup.py")
    dedup = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, dedup)  # its dataclasses look the module up
    spec.loader.exec_module(dedup)
    assert dedup._get_cohort_from_path(tmp_path / "X-ingest" / "CHS-ingest" / "a.yaml") == "CHS"
    assert dedup._get_cohort_from_path(tmp_path / "plain" / "a.yaml") == "UNKNOWN"


# -- 2.12 reads the source linkml-map reads ------------------------------------------------------

def test_212_value_outranks_expr():
    pytest.importorskip("linkml_map")
    from _required_nulls import find_issues
    # value is read and the expr never runs: no raise, no null
    cd = {"populated_from": "T", "slot_derivations": {
        "s": {"value": "x", "expr": "float({phv1})"}}}
    assert find_issues("C", cd, {"C": ["s"]}) == []
    # negative control: the same expr alone raises on a stray value
    cd["slot_derivations"]["s"] = {"expr": "float({phv1})"}
    assert "raises" in [i.kind for i in find_issues("C", cd, {"C": ["s"]})]


def test_212_expr_outranks_object_derivations():
    pytest.importorskip("linkml_map")
    from _required_nulls import find_issues
    nested = [{"class_derivations": {"Q": {"populated_from": "T", "slot_derivations": {
        "v": {"populated_from": "phv2"}}}}}]
    cd = {"populated_from": "T", "slot_derivations": {
        "s": {"expr": "case(({phv1} == 1, 'y'))", "object_derivations": nested}}}
    assert [(i.kind, i.slot) for i in find_issues("C", cd, {"C": ["s"]})] == [("null", "s")]


# -- list-form top-level class_derivations -------------------------------------------------------

def _bogus(form):
    cd = {"populated_from": "T", "slot_derivations": {
        "id": {"value": "x"}, "condition_bogus_slot": {"value": "x"}}}
    if form == "dict":
        return {"C": cd}
    if form == "keyed":
        return [{"C": cd}]
    return [dict(cd, name="C")]


@pytest.mark.parametrize("form", ["dict", "keyed", "named"])
def test_list_form_top_level_is_walked_through_main(form, tmp_path, monkeypatch, paths):
    import yaml
    d = tmp_path / "priority_variables_transform" / "CHS-ingest"
    d.mkdir(parents=True)
    (d / "_ids.yaml").write_text("mint_ids: true\n", encoding="utf-8")
    (d / "x.yaml").write_text(yaml.safe_dump([{"class_derivations": _bogus(form)}]),
                              encoding="utf-8")
    seen = {}
    real = K.finalize

    def spy(findings, **kw):
        seen["findings"] = list(findings)
        return real(findings, **kw)

    monkeypatch.setattr(vmc._known_issues, "finalize", spy)
    monkeypatch.setattr(vmc, "TRANSFORM_DIR", tmp_path / "priority_variables_transform")
    monkeypatch.setattr(sys, "argv", ["validate_model_conformance.py", "--cohort", "CHS",
                                      "--bdchm-schema", str(paths[1])])
    vmc.main()
    msgs = [f.message for f in seen["findings"] if f.check == "2.2"]
    assert msgs == ["Slot 'condition_bogus_slot' is not valid for C"], form


def test_list_form_unreadable_item_is_reported(ctx):
    found = vmc.validate_class_derivations([{"A": {}, "B": {}}], 0, "x.yaml", ctx)
    assert [(f.check, f.severity) for f in found] == [("2.5", "ERROR")]
    assert "class_derivations item 0 is not a recognized derivation" in found[0].message


def test_phv_dedup_reads_list_form(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "hvlint_phase2_check_phv_dedup_list", HVLINT / "phase-2" / "check_phv_dedup.py")
    dedup = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, dedup)
    spec.loader.exec_module(dedup)
    cond = {"slot_derivations": {"condition_concept": {"value": "MONDO:0005044"},
                                 "condition_status": {"populated_from": "phv00000001"}}}
    for cds in ({"Condition": cond}, [{"Condition": cond}]):
        assert list(dedup.extract_value_phvs({"class_derivations": cds}, 0)) == [
            ("phv00000001", "MONDO:0005044", 0)]
