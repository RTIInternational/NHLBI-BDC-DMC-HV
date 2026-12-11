"""Phase 2: 2.15 (identifier neither derived nor minted), the 2.7 extensions, 2.12's message
and fingerprint, and the "did not run" marking of 2.12 and 2.0.

Every rule is driven through ``validate_class_derivations`` with a context that
``load_bdchm_schema`` builds from a small local schema, or through ``main()`` on a temporary
spec tree, so no test needs the network.

Run: python -m pytest hv-lint/tests/test_phase2_ids_enums.py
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
    slots: [condition_status, condition_provenance, value_enum]
  Person:
    is_a: Entity
    slots: [species]
  Quantity:
    slots: [value_decimal]
slots:
  id:
    identifier: true
    required: true
  condition_status:
    range: ConditionStatusEnum
    required: true
  condition_provenance:
    range: ProvenanceEnum
  value_enum:
    range: BaseValueEnum
  species:
    range: string
  value_decimal:
    range: decimal
enums:
  ConditionStatusEnum:
    permissible_values:
      PRESENT: {}
      ABSENT: {}
  ProvenanceEnum:
    permissible_values:
      SELF_REPORT: {}
      EHR: {}
  OtherStatusEnum:
    permissible_values:
      MAYBE: {}
  EducationEnum:
    permissible_values:
      "OMOP:1990362":
        title: 8TH_GRADE_OR_LESS
        meaning: OMOP:1990362
      "OMOP:1990281":
        title: HIGH_SCHOOL_NO_DIPLOMA
        meaning: OMOP:1990281
  BaseValueEnum:
    inherits:
      - EducationEnum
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
    sds = {"condition_status": {"value": "PRESENT"}}
    sds.update(slots)
    return {"Condition": {"populated_from": "pht000001", "slot_derivations": sds}}


def _found(cds, ctx, check, settings=None):
    return [f for f in vmc.validate_class_derivations(cds, 0, "CHS-ingest/x.yaml", ctx,
                                                      id_settings=settings)
            if f.check == check]


def _settings(tmp_path, ids_text=None, valid=None):
    d = tmp_path / "CHS-ingest"
    d.mkdir(parents=True, exist_ok=True)
    if ids_text is not None:
        (d / "_ids.yaml").write_text(ids_text, encoding="utf-8")
    return vmc.load_id_settings(d, valid or {"Condition", "Person", "Quantity", "Entity"})


# -- 2.15: identifier neither derived nor minted -------------------------------------------------

def test_215_no_id_and_minting_off_is_an_error(ctx, tmp_path):
    st = _settings(tmp_path, "mint_ids: false\n")
    (f,) = _found(_condition(), ctx, "2.15", st)
    assert f.severity == "ERROR"
    assert "Condition does not derive its identifier slot 'id'" in f.message
    assert "the specification's mint_ids is false" in f.message


def test_215_minting_through_class_defaults_is_clean(ctx, tmp_path):
    st = _settings(tmp_path, "class_defaults:\n  Condition: {mint_ids: true}\n")
    assert st.spec_mint_ids is None and st.class_defaults == {"Condition": True}
    assert _found(_condition(), ctx, "2.15", st) == []
    # negative control: the same settings do not mint Person
    person = {"Person": {"populated_from": "pht000001", "slot_derivations": {
        "species": {"value": "human"}}}}
    (f,) = _found(person, ctx, "2.15", st)
    assert "no mint_ids is set" in f.message


def test_215_precedence_matches_linkml_map(ctx, tmp_path):
    # class_defaults beats the specification ...
    st = _settings(tmp_path, "mint_ids: true\nclass_defaults:\n  Condition: {mint_ids: false}\n")
    (f,) = _found(_condition(), ctx, "2.15", st)
    assert "class_defaults 'Condition' sets mint_ids false" in f.message
    # ... and the class derivation's own mint_ids beats class_defaults
    cd = _condition()
    cd["Condition"]["mint_ids"] = True
    assert _found(cd, ctx, "2.15", st) == []


def test_215_a_derived_id_needs_no_minting(ctx, tmp_path):
    st = _settings(tmp_path, "mint_ids: false\n")
    assert _found(_condition(id={"expr": 'uuid5("x", str({phv1}))'}), ctx, "2.15", st) == []


def test_215_nested_class_derivations_are_checked(ctx, tmp_path):
    st = _settings(tmp_path, "mint_ids: true\nclass_defaults:\n  Person: {mint_ids: false}\n")
    cd = _condition(value_enum={"class_derivations": [{"Person": {"slot_derivations": {
        "species": {"value": "human"}}}}]})
    (f,) = _found(cd, ctx, "2.15", st)
    assert f.message.startswith("Condition.value_enum.Person does not derive")
    assert "refuses to map Condition" in f.message


def test_215_bad_class_name_and_non_boolean_in_ids_yaml(tmp_path):
    st = _settings(tmp_path, "mint_ids: true\nclass_defaults:\n  Conditon: {mint_ids: false}\n")
    (f,) = st.findings
    assert f.severity == "ERROR" and f.check == "2.15" and f.block == -1
    assert "class_defaults names 'Conditon', which is not a BDC-HM class" in f.message
    assert K.cohort_relative(f.file) == "CHS-ingest/" and not st.known
    st = _settings(tmp_path / "b", "mint_ids: 'yes'\n")
    assert [f.message for f in st.findings] == ["_ids.yaml: mint_ids is 'yes', not true or false"]
    st = _settings(tmp_path / "c", "class_defaults:\n  Condition: {mint_ids: 1}\n")
    assert "class_defaults 'Condition' mint_ids is 1, not true or false" in st.findings[0].message


def test_215_conflicting_fragments_are_an_error(tmp_path):
    d = tmp_path / "CHS-ingest"
    d.mkdir()
    (d / "_ids.yaml").write_text("mint_ids: true\n", encoding="utf-8")
    (d / "afib.yaml").write_text("- mint_ids: false\n", encoding="utf-8")
    st = vmc.load_id_settings(d, {"Condition"})
    assert not st.known
    assert "conflict" in st.findings[0].message


def test_215_unparseable_ids_yaml_is_unrun(tmp_path):
    st = _settings(tmp_path, "mint_ids: [true\n")
    (f,) = st.findings
    assert st.ids_file == "unparseable" and getattr(f, "unrun", False)


# -- through main() ------------------------------------------------------------------------------

STATUS_BLOCK = [{"class_derivations": _condition()}]


def _tree(tmp_path, ids_text=None, blocks=STATUS_BLOCK):
    root = tmp_path / "hv"
    d = root / "priority_variables_transform" / "CHS-ingest"
    d.mkdir(parents=True)
    (d / "afib.yaml").write_text(yaml.safe_dump(blocks, sort_keys=False), encoding="utf-8")
    if ids_text is not None:
        (d / "_ids.yaml").write_text(ids_text, encoding="utf-8")
    return root


def _main(monkeypatch, root, schema_path, *extra):
    """Run main() in-process; return (exit code, findings handed to finalize, its checks)."""
    seen = {}
    real = K.finalize

    def spy(findings, **kw):
        seen["findings"], seen["checks"] = list(findings), set(kw["checks"])
        return real(findings, **kw)

    monkeypatch.setattr(vmc._known_issues, "finalize", spy)
    monkeypatch.setattr(vmc, "TRANSFORM_DIR", root / "priority_variables_transform")
    monkeypatch.setattr(sys, "argv", ["validate_model_conformance.py", "--cohort", "CHS",
                                      "--bdchm-schema", str(schema_path), *extra])
    rc = vmc.main()
    return rc, seen["findings"], seen["checks"]


def test_215_missing_ids_yaml_fails_main(monkeypatch, tmp_path, schema_path, capsys):
    pytest.importorskip("linkml_map")
    rc, found, _ = _main(monkeypatch, _tree(tmp_path), schema_path)
    cohort = [f for f in found if f.check == "2.15" and f.block == -1]
    assert rc == 1 and len(cohort) == 1
    assert "CHS-ingest has no _ids.yaml" in cohort[0].message
    assert K.cohort_relative(cohort[0].file) == "CHS-ingest/"
    assert any(f.check == "2.15" and f.block == 0 for f in found)


def test_215_ids_yaml_present_is_clean_and_not_linted_as_a_spec(monkeypatch, tmp_path,
                                                                schema_path, capsys):
    pytest.importorskip("linkml_map")
    rc, found, checks = _main(monkeypatch, _tree(tmp_path, "mint_ids: true\n"), schema_path)
    out = capsys.readouterr().out
    assert "Found 1 YAML files" in out
    assert [f for f in found if f.check == "2.15"] == [] and rc == 0, out[-2000:]
    assert "2.15" in checks


def test_215_bad_class_default_fails_main(monkeypatch, tmp_path, schema_path):
    pytest.importorskip("linkml_map")
    rc, found, _ = _main(monkeypatch, _tree(
        tmp_path, "mint_ids: true\nclass_defaults:\n  Persn: {mint_ids: false}\n"), schema_path)
    assert rc == 1
    assert [f.message for f in found if f.check == "2.15"] == [
        "_ids.yaml: class_defaults names 'Persn', which is not a BDC-HM class: its setting "
        "reaches no class derivation"]


# -- 2.12 did not run / 2.0 not checked ----------------------------------------------------------

def test_212_unrun_is_marked_and_out_of_scope(monkeypatch, tmp_path, schema_path):
    monkeypatch.setattr(vmc, "find_issues", None)
    monkeypatch.setattr(vmc, "_FIND_ISSUES_ERROR", "KeyError: 'millimeter_Hg'")
    root = _tree(tmp_path, "mint_ids: true\n")
    rc, found, checks = _main(monkeypatch, root, schema_path)
    (f,) = [f for f in found if f.check == "2.12"]
    assert rc == 1 and getattr(f, "unrun", False) and "did not run" in f.message
    assert "2.12" not in checks and "2.7" in checks


def test_212_runs_in_scope_when_linkml_map_imports(monkeypatch, tmp_path, schema_path):
    pytest.importorskip("linkml_map")
    _, found, checks = _main(monkeypatch, _tree(tmp_path, "mint_ids: true\n"), schema_path)
    assert "2.12" in checks and not [f for f in found if f.check == "2.12"]


def test_20_parse_failure_and_empty_file_are_unrun(monkeypatch, tmp_path, schema_path):
    pytest.importorskip("linkml_map")
    root = _tree(tmp_path, "mint_ids: true\n")
    d = root / "priority_variables_transform" / "CHS-ingest"
    (d / "broken.yaml").write_text("- class_derivations: [\n", encoding="utf-8")
    (d / "empty.yaml").write_text("# nothing\n", encoding="utf-8")
    _, found, _ = _main(monkeypatch, root, schema_path)
    zero = [f for f in found if f.check == "2.0"]
    assert len(zero) == 2 and all(getattr(f, "unrun", False) for f in zero)


# -- 2.12 message: example outside the fingerprint, cast hint on stray-only raises ---------------

def _qty(expr, flt=None):
    cd = {"populated_from": "pht000001", "slot_derivations": {"value_decimal": {"expr": expr}}}
    if flt:
        cd["filter_rows"] = flt
    return {"Quantity": cd}


def test_212_example_is_outside_the_fingerprint():
    pytest.importorskip("linkml_map")
    a = _found(_qty("float({phv1})", "{phv2} == 1"), vmc.ValidationContext(), "2.12")
    b = _found(_qty("float({phv1})", "{phv2} == 3"), vmc.ValidationContext(), "2.12")
    assert len(a) == len(b) == 1 and a[0].message != b[0].message
    assert K.message_key(a[0].message) == K.message_key(b[0].message)
    assert "ValueError: could not convert string to float: 'Z'" in K.message_key(a[0].message)
    assert "[example: e.g. " in a[0].message


def test_212_stray_only_cast_gets_the_hint_and_stays_warning():
    pytest.importorskip("linkml_map")
    (f,) = _found(_qty("float({phv1})"), vmc.ValidationContext(), "2.12")
    assert f.severity == "WARNING"
    assert "use linkml-map's null-safe arithmetic ({x} * k, or 0 + {a} + {b}) and filter " \
           "non-numeric rows" in f.message


def test_212_no_hint_without_a_cast_or_on_a_named_value():
    pytest.importorskip("linkml_map")
    (f,) = _found(_qty("len({phv1})"), vmc.ValidationContext(), "2.12")
    assert f.severity == "WARNING" and "null-safe" not in f.message
    (f,) = _found(_qty("float({phv1})", "{phv1} == 'abc'"), vmc.ValidationContext(), "2.12")
    assert f.severity == "ERROR" and "null-safe" not in f.message


# -- 2.7 extensions ------------------------------------------------------------------------------

def test_27_title_on_an_inherits_enum_names_the_key(ctx):
    cd = _condition(value_enum={"populated_from": "phv1", "value_mappings": {
        "1": "8TH_GRADE_OR_LESS", "2": "OMOP:1990281", "3": "NOT_A_VALUE"}})
    found = _found(cd, ctx, "2.7")
    assert [f.message for f in found] == [
        "value_mappings target '8TH_GRADE_OR_LESS' is not a valid member of "
        "the enum for Condition.value_enum: linkml-map does not resolve titles on an inherits "
        "enum; write 'OMOP:1990362' [example: from source '1']",
        "value_mappings target 'NOT_A_VALUE' is not a valid member of the "
        "enum for Condition.value_enum (valid: OMOP:1990281, OMOP:1990362) "
        "[example: from source '3']"]


def test_27_spec_range_override_resolves_but_the_schema_enum_validates(ctx):
    # MAYBE resolves in the override and is written as MAYBE, which the schema's
    # ConditionStatusEnum rejects: BDC-HM validates the record against the schema
    (f,) = _found(_condition(condition_status={"value": "MAYBE", "range": "OtherStatusEnum"}),
                  ctx, "2.7")
    assert "Condition.condition_status (range OtherStatusEnum)" in f.message
    assert "linkml-map writes 'MAYBE'" in f.message and "not a key of ConditionStatusEnum" in f.message
    # PRESENT does not resolve in the override: strict linkml-map raises
    (f,) = _found(_condition(condition_status={"value": "PRESENT", "range": "OtherStatusEnum"}),
                  ctx, "2.7")
    assert "does not resolve in OtherStatusEnum" in f.message
    # negative control: without the override the schema's enum applies
    (f,) = _found(_condition(condition_status={"value": "MAYBE"}), ctx, "2.7")
    assert "(valid: ABSENT, PRESENT)" in f.message
    # a range that is not an enum writes the value unchanged; it must be a schema key
    (f,) = _found(_condition(condition_status={"value": "MAYBE", "range": "string"}), ctx, "2.7")
    assert "range string is not an enum" in f.message
    assert _found(_condition(condition_status={"value": "PRESENT", "range": "string"}),
                  ctx, "2.7") == []


def test_27_fallback_targets_are_checked(ctx):
    prov = {"populated_from": "phv1", "value_mappings": {"1": "EHR"},
            "value_if_missing": "SELF_REPORT", "value_if_unmapped": "PATIENT_SELF_REPORT"}
    (f,) = _found(_condition(condition_provenance=prov), ctx, "2.7")
    assert f.message.startswith("value_if_unmapped 'PATIENT_SELF_REPORT' is not a valid member")
    prov["value_if_unmapped"] = "EHR"
    assert _found(_condition(condition_provenance=prov), ctx, "2.7") == []

# -- 2.12 on a sampled block: each row that passed the filter is varied alone ---------------------

def _narrow(extra=""):
    # five variables, each with seven candidates: 16,807 rows, so 2.12 samples; about one row
    # in 600 passes the filter
    flt = " and ".join(f"{{a{i}}} == 1" for i in range(5)) + extra
    return {"Condition": {"populated_from": "pht000001", "filter_rows": flt, "slot_derivations": {
        "condition_status": {"populated_from": "g",
                             "value_mappings": {"0": "ABSENT", "1": "PRESENT"}}}}}


def test_212_sampled_block_varies_rows_that_passed_the_filter():
    pytest.importorskip("linkml_map")
    ctx = vmc.ValidationContext(required_slots={"Condition": {"condition_status"}})
    (f,) = _found(_narrow(), ctx, "2.12")
    assert f.severity == "ERROR" and "condition_status is required but comes out null" in f.message
    # negative control: a filter that also admits only mapped codes is clean
    assert _found(_narrow(" and str({g}) in ['0', '1']"), ctx, "2.12") == []
