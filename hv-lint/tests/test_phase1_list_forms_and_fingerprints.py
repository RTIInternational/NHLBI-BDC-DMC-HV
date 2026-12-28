"""Phase 1: list-form class_derivations, the 1.12 / 1.2 fingerprint, and the shared tables.

- 1.2 / 1.6 / 1.7 / 1.8 / 1.11 / 1.12 read a top-level ``class_derivations`` written as a list
  (``- Condition: {...}`` or ``- name: Condition``) as linkml-map does.
- ``object_derivations`` whose inner ``class_derivations`` is a list is walked, not crashed on.
- 1.12 / 1.2: the "differs only in ..." detail sits in the ``[example: ...]`` suffix, so editing a
  context slot of one copy keeps the known-issue fingerprint; "Identical to" vs "Same records as"
  stays in the core text.
- The source-precedence table and the cohort-of-path helper are the shared ones.

Run: python -m pytest hv-lint/tests/test_phase1_list_forms_and_fingerprints.py
"""

import copy
import json
import sys
from pathlib import Path

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "tests", "phase-1", "phase-3"):
    sys.path.insert(0, str(HVLINT / sub) if sub else str(HVLINT))
import _derivations  # noqa: E402
import _e2e as E  # noqa: E402
import _known_issues  # noqa: E402
import check_cross_block_consistency as c16  # noqa: E402
import check_cross_file_duplicates as xfd  # noqa: E402
import check_cross_file_pht_consistency as c18  # noqa: E402
import validate_yaml_structure as vys  # noqa: E402

VISIT = 'uuid5("https://w3id.org/bdchm/Visit", str({phv00002000}) + ":EXAM 1")'


def cond_body(phv="phv00204706", evidence=None, status=None):
    slots = {
        "associated_visit": {"expr": VISIT},
        "condition_concept": {"value": "MONDO:0005010"},
        "condition_status": status or {"populated_from": phv,
                                       "value_mappings": {"0": "ABSENT", "1": "PRESENT"}},
    }
    if evidence is not None:
        slots["associated_evidence"] = {"value": evidence}
    return {"populated_from": "pht004063", "slot_derivations": slots}


def as_dict(body):
    return {"class_derivations": {"Condition": body}}


def as_keyed_list(body):
    return {"class_derivations": [{"Condition": body}]}


def as_named_list(body):
    return {"class_derivations": [dict(name="Condition", **body)]}


FORMS = (as_dict, as_keyed_list, as_named_list)


def dumped(t, script, *args):
    out = t.tmp / f"dump-{Path(script).stem}.jsonl"
    if out.exists():
        out.unlink()
    res = t.run(script, *args, extra_env={"HVLINT_DUMP_FINDINGS": str(out)})
    rows = ([json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
            if out.exists() else [])
    return res, rows


# -- list-form top-level class_derivations ------------------------------------------------------

def test_list_form_identity_matches_the_mapping_form():
    want = xfd.block_identities(as_dict(cond_body()))
    assert want
    for form in (as_keyed_list, as_named_list):
        got = xfd.block_identities(form(cond_body()))
        # the named form carries `name` in the body, which only a whole-body identity would see
        assert got == want, form.__name__


def test_list_form_file_with_two_identical_blocks_gives_12_and_its_dead_mapping_gives_111(tmp_path):
    """1.2 and 1.11 through ``main()`` on a ``[{Condition: {...}}]`` file."""
    dead = {"expr": "{phv00204706}", "value_mappings": {"1": "PRESENT"}}
    t = E.Tree(tmp_path, "ARIC")
    t.write("a.yaml", [as_keyed_list(cond_body(status=dead)),
                       as_keyed_list(cond_body(status=dead))])
    res, rows = dumped(t, "phase-1/validate_yaml_structure.py")
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    got = sorted((r["check"], r["severity"], r["block"]) for r in rows)
    assert ("1.2", "ERROR", 1) in got, got
    assert ("1.11", "CRITICAL", 0) in got and ("1.11", "CRITICAL", 1) in got, got
    assert not [r for r in rows if r["check"] == "1.0"], rows


def test_list_form_file_with_two_different_blocks_gives_no_12(tmp_path):
    """Control: two list-form blocks reading different variables are not duplicates."""
    t = E.Tree(tmp_path, "ARIC")
    t.write("a.yaml", [as_named_list(cond_body("phv00204706")),
                       as_named_list(cond_body("phv00204707"))])
    res, rows = dumped(t, "phase-1/validate_yaml_structure.py")
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert [r for r in rows if r["check"] in ("1.0", "1.2")] == []


def test_list_form_copies_in_two_files_give_112(tmp_path):
    t = E.Tree(tmp_path, "ARIC")
    t.write("a.yaml", [as_keyed_list(cond_body())])
    t.write("b.yaml", [as_named_list(cond_body())])
    res, rows = dumped(t, "phase-1/check_cross_file_duplicates.py")
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert [(r["check"], r["file"]) for r in rows] == [("1.12", "ARIC-ingest/b.yaml")]


def test_list_form_class_with_a_repeated_name_is_compared_per_occurrence():
    a = {"class_derivations": [{"Condition": cond_body("phv00204706")},
                               {"Condition": cond_body("phv00204707", evidence="E1")}]}
    b = copy.deepcopy(a)
    b["class_derivations"][1]["Condition"]["slot_derivations"]["associated_evidence"] = {
        "value": "E2"}
    assert xfd._context_diff(a, b) == ["associated_evidence"]
    assert xfd._context_diff(a, copy.deepcopy(a)) == []


def test_16_reads_list_form_blocks():
    full = cond_body()
    full["slot_derivations"]["condition_provenance"] = {"value": "STUDY_RECORD"}
    f = c16.check_cross_block_consistency([as_keyed_list(full), as_named_list(cond_body())],
                                          "ARIC-ingest/a.yaml")
    assert [(x.check, x.block) for x in f] == [("1.6", 1)]
    assert "condition_provenance" in f[0].message


def test_17_reads_list_form_blocks():
    def drug(code):
        return {"class_derivations": [{"DrugExposure": {
            "populated_from": "pht004063", "slot_derivations": {
                "drug_concept": {"expr": f"case(({{phv00204706}} == 1, '{code}'))"}}}}]}
    f = vys.check_drug_exposure_duplicates([drug("RxNorm:1"), drug("ATC:C01")],
                                           "ARIC-ingest/a.yaml")
    assert [x.check for x in f] == ["1.7"]
    # control: one concept, no finding
    assert vys.check_drug_exposure_duplicates([drug("RxNorm:1"), drug("RxNorm:1")],
                                              "ARIC-ingest/a.yaml") == []


def test_18_reads_list_form_blocks():
    body = cond_body()
    body["populated_from"] = "pht004063"
    for form in FORMS:
        refs = c18._extract_visit_refs(form(body), 0, "priority_variables_transform/ARIC-ingest/a.yaml")
        assert [(r.pht, r.bdchm_class) for r in refs] == [("pht004063", "Condition")], form


# -- object_derivations with a list-form inner class_derivations --------------------------------

def _od_block(inner_slot):
    return {"class_derivations": {"MeasurementObservation": {
        "populated_from": "pht000001", "slot_derivations": {
            "observation_type": {"value": "OMOP:1"},
            "value_quantity": {"object_derivations": [{"class_derivations": [
                {"Quantity": {"slot_derivations": {"value_decimal": inner_slot}}}]}]},
        }}}}


def test_object_derivations_with_list_inner_class_derivations_is_read():
    blk = _od_block({"populated_from": "phv00000003"})
    assert vys.check_dead_slot_keys(blk, 0, "x") == []
    ids = xfd.block_identities(blk)
    assert ids and ids[0][1][2] == "phv00000003"
    f = vys.check_duplicates([blk, copy.deepcopy(blk)], "MESA-ingest/x.yaml")
    assert [(x.check, x.block) for x in f] == [("1.2", 1)]
    # control: a different nested source is not a duplicate
    other = _od_block({"populated_from": "phv00000004"})
    assert vys.check_duplicates([blk, other], "MESA-ingest/x.yaml") == []


def test_object_derivations_list_inner_dead_mapping_gives_111():
    blk = _od_block({"expr": "{phv00000003} * 2", "value_mappings": {"1": "2"}})
    f = vys.check_dead_slot_keys(blk, 0, "x")
    assert [(x.check, x.severity) for x in f] == [("1.11", "CRITICAL")]
    assert "value_quantity.Quantity.value_decimal" in f[0].message


# -- fingerprints: the context detail is an example ---------------------------------------------

def test_112_detail_is_an_example_and_the_lead_stays_in_the_core():
    a = as_dict(cond_body())
    b = as_dict(cond_body(evidence="E1"))
    refs = [(xfd.BlockRef("ARIC-ingest/a.yaml", 0), a), (xfd.BlockRef("ARIC-ingest/b.yaml", 0), b)]
    (f,) = xfd.find_cross_file_duplicates({"ARIC": refs})
    assert f.message.startswith("Identical to ARIC-ingest/a.yaml block 0")
    assert f.message.endswith("[example: differs only in associated_evidence]")
    assert "differs only" not in _known_issues.message_key(f.message)
    # a filter written differently: the core says "Same records as"
    a["class_derivations"]["Condition"]["filter_rows"] = "{phv00204706} in ['0', '1']"
    b["class_derivations"]["Condition"]["filter_rows"] = "{phv00204706} in ['1', '0']"
    (g,) = xfd.find_cross_file_duplicates({"ARIC": refs})
    assert g.message.startswith("Same records as ARIC-ingest/a.yaml block 0")
    assert "filter_rows wording" in g.message
    assert "filter_rows wording" not in _known_issues.message_key(g.message)


def _keys(rows, check):
    return sorted(r["key"] for r in rows if r["check"] == check)


def test_112_fingerprint_survives_an_associated_evidence_edit(tmp_path):
    t = E.Tree(tmp_path, "ARIC")
    t.write("a.yaml", [as_dict(cond_body(evidence="E0"))])
    keys, messages = [], []
    for evidence in ("E1", "E2", "E0"):
        t.write("b.yaml", [as_dict(cond_body(evidence=evidence))])
        res, rows = dumped(t, "phase-1/check_cross_file_duplicates.py")
        assert "Traceback" not in res.stderr, res.stderr[-1500:]
        keys.append(_keys(rows, "1.12"))
        messages.append([r["message"] for r in rows if r["check"] == "1.12"])
    assert len(keys[0]) == 1 and keys[0] == keys[1] == keys[2], keys
    assert "associated_evidence" in messages[0][0]
    assert "associated_evidence" not in messages[2][0]


def test_12_fingerprint_survives_an_associated_evidence_edit(tmp_path):
    t = E.Tree(tmp_path, "ARIC")
    keys = []
    for evidence in ("E0", "E1", "E2"):
        t.write("a.yaml", [as_dict(cond_body(evidence="E0")), as_dict(cond_body(evidence=evidence))])
        res, rows = dumped(t, "phase-1/validate_yaml_structure.py")
        assert "Traceback" not in res.stderr, res.stderr[-1500:]
        keys.append(_keys(rows, "1.2"))
    assert len(keys[0]) == 1 and keys[0] == keys[1] == keys[2], keys


def test_12_core_distinguishes_identical_from_same_records():
    a, b = as_dict(cond_body()), as_dict(cond_body(evidence="E1"))
    (f,) = vys.check_duplicates([a, b], "ARIC-ingest/a.yaml")
    assert "is identical to block 0" in f.message
    assert f.message.endswith("[example: differs only in associated_evidence]")
    b["class_derivations"]["Condition"]["filter_rows"] = "{phv00204706} == '1'"
    a["class_derivations"]["Condition"]["filter_rows"] = "{phv00204706}=='1'"
    (g,) = vys.check_duplicates([a, b], "ARIC-ingest/a.yaml")
    assert "emits the same records as block 0" in g.message


# -- shared tables -----------------------------------------------------------------------------

def test_phase1_uses_the_shared_precedence_table():
    for name in ("SOURCE_KEYS", "IMPLICIT_SOURCE", "key_is_set", "winning_source"):
        assert getattr(xfd, name) is getattr(_derivations, name), name
        assert getattr(vys, name) is getattr(_derivations, name), name
    for mod in (xfd, vys):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "def winning_source" not in src and "def key_is_set" not in src
        assert "SOURCE_KEYS: tuple" not in src


def test_18_cohort_is_the_study_directory_below_the_transform_root():
    assert c18._cohort_of("priority_variables_transform/MESA-ingest/a.yaml") == "MESA"
    # a checkout that itself sits under a *-ingest directory does not name the cohort
    assert c18._cohort_of("/w/OUTER-ingest/hv/priority_variables_transform/MESA-ingest/a.yaml") \
        == "MESA"
    assert c18._cohort_of("priority_variables_transform/a.yaml") == ""


def test_112_groups_by_cohort_of_path_including_subdirectories(tmp_path):
    t = E.Tree(tmp_path / "OUTER-ingest", "ARIC")
    t.write("a.yaml", [as_dict(cond_body())])
    (t.dir / "sub").mkdir()
    (t.dir / "sub" / "b.yaml").write_text(json.dumps([as_dict(cond_body())]), encoding="utf-8")
    res, rows = dumped(t, "phase-1/check_cross_file_duplicates.py")
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert [(r["check"], r["file"]) for r in rows] == [("1.12", "ARIC-ingest/sub/b.yaml")]
