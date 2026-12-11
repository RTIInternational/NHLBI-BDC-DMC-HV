"""Known-issue gate: did-not-run findings, the check-set guard, populated_from-dropped blocks
and filter-only phvs in the block identity.

Run: python -m pytest hv-lint/tests/test_known_issues_unrun.py
"""

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT))
sys.path.insert(0, str(HVLINT / "tests"))
import _e2e as E  # noqa: E402
import _known_issues as K  # noqa: E402


@dataclass
class F:
    file: str
    block: int
    check: str
    severity: str
    message: str


def _cond(value_phv: str, pht: str = "pht000012", flt: str | None = None) -> dict:
    cd: dict = {"populated_from": pht, "slot_derivations": {
        "associated_participant": {"expr": 'uuid5("P", str({phv00001558}) + ":FHS")'},
        "condition_status": {"populated_from": value_phv,
                             "value_mappings": {"0": "ABSENT", "1": "PRESENT"}}}}
    if flt:
        cd["filter_rows"] = flt
    return {"class_derivations": {"Condition": cd}}


def _rs(name: str | None, pht: str | None = "pht000001", cls: str = "ResearchStudy") -> dict:
    slots: dict = {"id": {"value": "phs000001"}}
    if name is not None:
        slots["name"] = {"value": name}
    cd: dict = {"slot_derivations": slots}
    if pht:
        cd["populated_from"] = pht
    return {"class_derivations": {cls: cd}}


@pytest.fixture
def tree(tmp_path, monkeypatch):
    d = tmp_path / "priority_variables_transform" / "FHS-ingest"
    d.mkdir(parents=True)
    spec = d / "afib.yaml"
    spec.write_text(yaml.safe_dump([_cond("phv00000001"), _cond("phv00000002")]),
                    encoding="utf-8")
    ki, bl = tmp_path / "ki.yaml", tmp_path / "bl.json"
    ki.write_text("", encoding="utf-8")
    monkeypatch.setenv("HVLINT_KNOWN_ISSUES", str(ki))
    monkeypatch.setenv("HVLINT_WARNING_BASELINE", str(bl))
    for v in ("HVLINT_PRUNE", "HVLINT_UPDATE_BASELINE", "HVLINT_RUN_ALL", K.STAGE_ENV,
              K.PRUNE_REMOVED_ENV):
        monkeypatch.delenv(v, raising=False)
    return {"spec": spec, "ki": ki, "bl": bl, "dir": d}


def _run(findings, t, checks=("1.0", "5.11"), **kw):
    return K.finalize(findings, checks=checks, scanned_files=sorted(t["dir"].glob("*.yaml")),
                      make_finding=F, **kw)


def _at(path, block=0, check="5.11", severity="ERROR", msg="a finding"):
    return F(str(path), block, check, severity, msg)


def _key(f: F) -> K.Key:
    ids = K.file_identities(yaml.safe_load(Path(f.file).read_text(encoding="utf-8")))
    block = ids[f.block] if f.block >= 0 else "file"
    return K.Key(f.check, K.cohort_relative(f.file), block, K.message_key(f.message))


def _list(t, *findings) -> None:
    t["ki"].write_text("".join(K.entry_line(_key(f), 882, "defect") + "\n" for f in findings),
                       encoding="utf-8")


# -- 1. a check that did not run is never silenced ------------------------------------------

def test_an_entry_cannot_silence_a_did_not_run_finding(tree):
    unrun = K.mark_unrun(_at(tree["spec"], 0, "1.0", msg="Failed to parse YAML: boom"))
    _list(tree, unrun)
    extra = _run([unrun], tree)
    assert unrun.severity == "ERROR" and "known issue" not in unrun.message
    named = [x for x in extra if x.check == "KI" and x.severity == "ERROR"]
    assert len(named) == 1
    assert "a did-not-run finding cannot be listed as a known issue" in named[0].message
    assert "#882" in named[0].message
    crit = [x for x in extra if x.severity == "CRITICAL"]
    assert len(crit) == 1 and "1 check(s) did not run: [1.0] FHS-ingest/afib.yaml" in \
        crit[0].message
    assert not [x for x in extra if "stale" in x.message]


def test_an_ordinary_listed_finding_is_still_silenced(tree):
    """Negative control: an entry still downgrades a finding that ran, with no CRITICAL."""
    f = _at(tree["spec"], 0)
    _list(tree, f)
    assert _run([f], tree) == []
    assert f.severity == "INFO" and "known issue #882" in f.message


@pytest.mark.parametrize("mode", ["prune", "update"])
@pytest.mark.parametrize("cause", ["unrun", "unkeyed"])
def test_no_rewrite_from_a_run_with_an_unrun_or_unkeyed_failure(tree, monkeypatch, mode, cause):
    stale = _at(tree["spec"], 1)
    _list(tree, stale)
    K.write_baseline({"5.11": {"FHS": ["FHS-ingest/afib.yaml | x | gone"]}})
    ki, bl = tree["ki"].read_text(encoding="utf-8"), tree["bl"].read_text(encoding="utf-8")
    bad = (K.mark_unrun(_at(tree["spec"], 0, "1.0", msg="Failed to parse YAML: boom"))
           if cause == "unrun" else F("hv-lint", -1, "3.0", "ERROR", "index missing"))
    monkeypatch.setenv("HVLINT_RUN_ALL", "1")
    stage = tree["dir"].parent.parent / "stage.jsonl"
    monkeypatch.setenv(K.STAGE_ENV, str(stage))
    extra = _run([bad], tree, mode=mode)
    refusal = [x for x in extra if f"refusing to {mode}" in x.message]
    assert len(refusal) == 1 and refusal[0].severity == "ERROR", [x.message for x in extra]
    assert ("did not run" if cause == "unrun" else "no fingerprint") in refusal[0].message
    assert tree["ki"].read_text(encoding="utf-8") == ki
    assert tree["bl"].read_text(encoding="utf-8") == bl
    if mode == "prune":
        assert K.apply_staged_prune(stage)[2], "the stage must carry the refusal"


def test_a_clean_prune_is_not_refused(tree, monkeypatch):
    """Negative control: with no unrun or unkeyed finding the prune still removes a stale entry."""
    _list(tree, _at(tree["spec"], 1))
    monkeypatch.setenv("HVLINT_RUN_ALL", "1")
    extra = _run([], tree, mode="prune")
    assert not [x for x in extra if "refusing" in x.message]
    assert K.load_entries() == []


def _phv_dedup(t, fail_on):
    return t.run("phase-2/check_phv_dedup.py", "--cohort", t.cohort, "--fail-on", fail_on)


def _crossref(t, fail_on):
    return t.run("phase-3/validate_dbgap_crossref.py", "--cohort", t.cohort, "--cache-dir",
                 str(E.CACHE), "--fail-on", fail_on)


def _structure(t, fail_on):
    return t.run("phase-1/validate_yaml_structure.py", "--cohort", t.cohort, "--fail-on",
                 fail_on)


@pytest.mark.parametrize("runner", [_structure, _phv_dedup, _crossref])
def test_a_listed_parse_failure_fails_every_component_at_critical(tmp_path, runner):
    """Through main(): the parse failure is listed as a known issue, and the run still fails at
    --fail-on critical, naming the entry."""
    t = E.Tree(tmp_path, "FHS")
    t.write("good.yaml", [_cond("phv00000001")])
    (t.dir / "broken.yaml").write_text("- x: [unclosed\n", encoding="utf-8")
    first = runner(t, "error")
    assert first.returncode == 1
    lines = [x for x in t.list_as_known(first, 882) if "broken.yaml" in x]
    assert lines, first.stdout[-3000:]
    t.ki.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res = runner(t, "critical")
    assert res.returncode == 1, res.stdout[-3000:]
    assert "check(s) did not run" in res.stdout
    assert "a did-not-run finding cannot be listed as a known issue" in res.stdout


def test_a_real_30_defect_is_not_marked_unrun(tmp_path):
    """Negative control through main(): a 3.0 joins type error is a real defect, so it fails at
    --fail-on error but not at critical, and no did-not-run CRITICAL is added."""
    t = E.Tree(tmp_path, "FHS")
    bad = _cond("phv00000001")
    bad["class_derivations"]["Condition"]["joins"] = "pht000001"
    t.write("joins.yaml", [bad])
    res = _crossref(t, "error")
    assert res.returncode == 1 and "joins is str" in res.stdout, res.stdout[-3000:]
    assert "did not run" not in res.stdout
    assert _crossref(t, "critical").returncode == 0


# -- 5. a finding outside the component's checks set --------------------------------------

def test_a_warning_outside_the_checks_set_is_an_error(tree):
    w = _at(tree["spec"], 0, "9.9", "WARNING", "a rule nobody declared")
    extra = _run([w], tree)
    assert len(extra) == 1 and extra[0].severity == "ERROR"
    assert "rule 9.9 reported a finding but is not in this component's checks set" in \
        extra[0].message


def test_a_listed_error_outside_the_checks_set_is_still_flagged(tree):
    """An entry for a rule the component does not declare could never go stale, so it would
    silence that ERROR for good: the guard counts the finding before the entry downgrades it."""
    e = _at(tree["spec"], 0, "9.9", "ERROR", "an undeclared rule's defect")
    _list(tree, e)
    extra = _run([e], tree)
    assert any("rule 9.9 reported a finding but is not in this component's checks set"
               in x.message for x in extra)


def test_a_warning_inside_the_checks_set_is_ratcheted_not_flagged(tree):
    w = _at(tree["spec"], 0, "5.11", "WARNING", "declared")
    extra = _run([w], tree)
    assert len(extra) == 1 and extra[0].check == "RATCHET" and "new WARNING" in extra[0].message


# -- 2. NO_BASELINE_RULES -------------------------------------------------------------------

def test_update_refuses_a_new_no_slot_derivations_row(tree, monkeypatch):
    w = _at(tree["spec"], 0, "2.4", "WARNING", "Condition has no slot_derivations")
    monkeypatch.setenv("HVLINT_RUN_ALL", "1")
    extra = _run([w], tree, checks=("2.4",), mode="update")
    assert [x for x in extra if "refusing to add a baseline row" in x.message]
    assert K.load_baseline() == {}


# -- 3. populated_from dropped is a fix, not a removal ---------------------------------------

def test_dropping_populated_from_on_a_literal_block_reads_as_fixed(tree):
    p = tree["dir"] / "researchstudy.yaml"
    p.write_text(yaml.safe_dump([_rs("Study A")]), encoding="utf-8")
    e = _at(p, 0, "5.11", msg="ResearchStudy missing required slot 'program'")
    _list(tree, e)
    p.write_text(yaml.safe_dump([_rs("Study A", pht=None)]), encoding="utf-8")
    extra = _run([], tree)
    assert len(extra) == 1 and "the issue is fixed here" in extra[0].message, \
        [x.message for x in extra]


def test_dropping_populated_from_on_a_nameless_block_with_an_ordinal_reads_as_fixed(tree):
    p = tree["dir"] / "researchstudy.yaml"
    p.write_text(yaml.safe_dump([_rs(None), _rs(None)]), encoding="utf-8")
    e = _at(p, 1, "5.11", msg="missing")
    assert _key(e).block == "ResearchStudy@pht000001:-#2"
    _list(tree, e)
    p.write_text(yaml.safe_dump([_rs(None, pht=None), _rs(None, pht=None)]), encoding="utf-8")
    extra = _run([], tree)
    assert len(extra) == 1 and "the issue is fixed here" in extra[0].message


@pytest.mark.parametrize("before,after,victim", [
    # one of two nameless blocks on two tables deleted
    ([_rs(None, cls="Participant", pht="pht000001"), _rs(None, cls="Participant",
                                                         pht="pht000002")],
     [_rs(None, cls="Participant", pht="pht000002")], 0),
    # one of two same-name blocks on different tables deleted
    ([_rs("Study A", pht="pht000001"), _rs("Study A", pht="pht000002")],
     [_rs("Study A", pht="pht000002")], 0),
    # a block repointed to a different table
    ([_rs("Study A", pht="pht000001")], [_rs("Study A", pht="pht000009")], 0),
], ids=["one-of-two-tables", "same-name-other-table", "repointed"])
def test_a_table_change_that_is_not_a_drop_reads_as_removed(tree, before, after, victim):
    p = tree["dir"] / "researchstudy.yaml"
    p.write_text(yaml.safe_dump(before), encoding="utf-8")
    _list(tree, _at(p, victim, "5.11", msg="missing"))
    p.write_text(yaml.safe_dump(after), encoding="utf-8")
    extra = _run([], tree)
    assert len(extra) == 1 and "block removed" in extra[0].message, [x.message for x in extra]
    assert "not a fix" in extra[0].message


# -- 4. filter-only phvs ---------------------------------------------------------------------

def test_adding_a_filter_to_a_block_that_does_not_collide_keeps_its_identity():
    plain = _cond("phv00000001")
    filtered = _cond("phv00000001", flt="str({phv00000077}) in ['0', '1']")
    assert K.file_identities([plain, _cond("phv00000002")]) == \
        K.file_identities([filtered, _cond("phv00000002")])
    assert K.block_identity(filtered) == "Condition@pht000012:phv00000001"


def test_a_phv_the_filter_shares_with_a_slot_stays_in_the_identity():
    both = _cond("phv00000001", flt="{phv00000001} != None")
    assert K.block_identity(both) == "Condition@pht000012:phv00000001"


def test_value_phvs_still_reads_filter_phvs():
    """1.14 evidence and value_phvs keep the filter's phvs; only the identity drops them."""
    filtered = _cond("phv00000001", flt="{phv00000077} == 1")
    assert K.value_phvs(filtered["class_derivations"]) == {"phv00000001", "phv00000077"}


def _two_filtered():
    return [_cond("phv00000001", flt="{phv00000071} == 1"),
            _cond("phv00000001", flt="{phv00000072} == 1")]


def test_blocks_that_differ_only_in_filter_phvs_stay_distinct():
    ids = K.file_identities(_two_filtered())
    assert ids == ["Condition@pht000012:phv00000001~filter:phv00000071",
                   "Condition@pht000012:phv00000001~filter:phv00000072"]
    assert K.file_identities(list(reversed(_two_filtered()))) == list(reversed(ids))


def test_a_colliding_block_with_no_filter_is_suffixed_too():
    ids = K.file_identities([_cond("phv00000001"), _two_filtered()[0]])
    assert ids == ["Condition@pht000012:phv00000001~filter:-",
                   "Condition@pht000012:phv00000001~filter:phv00000071"]


def test_collisions_with_no_filter_keep_their_ordinal():
    assert K.file_identities([_cond("phv00000001"), _cond("phv00000001")]) == [
        "Condition@pht000012:phv00000001", "Condition@pht000012:phv00000001#2"]


@pytest.mark.parametrize("keep", [0, 1])
def test_deleting_one_filtered_block_never_hands_its_entries_to_the_other(tree, keep):
    blocks = _two_filtered()
    tree["spec"].write_text(yaml.safe_dump(blocks), encoding="utf-8")
    gone = _at(tree["spec"], 1 - keep, msg="the deleted block's finding")
    _list(tree, gone)
    tree["spec"].write_text(yaml.safe_dump([blocks[keep]]), encoding="utf-8")
    survivor = _at(tree["spec"], 0, msg="the deleted block's finding")
    extra = _run([survivor], tree)
    assert survivor.severity == "ERROR", "the survivor must not inherit the entry"
    stale = [x for x in extra if "#882" in x.message]
    assert len(stale) == 1 and "block removed" in stale[0].message, [x.message for x in extra]


def test_deleting_an_unfiltered_block_does_not_hand_its_entries_to_a_filtered_one(tree):
    blocks = [_cond("phv00000001"), _two_filtered()[0]]
    tree["spec"].write_text(yaml.safe_dump(blocks), encoding="utf-8")
    _list(tree, _at(tree["spec"], 0, msg="m"))
    tree["spec"].write_text(yaml.safe_dump([blocks[1]]), encoding="utf-8")
    survivor = _at(tree["spec"], 0, msg="m")
    extra = _run([survivor], tree)
    assert survivor.severity == "ERROR"
    assert [x for x in extra if "#882" in x.message]


def test_finalize_matches_entries_by_the_filter_tie_break(tree):
    tree["spec"].write_text(yaml.safe_dump(_two_filtered()), encoding="utf-8")
    a, b = _at(tree["spec"], 0, msg="m"), _at(tree["spec"], 1, msg="m")
    _list(tree, b)
    assert _run([a, b], tree) == []
    assert b.severity == "INFO" and a.severity == "ERROR"


def test_dump_records_the_filter_identity(tree, tmp_path, monkeypatch):
    tree["spec"].write_text(yaml.safe_dump(_two_filtered()), encoding="utf-8")
    dump = tmp_path / "dump.jsonl"
    monkeypatch.setenv("HVLINT_DUMP_FINDINGS", str(dump))
    _run([_at(tree["spec"], 1, msg="m")], tree)
    rec = json.loads(dump.read_text(encoding="utf-8").splitlines()[0])
    assert re.search(r"~filter:phv00000072 \| m$", rec["key"])


def test_phv_dedup_reports_a_block_it_cannot_read(tmp_path):
    """A list-form slot_derivations (linkml-map loads it) is a block 2.8 cannot read: the run
    fails naming it, instead of reading it as a block with no PHVs."""
    t = E.Tree(tmp_path, "FHS")
    bad = {"class_derivations": {"Condition": {"populated_from": "pht000012", "slot_derivations": [
        {"name": "condition_status", "populated_from": "phv00000001"}]}}}
    t.write("good.yaml", [_cond("phv00000001"), bad])
    res = _phv_dedup(t, "critical")
    assert res.returncode == 1, res.stdout[-3000:]
    assert "block not checked: slot_derivations is list" in res.stdout, res.stdout[-3000:]
