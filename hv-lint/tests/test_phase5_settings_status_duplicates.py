"""Phase 5: settings files are not specs (B10), 5.8 severity by what the status becomes (B12), and
5.1's duplicate vs conflicting Visit rows (B15). Each is driven through the rule function or
``main()`` on a minimal synthetic spec, with a negative control that shows the finding still fires.

Run: python -m pytest hv-lint/tests/test_phase5_settings_status_duplicates.py
"""

import sys
from pathlib import Path

import yaml

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-5", "tests"):
    sys.path.insert(0, str(HVLINT / sub) if sub else str(HVLINT))

import _e2e as E  # noqa: E402
import validate_visit_structure as vvs  # noqa: E402


def checks(findings, check=None):
    return [(f.check, f.severity) for f in findings if check is None or f.check == check]


# -- B10: settings files ---------------------------------------------------------------------------

def test_find_yaml_files_skips_a_settings_file(tmp_path):
    d = tmp_path / "priority_variables_transform" / "STUDY-ingest"
    d.mkdir(parents=True)
    for name in ("_ids.yaml", "visit.yaml", "afib.yaml"):
        (d / name).write_text("[]\n", encoding="utf-8")
    names = [f.name for f in vvs.find_yaml_files(tmp_path / "priority_variables_transform", "all")]
    assert names == ["afib.yaml", "visit.yaml"]


def test_find_yaml_files_reads_what_linkml_map_reads(tmp_path):
    """Discovery is ``_paths.spec_files``: ``*.yml`` and nested files are specs, and so is a
    ``_`` file that carries class_derivations; only a settings-only ``_`` file is left out."""
    d = tmp_path / "priority_variables_transform" / "STUDY-ingest"
    (d / "sub").mkdir(parents=True)
    spec = yaml.safe_dump([{"class_derivations": {"Condition": {"populated_from": "pht000001"}}}])
    (d / "_ids.yaml").write_text("mint_ids: true\n", encoding="utf-8")
    (d / "_extra.yaml").write_text(spec, encoding="utf-8")
    (d / "afib.yml").write_text(spec, encoding="utf-8")
    (d / "sub" / "deep.yaml").write_text(spec, encoding="utf-8")
    (tmp_path / "priority_variables_transform" / "HCHS-ingest").mkdir()
    (tmp_path / "priority_variables_transform" / "HCHS-ingest" / "x.yaml").write_text(
        spec, encoding="utf-8")
    names = sorted(f.relative_to(d).as_posix() for f in vvs.find_yaml_files(
        tmp_path / "priority_variables_transform", "STUDY"))
    assert names == ["_extra.yaml", "afib.yml", "sub/deep.yaml"]


def test_main_does_not_read_a_settings_file(tmp_path):
    """A settings file no Phase 5 rule can read gives no 5.0 'could not parse' ERROR; the same
    text in a spec file still does."""
    broken = "mint_ids: [unclosed\n"
    t = E.Tree(tmp_path / "a", "CHS")
    t.write("visit.yaml", [E.fixture_block("chs_visit_b1.yaml")])
    (t.dir / "_ids.yaml").write_text(broken, encoding="utf-8")
    res = E.phase5(t)
    assert "Could not parse _ids.yaml" not in res.stdout, res.stdout[-2000:]

    t = E.Tree(tmp_path / "b", "CHS")
    t.write("visit.yaml", [E.fixture_block("chs_visit_b1.yaml")])
    (t.dir / "ids.yaml").write_text(broken, encoding="utf-8")
    res = E.phase5(t)
    assert "Could not parse ids.yaml" in res.stdout, res.stdout[-2000:]


# -- B12: 5.8 severity by impact -------------------------------------------------------------------

CASE = ("uuid5(\"https://w3id.org/bdchm/Visit\", str({phv00000001}) + \":\" + "
        "case(({phv00000002} == 1, 'COPDGene P2'), ({phv00000002} == 2, 'COPDGene P3')))")
DETAIL = {
    "phv00000009": {"coll_interval": "Collected in: P3", "name": "x"},
    "phv00000011": {"coll_interval": "Collected in: P3", "name": "y"},
    "phv00000012": {"coll_interval": "Collected in: P2 P3", "name": "z"},
}


def _run(tmp_path, status, extra=None):
    d = tmp_path / "priority_variables_transform" / "COPDGene-ingest"
    d.mkdir(parents=True, exist_ok=True)
    slots = {"associated_visit": {"expr": CASE}, "condition_status": status, **(extra or {})}
    f = d / "x.yaml"
    f.write_text(yaml.safe_dump([{"class_derivations": {"Condition": {
        "populated_from": "pht000001", "slot_derivations": slots}}}]), encoding="utf-8")
    return vvs.check_5_8_collection_interval([f], tmp_path, DETAIL)


def test_58_value_if_missing_fill_is_critical(tmp_path):
    f = _run(tmp_path, {"populated_from": "phv00000009", "value_mappings": {"1": "PRESENT"},
                        "value_if_missing": "ABSENT"})
    assert checks(f) == [("5.8", "CRITICAL")]
    assert "value_if_missing 'ABSENT'" in f[0].message


def test_58_status_emitted_null_is_a_warning(tmp_path):
    f = _run(tmp_path, {"populated_from": "phv00000009", "value_mappings": {"1": "PRESENT"}})
    assert checks(f) == [("5.8", "WARNING")]
    assert "condition_status is emitted null" in f[0].message


def test_58_expr_computing_a_value_from_the_null_is_critical(tmp_path):
    f = _run(tmp_path, {"expr": "case(({phv00000009} == 1, 'PRESENT'), (True, 'ABSENT'))"})
    assert checks(f) == [("5.8", "CRITICAL")]
    assert "comes out 'ABSENT'" in f[0].message


def test_58_expr_null_from_the_null_is_a_warning(tmp_path):
    f = _run(tmp_path, {"expr": "case(({phv00000009} == 1, 'PRESENT'), "
                                "({phv00000009} == 0, 'ABSENT'))"})
    assert checks(f) == [("5.8", "WARNING")]
    assert "comes out null" in f[0].message


def test_58_expr_binds_every_variable_null_at_the_phase(tmp_path):
    """phv00000011 is also not collected at P2, so it is null there too and the result is known."""
    expr = "case(({phv00000009} == 1 or {phv00000011} == 1, 'PRESENT'), (True, 'ABSENT'))"
    f = _run(tmp_path, {"expr": expr})
    assert checks(f) == [("5.8", "CRITICAL"), ("5.8", "CRITICAL")]
    assert all("comes out 'ABSENT'" in x.message for x in f)


def test_58_expr_reading_a_collected_variable_stays_critical(tmp_path):
    """phv00000012 is collected at P2: its value is unknown, so the outcome cannot be told and
    the severity stays CRITICAL (fail safe)."""
    expr = "case(({phv00000009} == 1, 'PRESENT'), ({phv00000012} == 1, 'ABSENT'))"
    f = _run(tmp_path, {"expr": expr})
    assert checks(f) == [("5.8", "CRITICAL")]
    assert "does not come from a collected answer" in f[0].message


def test_58_a_phv_the_status_does_not_read_is_a_warning(tmp_path):
    f = _run(tmp_path, {"populated_from": "phv00000012", "value_mappings": {"1": "PRESENT"},
                        "value_if_missing": "ABSENT"},
             extra={"onset_age": {"populated_from": "phv00000009"}})
    assert checks(f) == [("5.8", "WARNING")]
    assert "condition_status does not read phv00000009" in f[0].message


# -- B15: 5.1 duplicate vs conflicting Visit rows ---------------------------------------------------

def _vb(i, pht, start=None, end=None):
    return vvs.VisitBlock(i, None, {"E1"}, pht, True, None, start, end, set(), set(), True)


def _51(*blocks):
    reg = vvs.VisitRegistry("X", "X-ingest/visit.yaml", list(blocks), set(), {"E1"}, True)
    return vvs.check_5_1_uniqueness(reg)


def test_51_qualifying_a_reference_is_not_a_conflict():
    """``{pht1.phv}`` and ``{phv}`` read one variable: duplicate rows, not conflicting ones."""
    f = _51(_vb(0, "pht000001", "{phv00000099} * 365"),
            _vb(1, "pht000002", "{pht000001.phv00000099} * 365"))
    assert checks(f) == [("5.1", "WARNING")]
    assert f[0].message.startswith("duplicate Visit rows: same id and same age from 2 tables")
    # The table's own qualifier is dropped too.
    f = _51(_vb(0, "pht000001", "{pht000001.phv00000099} * 365"),
            _vb(1, "pht000002", "{phv00000099} * 365"))
    assert f[0].message.startswith("duplicate Visit rows")


def test_51_different_ages_name_each_table():
    f = _51(_vb(0, "pht000001", "{phv00000098} * 365"), _vb(1, "pht000002", "{phv00000099} * 365"))
    assert checks(f) == [("5.1", "WARNING")]
    m = f[0].message
    assert m.startswith("conflicting Visit rows: same id with different ages")
    assert "pht000001 '{phv00000098} * 365'; pht000002 '{phv00000099} * 365'" in m


def test_51_a_different_end_age_is_a_conflict():
    f = _51(_vb(0, "pht000001", "{phv00000098} * 365", "{phv00000098} * 365"),
            _vb(1, "pht000002", "{phv00000098} * 365", "{phv00000097} * 365"))
    assert f[0].message.startswith("conflicting Visit rows")
    assert "pht000002 '{phv00000098} * 365' to '{phv00000097} * 365'" in f[0].message


def test_51_no_age_anywhere_is_a_duplicate():
    f = _51(_vb(0, "pht000001"), _vb(1, "pht000002"), _vb(2, "pht000003"))
    assert checks(f) == [("5.1", "WARNING"), ("5.1", "WARNING")]
    assert all(x.message.startswith("duplicate Visit rows: same id and same age from 3 tables")
               for x in f)


def test_51_main_reports_a_joined_age_as_a_duplicate(tmp_path):
    """Through main(): one visit from its own table and from a table joined to it, with the age
    read from the first table in both."""
    t = E.Tree(tmp_path, "CHS")
    t.write("visit.yaml", [E.fixture_block("chs_visit_b1.yaml"),
                           E.fixture_block("chs_visit_b2.yaml")])
    res = E.phase5(t)
    assert "[5.1] duplicate Visit rows: same id and same age from 2 tables" in res.stdout, (
        res.stdout[-2000:])
    assert "conflicting Visit rows" not in res.stdout
