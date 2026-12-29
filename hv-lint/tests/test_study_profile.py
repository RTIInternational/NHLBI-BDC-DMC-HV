"""Phase 6 rule 6.8, the study-profile files of a ``phs######.v#`` study folder: the valid
fixture passes, every refusal fires on its own fixture and on nothing else, absent files are fine,
and a finding's fingerprint is the row's content, not its line number.

fixtures/study_profile/valid/ is a transform directory holding one CFS-shaped study folder
(phs000284.v2: visits 1, 1.5, 2, 3 and 5 of pht001902.v1's ``visit`` variable, metadata only, with
invented confirmations). Each fixtures/study_profile/e_*/ is an OVERLAY on it, as in
study_guide_VT/tools/test_check_guides.py: its files replace valid/'s, ``DELETE`` lists files to
remove, ``REPLACE`` holds one edit per line (``<file> ==> <old text> ==> <new text>``) and
``EXPECT`` lists the 6.8 messages the overlay must produce -- exactly those, so a fixture also
proves the other refusals stay quiet. fixtures/study_profile/_schema/columns.tsv is the guide's
Cohort Tables / Cohort Visits column dictionary (HV #1034), which the shipped guide may not hold
yet.

Run: python -m pytest hv-lint/tests/test_study_profile.py
"""

import json
import shutil
import sys
from pathlib import Path

import pytest

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT))
sys.path.insert(0, str(HVLINT / "phase-6"))

import _cohorts  # noqa: E402
import run_phase6  # noqa: E402
import validate_study_profile as P  # noqa: E402

FIXTURES = HVLINT / "tests" / "fixtures" / "study_profile"
BROKEN = sorted(p for p in FIXTURES.glob("e_*") if p.is_dir())
CONTROL_FILES = {"EXPECT", "DELETE", "REPLACE"}
REAL_SCHEMA = HVLINT.parent / "study_guide_VT" / "_schema" / "columns.tsv"
CFS = "phs000284.v2"


def make_tree(root: Path, overlay: Path | None = None, *, schema: bool = True) -> Path:
    """An HV root: the valid transform directory (plus ``overlay``) and a guide directory whose
    ``_schema/columns.tsv`` defines the Cohort Tables and Cohort Visits columns."""
    transform = root / "priority_variables_transform"
    shutil.copytree(FIXTURES / "valid", transform)
    schema_dir = root / "study_guide_VT" / "_schema"
    schema_dir.mkdir(parents=True)
    if schema:
        shutil.copyfile(FIXTURES / "_schema" / "columns.tsv", schema_dir / "columns.tsv")
    if overlay is not None:
        for src in overlay.rglob("*"):
            rel = src.relative_to(overlay)
            if src.is_file() and rel.name not in CONTROL_FILES:
                (transform / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, transform / rel)
        if (overlay / "DELETE").exists():
            for name in (overlay / "DELETE").read_text(encoding="utf-8").split():
                (transform / name).unlink()
        if (overlay / "REPLACE").exists():
            for line in (overlay / "REPLACE").read_text(encoding="utf-8").splitlines():
                name, before, after = line.split(" ==> ")
                target = transform / name
                text = target.read_text(encoding="utf-8")
                assert text.count(before) == 1, (overlay.name, name, before)
                target.write_text(text.replace(before, after), encoding="utf-8", newline="\n")
    return root


def run(monkeypatch, root: Path, *args: str) -> tuple[int, list[dict]]:
    """``main`` on ``root``; its exit code and every finding it reports (known-issue dump)."""
    dump = root / "dump.jsonl"
    dump.unlink(missing_ok=True)
    monkeypatch.setenv("HV_ROOT", str(root))
    monkeypatch.setenv("HVLINT_DUMP_FINDINGS", str(dump))
    rc = P.main(["--guides-dir", str(root / "study_guide_VT"), *args])
    rows = [json.loads(x) for x in dump.read_text(encoding="utf-8").splitlines()]
    return rc, rows


def messages(rows: list[dict]) -> list[str]:
    return sorted(r["message"] for r in rows if r["check"] == "6.8")


def test_the_valid_cfs_folder_passes(tmp_path, monkeypatch, capsys):
    rc, rows = run(monkeypatch, make_tree(tmp_path))
    out = capsys.readouterr().out
    assert rc == 0, out
    assert rows == []
    assert "Folders with profile: 1" in out and "Profile files read:   2" in out


@pytest.mark.parametrize("overlay", BROKEN, ids=lambda p: p.name)
def test_each_refusal_fires_on_its_fixture_and_nothing_else(tmp_path, monkeypatch, overlay):
    expect = sorted(overlay.joinpath("EXPECT").read_text(encoding="utf-8").splitlines())
    rc, rows = run(monkeypatch, make_tree(tmp_path, overlay))
    assert rc == 1
    assert messages(rows) == expect
    assert all(r["severity"] == "ERROR" for r in rows if r["check"] == "6.8")


def test_every_refusal_of_the_spec_has_a_fixture():
    assert {p.name for p in BROKEN} >= {
        "e_missing_column", "e_version_mismatch", "e_cohort_mismatch",
        "e_duplicate_visit_label", "e_confirmed_unknown_column", "e_confirmed_blank_cell",
        "e_confirmed_without_by", "e_confirmed_without_date", "e_ordinal_not_decimal",
        "e_duplicate_source_key", "e_home_table_unknown"}


# -- absent files ------------------------------------------------------------------------------

@pytest.mark.parametrize("delete", [(P.TABLES_FILE, P.VISITS_FILE), (P.VISITS_FILE,)])
def test_absent_files_are_fine(tmp_path, monkeypatch, capsys, delete):
    root = make_tree(tmp_path)
    for name in delete:
        (root / "priority_variables_transform" / CFS / name).unlink()
    rc, rows = run(monkeypatch, root)
    assert rc == 0, capsys.readouterr().out
    assert rows == []


def test_a_guide_without_the_cohort_files_did_not_run_only_where_a_profile_exists(
        tmp_path, monkeypatch, capsys):
    """The column dictionary is the guide's: with no Cohort Tables / Cohort Visits columns in it
    (a guide from before they existed) a profile file cannot be checked, which is a check that
    did not run, never a pass. A folder with no profile file needs no dictionary."""
    root = make_tree(tmp_path, schema=False)
    rc, rows = run(monkeypatch, root)
    out = capsys.readouterr().out
    assert rc == 1
    assert messages(rows) == [
        ("the study guide's _schema/columns.tsv defines no 'Cohort Tables.tsv' columns, so 6.8 "
         "DID NOT RUN on study-profile-tables.tsv"),
        ("the study guide's _schema/columns.tsv defines no 'Cohort Visits.tsv' columns, so 6.8 "
         "DID NOT RUN on study-profile-visits.tsv")]
    assert "2 check(s) did not run" in out
    for name in (P.TABLES_FILE, P.VISITS_FILE):
        (root / "priority_variables_transform" / CFS / name).unlink()
    rc, rows = run(monkeypatch, root)
    assert rc == 0 and rows == []


def test_an_unreadable_profile_file_did_not_run(tmp_path, monkeypatch, capsys):
    root = make_tree(tmp_path)
    (root / "priority_variables_transform" / CFS / P.TABLES_FILE).write_bytes(b"cohort\t\xff\n")
    rc, rows = run(monkeypatch, root)
    assert rc == 1
    got = messages(rows)
    assert len(got) == 1 and got[0].startswith(
        "Could not read study-profile-tables.tsv, so 6.8 did not check it: UnicodeDecodeError")
    assert "1 check(s) did not run" in capsys.readouterr().out


# -- the folder --------------------------------------------------------------------------------

def test_a_row_naming_another_cohort_than_its_release_is_refused(tmp_path, monkeypatch):
    """A release the cache manifest names (phs001119.v1 -> SPIROMICS) fixes the cohort every row
    must name, in any spelling ``_cohorts.same_cohort`` folds."""
    # Another test in this process may have left a run cache directory set (Phase 6 takes no
    # --cache-dir), which would hide the committed cache manifest this test resolves through.
    monkeypatch.setattr(_cohorts, "_run_cache_dir", None)
    root = make_tree(tmp_path)
    transform = root / "priority_variables_transform"
    spiro = transform / "phs001119.v1"
    (transform / CFS).rename(spiro)
    for path in spiro.glob("*.tsv"):
        path.write_text(path.read_text(encoding="utf-8").replace(CFS, "phs001119.v1"),
                        encoding="utf-8", newline="\n")
    rc, rows = run(monkeypatch, root)
    assert rc == 1
    got = messages(rows)
    assert len(got) == 10
    assert ("row 2 (table 'pht001899.v2'): cohort 'CFS' does not match the folder: the folder's "
            "release 'phs001119.v1' is cohort 'SPIROMICS'") in got
    for path in spiro.glob("*.tsv"):
        lines = path.read_text(encoding="utf-8").splitlines()
        cased = [lines[0]] + [("spiromics" if i % 2 else "SPIROMICS") + line[len("CFS"):]
                              for i, line in enumerate(lines[1:])]
        path.write_text("\n".join(cased) + "\n", encoding="utf-8", newline="\n")
    rc, rows = run(monkeypatch, root)
    assert rc == 0 and rows == []


def test_a_profile_in_a_cohort_named_folder_is_refused(tmp_path, monkeypatch):
    root = make_tree(tmp_path)
    cfs = root / "priority_variables_transform" / CFS
    cohort_dir = root / "priority_variables_transform" / "CFS-ingest"
    cohort_dir.mkdir()
    shutil.copyfile(cfs / P.TABLES_FILE, cohort_dir / P.TABLES_FILE)
    rc, rows = run(monkeypatch, root)
    assert rc == 1
    assert messages(rows) == [
        ("study-profile-tables.tsv is in 'CFS-ingest/', a folder named by cohort, where nothing "
         "reads it: a study profile is read only at the top of a phs######.v# folder")]
    assert [r["file"] for r in rows if r["check"] == "6.8"] == [
        "CFS-ingest/study-profile-tables.tsv"]


def test_a_named_cohort_reads_only_its_own_folder(tmp_path, monkeypatch, capsys):
    root = make_tree(tmp_path, FIXTURES / "e_duplicate_visit_label")
    other = root / "priority_variables_transform" / "phs001119.v1"
    other.mkdir()
    rc, rows = run(monkeypatch, root, "--cohort", "phs001119.v1")
    assert rc == 0, capsys.readouterr().out
    assert rows == []
    rc, rows = run(monkeypatch, root, "--cohort", CFS)
    assert rc == 1 and len(messages(rows)) == 1


def test_a_named_cohort_with_no_folder_did_not_run(tmp_path, monkeypatch, capsys):
    rc, rows = run(monkeypatch, make_tree(tmp_path), "--cohort", "phs000999.v1")
    assert rc == 1
    assert messages(rows) == [
        "No study folder for cohort 'phs000999.v1', so 6.8 DID NOT RUN for it"]


def test_home_table_matches_a_table_stated_without_its_version():
    assert P._same_table("pht001902", "pht001902.v1")
    assert P._same_table("pht001902.v1", "pht001902")
    assert not P._same_table("pht001902.v2", "pht001902.v1")
    assert not P._same_table("pht001903", "pht001902.v1")



def _visits_path(root: Path) -> Path:
    return next(root.rglob(P.VISITS_FILE))


def test_one_code_under_two_home_tables_is_two_visits(tmp_path, monkeypatch, capsys):
    """A bare code is a code of its home table's key column (MESA: visit 3 of two tables)."""
    root = make_tree(tmp_path)
    path = _visits_path(root)
    text = path.read_text(encoding="utf-8")
    assert text.count("CFS GCRC Lab Visit") == 1
    lines = text.splitlines()
    i = next(n for n, line in enumerate(lines) if line.split("\t")[2] == "CFS GCRC Lab Visit")
    cells = lines[i].split("\t")
    header = lines[0].split("\t")
    cells[header.index("home_table")] = "pht001903.v1"
    cells[header.index("source_key")] = "3"
    lines[i] = "\t".join(cells)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    rc, rows = run(monkeypatch, root)
    assert rc == 0, capsys.readouterr().out
    assert messages(rows) == []


def test_source_keys_compare_in_canonical_form(tmp_path, monkeypatch):
    root = make_tree(tmp_path)
    path = _visits_path(root)
    lines = path.read_text(encoding="utf-8").splitlines()
    header = lines[0].split("\t")
    for n, key in ((1, "A=1;B=2"), (2, "A=1; B = 2")):
        cells = lines[n].split("\t")
        cells[header.index("source_key")] = key
        lines[n] = "\t".join(cells)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    rc, rows = run(monkeypatch, root)
    assert rc == 1
    expected = ("source_key 'A=1; B=2' appears on 2 rows of home_table 'pht001902' "
                "(row 2, row 3); it must be unique per home table")
    assert messages(rows) == [expected]


def test_canonical_source_key_matches_the_pipeline():
    assert P.canonical_source_key(" 1.5 ") == "1.5"
    assert P.canonical_source_key("A=1;B = 2") == "A=1; B=2"
    assert P.canonical_source_key("A=1; B=2;") == "A=1; B=2"
    assert P.canonical_source_key("") == ""

# -- fingerprints ------------------------------------------------------------------------------

def test_fingerprint_names_the_row_by_content_not_by_line(tmp_path, monkeypatch):
    """Inserting a row above a finding moves its line number; its known-issue fingerprint (A7)
    must not move, or every edit to the file would make an entry stale."""
    overlay = FIXTURES / "e_ordinal_not_decimal"
    rc, before = run(monkeypatch, make_tree(tmp_path / "a", overlay))
    assert rc == 1
    root = make_tree(tmp_path / "b", overlay)
    visits = root / "priority_variables_transform" / CFS / P.VISITS_FILE
    lines = visits.read_text(encoding="utf-8").splitlines()
    extra = lines[1].replace("CFS Baseline Visit", "CFS Screening").replace("\t1\t", "\t0\t", 1)
    extra = extra.replace("code 1\t1\t", "code 0\t0\t")
    visits.write_text("\n".join([lines[0], extra, *lines[1:]]) + "\n", encoding="utf-8",
                      newline="\n")
    rc, after = run(monkeypatch, root)
    assert rc == 1
    b = [r for r in before if r["check"] == "6.8"]
    a = [r for r in after if r["check"] == "6.8"]
    assert len(b) == len(a) == 1
    assert "row 3 " in b[0]["message"] and "row 4 " in a[0]["message"]
    assert b[0]["key"] == a[0]["key"]
    assert b[0]["key"] == (f"{CFS}/study-profile-visits.tsv | file | row # (visit_label "
                           f"'CFS Pilot Study'): ordinal '1,5' is not a whole number or decimal")


# -- wiring and the shipped tree ---------------------------------------------------------------

def test_phase_6_runs_the_study_profile_component():
    comp = run_phase6.COMPONENTS["study-profile"]
    assert comp["script"] == HVLINT / "phase-6" / "validate_study_profile.py"
    assert comp["script"].is_file()


def test_the_schema_fixture_is_the_guides_own_columns_when_the_guide_has_them():
    """The fixture's column dictionary is the guide's Cohort Tables / Cohort Visits rows (HV
    #1034); once the shipped guide defines them, the two must agree."""
    real = P.load_guide_columns(REAL_SCHEMA.parent.parent)
    if not real:
        pytest.skip("the shipped study guide defines no Cohort Tables / Cohort Visits columns yet")
    assert real == P.load_guide_columns(FIXTURES)


def test_the_shipped_tree_has_no_profile_file_and_passes(monkeypatch, capsys):
    """No study folder ships a profile file yet, so 6.8 adds nothing to any cohort's result."""
    monkeypatch.setenv("HV_ROOT", str(HVLINT.parent))
    assert P.main([]) == 0
    out = capsys.readouterr().out
    assert "Profile files read:   0" in out and "Findings:             None" in out
