"""Tests for check_guides.py: every ERROR check fires on its fixture, and the valid fixture passes.

    python -m pytest -q study_guide_VT/tools/

fixtures/valid/ is a complete, minimal guide directory. Each fixtures/e_*/ is an OVERLAY on it: the
files it holds replace valid/'s, `DELETE` lists files to remove, `ARGS` adds checker arguments,
`baseline_ids.txt` is passed as --baseline-ids, and `EXPECT` names the one ERROR code the overlay
must produce -- and no other, so a fixture also proves the check does not misfire elsewhere.
Each fixtures/ok_*/ is an overlay of the same kind that must pass with no ERROR: a valid shape a check
must not reject.
All fixtures run against fixtures/bdchm-mini.yaml and the real _schema/, offline.
"""
from __future__ import annotations

import shlex
import shutil
import sys
import urllib.error
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import build_generated as bg
import check_guides as cg

FIXTURES = TOOLS / "fixtures"
SCHEMA = TOOLS.parent / "_schema"
MINI = FIXTURES / "bdchm-mini.yaml"
BROKEN = sorted(p for p in FIXTURES.glob("e_*") if p.is_dir())
PASSING = sorted(p for p in FIXTURES.glob("ok_*") if p.is_dir())
# REPLACE: one edit per line, "<file relative to the guide> ==> <old text> ==> <new text>" (tabs allowed in
# the texts), applied after the copy. A fixture that needs one changed cell of a large file (the schema)
# edits it instead of copying it, so it cannot go stale when the rest of that file changes.
CONTROL_FILES = {"EXPECT", "DELETE", "ARGS", "baseline_ids.txt", "REPLACE"}


def make_guide(tmp_path: Path, overlay: Path | None = None) -> tuple[Path, list[str]]:
    guide = tmp_path / "guide"
    shutil.copytree(FIXTURES / "valid", guide)
    shutil.copytree(SCHEMA, guide / "_schema")
    args = ["--guides", str(guide)]
    if overlay:
        for src in overlay.rglob("*"):
            rel = src.relative_to(overlay)
            if src.is_file() and rel.name not in CONTROL_FILES:
                (guide / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, guide / rel)
        if (overlay / "DELETE").exists():
            for name in (overlay / "DELETE").read_text().split():
                (guide / name).unlink()
        if (overlay / "REPLACE").exists():
            for line in (overlay / "REPLACE").read_text(encoding="utf-8").splitlines():
                name, before, after = line.split(" ==> ")
                target = guide / name
                text = target.read_text(encoding="utf-8")
                assert text.count(before) == 1, (overlay.name, name, before)
                target.write_text(text.replace(before, after), encoding="utf-8")
        if (overlay / "ARGS").exists():
            args += shlex.split((overlay / "ARGS").read_text())
        if (overlay / "baseline_ids.txt").exists():
            args += ["--baseline-ids", str(overlay / "baseline_ids.txt")]
    if "--bdchm-path" not in args:
        args += ["--bdchm-path", str(MINI)]
    return guide, args


def run(args: list[str], capsys) -> tuple[int, str]:
    rc = cg.main(args)
    return rc, capsys.readouterr().out


def codes(out: str, severity: str) -> set[str]:
    return {ln.split()[1] for ln in out.splitlines() if ln.startswith(severity + " ")}


def test_valid_fixture_passes(tmp_path, capsys):
    _, args = make_guide(tmp_path)
    rc, out = run(args, capsys)
    assert rc == 0, out
    assert codes(out, "ERROR") == set()


def test_valid_fixture_reports_each_warning(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    _, out = run(args + ["--gaps-out", str(tmp_path / "gaps.tsv")], capsys)
    assert codes(out, "WARN") == {"W-DRIFT", "W-LEGACY", "W-EXAMPLES", "W-PREFIX", "W-HMGAP"}, out
    assert not (guide / "_generated" / "hm_gaps.tsv").exists()
    gaps = (tmp_path / "gaps.tsv").read_text().splitlines()
    assert gaps[0].startswith("where\tconcept_id\tcurie")
    assert any("ATC:C09A" in g and "DrugExposureConceptEnum" in g for g in gaps)
    assert any("OMOP:3024561" in g and "MeasurementObservationTypeEnum" in g for g in gaps)


@pytest.mark.parametrize("fixture", BROKEN, ids=[p.name for p in BROKEN])
def test_broken_fixture_fires_exactly_its_check(fixture, tmp_path, capsys):
    expected = (fixture / "EXPECT").read_text().strip()
    _, args = make_guide(tmp_path, fixture)
    rc, out = run(args, capsys)
    assert rc == 1, out
    assert codes(out, "ERROR") == {expected}, out


@pytest.mark.parametrize("fixture", PASSING, ids=[p.name for p in PASSING])
def test_passing_fixture_has_no_error(fixture, tmp_path, capsys):
    _, args = make_guide(tmp_path, fixture)
    rc, out = run(args, capsys)
    assert rc == 0 and codes(out, "ERROR") == set(), out


def test_every_error_check_has_a_fixture():
    covered = {(p / "EXPECT").read_text().strip() for p in BROKEN}
    assert covered == set(cg.ERROR_CHECKS), set(cg.ERROR_CHECKS) ^ covered


def test_long_rule_warns(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    rules = guide / "Rules.tsv"
    rules.write_text(rules.read_text().replace("writes no row.", "writes no row." + " Padding words." * 40))
    rc, out = run(args, capsys)
    assert rc == 0 and "W-LONG" in codes(out, "WARN"), out


def test_ref_override_warns(tmp_path, capsys):
    guide, _ = make_guide(tmp_path)
    args = ["--guides", str(guide), "--bdchm-ref", "v9.9.9-does-not-exist"]
    _, out = run(args, capsys)
    assert "W-REF" in codes(out, "WARN")
    assert "E-BDCHM" in codes(out, "ERROR")  # a ref that cannot be fetched fails closed


def test_emit_ids(tmp_path, capsys):
    guide, _ = make_guide(tmp_path)
    rc, out = run(["--emit-ids", "--guides", str(guide)], capsys)
    ids = out.split()
    assert rc == 0 and "atrial_fibrillation" in ids and "atrial_fib_old" in ids and ids == sorted(ids)


def test_ucum_plausible():
    for ok in ["mg/dL", "mm[Hg]", "{beats}/min", "{#}/wk", "10*3/uL", "%", "kg/m2", "pg/{cell}", "{USD}"]:
        assert cg.ucum_plausible(ok), ok
    for bad in ["mg per dL", "mm[Hg", "{a{b}}", "", "mg/dL)"]:
        assert not cg.ucum_plausible(bad), bad


def test_prefixes_cover_v1_usage():
    _, prefixes = cg.load_schema(SCHEMA)
    for curie in ["MONDO:0004981", "HP:0001653", "OBA:2050068", "OBA:VT0000180", "CMO:0000009", "EFO:0009188", "OMOP:3046965",
                  "ATC:C09A", "ATC:C09BA", "RxCUI:36567", "NDFRT:N0000175415", "VANDF:CV150", "ICD10CM:I25.10",
                  "ICD10CM:R99", "NCBITaxon:9606", "rxnorm:36567"]:
        assert cg.curie_problem(curie, prefixes) is None, curie
    assert {p for p, r in prefixes.items() if r["status"] == "advisory"} == {"ATC", "RxCUI", "NDFRT", "VANDF"}


def test_real_bdchm_builds_seven_classes():
    """Network: the pinned BDC-HM parses and yields every guide class. Skipped offline."""
    ref = bg.read_manifest(bg.GUIDES_DIR)["bdchm_ref"]
    try:
        model = bg.load_model(ref)
    except urllib.error.HTTPError:
        raise  # the pinned ref does not resolve: a failure, not an offline skip
    except (urllib.error.URLError, OSError) as exc:
        pytest.skip(f"BDC-HM not reachable: {exc}")
    text = bg.build(model, ref)["bdchm_slots.tsv"]
    classes = {ln.split("\t")[0] for ln in text.splitlines()[1:]}
    assert set(bg.GUIDE_CLASSES) <= classes and {"Quantity", "Context", "Activity", "CauseOfDeath"} <= classes
    assert model.resolve_path("MeasurementObservation", "context.activity.activity_type")["range"] == "ActivityTypeEnum"
    assert not model.enum_accepts("DrugExposureConceptEnum", "ATC:C09A")
    assert model.enum_accepts("ConditionConceptEnum", "MONDO:0004981")


def test_no_default_warns(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    codes_tsv = guide / "Codes.tsv"
    codes_tsv.write_text(codes_tsv.read_text().replace(
        "glucose_blood\tOMOP:3004249\tobservation_type\t\tyes", "glucose_blood\tOMOP:3004249\tobservation_type\t\tno"))
    rc, out = run(args, capsys)
    assert rc == 0 and "W-NODEFAULT" in codes(out, "WARN"), out


def test_missing_rules_files_fail(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    (guide / "Rules.tsv").unlink()
    (guide / "Cohort Rules.tsv").unlink()
    rc, out = run(args, capsys)
    assert rc == 1 and "E-FILES" in codes(out, "ERROR")


def test_stale_reference_warns(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    rules = guide / "Rules.tsv"
    rules.write_text(rules.read_text().replace("writes no row.", "writes no row (Condition Metadata, rule 5)."))
    rc, out = run(args, capsys)
    assert rc == 0 and "W-STALEREF" in codes(out, "WARN"), out
    assert "Rules.tsv:2" in next(ln for ln in out.splitlines() if "W-STALEREF" in ln)


def test_drift_names_every_occurrence(tmp_path, capsys):
    _, args = make_guide(tmp_path)
    _, out = run(args, capsys)
    line = next(ln for ln in out.splitlines() if "W-DRIFT" in ln)
    assert "MeasurementObservation Concepts.tsv:2" in line and "Rules.tsv:3" in line, line
    assert "Use the generic blood code unless the variable says serum or plasma" in line, line


def test_allowed_failure_prints_the_column_description(tmp_path, capsys):
    _, args = make_guide(tmp_path, FIXTURES / "e_allowed_rule_slot_class")
    _, out = run(args, capsys)
    line = next(ln for ln in out.splitlines() if "E-ALLOWED" in ln)
    assert "Never Class.slot" in line and "re:" not in line, line


def test_column_test_list_and_slot_path_list_resolve(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    rules = guide / "Rules.tsv"
    rules.write_text(rules.read_text().replace("\tstatus_class=episodic\t", "\tstatus_class=episodic;status_class=permanent\t"))
    cohort = guide / "Cohort Rules.tsv"
    cohort.write_text(cohort.read_text().replace("\tCondition.condition_status\t",
                                                 "\tCondition.condition_status;Person.vital_status\t"))
    rc, out = run(args, capsys)
    assert rc == 0, out
    rules.write_text(rules.read_text().replace("status_class=permanent", "status_klass=permanent"))
    cohort.write_text(cohort.read_text().replace("Person.vital_status", "Person.vital_state"))
    rc, out = run(args, capsys)
    assert codes(out, "ERROR") == {"E-REF", "E-HM"}, out


def test_prefix_spelling_gap_note(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    drugs = guide / "DrugExposure Concepts.tsv"
    drugs.write_text(drugs.read_text().replace("rxnorm:36567", "RxCUI:36567"))
    rc, out = run(args + ["--gaps-out", str(tmp_path / "gaps.tsv")], capsys)
    assert rc == 0, out
    gaps = (tmp_path / "gaps.tsv").read_text().splitlines()
    assert any("RxCUI:36567" in g and g.endswith("prefix RxCUI; BDC-HM spells it rxnorm") for g in gaps), gaps
    assert any("ATC:C09A" in g and g.endswith("not a permissible value") for g in gaps), gaps


def test_other_ref_skips_generated_freshness(tmp_path, capsys, monkeypatch):
    """_generated/ is built from the pinned ref; checking another ref warns instead of comparing it."""
    guide, _ = make_guide(tmp_path)
    (guide / "_generated" / "bdchm_slots.tsv").write_text("stale\n")
    mini = bg.load_model(path=MINI)
    monkeypatch.setattr(cg.bg, "load_model", lambda *_, **__: mini)
    rc, out = run(["--guides", str(guide), "--bdchm-ref", "v9.9.9"], capsys)
    assert rc == 0 and "W-REF" in codes(out, "WARN") and "freshness not checked" in out, out
    rc, out = run(["--guides", str(guide), "--bdchm-ref", "fba4a521211baee71eeb62d24d2bdf951b87b47c"], capsys)
    assert "E-GENERATED" in codes(out, "ERROR"), out


def test_cohort_names_any_case_and_full_study_names():
    for text in ["ARIC exam 1", "in aric", "the Framingham Offspring", "Jackson Heart Study", "MULTI-ETHNIC STUDY",
                 "Women's Health Initiative", "Hispanic Community Health Study / Study of Latinos", "hchs/sol",
                 "Cardiovascular Health Study", "Coronary Artery Risk Development", "Lung Tissue Research Consortium"]:
        assert cg.COHORT_RE.search(text), text
    for text in ["cardiac output", "chest pain", "Whitney", "mesangial", "a cohort's own items"]:
        assert not cg.COHORT_RE.search(text), text


def test_short_row_is_padded_and_long_row_is_an_error(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    conv = guide / "Conversions.tsv"
    text = conv.read_text()
    full = "albumin_blood\t%\tmanual\t\t\t\t\n"
    assert full in text
    conv.write_text(text.replace(full, "albumin_blood\t%\tmanual\n"))
    rc, out = run(args, capsys)
    assert rc == 0 and "E-HEADER" not in out, out
    conv.write_text(text.replace(full, "albumin_blood\t%\tmanual\t\t\t\t\t\n"))
    rc, out = run(args, capsys)
    assert rc == 1 and codes(out, "ERROR") == {"E-HEADER"}, out


def test_factor_that_is_not_a_number_does_not_crash(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    conv = guide / "Conversions.tsv"
    text = conv.read_text()
    assert "\tmultiply\t18.016\t" in text
    conv.write_text(text.replace("\tmultiply\t18.016\t", "\tmultiply\tx18\t"))
    rc, out = run(args, capsys)
    assert rc == 1 and codes(out, "ERROR") == {"E-ALLOWED"}, out


def test_slot_missing_from_bdchm_is_an_error_not_a_crash(tmp_path, capsys):
    """A pin move that drops a concept slot is reported, never a KeyError."""
    _guide, args = make_guide(tmp_path)
    moved = tmp_path / "bdchm-moved.yaml"
    moved.write_text(MINI.read_text().replace(
        "      condition_concept: {range: ConditionConceptEnum, required: true}\n", ""))
    args[args.index("--bdchm-path") + 1] = str(moved)
    rc, out = run(args, capsys)
    assert rc == 1 and "E-HM" in codes(out, "ERROR") and "condition_concept" in out, out


def test_context_activity_test_must_be_an_activity_key(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    rules = guide / "Rules.tsv"
    assert "\tstatus_class=episodic\t" in rules.read_text()
    rules.write_text(rules.read_text().replace("\tstatus_class=episodic\t", "\tcontext_activity=FASTING\t"))
    rc, out = run(args, capsys)
    assert rc == 0, out
    rules.write_text(rules.read_text().replace("context_activity=FASTING", "context_activity=FASTED"))
    rc, out = run(args, capsys)
    assert codes(out, "ERROR") == {"E-REF"} and "ActivityTypeEnum" in out, out


def test_emit_ids_on_a_missing_directory(tmp_path, capsys):
    rc = cg.main(["--emit-ids", "--guides", str(tmp_path / "absent")])
    out, err = capsys.readouterr()
    assert rc == 0 and out == "" and "does not exist" in err


def test_hmgap_names_the_local_schema_path(tmp_path, capsys):
    _, args = make_guide(tmp_path)
    _, out = run(args, capsys)
    line = next(ln for ln in out.splitlines() if "W-HMGAP" in ln)
    assert str(MINI) in line, line


def test_build_readme_names_the_ref_built(tmp_path, monkeypatch):
    guide, _ = make_guide(tmp_path)
    mini = bg.load_model(path=MINI)
    monkeypatch.setattr(bg, "load_model", lambda *_, **__: mini)
    bg.main(["--guides", str(guide), "--bdchm-ref", "v9.9.9"])
    assert "BDC-HM `v9.9.9`" in (guide / "_generated" / "README.md").read_text()
    bg.main(["--guides", str(guide)])
    assert "BDC-HM `fba4a521211baee71eeb62d24d2bdf951b87b47c`" in (guide / "_generated" / "README.md").read_text()


def test_prose_rule_citation_must_resolve(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    rules = guide / "Rules.tsv"
    lines = rules.read_text().splitlines()
    head = lines[0].split("\t")
    row = lines[1].split("\t")
    row[head.index("rule")] += " See P-NO-SUCH-RULE."
    rules.write_text("\n".join([lines[0], "\t".join(row)] + lines[2:]) + "\n")
    rc, out = run(args, capsys)
    assert rc == 1 and "cites rule 'P-NO-SUCH-RULE'" in out, out


@pytest.mark.parametrize("cited, bad", [
    ("P-NO-SUCH-RULE", True), ("CND-nope", True), ("MO-context-9", True), ("SDOH-x", True),
    ("P-MISSING", False), ("CND-condition_status-HISTORICAL", False),
    ("the P-R interval", False), ("MESA-style", False),
])
def test_prose_citation_families(tmp_path, capsys, cited, bad):
    guide, args = make_guide(tmp_path)
    rules = guide / "Rules.tsv"
    lines = rules.read_text().splitlines()
    head, row = lines[0].split("\t"), lines[1].split("\t")
    row[head.index("rule")] += f" See {cited}."
    rules.write_text("\n".join([lines[0], "\t".join(row)] + lines[2:]) + "\n")
    _, out = run(args, capsys)
    assert ("cites rule" in out) == bad, out


def test_rule_id_outside_families_is_an_error(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    rules = guide / "Rules.tsv"
    rules.write_text(rules.read_text().replace("CND-condition_status-HISTORICAL", "Condition-status-HISTORICAL", 1))
    rc, out = run(args, capsys)
    assert rc == 1 and "is not P-<TOPIC> or one of the families" in out, out


def test_non_utf8_file_is_reported_not_raised(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    p = guide / "Condition Concepts.tsv"
    p.write_bytes(p.read_bytes().replace(b"a", b"\xe9", 1))
    rc, out = run(args, capsys)
    assert rc == 1 and "E-FILES Condition Concepts.tsv: not UTF-8" in out, out


def test_applies_to_test_selecting_nothing_is_an_error(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    rules = guide / "Rules.tsv"
    rules.write_text(rules.read_text().replace("status_class=episodic", "output_file=no_such_file", 1))
    rc, out = run(args, capsys)
    assert rc == 1 and "selects no concept" in out, out


def test_malformed_schema_row_is_an_error(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    cols = guide / "_schema" / "columns.tsv"
    cols.write_text(cols.read_text().replace("Condition Concepts.tsv\tdescription\tyes", "Condition Concepts.tsv\tdescription\tYes", 1))
    rc, out = run(args, capsys)
    assert rc == 1 and "E-SCHEMA" in codes(out, "ERROR"), out


def test_dupcode_across_prefix_spellings(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    drugs = guide / "DrugExposure Concepts.tsv"
    curie = next(c for c in drugs.read_text().split() if c.startswith("rxnorm:"))
    drugs.write_text(drugs.read_text().replace(curie, "RxCUI:" + curie.split(":")[1], 1))
    codes_tsv = guide / "Codes.tsv"
    head = codes_tsv.read_text().splitlines()[0].split("\t")
    row = dict.fromkeys(head, "")
    cid = next(ln.split("\t")[0] for ln in drugs.read_text().splitlines()[1:] if "RxCUI:" in ln)
    row.update(concept_id=cid, curie=curie, role="alternate_concept", label="x", verified="legacy")
    codes_tsv.write_text(codes_tsv.read_text().rstrip("\n") + "\n" + "\t".join(row[h] for h in head) + "\n")
    rc, out = run(args, capsys)
    assert rc == 1 and "E-DUPCODE" in codes(out, "ERROR"), out


def test_branch_name_bdchm_ref_is_an_error(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    m = guide / "manifest.tsv"
    m.write_text(m.read_text().replace("fba4a521211baee71eeb62d24d2bdf951b87b47c", "main"))
    rc, out = run(args + ["--bdchm-path", str(MINI)], capsys)
    assert rc == 1 and "not a full 40-character commit SHA" in out, out


def test_unexpected_generated_file_is_an_error(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    (guide / "_generated" / "hm_gaps.tsv").write_text("x\n")
    rc, out = run(args, capsys)
    assert rc == 1 and "E-FILES _generated/hm_gaps.tsv" in out, out


@pytest.mark.parametrize("cell", ["   ", '"Quoted text"'])
def test_spaces_only_or_quoted_cell_is_an_error(tmp_path, capsys, cell):
    guide, args = make_guide(tmp_path)
    p = guide / "Condition Concepts.tsv"
    lines = p.read_text().splitlines()
    head, row = lines[0].split("\t"), lines[1].split("\t")
    row[head.index("vt_notes")] = cell
    p.write_text("\n".join([lines[0], "\t".join(row)] + lines[2:]) + "\n")
    rc, out = run(args, capsys)
    assert rc == 1 and "E-ALLOWED" in codes(out, "ERROR"), out


def test_cohort_name_joined_to_digit_or_underscore(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    p = guide / "Condition Concepts.tsv"
    lines = p.read_text().splitlines()
    head, row = lines[1 - 1].split("\t"), lines[1].split("\t")
    row[head.index("vt_notes")] = "Seen on ARIC_V1 forms."
    p.write_text("\n".join([lines[0], "\t".join(row)] + lines[2:]) + "\n")
    rc, out = run(args, capsys)
    assert rc == 1 and "E-COHORT" in codes(out, "ERROR"), out


@pytest.mark.parametrize("old, new", [("condition_status\tHISTORICAL", "no_such_slot\tHISTORICAL"),
                                      ("condition_status\tHISTORICAL", "condition_status\tNOT_A_KEY")])
def test_slot_example_must_resolve_in_bdchm(tmp_path, capsys, old, new):
    guide, args = make_guide(tmp_path)
    p = guide / "Slot Examples.tsv"
    p.write_text(p.read_text().replace(old, new))
    rc, out = run(args, capsys)
    assert rc == 1 and "E-HM Slot Examples.tsv:2" in out, out


def test_duplicate_slot_example_key_is_an_error(tmp_path, capsys):
    guide, args = make_guide(tmp_path)
    p = guide / "Slot Examples.tsv"
    lines = p.read_text().splitlines()
    p.write_text("\n".join(lines + [lines[1]]) + "\n")
    rc, out = run(args, capsys)
    assert rc == 1 and "E-ID Slot Examples.tsv:3" in out, out


def test_release_duplicate_names_both_rows_and_their_versions(tmp_path, capsys):
    _, args = make_guide(tmp_path, FIXTURES / "e_release_visit_blank_and_version")
    _, out = run(args, capsys)
    lines = [ln for ln in out.splitlines() if ln.startswith("ERROR ")]
    assert len(lines) == 1, out
    assert ("E-RELEASE Cohort Visits.tsv:3" in lines[0] and "Cohort Visits.tsv:2" in lines[0]
            and "phs000280.v8" in lines[0] and "blank" in lines[0]), lines


def test_exact_repeat_is_e_id_only_not_also_e_release(tmp_path, capsys):
    """Two rows with one cohort/dbgap_version/table are E-ID; E-RELEASE is for keys that differ only in spelling."""
    _, args = make_guide(tmp_path, FIXTURES / "e_release_table_spelling")
    guide = tmp_path / "guide"
    p = guide / "Cohort Tables.tsv"
    p.write_text(p.read_text().replace("\tpht000001\t", "\tpht000001.v1\t"))
    rc, out = run(args, capsys)
    assert rc == 1 and codes(out, "ERROR") == {"E-ID"}, out


def test_table_versions_that_differ_in_one_release_are_e_release(tmp_path, capsys):
    _, args = make_guide(tmp_path, FIXTURES / "e_release_table_spelling")
    p = tmp_path / "guide" / "Cohort Tables.tsv"
    p.write_text(p.read_text().replace("\tpht000001\t", "\tpht000001.v2\t"))
    rc, out = run(args, capsys)
    assert rc == 1 and codes(out, "ERROR") == {"E-RELEASE"}, out


def test_visit_reference_to_another_release_says_where_it_holds(tmp_path, capsys):
    _, args = make_guide(tmp_path, FIXTURES / "e_ref_cohort_tables_visit_release")
    _, out = run(args, capsys)
    line = next(ln for ln in out.splitlines() if "E-REF" in ln)
    assert "Cohort Tables.tsv:3" in line and "for phs000280.v9" in line and "only for phs000280.v8" in line, line


def test_versioned_home_table_must_match_the_release_version(tmp_path, capsys):
    """home_table pht000001.v2 does not resolve to a release whose table is pht000001.v1; an unversioned one does."""
    guide, args = make_guide(tmp_path)
    p = guide / "Cohort Visits.tsv"
    p.write_text(p.read_text().replace("\tpht000001.v1\t", "\tpht000001.v2\t"))
    rc, out = run(args, capsys)
    assert rc == 1 and codes(out, "ERROR") == {"E-REF"} and "home_table" in out, out
    p.write_text(p.read_text().replace("\tpht000001.v2\t", "\tpht000001\t"))
    rc, out = run(args, capsys)
    assert rc == 0, out


def test_answer_word_wider_than_its_rules_concept_list_is_an_error():
    """A row citing a rule scoped to a concept list must stay inside it; a selector-scoped rule
    ("status_class=episodic") is no concept list and is not compared."""
    concepts = {"fev1": None, "fvc": None}
    rule = {"rule_id": "MO-context-1", "class": "MeasurementObservation", "slot": "context.relative_timing",
            "applies_to": "fev1"}
    row = {"class": "MeasurementObservation", "slot": "context.relative_timing", "applies_to": "*"}
    assert "wider than rule MO-context-1" in cg.answer_word_outside_rule(row, rule, concepts)
    assert "wider" in cg.answer_word_outside_rule({**row, "applies_to": "fev1;fvc"}, rule, concepts)
    assert cg.answer_word_outside_rule({**row, "applies_to": "fev1"}, rule, concepts) is None
    selector = {**rule, "applies_to": "status_class=episodic"}
    assert cg.answer_word_outside_rule(row, selector, concepts) is None
    assert "slot" in cg.answer_word_outside_rule({**row, "slot": "body_position", "applies_to": "fev1"},
                                                 rule, concepts)


def test_answer_word_value_is_compared_as_an_enum_key():
    """A value name and the key it names are one value: MALE is SexEnum's OMOP:8507."""
    model = bg.load_model("", MINI)
    assert cg.enum_key(model, "SexEnum", "MALE") == cg.enum_key(model, "SexEnum", "OMOP:8507")
    assert cg.enum_key(model, "SexEnum", "FEMALE") != cg.enum_key(model, "SexEnum", "MALE")


def _real_answer_words(edit=lambda ln: ln) -> list[dict]:
    header, rows = cg.read_tsv(TOOLS.parent / "Answer Words.tsv")
    return [{**dict(zip(header, edit("\t".join(cells)).split("\t"))), "where": f"Answer Words.tsv:{n}"}
            for n, cells in rows]


def _append_word(row_start: str, word: str):
    def edit(ln: str) -> str:
        if not ln.startswith(row_start):
            return ln
        cells = ln.split("\t")
        cells[6] += f"|{word}"
        return "\t".join(cells)
    return edit


def _possible_to_present(ln: str) -> str:
    if "\tPRESENT\tdefinite|probable\t" in ln:
        return ln.replace("definite|probable", "definite|probable|possible")
    return ln.replace("\tUNKNOWN\tpossible|", "\tUNKNOWN\t")


@pytest.mark.parametrize("name, marked", [
    ("MESA_AncilMesaStressWave1", True),
    ("MESA_ancilmesalungvariant", True),
    ("MESA_AncilMesaExam3AbdominalAorticCT", True),
    ("MESA_AirNRExamMain", False),
    ("MESA_FamilyExamMain", False),
    ("vr_fxrev_2012_0_0746s", False),
    ("WHISE_Subject_Phenotypes", False),
    ("MESA_Cancil", False),
])
def test_table_name_word_matches_a_segment_start(name, marked):
    """"ancil" marks a table whose name has a segment starting with it, whatever the case, and never a
    segment that only contains it."""
    assert cg.table_name_matches("ancil", name) is marked


def test_table_name_segments():
    assert cg.table_name_segments("MESA_AncilMesaStressWave1") == ["mesa", "ancil", "mesa", "stress", "wave", "1"]
    assert cg.table_name_segments("MESA_AirNRExamMain") == ["mesa", "air", "nr", "exam", "main"]
    assert cg.table_name_segments("MESA_ancilmesalungvariant") == ["mesa", "ancilmesalungvariant"]


_TABLE_ROW = {"class": "*", "slot": "*", "applies_to": "*", "match": "table_name", "answer": "",
              "value": "ANCILLARY_STUDY", "words": "ancil", "rule_id": "P-VISITS-ANCILLARY"}


@pytest.mark.parametrize("change, said", [
    ({}, None),
    ({"match": "table_description", "words": "ancillary study|ancillary exam"}, None),
    ({"slot": "visit_category"}, "slot and applies_to must be *"),
    ({"applies_to": "fev1"}, "slot and applies_to must be *"),
    ({"value": "missing"}, "upper snake case"),
    ({"answer": "yes"}, "answer is for match=wording only"),
    ({"words": "ancil study"}, "segment starts"),
    ({"match": "label", "answer": "no", "value": "ABSENT", "words": "gone"}, "answer is for match=wording only"),
    ({"match": "wording", "answer": "yes", "value": "ABSENT", "words": "gone"}, None),
], ids=["table-name", "table-description", "slot", "applies-to", "value", "answer", "spaced-word",
        "label-answer", "wording-answer"])
def test_table_match_shape(change, said):
    problems = cg.table_match_problems({**_TABLE_ROW, **change})
    assert (problems == []) if said is None else any(said in p for p in problems), problems


def test_the_guides_table_rows_mark_the_ancillary_tables():
    """The guides' own table_name rows mark both spellings of the segment and nothing that only contains it."""
    rows = [r for r in _real_answer_words() if r["match"] == "table_name"]
    assert rows and all(cg.table_match_problems(r) == [] for r in rows)
    def marked(name):
        return any(cg.table_name_matches(w, name) for r in rows for w in r["words"].split("|"))
    assert marked("MESA_AncilMesaLungA1AT") and marked("MESA_ancilmesaurinesexhormone")
    assert not marked("MESA_FamilyExamMain")


def test_the_guides_answer_words_pass_the_answer_controls():
    assert cg.answer_word_problems(_real_answer_words(), set(cg.emit_ids(TOOLS.parent))) == []


@pytest.mark.parametrize("edit, said", [
    (_possible_to_present, "'Possible stroke' reads 'PRESENT'"),
    (_append_word("*\t*\t*\tlabel\t\tmissing", "no"), "bare answer word 'no'"),
    (_append_word("*\t*\t*\tlabel\t\tmissing", "no"), "'No' reads 'missing' for Condition.condition_status"),
    (_append_word("Condition\tcondition_status\t*\tlabel\t\tUNKNOWN", "yes"), "bare answer word 'yes'"),
    (_append_word("Condition\tcondition_status\t*\tlabel\t\tUNKNOWN", "yes"),
     "'Yes' reads 'UNKNOWN' for Condition.condition_status"),
    (_append_word("Procedure\tprocedure_status", "no"), "'No' reads 'UNKNOWN' for Procedure.procedure_status"),
    (lambda ln: ln.replace("|refused|unknown|", "|unknown|").replace("|not assessed|", "|not assessed|refused|"),
     "'Refused' reads 'missing'"),
    (lambda ln: ln.replace("\tFORMER_SMOKER\tformer|", "\tFORMER_SMOKER\tcurrent smoker|former|")
     .replace("\tCURRENT_SMOKER\tcurrent smoker|current\t", "\tCURRENT_SMOKER\tcurrent\t"),
     "'Current smoker' reads 'FORMER_SMOKER'"),
], ids=["possible-to-PRESENT", "no-in-missing", "no-in-missing-control", "yes-in-grade-UNKNOWN",
        "yes-in-grade-UNKNOWN-control", "no-in-procedure-UNKNOWN", "refused-to-missing", "smoker-to-FORMER"])
def test_answer_words_that_reverse_or_erase_an_answer_are_errors(edit, said):
    """Each edit passed every other check, and each turns an answer around: "Possible stroke" PRESENT,
    every No written as no row, every Yes UNKNOWN, a refusal dropped, a current smoker FORMER."""
    problems = cg.answer_word_problems(_real_answer_words(edit), set(cg.emit_ids(TOOLS.parent)))
    assert any(said in why for _, why in problems), problems
