"""Study folders named by dbGaP release (``phs001119.v1/``) beside ``<COHORT>-ingest/`` ones.

The danger these pin is a folder that one consumer finds and another does not: a folder no phase
discovers passes lint having checked nothing. So each test drives a real consumer -- ``all``
discovery, the phase mains, CI's Detect step, the root YAML gate -- on a tree holding the new
form, and the legacy form is checked to resolve exactly as before.

Run: python -m pytest hv-lint/tests/test_accession_folders.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

HVLINT = Path(__file__).resolve().parent.parent
REPO = HVLINT.parent
sys.path.insert(0, str(HVLINT))
sys.path.insert(0, str(HVLINT / "tests"))
sys.path.insert(0, str(HVLINT / "phase-1"))
import _cohorts  # noqa: E402
import _e2e as E  # noqa: E402
import _known_issues  # noqa: E402
import _paths  # noqa: E402
import _visit_ids  # noqa: E402
import changed_cohorts  # noqa: E402
import check_cross_file_pht_consistency as pht  # noqa: E402
from test_ci_coverage import _detect  # noqa: E402

PHASE1_COMPONENTS = ("yamllint", "quoting", "structure", "cross-block", "cross-file-pht",
                     "cross-file-dup")


def _tree(tmp_path: Path, *folders: str) -> Path:
    base = tmp_path / "priority_variables_transform"
    for name in folders:
        (base / name).mkdir(parents=True)
        (base / name / "visit.yaml").write_text("[]\n", encoding="utf-8")
    return base


def _fetch_manifest(root: Path, cohort: str, study: str, version: str) -> Path:
    d = root / "hv_dataqc" / "cache_fetcher" / "manifests"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"_manifest-{cohort}.yaml").write_text(
        f'current_version:\n  study_id: "{study}"\n  data_version: "{version}"\n',
        encoding="utf-8")
    return root


# -- the recogniser ----------------------------------------------------------------------------

@pytest.mark.parametrize("name, token", [
    ("ARIC-ingest", "ARIC"),
    ("COPDGene-ingest", "COPDGene"),
    ("phs001119.v1", "phs001119.v1"),
    ("phs001662.v4", "phs001662.v4"),
    ("phs001119.v1.p1", None),        # the participant set is not part of the folder name
    ("PHS001119.v1", None),
    ("phs001119.v1-ingest", None),    # an accession token has exactly one folder name
    ("phs01119.v1", None),
    ("SPIROMICS", None),
    ("-ingest", None),
    ("_archive", None),
])
def test_study_token_recognises_both_forms_and_nothing_else(name, token):
    assert _paths.study_token(name) == token
    if token:
        assert _paths.study_dir_name(token) == name


def test_a_file_in_an_accession_folder_belongs_to_that_folder(tmp_path):
    base = _tree(tmp_path, "ARIC-ingest", "phs001119.v1")
    (base / "phs001119.v1" / "sub").mkdir()
    assert _paths.cohort_of_path(base / "phs001119.v1" / "bmi.yaml", base) == "phs001119.v1"
    assert _paths.cohort_of_path(base / "phs001119.v1" / "sub" / "x.yaml", base) == "phs001119.v1"
    assert _paths.cohort_of_path(base / "ARIC-ingest" / "bmi.yaml", base) == "ARIC"
    assert [f.parent.name for f in _paths.spec_files(base, "phs001119.v1", specs_only=False)] \
        == ["phs001119.v1"]


# -- discovery ---------------------------------------------------------------------------------

def test_all_discovers_an_accession_folder_beside_the_cohort_named_ones(tmp_path):
    """The failure this whole change prevents: `all` reading no `phs######.v#` folder."""
    base = _tree(tmp_path, "ARIC-ingest", "phs001119.v1", "phs001662.v4", "notes")
    assert _cohorts.ingest_cohorts(base) == ["ARIC", "phs001119.v1", "phs001662.v4"]
    cache = tmp_path / "dbgap-cache"
    cache.mkdir()
    names = [c for c, _ in _cohorts.cohorts_to_load("all", cache, base)]
    assert names == ["ARIC", "phs001119.v1", "phs001662.v4"]


def test_the_legacy_discovery_is_unchanged(tmp_path):
    """Exactly the set the `endswith("-ingest")` scan found, for every cohort-named folder."""
    base = _tree(tmp_path, "ARIC-ingest", "COPDGene-ingest", "HCHS-ingest", "-ingest",
                 "old-ingest-x", "LTRC-ingest")
    legacy = sorted(d.name[: -len("-ingest")] for d in base.iterdir()
                    if d.is_dir() and d.name.endswith("-ingest"))
    legacy.remove("")  # the old scan's `-ingest` artefact, which every caller then skipped
    assert _cohorts.ingest_cohorts(base) == legacy
    assert _cohorts.canonical_cohort("copdgene", base) == "COPDGene"
    assert _cohorts.canonical_cohort("hchs_sol", base) == "HCHS"


def test_an_accession_token_canonicalises_to_its_folder(tmp_path):
    base = _tree(tmp_path, "phs001119.v1")
    assert _cohorts.canonical_cohort("PHS001119.V1", base) == "phs001119.v1"
    assert _cohorts.cohort_arg(" phs001119.v1 ", base) == "phs001119.v1"


def test_a_folder_holding_yaml_in_neither_form_is_reported(tmp_path):
    base = _tree(tmp_path, "ARIC-ingest", "phs001119.v1", "phs001119.v1.p1", "SPIROMICS")
    (base / "_archive").mkdir()
    (base / "_archive" / "old.yaml").write_text("[]\n", encoding="utf-8")
    (base / "empty").mkdir()
    assert _paths.unrecognised_study_dirs(base) == ["SPIROMICS", "phs001119.v1.p1"]


# -- the release an accession folder declares ---------------------------------------------------

def test_an_accession_folder_declares_its_own_release(tmp_path):
    nowhere = tmp_path / "no-manifests"
    nowhere.mkdir()
    assert _cohorts.declared_study("phs001119.v1", nowhere) == "phs001119.v1"
    root = _fetch_manifest(tmp_path / "clone", "spiromics", "phs001119", "v1.p1")
    assert _cohorts.declared_study("phs001119.v1", root) == "phs001119.v1"
    # the cohort-named form still reads the manifest
    assert _cohorts.declared_study("SPIROMICS", root) == "phs001119.v1"


def test_an_accession_folder_ignores_the_manifest_version(tmp_path):
    """Two releases of one study coexist: the manifest's current_version governs only the
    cohort-named folder, and the accession folder is linted against its own name."""
    root = _fetch_manifest(tmp_path / "clone", "ltrc", "phs001662", "v4.p2")
    assert _cohorts.declared_study("phs001662.v2", root) == "phs001662.v2"
    assert _cohorts.declared_study("LTRC", root) == "phs001662.v4"
    # its cohort-keyed rules are found by study_id alone
    assert _cohorts.cohort_name("phs001662.v2", root) == "ltrc"
    # and its cache is exactly its own release: no cohort or manifest fallback stands in
    cache = root / "hv-lint" / "dbgap-cache"
    cache.mkdir(parents=True)
    (cache / "phs001662.v4.json.gz").write_bytes(b"")
    (cache / "ltrc.json.gz").write_bytes(b"")
    assert _cohorts.candidate_keys("phs001662.v2", cache, root) == ["phs001662.v2"]
    assert _cohorts.cache_key_for("phs001662.v2", cache, root) == "phs001662.v2"


def test_cohort_keyed_rules_reach_an_accession_folder():
    """1.8's table-name arm, 1.14's evidence patterns and the 1.8/5.8 sub-phase map are keyed by
    cohort name; an accession token resolves through the committed fetch manifests."""
    if not (REPO / "hv_dataqc").is_dir():
        pytest.skip("not run inside an HV checkout")
    assert _cohorts.cohort_name("phs000179.v7") == "copdgene"
    assert _visit_ids.sub_phases("phs000179.v7") == {"P3B": "P3"}
    assert _visit_ids.sub_phases("COPDGene") == {"P3B": "P3"}
    assert pht.visit_evidence("phs000280.v8") is pht.VISIT_EVIDENCE["ARIC"]
    assert pht.visit_evidence("phs000209.v13") is pht.VISIT_EVIDENCE["MESA"]
    assert pht.visit_evidence("phs001119.v1") is None
    assert pht.is_table_name_cohort("phs000007.v35") and pht.is_table_name_cohort("FHS")
    assert not pht.is_table_name_cohort("phs000280.v8")
    # an accession no manifest names matches no cohort-keyed rule
    assert _visit_ids.sub_phases("phs999999.v1") == {}


def test_known_issue_fingerprints_name_the_accession_folder(tmp_path):
    f = tmp_path / "priority_variables_transform" / "phs001119.v1" / "bmi.yaml"
    assert _known_issues.cohort_relative(f) == "phs001119.v1/bmi.yaml"
    assert _known_issues.cohort_relative(f.parent) == "phs001119.v1/"
    assert _known_issues.cohort_of("phs001119.v1/bmi.yaml") == "phs001119.v1"
    assert _known_issues.cohort_of("FHS-ingest/afib.yaml") == "FHS"
    assert _known_issues._is_file_header("# phs001119.v1/")
    assert _known_issues._is_file_header("# FHS-ingest/")


# -- CI's Detect step ----------------------------------------------------------------------------

def test_changed_paths_map_to_study_tokens():
    assert changed_cohorts.changed_cohorts([
        "priority_variables_transform/phs001119.v1/bmi.yaml",
        "priority_variables_transform/ARIC-ingest/bmi.yaml",
        "priority_variables_transform/README.md",
        "priority_variables_transform/_archive/x.yaml",
        "hv-lint/_paths.py",
    ]) == ["ARIC", "phs001119.v1"]
    assert changed_cohorts.changed_cohorts(
        ["priority_variables_transform/phs001119.v1.p1/bmi.yaml"]) == ["all"]


def test_detect_narrows_to_an_accession_folder(tmp_path):
    """The workflow's own Detect step, run under bash on a fake diff."""
    for sub in "abcd":
        (tmp_path / sub).mkdir()
    spec = "priority_variables_transform/phs001119.v1/bmi.yaml"
    assert _detect(tmp_path / "a", [spec]) == "cohort=phs001119.v1"
    assert _detect(tmp_path / "b", ["priority_variables_transform/ARIC-ingest/bmi.yaml"]) == \
        "cohort=ARIC"
    assert _detect(tmp_path / "c", [spec, "priority_variables_transform/ARIC-ingest/x.yaml"]) == \
        "cohort=all"
    assert _detect(tmp_path / "d", ["priority_variables_transform/phs001119.v1.p1/x.yaml"]) == \
        "cohort=all"


# -- the phase mains -----------------------------------------------------------------------------

def _copdgene_tree(tmp_path: Path, folder_token: str, phase: str = "P2") -> E.Tree:
    """test_phase5_checks_through_main's COPDGene 5.8 tree, in the folder ``folder_token`` names:
    phv00568929 is collected at P3 only, and the case routes its rows to ``phase``."""
    def visit_expr(arms: str) -> str:
        return f'uuid5("https://w3id.org/bdchm/Visit", str({{phv00159568}}) + ":" + case({arms}))'

    t = E.Tree(tmp_path, folder_token)
    arm = f"({{phv00568798}} == '{phase}', 'COPDGene {phase}')"
    t.write("visit.yaml", [{"class_derivations": {"Visit": {
        "populated_from": "pht002239", "slot_derivations": {
            "id": {"expr": visit_expr(arm)},
            "associated_participant": {"expr": 'uuid5("https://w3id.org/bdchm/Participant", '
                                               'str({phv00159568}) + ":COPDGene")'},
            "age_at_visit_start": {"expr": "{phv00568808} * 365"}}}}}])
    t.write("drug.yaml", [{"class_derivations": {"DrugExposure": {
        "populated_from": "pht002239", "slot_derivations": {
            "associated_visit": {"expr": visit_expr(arm)},
            "value_string": {"populated_from": "phv00568929"}}}}}])
    return t


FINDING_58 = ("[5.8] DrugExposure visit case includes phases [P2] but phv00568929 (currmedhighbp) "
              "is only collected at [P3]")


@pytest.mark.parametrize("cohort_arg", ["phs000179.v7", "all"])
def test_phase5_checks_an_accession_folder_as_it_checks_the_cohort_folder(tmp_path, cohort_arg):
    legacy = E.phase5(_copdgene_tree(tmp_path / "legacy", "COPDGene"))
    assert FINDING_58 in legacy.stdout, legacy.stdout[-2000:]
    t = _copdgene_tree(tmp_path / "phs", "phs000179.v7")
    res = t.run("phase-5/validate_visit_structure.py", "--cohort", cohort_arg,
                "--cache-dir", str(E.CACHE), "--fail-on", "error")
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert res.returncode == 1, res.stdout[-2000:]
    assert FINDING_58 in res.stdout, res.stdout[-3000:]
    assert "declares no dbGaP release" not in res.stdout


def test_phase5_lints_two_releases_of_one_study_each_against_its_own(tmp_path):
    """COPDGene-ingest/ on the manifest's v7 beside phs000179.v6/: v7 is linted (its 5.8
    finding), and v6, whose release has no committed cache, fails closed rather than borrowing
    v7's index."""
    t = _copdgene_tree(tmp_path, "COPDGene")
    v6 = t.root / "priority_variables_transform" / "phs000179.v6"
    v6.mkdir()
    for f in t.dir.iterdir():
        (v6 / f.name).write_bytes(f.read_bytes())
    res = t.run("phase-5/validate_visit_structure.py", "--cohort", "all",
                "--cache-dir", str(E.CACHE), "--fail-on", "error")
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert res.returncode == 1, res.stdout[-2000:]
    assert "2 cohort(s) processed" in res.stdout, res.stdout[-3000:]
    assert FINDING_58 in res.stdout, res.stdout[-3000:]
    v6_lines = [ln for ln in res.stdout.splitlines() if "phs000179.v6" in ln]
    assert any("DID NOT RUN" in ln or "no recorded study provenance" in ln for ln in v6_lines), \
        res.stdout[-3000:]
    assert not any("COPDGene-ingest" in ln and "declared release" in ln
                   for ln in res.stdout.splitlines()), res.stdout[-3000:]


def test_phase3_loads_each_accession_release_and_fails_closed_on_a_missing_one(tmp_path):
    ok = _copdgene_tree(tmp_path / "ok", "phs000179.v7", phase="P3")
    res = ok.run("phase-3/validate_dbgap_crossref.py", "--cohort", "all",
                 "--cache-dir", str(E.CACHE), "--fail-on", "error")
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert "Loaded phs000179.v7" in res.stdout, res.stdout[-2000:] + res.stderr[-1500:]
    assert "ERROR" not in res.stderr, res.stderr[-1500:]
    # LTRC's v2 artifacts are committed beside the manifest's v4: the v2 folder is linted
    # against v2, and the release check passes because the folder name is the release.
    old = _copdgene_tree(tmp_path / "old", "phs001662.v2", phase="P3")
    res = E.phase3(old, "validate_dbgap_crossref.py")
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert "Loaded phs001662.v2" in res.stdout, res.stdout[-2000:] + res.stderr[-1500:]
    assert "study version check" not in res.stderr and "declares no" not in res.stderr
    # a release with no committed cache fails closed: a skip is not a pass
    missing = _copdgene_tree(tmp_path / "missing", "phs000179.v6", phase="P3")
    res = E.phase3(missing, "validate_dbgap_crossref.py")
    assert res.returncode == 1, res.stdout[-2000:]
    assert "no dbGaP index for cohort 'phs000179.v6'" in res.stderr, res.stderr[-1500:]


def test_phase1_fails_a_folder_no_phase_would_read(tmp_path):
    t = _copdgene_tree(tmp_path, "phs000179.v7", phase="P3")
    stray = t.root / "priority_variables_transform" / "phs000179.v7.p2"
    stray.mkdir()
    (stray / "visit.yaml").write_text("[]\n", encoding="utf-8")
    res = t.run("phase-1/run_phase1.py", "--cohort", "all", "--skip", *PHASE1_COMPONENTS)
    assert res.returncode == 1, res.stdout[-2000:]
    assert "phs000179.v7.p2/ holds YAML but is not a study folder" in res.stderr
    stray.joinpath("visit.yaml").unlink()
    res = t.run("phase-1/run_phase1.py", "--cohort", "all", "--skip", *PHASE1_COMPONENTS)
    assert res.returncode == 0, res.stdout[-2000:] + res.stderr[-1500:]


# -- the root YAML gate (validate_ingest_yamls.yml) -----------------------------------------------

def _root_gate(cwd: Path) -> subprocess.CompletedProcess:
    pytest.importorskip("linkml_map")
    return subprocess.run([sys.executable, str(REPO / "validate_ingest_yamls.py")], cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8",
                          env=dict(os.environ, PYTHONIOENCODING="utf-8"))


def test_the_yaml_gate_validates_an_accession_folder(tmp_path):
    """The gate globbed `*-ingest*`, so a broken spec in `phs001119.v1/` passed it unread."""
    base = tmp_path / "priority_variables_transform"
    good = REPO / "priority_variables_transform" / "COPDGene-ingest" / "visit.yaml"
    (base / "COPDGene-ingest").mkdir(parents=True)
    (base / "COPDGene-ingest" / "visit.yaml").write_bytes(good.read_bytes())
    res = _root_gate(tmp_path)
    assert res.returncode == 0, res.stdout[-2000:]
    (base / "phs001119.v1").mkdir()
    (base / "phs001119.v1" / "bad.yaml").write_text(
        yaml.safe_dump([{"class_derivations": {"Visit": {"no_such_key": 1}}}]),
        encoding="utf-8")
    res = _root_gate(tmp_path)
    assert res.returncode == 1, res.stdout[-2000:]
    assert "phs001119.v1/bad.yaml" in res.stdout.replace("\\", "/"), res.stdout[-2000:]


def test_the_yaml_gate_fails_a_folder_it_would_not_read(tmp_path):
    base = tmp_path / "priority_variables_transform"
    good = REPO / "priority_variables_transform" / "COPDGene-ingest" / "visit.yaml"
    (base / "COPDGene-ingest").mkdir(parents=True)
    (base / "COPDGene-ingest" / "visit.yaml").write_bytes(good.read_bytes())
    (base / "phs001119.v1.p1").mkdir()
    (base / "phs001119.v1.p1" / "visit.yaml").write_bytes(good.read_bytes())
    res = _root_gate(tmp_path)
    assert res.returncode == 1, res.stdout[-2000:]
    assert "phs001119.v1.p1/ holds YAML but is not a study folder" in res.stdout
