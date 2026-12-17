"""Phase 1: spec discovery, the class_derivations / object_derivations conflict, the 1.12 / 1.2
identity of observation value slots and of the evaluated source, and 1.8's collection-interval
wiring in ``main()``.

- Discovery follows linkml-map's ``resolve_spec_paths`` through ``_paths.spec_files``: every
  ``*.yaml`` and ``*.yml`` under a ``<cohort>-ingest`` directory, recursively. A ``_`` file that
  carries ``class_derivations`` is a spec; the text-format checks also read settings files.
- 1.11 CRITICAL: ``class_derivations`` and ``object_derivations`` on one slot.
- 1.12 / 1.2: a top-level ``value_boolean`` / ``value_string`` is an observation's value; a block
  with no recognisable value slot is compared on its whole body; ``_src`` reads the source
  ``winning_source`` picks.
- 1.8: ``main()`` loads collection intervals for the cohorts ``overlap_cohorts`` names.

Run: python -m pytest hv-lint/tests/test_phase1_discovery_and_identity.py
"""

from __future__ import annotations

import copy
import gzip
import json
import re
import sys
import warnings
from pathlib import Path

import pytest
import yaml

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-1", "tests"):
    sys.path.insert(0, str(HVLINT / sub) if sub else str(HVLINT))
import _cohorts  # noqa: E402
import _e2e as E  # noqa: E402
import check_cross_file_duplicates as xfd  # noqa: E402
import check_cross_file_pht_consistency as c18  # noqa: E402
import check_quoting_rules as cqr  # noqa: E402
import run_yamllint as ryl  # noqa: E402
import validate_yaml_structure as vys  # noqa: E402

VISIT = 'uuid5("https://w3id.org/bdchm/Visit", str({phv00002000}) + ":EXAM 1")'
VM = {"0": "ABSENT", "1": "PRESENT"}


def cond(phv="phv00204706", provenance=None):
    slots = {
        "associated_visit": {"expr": VISIT},
        "condition_concept": {"value": "MONDO:0005010"},
        "condition_status": {"populated_from": phv, "value_mappings": VM},
    }
    if provenance:
        slots["condition_provenance"] = {"value": provenance}
    return {"class_derivations": {"Condition": {"populated_from": "pht004063",
                                                "slot_derivations": slots}}}


def dead_key_block():
    """A block with one 1.11 CRITICAL (value_mappings beside expr)."""
    return {"class_derivations": {"Condition": {"populated_from": "pht004063", "slot_derivations": {
        "condition_status": {"expr": "e", "value_mappings": VM}}}}}


def dumped(t, script, *args):
    out = t.tmp / f"dump-{Path(script).stem}.jsonl"
    out.unlink(missing_ok=True)
    res = t.run(script, *args, extra_env={"HVLINT_DUMP_FINDINGS": str(out)})
    rows = ([json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
            if out.exists() else [])
    return res, rows


def xfile(a, b, names=("a.yaml", "b.yaml")):
    refs = [(xfd.BlockRef(f"ARIC-ingest/{names[0]}", 0), a),
            (xfd.BlockRef(f"ARIC-ingest/{names[1]}", 0), b)]
    return xfd.find_cross_file_duplicates({"ARIC-ingest": refs})


# -- Discovery ------------------------------------------------------------------------------------

BLOCK_SCRIPTS = [
    "phase-1/validate_yaml_structure.py",
    "phase-1/check_cross_block_consistency.py",
    "phase-1/check_cross_file_duplicates.py",
    "phase-1/check_cross_file_pht_consistency.py",
]


@pytest.mark.parametrize("script", BLOCK_SCRIPTS)
def test_underscore_file_with_derivations_and_yml_file_are_specs(tmp_path, script):
    """``_extra.yaml`` holding class_derivations, and ``b.yml``, are read by every block rule;
    ``_ids.yaml`` (settings only) is not."""
    t = E.Tree(tmp_path, "ARIC")
    t.write("a.yaml", [cond()])
    t.write("_extra.yaml", [cond(phv="phv00204707")])
    (t.dir / "b.yml").write_text(yaml.safe_dump([cond(phv="phv00204708")]), encoding="utf-8")
    (t.dir / "_ids.yaml").write_text("mint_ids: true\n", encoding="utf-8")
    res, _rows = dumped(t, script)
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert re.search(r"Files checked:\s+3\b", res.stdout), res.stdout[-1500:]


@pytest.mark.parametrize("module", [vys, xfd, c18])
def test_find_yaml_files_follows_linkml_map(tmp_path, module):
    base = tmp_path / "priority_variables_transform"
    d = base / "ARIC-ingest"
    (d / "sub").mkdir(parents=True)
    (d / "a.yaml").write_text(yaml.safe_dump([cond()]), encoding="utf-8")
    (d / "b.yml").write_text(yaml.safe_dump([cond()]), encoding="utf-8")
    (d / "sub" / "c.yaml").write_text(yaml.safe_dump([cond()]), encoding="utf-8")
    (d / "_extra.yaml").write_text(yaml.safe_dump([cond()]), encoding="utf-8")
    (d / "_ids.yaml").write_text("mint_ids: true\n", encoding="utf-8")
    (d / "notes.txt").write_text("x", encoding="utf-8")
    names = sorted(f.relative_to(d).as_posix() for f in module.find_yaml_files(base, "aric"))
    specs = ["_extra.yaml", "a.yaml", "b.yml", "sub/c.yaml"]
    # validate_yaml_structure also parses and text-checks the settings file
    assert names == (sorted(specs + ["_ids.yaml"]) if module is vys else specs)


def test_block_rules_report_in_a_yml_and_an_underscore_spec(tmp_path):
    """Negative control for discovery: the findings themselves land on those files."""
    t = E.Tree(tmp_path, "ARIC")
    t.write("a.yaml", [cond()])
    t.write("_extra.yaml", [dead_key_block()])
    (t.dir / "b.yml").write_text(yaml.safe_dump([dead_key_block()]), encoding="utf-8")
    _res, rows = dumped(t, "phase-1/validate_yaml_structure.py")
    assert sorted((r["file"], r["check"]) for r in rows if r["check"] == "1.11") == [
        ("ARIC-ingest/_extra.yaml", "1.11"), ("ARIC-ingest/b.yml", "1.11")]
    # 1.12 compares a .yml spec with a .yaml spec of the same cohort
    for name in ("_extra.yaml", "b.yml"):
        (t.dir / name).unlink()
    (t.dir / "c.yml").write_text(yaml.safe_dump([cond(provenance="STUDY_RECORD")]),
                                 encoding="utf-8")
    _res, rows = dumped(t, "phase-1/check_cross_file_duplicates.py")
    assert [(r["file"], r["check"]) for r in rows if r["check"] == "1.12"] == [
        ("ARIC-ingest/c.yml", "1.12")]


@pytest.mark.parametrize("module", [cqr])
def test_text_checks_read_every_yaml_file_recursively(tmp_path, module):
    d = tmp_path / "ARIC-ingest"
    (d / "sub").mkdir(parents=True)
    for name in ("a.yaml", "b.yml", "sub/c.yaml", "_ids.yaml"):
        (d / name).write_text("a: 1\n", encoding="utf-8")
    got = sorted(f.relative_to(d).as_posix() for f in module.collect_yaml_files([d]))
    assert got == ["_ids.yaml", "a.yaml", "b.yml", "sub/c.yaml"]


def test_yamllint_lints_a_yml_file(tmp_path, capsys):
    pytest.importorskip("yamllint")
    d = tmp_path / "ARIC-ingest"
    (d / "sub").mkdir(parents=True)
    (d / "a.yaml").write_text("a: 1\n", encoding="utf-8")
    (d / "b.yml").write_text("a: 1\na: 2\n", encoding="utf-8")        # key-duplicates
    (d / "sub" / "c.yaml").write_text("a: 1\na: 2\n", encoding="utf-8")
    assert ryl.run_yamllint_summary([d]) != 0
    out = capsys.readouterr().out
    assert re.search(r"Files scanned:\s+3\b", out), out
    assert re.search(r"Files with issues:\s+2\b", out), out


# -- P1-3: class_derivations and object_derivations on one slot ------------------------------------

QTY = [{"Quantity": {"slot_derivations": {"value_decimal": {"populated_from": "phv00000002"}}}}]
OD = [{"class_derivations": {"Quantity": {"slot_derivations": {
    "value_decimal": {"populated_from": "phv00000003"}}}}}]


def both_block(nested: bool) -> dict:
    slot = {"class_derivations": copy.deepcopy(QTY), "object_derivations": copy.deepcopy(OD)}
    if not nested:
        slots = {"value_quantity": slot}
    else:
        slots = {"observations": {"class_derivations": [{"MeasurementObservation": {
            "slot_derivations": {"value_quantity": slot}}}]}}
    return {"class_derivations": {"MeasurementObservation" if not nested
                                  else "MeasurementObservationSet": {
                                      "populated_from": "pht000001", "slot_derivations": slots}}}


def _conflicts(block):
    return [(f.check, f.severity, f.message) for f in vys.check_dead_slot_keys(block, 0, "x.yaml")]


def test_both_derivation_keys_on_a_top_level_slot_is_critical():
    assert _conflicts(both_block(nested=False)) == [(
        "1.11", "CRITICAL",
        "class_derivations and object_derivations both set on MeasurementObservation."
        "value_quantity -- linkml-map refuses to load the spec: SpecificationError")]


def test_both_derivation_keys_on_a_nested_slot_is_critical():
    f = _conflicts(both_block(nested=True))
    assert [(c, s) for c, s, _m in f] == [("1.11", "CRITICAL")]
    assert "MeasurementObservationSet.observations.MeasurementObservation.value_quantity" in f[0][2]
    assert "replaces the class_derivations" in f[0][2]


def test_one_derivation_key_alone_is_silent():
    """Negative control."""
    b = both_block(nested=False)
    del b["class_derivations"]["MeasurementObservation"]["slot_derivations"]["value_quantity"][
        "object_derivations"]
    assert _conflicts(b) == []


def test_both_derivation_keys_match_linkml_map():
    """The consumer: the top-level conflict does not load; the nested one loads with the
    object_derivations in place of the class_derivations."""
    pytest.importorskip("linkml_map")
    from linkml_map.transformer.errors import SpecificationError
    from linkml_map.transformer.object_transformer import ObjectTransformer

    with pytest.raises(SpecificationError):
        ObjectTransformer().create_transformer_specification(both_block(nested=False))
    tr = ObjectTransformer()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        tr.create_transformer_specification(both_block(nested=True))
    cds = tr.specification.class_derivations
    top = cds["MeasurementObservationSet"] if isinstance(cds, dict) else next(
        c for c in cds if c.name == "MeasurementObservationSet")
    mo = top.slot_derivations["observations"].class_derivations[0]
    qty = mo.slot_derivations["value_quantity"].class_derivations
    assert [q.slot_derivations["value_decimal"].populated_from for q in qty] == ["phv00000003"]


def test_both_derivation_keys_through_main(tmp_path):
    t = E.Tree(tmp_path, "ARIC")
    t.write("a.yaml", [both_block(nested=False)])
    res, rows = dumped(t, "phase-1/validate_yaml_structure.py")
    assert res.returncode == 1
    assert [(r["check"], r["severity"]) for r in rows if r["check"] == "1.11"] == [
        ("1.11", "CRITICAL")]


# -- P1-5: observation value slots ----------------------------------------------------------------

def obs(value_slot: str | None, phv="phv00000001", provenance=None, extra=None) -> dict:
    slots = {"observation_type": {"value": "OMOP:1"},
             "associated_visit": {"value": "T EXAM 1"}}
    if value_slot:
        slots[value_slot] = {"populated_from": phv}
    if provenance:
        slots["observation_provenance"] = {"value": provenance}
    slots.update(extra or {})
    return {"class_derivations": {"Observation": {"populated_from": "pht000001",
                                                  "slot_derivations": slots}}}


@pytest.mark.parametrize("slot", ["value_boolean", "value_string", "value_enum"])
def test_top_level_observation_value_slot_is_the_source(slot):
    (ident,) = xfd.block_identities(obs(slot))
    assert ident[1][1:3] == ("pht000001", "phv00000001")
    # same value, different provenance: the same records
    f = xfile(obs(slot, provenance="STUDY_RECORD"), obs(slot, provenance="PATIENT_SELF_REPORT"))
    assert [(x.check, x.severity) for x in f] == [("1.12", "ERROR")]
    assert "source=phv00000001" in f[0].message
    # negative control: a different source variable is not a duplicate
    assert xfile(obs(slot), obs(slot, phv="phv00000002")) == []
    assert vys.check_duplicates([obs(slot), obs(slot, phv="phv00000002")], "x.yaml") == []


def test_second_value_slot_takes_part_in_the_identity():
    a = obs("value_enum", extra={"value_string": {"populated_from": "phv00000005"}})
    b = obs("value_enum", extra={"value_string": {"populated_from": "phv00000006"}})
    assert xfile(a, b) == []
    assert len(xfile(a, copy.deepcopy(a))) == 1


def test_block_with_no_value_slot_is_compared_on_its_whole_body():
    a = obs(None)
    assert xfd.block_identities(a)[0][1][1] == "body"
    f = vys.check_duplicates([a, copy.deepcopy(a)], "x.yaml")
    assert [(x.check, x.block) for x in f] == [("1.2", 1)]
    assert len(xfile(a, copy.deepcopy(a))) == 1
    # negative control: bodies that differ anywhere are not duplicates
    assert xfile(a, obs(None, provenance="STUDY_RECORD")) == []
    assert vys.check_duplicates([a, obs(None, provenance="STUDY_RECORD")], "x.yaml") == []


def test_status_slot_with_no_source_is_compared_on_its_whole_body():
    a = cond()
    a["class_derivations"]["Condition"]["slot_derivations"]["condition_status"] = {
        "value_mappings": VM}
    assert len(xfile(a, copy.deepcopy(a))) == 1
    b = copy.deepcopy(a)
    b["class_derivations"]["Condition"]["slot_derivations"]["condition_concept"] = {
        "value": "MONDO:0005068"}
    assert xfile(a, b) == []


# -- P1-7: _src reads winning_source --------------------------------------------------------------

@pytest.mark.parametrize("slot", [
    {"value": "PRESENT", "expr": "e", "populated_from": "p"},
    {"value": 0, "populated_from": "p"},
    {"value": None, "expr": "e"},
    {"expr": "", "populated_from": "p"},
    {"expr": "e", "populated_from": "p"},
    {"populated_from": "p"},
    {"value": "", "expr": "e"},
    {"unit_conversion": {"target_unit": "kg"}, "populated_from": "p", "expr": "e"},
    {"sources": ["p", "q"]},
    {},
])
def test_src_follows_winning_source(slot):
    winner = xfd.winning_source(slot)
    src = xfd._src(slot)
    if winner == xfd.IMPLICIT_SOURCE:
        assert src == ""
    elif winner == "unit_conversion":
        assert src.startswith("p ") and "kg" in src
    elif isinstance(slot[winner], list):
        assert src == json.dumps(slot[winner], sort_keys=True)
    else:
        assert src == str(slot[winner])


def test_unit_conversion_target_is_part_of_the_source():
    def wt(unit):
        return obs("value_enum", extra={"value_quantity": {"class_derivations": [{"Quantity": {
            "slot_derivations": {"value_decimal": {
                "populated_from": "phv00000009",
                "unit_conversion": {"source_unit": "[lb_av]", "target_unit": unit}}}}}]}})
    assert len(xfile(wt("kg"), wt("kg"))) == 1
    assert xfile(wt("kg"), wt("g")) == []


# -- P1-8: 1.8's collection-interval wiring in main() ---------------------------------------------

STUDY, VERSION = "phs999999", "v1"
KEY = f"{STUDY}.{VERSION}"
PHT = "pht000001"
CASE = ('uuid5("https://w3id.org/bdchm/Visit", str({phv00000001}) + ":" + '
        "case(({phv00000002} == 1, 'HCHS P{a}'), ({phv00000002} == 2, 'HCHS P{b}')))")


def _overlap_block(status_phv: str, a: int, b: int) -> dict:
    return {"class_derivations": {"Condition": {"populated_from": PHT, "slot_derivations": {
        "associated_visit": {"expr": CASE.replace("{a}", str(a)).replace("{b}", str(b))},
        "condition_concept": {"value": "MONDO:0005010"},
        "condition_status": {"populated_from": status_phv, "value_mappings": VM},
    }}}}


def _overlap_tree(root: Path, intervals: dict[str, str]) -> Path:
    """An HCHS tree whose two blocks on one table carry {P1, P2} and {P2, P3}, and a cache whose
    detail index holds ``intervals``; returns the cache directory."""
    ingest = root / "priority_variables_transform" / "HCHS-ingest"
    ingest.mkdir(parents=True)
    (ingest / "a.yaml").write_text(yaml.safe_dump([_overlap_block("phv00000003", 1, 2)]),
                                   encoding="utf-8")
    (ingest / "b.yaml").write_text(yaml.safe_dump([_overlap_block("phv00000004", 2, 3)]),
                                   encoding="utf-8")
    decl = root / "hv_dataqc" / "cache_fetcher" / "manifests"
    decl.mkdir(parents=True)
    (decl / "_manifest-hchs_sol.yaml").write_text(
        f'current_version:\n  study_id: "{STUDY}"\n  data_version: "{VERSION}.p1"\n',
        encoding="utf-8")
    cache = root / "cache"
    cache.mkdir()
    phvs = [f"phv0000000{i}" for i in range(1, 5)]
    with gzip.open(cache / f"{KEY}.json.gz", "wt", encoding="utf-8") as f:
        json.dump({p: PHT for p in phvs}, f)
    detail = {p: {"pht": PHT} for p in phvs}
    for p, ci in intervals.items():
        detail[p]["coll_interval"] = ci
    with gzip.open(cache / f"{KEY}_detail.json.gz", "wt", encoding="utf-8") as f:
        json.dump(detail, f)
    entry = {"cohort": "HCHS", "study": STUDY, "study_version": VERSION,
             _cohorts.ARTIFACTS_FIELD: {n: _cohorts.artifact_record(cache / n)
                                        for n in (f"{KEY}.json.gz", f"{KEY}_detail.json.gz")}}
    (cache / "manifest.json").write_text(
        json.dumps({"manifest_version": 1, "entries": {KEY: entry}}), encoding="utf-8")
    return cache


def _run_18(monkeypatch, tmp_path, intervals) -> list[tuple[str, str]]:
    cache = _overlap_tree(tmp_path, intervals)
    dump = tmp_path / "dump.jsonl"
    monkeypatch.setenv("HV_ROOT", str(tmp_path))
    monkeypatch.setenv("HVLINT_DUMP_FINDINGS", str(dump))
    monkeypatch.setattr(c18, "TRANSFORM_DIR", tmp_path / "priority_variables_transform")
    monkeypatch.setattr(sys, "argv", ["check_cross_file_pht_consistency.py", "--cohort", "all",
                                      "--cache-dir", str(cache), "--fail-on", "error"])
    c18.main()
    rows = [json.loads(x) for x in dump.read_text(encoding="utf-8").splitlines()]
    return sorted((r["check"], r["severity"]) for r in rows if r["check"] == "1.8")


JUSTIFIED = {"phv00000003": "Collected in: P1 P2", "phv00000004": "Collected in: P2 P3"}


def test_18_main_reads_intervals_for_an_overlap_cohort(tmp_path, monkeypatch):
    assert _run_18(monkeypatch, tmp_path, JUSTIFIED) == []


def test_18_main_warns_when_overlap_cohorts_is_emptied(tmp_path, monkeypatch):
    """Mutation control: with ``wanted`` empty no interval is loaded, and the same tree warns."""
    monkeypatch.setattr(c18, "overlap_cohorts", lambda refs: set())
    assert _run_18(monkeypatch, tmp_path, JUSTIFIED) == [("1.8", "WARNING")]


def test_18_main_warns_without_intervals(tmp_path, monkeypatch):
    """Negative control: the tree's overlap is a real WARNING when dbGaP does not justify it."""
    assert _run_18(monkeypatch, tmp_path, {"phv00000003": "Collected in: P1 P2"}) == [
        ("1.8", "WARNING")]
