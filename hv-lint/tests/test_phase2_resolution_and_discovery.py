"""Phase 2: rule 2.7 judged on the value linkml-map writes (spec-level ``range:``, linkml-map's
own EnumIndex and its fallback, quoted None / '' case() results), 2.14 on every key that writes
the string "None", 2.15's cohort ERROR only for derivations that do not mint, 2.12 on the
``object_derivations`` form, and spec discovery that mirrors linkml-map (``.yml`` and ``_``
files with derivations).

Every rule is driven through ``validate_class_derivations`` with a context ``load_bdchm_schema``
builds from a small local schema, or through ``main()`` on a temporary spec tree.

Run: python -m pytest hv-lint/tests/test_phase2_resolution_and_discovery.py
"""

import sys
from pathlib import Path

import pytest
import yaml

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-2"):
    sys.path.insert(0, str(HVLINT / sub))
import _known_issues as K  # noqa: E402
import validate_model_conformance as vmc  # noqa: E402

pytest.importorskip("linkml_runtime")

SCHEMA = """\
id: https://example.org/mini
name: mini
prefixes:
  linkml: https://w3id.org/linkml/
  OMOP: https://example.org/omop/
  OMOPX: https://example.org/omop/
imports:
  - linkml:types
default_prefix: mini
default_range: string
classes:
  Entity:
    abstract: true
    slots: [id]
  Condition:
    is_a: Entity
    slots: [condition_status, value_enum, tiered, description]
  MeasurementObservation:
    is_a: Entity
    slots: [observation_type, value_quantity]
  Quantity:
    slots: [value_decimal, unit]
slots:
  id:
    identifier: true
    required: true
  condition_status:
    range: StatusEnum
    required: true
  value_enum:
    range: OpenEnum
  tiered:
    range: TierEnum
  description:
    range: string
  observation_type:
    range: string
    required: true
  value_quantity:
    range: Quantity
  value_decimal:
    range: decimal
  unit:
    range: string
    required: true
enums:
  StatusEnum:
    permissible_values:
      "OMOP:4100001": {title: PRESENT, meaning: "OMOP:4100001"}
      "OMOP:4100002": {title: ABSENT, meaning: "OMOP:4100002"}
  AltStatusEnum:
    permissible_values:
      "OMOP:4100001": {title: "yes"}
      "OMOP:4100009": {title: "maybe"}
  OpenEnum:
    inherits: [StatusEnum]
  TierEnum:
    permissible_values:
      A: {title: x}
      B: {aliases: [x]}
"""


@pytest.fixture(scope="module")
def schema_path(tmp_path_factory) -> Path:
    p = tmp_path_factory.mktemp("schema") / "mini.yaml"
    p.write_text(SCHEMA, encoding="utf-8")
    return p


@pytest.fixture(scope="module")
def ctx(schema_path):
    return vmc.load_bdchm_schema("", str(schema_path))


def _condition(**slots) -> dict:
    sds = {"id": {"value": "c1"}, "condition_status": {"value": "OMOP:4100001"}}
    sds.update(slots)
    return {"Condition": {"populated_from": "pht000001", "slot_derivations": sds}}


def _found(cds, ctx, check, settings=None):
    return [f for f in vmc.validate_class_derivations(cds, 0, "CHS-ingest/x.yaml", ctx,
                                                      id_settings=settings)
            if f.check == check]


# -- 2.7: spec-level range: ----------------------------------------------------------------------

def test_27_override_closed_enum_resolving_to_a_schema_key_is_clean(ctx):
    # 'yes' is AltStatusEnum's title of OMOP:4100001, which linkml-map writes and StatusEnum accepts
    assert _found(_condition(condition_status={"value": "yes", "range": "AltStatusEnum"}),
                  ctx, "2.7") == []
    # negative control: 'maybe' is written as OMOP:4100009, which StatusEnum does not have
    (f,) = _found(_condition(condition_status={"value": "maybe", "range": "AltStatusEnum"}),
                  ctx, "2.7")
    assert f.severity == "ERROR" and "linkml-map writes 'OMOP:4100009'" in f.message
    assert "not a key of StatusEnum" in f.message


def test_27_override_that_is_not_an_enum_writes_a_title_unresolved(ctx):
    # with no override linkml-map resolves the title PRESENT to OMOP:4100001 ...
    assert _found(_condition(condition_status={"value": "PRESENT"}), ctx, "2.7") == []
    # ... with `range: string` it writes 'PRESENT', which StatusEnum rejects
    (f,) = _found(_condition(condition_status={"value": "PRESENT", "range": "string"}),
                  ctx, "2.7")
    assert "range string is not an enum" in f.message


def test_27_dynamic_override_checks_the_raw_value_against_the_schema_enum(ctx):
    # OpenEnum inherits, so linkml-map has no index and passes the value through: a key or a
    # meaning of the schema enum is valid, a title is not
    assert _found(_condition(condition_status={"value": "OMOP:4100002", "range": "OpenEnum"}),
                  ctx, "2.7") == []
    (f,) = _found(_condition(condition_status={"value": "ABSENT", "range": "OpenEnum"}),
                  ctx, "2.7")
    assert "range OpenEnum is not a closed enum" in f.message


def test_27_override_reaches_mappings_fallbacks_and_case_results(ctx):
    sd = {"populated_from": "phv1", "range": "AltStatusEnum",
          "value_mappings": {"1": "yes", "2": "maybe"}, "value_if_unmapped": "maybe"}
    msgs = [f.message for f in _found(_condition(condition_status=sd), ctx, "2.7")]
    # one finding per written spelling: the mapping target and the fallback write 'maybe'
    assert len(msgs) == 1 and "writes 'OMOP:4100009'" in msgs[0]
    assert msgs[0].endswith("[example: from source '2'; also value_if_unmapped]")
    sd = {"expr": "case(({phv1} == '1', 'yes'), (True, 'maybe'))", "range": "AltStatusEnum"}
    (f,) = _found(_condition(condition_status=sd), ctx, "2.7")
    assert f.message.startswith("case() result 'maybe'")


# -- 2.7: quoted None / null / '' case() results -------------------------------------------------

@pytest.mark.parametrize("result", ["None", "null", ""])
def test_27_quoted_none_case_result_is_reported(ctx, result):
    expr = f"case(({{phv1}} == '1', '{result}'), (True, 'OMOP:4100001'))"
    (f,) = _found(_condition(condition_status={"expr": expr}), ctx, "2.7")
    assert f.severity == "ERROR" and f.message.startswith(f"case() result '{result}'")


def test_27_python_none_case_result_is_not_a_written_string(ctx):
    expr = "case(({phv1} == '1', None), (True, 'OMOP:4100001'))"
    assert _found(_condition(condition_status={"expr": expr}), ctx, "2.7") == []


def test_27_quoted_none_case_result_raises_in_linkml_map(schema_path, tmp_path):
    """The consumer: strict linkml-map rejects the string 'None' an arm returns."""
    pytest.importorskip("linkml_map")
    from linkml_map.transformer.object_transformer import ObjectTransformer
    from linkml_runtime.utils.schemaview import SchemaView
    src = tmp_path / "src.yaml"
    src.write_text("id: https://example.org/src\nname: src\nprefixes: {linkml: "
                   "https://w3id.org/linkml/}\nimports: [linkml:types]\ndefault_range: string\n"
                   "classes:\n  T:\n    attributes:\n      a: {}\n", encoding="utf-8")
    tr = ObjectTransformer(strict=True)
    tr.source_schemaview = SchemaView(str(src))
    tr.target_schemaview = SchemaView(str(schema_path))
    tr.create_transformer_specification({"class_derivations": {"Condition": {
        "populated_from": "T", "slot_derivations": {
            "id": {"value": "c1"},
            "condition_status": {"expr": "case(({a} == '1', 'None'), (True, 'OMOP:4100001'))"}}}}})
    with pytest.raises(Exception, match="not a permissible value"):
        tr.map_object({"a": "1"}, source_type="T", target_type="Condition")


# -- 2.7: linkml-map's EnumIndex, and the fallback -----------------------------------------------

def test_27_uses_linkml_map_enum_index(ctx):
    pytest.importorskip("linkml_map")
    assert type(ctx.enum_indexes["StatusEnum"]).__name__ == "EnumIndex"
    assert ctx.enum_indexes["OpenEnum"] is None
    # a meaning is matched as an expanded URI: OMOPX:4100002 and OMOP:4100002 are the same concept
    assert _found(_condition(condition_status={"value": "OMOPX:4100002"}), ctx, "2.7") == []
    # a title decides before an alias: 'x' is A's title and B's alias, so it resolves to A
    assert _found(_condition(tiered={"value": "x"}), ctx, "2.7") == []
    # negative control: a spelling no tier holds
    (f,) = _found(_condition(tiered={"value": "y"}), ctx, "2.7")
    assert "(valid:" in f.message


def test_27_fallback_index_where_linkml_map_does_not_import(schema_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "linkml_map.utils.enum_index", None)
    fb = vmc.load_bdchm_schema("", str(schema_path))
    assert type(fb.enum_indexes["StatusEnum"]).__name__ == "_SpellingIndex"
    assert _found(_condition(condition_status={"value": "ABSENT"}), fb, "2.7") == []
    (f,) = _found(_condition(condition_status={"value": "MISSING"}), fb, "2.7")
    assert f.severity == "ERROR"
    # the fallback pools titles and aliases, so 'x' (A's title, B's alias) stays unresolved
    assert _found(_condition(tiered={"value": "x"}), fb, "2.7")


# -- 2.14: the string None in value, value_if_missing, value_if_unmapped -------------------------

@pytest.mark.parametrize("key, extra", [
    ("value", {}),
    ("value_if_missing", {"populated_from": "phv1"}),
    ("value_if_unmapped", {"populated_from": "phv1", "value_mappings": {"1": "OMOP:4100001"}}),
])
def test_214_string_none_in_any_written_key(ctx, key, extra):
    sd = {**extra, key: "None"}
    (f,) = _found(_condition(condition_status=sd), ctx, "2.14")
    assert f.severity == "ERROR" and f.message.startswith(f"{key}: None on Condition.condition_status")
    # 2.7 does not count the same defect twice
    assert _found(_condition(condition_status=sd), ctx, "2.7") == []
    # on a free-text slot it is 2.14's too
    assert _found(_condition(description=sd), ctx, "2.14")
    # negative control: YAML null writes no string
    assert _found(_condition(condition_status={**extra, key: None}), ctx, "2.14") == []


def test_214_value_if_unmapped_none_is_written_by_linkml_map(schema_path, tmp_path, ctx):
    """The consumer: linkml-map writes the string 'None' for an unmapped code."""
    pytest.importorskip("linkml_map")
    from linkml_map.transformer.object_transformer import ObjectTransformer
    from linkml_runtime.utils.schemaview import SchemaView
    src = tmp_path / "src.yaml"
    src.write_text("id: https://example.org/src\nname: src\nprefixes: {linkml: "
                   "https://w3id.org/linkml/}\nimports: [linkml:types]\ndefault_range: string\n"
                   "classes:\n  T:\n    attributes:\n      a: {}\n", encoding="utf-8")
    sd = yaml.safe_load("{populated_from: a, value_mappings: {'1': one}, value_if_unmapped: None}")
    tr = ObjectTransformer()
    tr.source_schemaview = SchemaView(str(src))
    tr.target_schemaview = SchemaView(str(schema_path))
    tr.create_transformer_specification({"class_derivations": {"Condition": {
        "populated_from": "T", "slot_derivations": {"id": {"value": "c1"}, "description": sd}}}})
    out = tr.map_object({"a": "2"}, source_type="T", target_type="Condition")
    assert out["description"] == "None"
    assert _found(_condition(description=sd), ctx, "2.14")


# -- 2.12: object_derivations nested form --------------------------------------------------------

def _measurement(nested: dict) -> dict:
    return {"MeasurementObservation": {"populated_from": "pht000001", "slot_derivations": {
        "id": {"value": "m1"}, "observation_type": {"value": "X"}, "value_quantity": nested}}}


def _quantity(unit_sd: dict) -> dict:
    return {"populated_from": "pht000001", "slot_derivations": {
        "value_decimal": {"populated_from": "phv2"}, "unit": unit_sd}}


@pytest.mark.parametrize("form", ["class_derivations", "object_derivations"])
def test_212_nested_null_required_slot_in_either_form(ctx, form):
    pytest.importorskip("linkml_map")

    def nested(unit_sd):
        q = _quantity(unit_sd)
        return ({"class_derivations": [{"Quantity": q}]} if form == "class_derivations"
                else {"object_derivations": [{"class_derivations": {"Quantity": q}}]})

    found = _found(_measurement(nested({"populated_from": "phv3",
                                        "value_mappings": {"1": "mg"}})), ctx, "2.12")
    assert any("value_quantity -> Quantity.unit is required but comes out null" in f.message
               for f in found), [f.message for f in found]
    # negative control: a static unit is never null
    assert not [f for f in _found(_measurement(nested({"value": "mg"})), ctx, "2.12")
                if "Quantity.unit" in f.message]


# -- 2.15 and discovery, through main() ----------------------------------------------------------

def _main(monkeypatch, root, schema_path):
    seen = {}
    real = K.finalize

    def spy(findings, **kw):
        seen["findings"], seen["files"] = list(findings), list(kw["scanned_files"])
        return real(findings, **kw)

    monkeypatch.setattr(vmc._known_issues, "finalize", spy)
    monkeypatch.setattr(vmc, "TRANSFORM_DIR", root / "priority_variables_transform")
    monkeypatch.setattr(sys, "argv", ["validate_model_conformance.py", "--cohort", "CHS",
                                      "--bdchm-schema", str(schema_path)])
    rc = vmc.main()
    return rc, seen["findings"], seen["files"]


def _no_id_block(**top) -> dict:
    cd = _condition()
    del cd["Condition"]["slot_derivations"]["id"]
    return {**top, "class_derivations": cd}


def _tree(tmp_path, files: dict) -> Path:
    root = tmp_path / "hv"
    d = root / "priority_variables_transform" / "CHS-ingest"
    d.mkdir(parents=True)
    for name, data in files.items():
        (d / name).write_text(data if isinstance(data, str) else yaml.safe_dump(data),
                              encoding="utf-8")
    return root


def test_215_a_spec_that_mints_needs_no_ids_yaml(monkeypatch, tmp_path, schema_path):
    pytest.importorskip("linkml_map")
    root = _tree(tmp_path, {"afib.yaml": [_no_id_block(mint_ids=True)]})
    rc, found, _ = _main(monkeypatch, root, schema_path)
    assert [f.message for f in found if f.check == "2.15"] == [] and rc == 0


def test_215_cohort_error_stands_when_a_block_does_not_mint(monkeypatch, tmp_path, schema_path):
    pytest.importorskip("linkml_map")
    root = _tree(tmp_path, {"afib.yaml": [_no_id_block()]})
    rc, found, _ = _main(monkeypatch, root, schema_path)
    assert rc == 1
    assert [f.block for f in found if f.check == "2.15"] == [0, -1]


def test_215_with_minting_set_explicitly_per_class(ctx, tmp_path):
    d = tmp_path / "CHS-ingest"
    d.mkdir()
    st = vmc.load_id_settings(d, ctx.valid_classes)
    cd = _no_id_block()["class_derivations"]
    cd["Condition"]["mint_ids"] = True
    assert _found(cd, ctx, "2.15", st) == [] and not st.needs_minting
    cd["Condition"]["mint_ids"] = "yes"
    assert _found(cd, ctx, "2.15", st) and st.needs_minting


def test_discovery_reads_yml_and_underscore_specs(monkeypatch, tmp_path, schema_path):
    pytest.importorskip("linkml_map")
    bad = {"class_derivations": {"Conditon": {"populated_from": "pht000001",
                                              "slot_derivations": {}}}}
    root = _tree(tmp_path, {"_ids.yaml": "mint_ids: true\n", "afib.yml": [bad],
                            "_extra.yaml": [bad]})
    rc, found, files = _main(monkeypatch, root, schema_path)
    assert sorted(p.name for p in files) == ["_extra.yaml", "afib.yml"]
    assert sorted(Path(f.file).name for f in found if f.check == "2.3") == ["_extra.yaml",
                                                                          "afib.yml"]
    assert rc == 1


def test_215_reads_settings_from_a_yml_file(monkeypatch, tmp_path, schema_path):
    pytest.importorskip("linkml_map")
    root = _tree(tmp_path, {"afib.yaml": [_no_id_block()], "_ids.yml": "mint_ids: true\n"})
    rc, found, files = _main(monkeypatch, root, schema_path)
    assert [p.name for p in files] == ["afib.yaml"]
    assert [f for f in found if f.check == "2.15"] == [] and rc == 0


def test_215_unparseable_settings_file_is_a_cohort_error_marked_unrun(monkeypatch, tmp_path,
                                                                      schema_path):
    """An unparseable `_` file is a settings file, not a spec: 2.0 does not see it, so 2.15
    reports it itself, once, at cohort level, and no known-issue entry can silence it."""
    pytest.importorskip("linkml_map")
    root = _tree(tmp_path, {"afib.yaml": [_no_id_block()], "_ids.yaml": "mint_ids: [true\n"})
    rc, found, files = _main(monkeypatch, root, schema_path)
    assert [p.name for p in files] == ["afib.yaml"]
    assert [f for f in found if f.check == "2.0"] == []
    cohort = [f for f in found if f.check == "2.15" and f.block == -1]
    assert len(cohort) == 1 and "_ids.yaml: does not parse" in cohort[0].message
    assert getattr(cohort[0], "unrun", False) and rc == 1

# -- structure linkml-map loads or rejects (2.4, 2.5, 2.12 on a slot with no source) -------------

def _linkml_map_loads(cds) -> bool:
    """Whether linkml-map loads a cohort directory holding these class derivations (the way dm-bip
    reads a cohort: every spec merged, then loaded once)."""
    pytest.importorskip("linkml_map")
    import tempfile
    import warnings

    from linkml_map.utils.loaders import load_specification
    from linkml_map.utils.spec_merge import load_and_merge_specs
    with tempfile.TemporaryDirectory() as d:
        Path(d, "a.yaml").write_text(yaml.safe_dump([{"class_derivations": cds}]), encoding="utf-8")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                load_specification(load_and_merge_specs((d,)))
        except Exception:  # noqa: BLE001 - any refusal to load is the answer
            return False
    return True


@pytest.mark.parametrize("body", [None, {}, {"value": None}, {"expr": ""}, {"populated_from": ""},
                                  {"missing_values": ["9"]}])
def test_212_required_slot_with_no_source_is_null(ctx, body):
    """linkml-map loads each body and reads the same-name column, which a dbGaP table never has:
    the slot is always null, exactly as `value: null` is."""
    pytest.importorskip("linkml_map")
    cds = _condition(condition_status=body)
    assert _linkml_map_loads(cds)
    found = _found(cds, ctx, "2.12")
    assert [f.message.split(" -- ")[0] for f in found] == [
        "Condition.condition_status is required but comes out null for a row the block emits"]
    # negative control: a source is set
    assert _found(_condition(condition_status={"value": "OMOP:4100001"}), ctx, "2.12") == []


def test_212_nested_required_slot_with_null_body_is_null(ctx):
    pytest.importorskip("linkml_map")
    q = {"populated_from": "pht000001", "slot_derivations": {
        "value_decimal": {"populated_from": "phv2"}, "unit": None}}
    found = _found(_measurement({"class_derivations": [{"Quantity": q}]}), ctx, "2.12")
    assert any("value_quantity -> Quantity.unit is required but comes out null" in f.message
               for f in found), [f.message for f in found]


def test_24_null_slot_derivations_is_a_load_failure(ctx):
    top = {"Condition": {"populated_from": "pht000001", "slot_derivations": None}}
    nested = _measurement({"class_derivations": [{"Quantity": {"slot_derivations": None}}]})
    for cds, where in ((top, "Condition"), (nested, "MeasurementObservation.value_quantity.Quantity")):
        assert not _linkml_map_loads(cds)
        msgs = [(f.severity, f.message) for f in _found(cds, ctx, "2.4")]
        expected = (f"{where} slot_derivations is null: linkml-map fails to load the cohort; "
                    f"list the slots or delete the key")
        assert ("ERROR", expected) in msgs, msgs
    # negative control: the key absent is the "no slot_derivations" WARNING, and loads
    absent = {"Condition": {"populated_from": "pht000001"}}
    assert _linkml_map_loads(absent)
    assert [f.severity for f in _found(absent, ctx, "2.4")
            if "slot_derivations" in f.message] == ["WARNING"]


@pytest.mark.parametrize("cds, where", [
    ({"Condition": "pht1"}, "Condition class derivation body is str"),
    ([{"Condition": "pht1"}], "class_derivations item 0 is not a recognized derivation"),
    (_measurement({"class_derivations": [{"Quantity": ["a"]}]}),
     ("class_derivation item 0 on MeasurementObservation.value_quantity is not a recognized "
      "derivation: expected `- name: X` or a single class-keyed mapping `- X: {...}`, class body "
      "is list, expected a mapping")),
    (_measurement({"class_derivations": {"Quantity": "pht1"}}),
     "class_derivations entry 'Quantity' on MeasurementObservation.value_quantity is str"),
    (_measurement({"class_derivations": {"Quantity": None}}),
     "class_derivations entry 'Quantity' on MeasurementObservation.value_quantity is NoneType"),
])
def test_25_class_body_linkml_map_rejects_is_reported_not_linted_as_empty(ctx, cds, where):
    assert not _linkml_map_loads(cds)
    found = vmc.validate_class_derivations(cds, 0, "CHS-ingest/x.yaml", ctx)
    assert [f.check for f in found if where in f.message] == ["2.5"], [f.message for f in found]
    # read as an empty class it would also say the class misses its slots
    assert not [f for f in found if "has no slot_derivations" in f.message]


def test_25_null_class_body_loads_and_stays_an_empty_class(ctx):
    for cds in ({"Condition": None}, [{"Condition": None}]):
        assert _linkml_map_loads(cds)
        found = vmc.validate_class_derivations(cds, 0, "CHS-ingest/x.yaml", ctx)
        assert not [f for f in found if f.check == "2.5"]
        assert "Condition missing required slot 'condition_status'" in [f.message for f in found]


def test_25_slot_level_class_derivations_mapping_is_read(ctx):
    """linkml-map loads `value_quantity: {class_derivations: {Quantity: {...}}}`; the rules reach
    inside it as they do the list form."""
    q = _quantity({"populated_from": "phv3", "value_mappings": {"1": "mg"}})
    cds = _measurement({"class_derivations": {"Quantity": q}})
    assert _linkml_map_loads(cds)
    found = vmc.validate_class_derivations(cds, 0, "CHS-ingest/x.yaml", ctx)
    assert not [f for f in found if f.check == "2.5"], [f.message for f in found]
    assert any("value_quantity -> Quantity.unit is required but comes out null" in f.message
               for f in found if f.check == "2.12")
    wrong = _measurement({"class_derivations": {"Condition": {"slot_derivations": {}}}})
    assert [f.check for f in vmc.validate_class_derivations(wrong, 0, "CHS-ingest/x.yaml", ctx)
            if "does not match expected range" in f.message] == ["2.5b"]


def test_24_list_form_slot_derivations_is_an_error_naming_the_form(ctx):
    cds = {"Condition": {"populated_from": "pht000001", "slot_derivations": [
        {"name": "condition_status", "value": "OMOP:4100001"}]}}
    assert _linkml_map_loads(cds)
    (f,) = [f for f in _found(cds, ctx, "2.4") if "slot_derivations is" in f.message]
    assert f.severity == "ERROR" and "HV-Lint reads only the mapping form" in f.message


def test_24_slot_body_linkml_map_rejects_is_reported(ctx):
    cds = _condition(description="phv1")
    assert not _linkml_map_loads(cds)
    assert [f.message for f in _found(cds, ctx, "2.4")] == [
        ("Condition.description slot derivation is str, expected a mapping: linkml-map fails to "
         "load the cohort")]


# -- 2.7 reads every literal an expression returns -------------------------------------------------

@pytest.mark.parametrize("expr", [
    "None if {phv1} == 'M' else 'PRESNT'",
    "'PRESNT' if {phv1} == '1' else None",
    "'OMOP:4100001' if {phv1} == '1' else ('PRESNT' if {phv1} == '2' else None)",
    "'PRESNT'",
])
def test_27_conditional_and_constant_results_are_checked(ctx, expr):
    (f,) = _found(_condition(condition_status={"expr": expr}), ctx, "2.7")
    assert f.message.startswith("expr result 'PRESNT' is not a valid member"), f.message


def test_27_conditional_test_operands_are_not_results(ctx):
    expr = "'OMOP:4100001' if {phv1} == 'PRESNT' else None"
    assert _found(_condition(condition_status={"expr": expr}), ctx, "2.7") == []
