"""Study folders named by dbGaP release (``phs001119.v1/``) beside ``<COHORT>-ingest/`` ones.

The danger these pin is a folder that one consumer finds and another does not: a folder no phase
discovers passes lint having checked nothing. So each test drives a real consumer -- ``all``
discovery, the phase mains, CI's Detect step, the root YAML gate -- on a tree holding the new
form, and the legacy form is checked to resolve exactly as before.

Run: python -m pytest hv-lint/tests/test_accession_folders.py
"""

from __future__ import annotations

import json
import os
import shutil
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
from test_rules_through_main import _relabel  # noqa: E402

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


def test_a_study_folder_set_aside_under_an_underscore_directory_is_not_read(tmp_path):
    """`_archive/ARIC-ingest/` is never handed to linkml-map, and CI's Detect step skips it; a
    `_` directory INSIDE a study folder is read, as linkml-map reads the folder recursively."""
    base = _tree(tmp_path, "ARIC-ingest", "_archive/ARIC-ingest", ".old/phs001119.v1")
    inside = base / "ARIC-ingest" / "_drafts" / "x.yaml"
    inside.parent.mkdir()
    inside.write_text("[]\n", encoding="utf-8")
    want = [base / "ARIC-ingest" / "_drafts" / "x.yaml", base / "ARIC-ingest" / "visit.yaml"]
    assert _paths.spec_files(base, specs_only=False) == want
    assert _paths.spec_files(base, "ARIC", specs_only=False) == want
    assert _paths.spec_files(base / "ARIC-ingest", specs_only=False) == want
    assert changed_cohorts.changed_cohorts(
        ["priority_variables_transform/_archive/ARIC-ingest/visit.yaml"]) == []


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


def _release_cache(t: E.Tree, sub: str, src: str, key: str, cohort: str) -> Path:
    """A cache outside any HV clone holding the committed ``src`` artifacts re-keyed as release
    ``key`` of ``cohort``. Neither the committed cache manifest nor any fetch manifest names
    ``key``, so only the run's own ``--cache-dir`` resolves it to ``cohort``."""
    cache = t.tmp / sub
    cache.mkdir(parents=True)
    entry = dict(json.loads((E.CACHE / "manifest.json").read_text(encoding="utf-8"))
                 ["entries"][src])
    artifacts = {}
    for name, record in entry["artifacts"].items():
        renamed = key + name[len(src):]
        shutil.copyfile(E.CACHE / name, cache / renamed)
        artifacts[renamed] = record
    entry.update(cohort=cohort, study_version=key.split(".", 1)[1], artifacts=artifacts)
    (cache / "manifest.json").write_text(json.dumps({"entries": {key: entry}}), encoding="utf-8")
    return cache


def test_a_staged_release_reads_its_cohort_rules_through_the_run_cache_for_phase1(tmp_path):
    """Copilot review on #1041: on a staged root (no fetch manifests) with a ``--cache-dir`` whose
    manifest holds a release the committed cache does not, 1.14 found no ARIC rule and reported
    itself not applicable -- the relabelled block passed. The rule lookup must read the run's
    cache, not the committed default."""
    t = E.Tree(tmp_path, "phs000280.v10")
    t.write("afib.yaml", [_relabel(E.fixture_block("aric_afib_atrfib31.yaml"),
                                   "ARIC EXAM 3", "ARIC EXAM 2")])
    assert not (t.root / "hv_dataqc").exists()
    cache = _release_cache(t, "cache", "phs000280.v8", "phs000280.v10", "ARIC")
    res = t.run("phase-1/check_cross_file_pht_consistency.py", "--cohort", "phs000280.v10",
                "--cache-dir", str(cache))
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert "1.14 not applicable" not in res.stdout, res.stdout[-1500:]
    assert res.returncode == 1 and "[1.14]" in res.stdout, res.stdout[-1500:] + res.stderr[-800:]


def test_a_staged_release_reads_its_sub_phases_through_the_run_cache_for_phase5(tmp_path):
    """The same lookup reaches 5.8's sub-phase map: COPDGene's P3B rolls into P3 only when
    ``phs000179.v8`` resolves to COPDGene, which on a staged root only the run's cache says. A
    P3B arm on a P3-only variable is then covered, and P3B is a phase 5.8 judges."""
    t = _copdgene_tree(tmp_path, "phs000179.v8", phase="P3B")
    assert not (t.root / "hv_dataqc").exists()
    cache = _release_cache(t, "cache", "phs000179.v7", "phs000179.v8", "COPDGENE")
    res = t.run("phase-5/validate_visit_structure.py", "--cohort", "phs000179.v8",
                "--cache-dir", str(cache), "--fail-on", "error")
    assert "Traceback" not in res.stderr, res.stderr[-1500:]
    assert "COPDGene P3B" not in res.stdout, res.stdout[-3000:]
    assert "DID NOT RUN" not in res.stdout, res.stdout[-3000:]
    assert res.returncode == 0, res.stdout[-3000:]
    # control: a cohort with no sub-phases gets the P3B label judged as no phase at all
    other = _copdgene_tree(tmp_path / "other", "phs000179.v8", phase="P3B")
    other_cache = _release_cache(other, "cache", "phs000179.v7", "phs000179.v8", "OTHER")
    res = other.run("phase-5/validate_visit_structure.py", "--cohort", "phs000179.v8",
                    "--cache-dir", str(other_cache), "--fail-on", "error")
    assert "COPDGene P3B" in res.stdout, res.stdout[-3000:]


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


def test_the_yaml_gate_validates_a_yml_file(tmp_path):
    """linkml-map reads `*.yml` too (``_paths.spec_files``); the gate globbed `*.yaml` only, so a
    malformed `.yml` spec passed it unread (review round 2, R2-10-28)."""
    base = tmp_path / "priority_variables_transform"
    good = REPO / "priority_variables_transform" / "COPDGene-ingest" / "visit.yaml"
    (base / "COPDGene-ingest").mkdir(parents=True)
    (base / "COPDGene-ingest" / "visit.yaml").write_bytes(good.read_bytes())
    (base / "COPDGene-ingest" / "bad.yml").write_text(
        yaml.safe_dump([{"class_derivations": {"Visit": {"no_such_key": 1}}}]),
        encoding="utf-8")
    res = _root_gate(tmp_path)
    assert res.returncode == 1, res.stdout[-2000:]
    assert "COPDGene-ingest/bad.yml" in res.stdout.replace("\\", "/"), res.stdout[-2000:]


# -- the root PHV dedup check (validate_ingest_yamls.yml, check-phv-dedup) -------------------------
#
# It reads the files linkml-map translates (``_paths.spec_files``) and compares a PHV only within
# its study folder (``_paths.cohort_of_path``): a study folder is one dbGaP release, so a cohort's
# v8 folder beside its v9 accession folder shares PHVs by design (review round 2, R2-10-28).

def _bp(phv: str, concept: str) -> dict:
    quantity = {"Quantity": {"slot_derivations": {"value_decimal": {"populated_from": phv},
                                                  "unit": {"value": "mm[Hg]"}}}}
    return {"class_derivations": {"MeasurementObservation": {
        "populated_from": "pht000001",
        "slot_derivations": {"observation_type": {"value": concept},
                             "value_quantity": {"class_derivations": [quantity]}}}}}


def _root_dedup(tmp_path: Path, files: dict[str, list]) -> subprocess.CompletedProcess:
    base = tmp_path / "priority_variables_transform"
    for rel, blocks in files.items():
        (base / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / rel).write_text(yaml.safe_dump(blocks), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "HV_ROOT"}
    return subprocess.run([sys.executable, str(REPO / "check_phv_dedup.py")], cwd=tmp_path,
                          capture_output=True, text=True, env=env)


SYS, DIA = "OMOP:4152194", "OMOP:4154790"


def test_root_dedup_does_not_compare_two_releases(tmp_path):
    """The same PHV in `ARIC-ingest/` (v8) and `phs000280.v9/` is two releases, not a duplicate."""
    res = _root_dedup(tmp_path, {"ARIC-ingest/bp.yaml": [_bp("phv00000001", SYS)],
                                 "phs000280.v9/bp.yaml": [_bp("phv00000001", DIA)]})
    assert res.returncode == 0, res.stdout
    assert "No duplicates found" in res.stdout and "in 2 study folders" in res.stdout


def test_root_dedup_still_fails_within_one_release(tmp_path):
    res = _root_dedup(tmp_path, {"phs000280.v9/a.yaml": [_bp("phv00000001", SYS)],
                                 "phs000280.v9/b.yaml": [_bp("phv00000001", DIA)],
                                 "ARIC-ingest/bp.yaml": [_bp("phv00000001", SYS)]})
    assert res.returncode == 1, res.stdout
    assert "phv00000001 mapped to 2 concepts in phs000280.v9" in res.stdout
    assert "ARIC-ingest/bp.yaml" not in res.stdout


_ROOT_DEDUP_KNOWN = """import sys
sys.path.insert(0, {repo!r})
import check_phv_dedup
check_phv_dedup.KNOWN_ISSUES = {known!r}
sys.exit(check_phv_dedup.main())
"""


def _root_dedup_known(tmp_path: Path, files: dict[str, list],
                      known: dict) -> subprocess.CompletedProcess:
    """`_root_dedup` with `KNOWN_ISSUES` set to ``known`` in the real `main()`."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    driver = tmp_path / "dedup_driver.py"
    driver.write_text(_ROOT_DEDUP_KNOWN.format(repo=str(REPO), known=known), encoding="utf-8")
    base = tmp_path / "priority_variables_transform"
    for rel, blocks in files.items():
        (base / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / rel).write_text(yaml.safe_dump(blocks), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "HV_ROOT"}
    return subprocess.run([sys.executable, str(driver)], cwd=tmp_path, capture_output=True,
                          text=True, env=env)


_TWO_RELEASES_DUPLICATED = {
    "ARIC-ingest/a.yaml": [_bp("phv00000001", SYS)],
    "ARIC-ingest/b.yaml": [_bp("phv00000001", DIA)],
    "phs000280.v9/a.yaml": [_bp("phv00000001", SYS)],
    "phs000280.v9/b.yaml": [_bp("phv00000001", DIA)],
}


def test_root_dedup_known_issue_covers_one_study_only(tmp_path):
    """Copilot review on #1041: KNOWN_ISSUES keyed by PHV alone let a duplicate tracked in
    ARIC-ingest/ hide the same PHV's untracked duplicate in phs000280.v9/."""
    res = _root_dedup_known(tmp_path, _TWO_RELEASES_DUPLICATED,
                            {("ARIC", "phv00000001"): "#1"})
    assert res.returncode == 1, res.stdout
    new = res.stdout.split("NEW DUPLICATES", 1)[1]
    assert "phv00000001 mapped to 2 concepts in phs000280.v9" in new, res.stdout
    assert "in ARIC" not in new, res.stdout
    known = res.stdout.split("KNOWN ISSUES", 1)[1].split("NEW DUPLICATES", 1)[0]
    assert "phv00000001 mapped to 2 concepts in ARIC (tracked in #1)" in known, res.stdout


def test_root_dedup_tracking_both_studies_passes_and_a_stale_entry_fails(tmp_path):
    both = {("ARIC", "phv00000001"): "#1", ("phs000280.v9", "phv00000001"): "#2"}
    res = _root_dedup_known(tmp_path / "both", _TWO_RELEASES_DUPLICATED, both)
    assert res.returncode == 0, res.stdout
    assert "NEW DUPLICATES" not in res.stdout and "STALE" not in res.stdout, res.stdout
    # the PHV is still duplicated in ARIC, but not in phs000280.v9: that entry is stale
    one = {k: v for k, v in _TWO_RELEASES_DUPLICATED.items() if k != "phs000280.v9/b.yaml"}
    res = _root_dedup_known(tmp_path / "stale", one, both)
    assert res.returncode == 1, res.stdout
    stale = res.stdout.split("STALE KNOWN_ISSUES ENTRIES", 1)[1]
    assert "phs000280.v9:phv00000001 (#2)" in stale and "ARIC" not in stale, res.stdout


@pytest.mark.parametrize("name", ["_x.yaml", "x.yml"])
def test_root_dedup_reads_every_file_linkml_map_translates(tmp_path, name):
    """A `_` file carrying derivations and a `.yml` file are translated, so their PHVs count."""
    res = _root_dedup(tmp_path, {"ARIC-ingest/a.yaml": [_bp("phv00000001", SYS)],
                                 f"ARIC-ingest/{name}": [_bp("phv00000001", DIA)]})
    assert res.returncode == 1, res.stdout
    assert f"ARIC-ingest/{name}" in res.stdout.replace("\\", "/"), res.stdout


def test_root_dedup_reads_a_nested_folder_as_its_outer_study(tmp_path):
    """`ARIC-ingest/phs001119.v1/` is translated with ARIC (the outermost study folder)."""
    res = _root_dedup(tmp_path, {"ARIC-ingest/a.yaml": [_bp("phv00000001", SYS)],
                                 "ARIC-ingest/phs001119.v1/b.yaml": [_bp("phv00000001", DIA)]})
    assert res.returncode == 1, res.stdout
    assert "phv00000001 mapped to 2 concepts in ARIC" in res.stdout


def test_root_dedup_skips_a_settings_only_file(tmp_path):
    """`_ids.yaml` carries no derivations: not a spec, not read for PHVs (control)."""
    base = tmp_path / "priority_variables_transform" / "ARIC-ingest"
    base.mkdir(parents=True)
    (base / "_ids.yaml").write_text("mint_ids: true\n", encoding="utf-8")
    res = _root_dedup(tmp_path, {"ARIC-ingest/a.yaml": [_bp("phv00000001", SYS)]})
    assert res.returncode == 0, res.stdout
    assert "across 1 files" in res.stdout


# -- a study folder named like a study folder, inside one (review round 2, R2-10-21) -------------
#
# dm-bip hands linkml-map the folder directly under priority_variables_transform/ and linkml-map
# reads it recursively, and CI's Detect step narrows by that same folder. A file's cohort is
# therefore its OUTERMOST study folder; reading the innermost one made `--cohort ARIC` select none
# of `ARIC-ingest/phs001119.v1/bmi.yaml` while CI narrowed the run to ARIC.

def _nested(tmp_path: Path) -> Path:
    base = _tree(tmp_path / "hv", "ARIC-ingest")
    (base / "ARIC-ingest" / "phs001119.v1").mkdir()
    (base / "ARIC-ingest" / "phs001119.v1" / "bmi.yaml").write_text("[]\n", encoding="utf-8")
    return base


def test_a_nested_study_named_folder_belongs_to_the_outer_study(tmp_path):
    base = _nested(tmp_path)
    nested = base / "ARIC-ingest" / "phs001119.v1" / "bmi.yaml"
    assert _paths.cohort_of_path(nested, base) == "ARIC"
    assert _paths.cohort_of_path(nested) == "ARIC"  # anchored at priority_variables_transform/
    assert nested in _paths.spec_files(base, "ARIC", specs_only=False)
    assert _paths.spec_files(base, "phs001119.v1", specs_only=False) == []
    # the token CI selects for the change is the study whose selection holds the file
    assert changed_cohorts.changed_cohorts(
        ["priority_variables_transform/ARIC-ingest/phs001119.v1/bmi.yaml"]) == ["ARIC"]
    assert changed_cohorts.unselected(
        ["priority_variables_transform/ARIC-ingest/phs001119.v1/bmi.yaml"], base) == []
    # and its known-issue fingerprint names the study folder it is linted under
    assert _known_issues.cohort_relative(nested) == "ARIC-ingest/phs001119.v1/bmi.yaml"


def test_a_checkout_under_a_study_named_directory_still_reads_the_inner_study():
    """The outermost study folder is counted from priority_variables_transform/, never above."""
    p = Path("/w/OUTER-ingest/hv/priority_variables_transform/MESA-ingest/sub/phs000209.v13/a.yaml")
    assert _paths.cohort_of_path(p) == "MESA"
    assert _known_issues.cohort_relative(p) == "MESA-ingest/sub/phs000209.v13/a.yaml"
    # no transform component and no root: the top is unknown, the innermost folder is the reading
    assert _paths.cohort_of_path(Path("/w/OUTER-ingest/x/MESA-ingest/a.yaml")) == "MESA"


def _detect_failing(tmp_path: Path, hv_root: Path, changed: list[str]):
    """The workflow's Detect step against the tree at ``hv_root``; returns (process, output)."""
    from test_ci_coverage import _FAKE_GIT, _detect_run, _posix_bash  # noqa: PLC0415
    bash = _posix_bash(tmp_path)
    script = tmp_path / "detect.sh"
    script.write_text(_FAKE_GIT + _detect_run().replace(
        "${{ github.event.pull_request.base.sha }}", "base"), encoding="utf-8", newline="\n")
    out = tmp_path / "github_output"
    out.write_text("", encoding="utf-8")
    env = dict(os.environ, GITHUB_OUTPUT=str(out), CHANGED_FILES=" ".join(changed),
               FAIL_PATHSPEC="", RENAMED_FILES="", HV_ROOT=str(hv_root),
               PATH=os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", ""))
    res = subprocess.run([bash, "-e", str(script)], cwd=REPO, env=env,
                         capture_output=True, text=True)
    return res, out.read_text(encoding="utf-8").strip()


def _changed_main(hv_root: Path, changed: list[str]) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
    env["HV_ROOT"] = str(hv_root)
    return subprocess.run([sys.executable, str(HVLINT / "changed_cohorts.py")],
                          input="\n".join(changed) + "\n", env=env, capture_output=True,
                          text=True)


@pytest.mark.parametrize("folder", ["ARIC-ingest", "phs001119.v1"])
def test_a_changed_study_folder_that_selects_no_yaml_fails_closed(tmp_path, folder):
    """Both folder forms: a changed study folder with nothing to lint must not narrow the run to
    a token that checks nothing and reports clean."""
    base = tmp_path / "hv" / "priority_variables_transform"
    (base / folder).mkdir(parents=True)
    (base / folder / "README.md").write_text("notes\n", encoding="utf-8")
    changed = [f"priority_variables_transform/{folder}/README.md"]
    res = _changed_main(base.parent, changed)
    assert res.returncode == 1, res.stdout
    assert res.stdout == ""
    assert f"priority_variables_transform/{folder}/ changed" in res.stderr
    assert "selects no YAML" in res.stderr
    # Control: once the folder holds a spec, the same change narrows to its token.
    (base / folder / "bmi.yaml").write_text("[]\n", encoding="utf-8")
    res = _changed_main(base.parent, changed)
    assert res.returncode == 0, res.stderr
    assert res.stdout.split() == [_paths.study_token(folder)]


def test_the_detect_step_fails_when_a_changed_folder_selects_nothing(tmp_path):
    base = tmp_path / "hv" / "priority_variables_transform"
    (base / "phs001119.v1").mkdir(parents=True)
    (base / "phs001119.v1" / "README.md").write_text("notes\n", encoding="utf-8")
    res, out = _detect_failing(tmp_path, base.parent,
                               ["priority_variables_transform/phs001119.v1/README.md"])
    assert res.returncode != 0
    assert "priority_variables_transform/phs001119.v1/ changed" in res.stderr
    assert "cohort=" not in out


def test_a_changed_yaml_its_token_does_not_select_fails_closed(tmp_path, monkeypatch):
    """The guard holds whatever the recogniser does next: a discovery that drops a changed file
    from its study's selection fails the Detect step instead of linting the rest of the study."""
    base = _nested(tmp_path)
    nested = base / "ARIC-ingest" / "phs001119.v1" / "bmi.yaml"
    real = _paths.spec_files
    monkeypatch.setattr(_paths, "spec_files",
                        lambda *a, **k: [f for f in real(*a, **k) if f != nested])
    errors = changed_cohorts.unselected(
        ["priority_variables_transform/ARIC-ingest/phs001119.v1/bmi.yaml",
         "priority_variables_transform/ARIC-ingest/visit.yaml"], base)
    assert errors == ["priority_variables_transform/ARIC-ingest/phs001119.v1/bmi.yaml changed, "
                      "but --cohort ARIC does not select it, so HV-Lint would not read it"]


def test_a_deleted_study_folder_is_left_to_the_phases(tmp_path):
    """A folder the diff removed has no files to select; the phases fail a token with no folder."""
    base = _tree(tmp_path / "hv", "ARIC-ingest")
    assert changed_cohorts.unselected(["priority_variables_transform/MESA-ingest/hdl.yaml"],
                                      base) == []
