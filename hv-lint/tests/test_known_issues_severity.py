"""Known-issue entries accept a severity (D4), entries are one line each, an ordinal entry whose
twin was deleted reads as removed, and an empty state file reads as empty.

Run: python -m pytest hv-lint/tests/test_known_issues_severity.py
"""

import json
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-3", "tests"):
    sys.path.insert(0, str(HVLINT / sub))
import _e2e as E  # noqa: E402
import _known_issues as K  # noqa: E402
import check_status_semantic as css  # noqa: E402
import silencing_summary as S  # noqa: E402
import validate_semantic as vs  # noqa: E402

PHV, PHT = "phv00000001", "pht000001"


@dataclass
class F:
    file: str
    block: int
    check: str
    severity: str
    message: str


def _status_block(phv: str = PHV) -> dict:
    return {"class_derivations": {"Condition": {"populated_from": PHT, "slot_derivations": {
        "condition_status": {"populated_from": phv,
                             "value_mappings": {"0": "ABSENT", "1": "PRESENT"}}}}}}


@pytest.fixture
def tree(tmp_path, monkeypatch):
    d = tmp_path / "priority_variables_transform" / "FHS-ingest"
    d.mkdir(parents=True)
    spec = d / "x.yaml"
    spec.write_text(yaml.safe_dump([_status_block()]), encoding="utf-8")
    ki, bl = tmp_path / "ki.yaml", tmp_path / "bl.json"
    ki.write_text("", encoding="utf-8")
    monkeypatch.setenv("HVLINT_KNOWN_ISSUES", str(ki))
    monkeypatch.setenv("HVLINT_WARNING_BASELINE", str(bl))
    return {"spec": spec, "ki": ki, "bl": bl, "dir": d}


def _39(spec: Path, dropped: int) -> F:
    """The real 3.9 finding for code '7' dropping ``dropped`` of 200 + dropped rows."""
    idx = vs.DetailIndex()
    idx.records[PHV] = vs.PhvDetail("X", PHT, "encoded value", None, "X", {})
    stats = {PHV: css.PhvStats(200 + dropped, {"0": 100, "1": 100, "7": dropped})}
    found = [f for f in vs.check_value_mappings_completeness(_status_block(), 0, str(spec), idx,
                                                             stats) if f.check == "3.9"]
    assert len(found) == 1
    f = found[0]
    return F(f.file, f.block, f.check, f.severity, f.message)


def _key(f: F) -> K.Key:
    ids = K.file_identities(yaml.safe_load(Path(f.file).read_text(encoding="utf-8")))
    return K.Key(f.check, K.cohort_relative(f.file), ids[f.block], K.message_key(f.message))


def _run(t, findings, **kw):
    return K.finalize(findings, checks={"3.9"}, scanned_files=[t["spec"]], make_finding=F, **kw)


# -- K1: an entry accepts a severity ---------------------------------------------------------

def test_a_warning_entry_does_not_silence_the_same_finding_escalated_to_error(tree):
    """The reviewer's repro: 3.9 is WARNING below half the slot and ERROR at half; the message
    key masks the counts, so both have one fingerprint. The WARNING entry must not silence the
    ERROR."""
    warn, err = _39(tree["spec"], 199), _39(tree["spec"], 200)
    assert (warn.severity, err.severity) == ("WARNING", "ERROR")
    assert _key(warn) == _key(err)
    tree["ki"].write_text(K.entry_line(_key(warn), 897, "pending", severity="WARNING") + "\n",
                          encoding="utf-8")

    extra = _run(tree, [err])
    assert err.severity == "ERROR" and "known issue" not in err.message
    assert [(x.check, x.severity) for x in extra] == [("KI", "ERROR")]
    assert "known issue #897 got worse: accepted WARNING, now ERROR" in extra[0].message
    assert "stale" not in extra[0].message
    assert "severity: ERROR" in extra[0].message          # the line to accept it, if intended

    # control: the WARNING it accepted still reads INFO, with no KI finding
    assert _run(tree, [warn]) == [] and warn.severity == "INFO"


def test_an_entry_without_severity_accepts_error_and_nothing_above(tree):
    err = _39(tree["spec"], 200)
    line = K.entry_line(_key(err), 897, "pending").replace(", severity: ERROR", "")
    assert "severity" not in line
    tree["ki"].write_text(line + "\n", encoding="utf-8")
    assert K.load_entries()[0].severity == "ERROR"
    crit = F(err.file, err.block, err.check, "CRITICAL", err.message)
    assert _run(tree, [err]) == [] and err.severity == "INFO"
    extra = _run(tree, [crit])
    assert crit.severity == "CRITICAL"
    assert [x.message.split(":")[0] for x in extra] == ["known issue #897 got worse"]


def test_an_entry_accepting_a_higher_severity_silences_a_lower_finding(tree):
    warn = _39(tree["spec"], 199)
    tree["ki"].write_text(K.entry_line(_key(warn), 897, "pending", severity="CRITICAL") + "\n",
                          encoding="utf-8")
    assert _run(tree, [warn]) == [] and warn.severity == "INFO"


def test_a_worse_warning_is_reported_once_not_also_by_the_ratchet(tree):
    warn = _39(tree["spec"], 199)
    tree["ki"].write_text(K.entry_line(_key(warn), 897, "pending", severity="INFO") + "\n",
                          encoding="utf-8")
    extra = _run(tree, [warn])
    assert warn.severity == "WARNING"
    assert [(x.check, x.message.split(":")[0]) for x in extra] == [
        ("KI", "known issue #897 got worse")]


def test_prune_refuses_beside_a_worse_known_issue(tree, monkeypatch):
    err = _39(tree["spec"], 200)
    tree["ki"].write_text(K.entry_line(_key(err), 897, "pending", severity="WARNING") + "\n",
                          encoding="utf-8")
    monkeypatch.setenv(K.RUN_ALL_ENV, "1")
    extra = _run(tree, [err], mode="prune")
    assert any("refusing to prune" in x.message and "above their accepted severity" in x.message
               for x in extra)


def test_an_unknown_severity_is_rejected(tree):
    tree["ki"].write_text('- {rule: "3.9", file: FHS-ingest/x.yaml, block: "b", message: "m", '
                          'issue: 1, status: pending, severity: SEVERE}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="severity 'SEVERE'"):
        K.load_entries()


def test_every_printed_entry_line_names_its_severity(tree, capsys):
    """The line an unlisted ERROR prints carries the finding's severity."""
    err = _39(tree["spec"], 200)
    _run(tree, [err])
    printed = [x for x in capsys.readouterr().out.splitlines() if x.strip().startswith("- {")]
    assert len(printed) == 1 and printed[0].rstrip().endswith("status: <status>, severity: ERROR}")
    entry = yaml.safe_load(printed[0].replace("<issue>", "1").replace("<status>", "defect"))[0]
    assert entry["severity"] == "ERROR"


def test_prune_and_update_keep_the_severity_of_the_entries_they_leave(tree, monkeypatch):
    warn = _39(tree["spec"], 199)
    gone = K.Key("3.9", "FHS-ingest/x.yaml", "Condition@pht000001:phv00000001",
                 "a message no finding has")
    lines = [K.entry_line(_key(warn), 897, "pending", note="kept", severity="WARNING"),
             K.entry_line(gone, 898, "defect", severity="HIGH")]
    tree["ki"].write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setenv(K.RUN_ALL_ENV, "1")
    _run(tree, [warn], mode="update")
    assert tree["ki"].read_text(encoding="utf-8").splitlines() == lines
    _run(tree, [_39(tree["spec"], 199)], mode="prune")
    assert tree["ki"].read_text(encoding="utf-8").splitlines() == [lines[0]]
    assert [(e.severity, e.note) for e in K.load_entries()] == [("WARNING", "kept")]


def test_silencing_summary_shows_severity_and_reads_a_missing_one_as_error(tmp_path, capsys):
    line = ('- {rule: "3.9", file: FHS-ingest/x.yaml, block: "b", message: "m", issue: 1, '
            'status: pending')
    for d, ki in (("base", line + "}\n"), ("head", line + ", severity: ERROR}\n"),
                  ("head2", line + ", severity: CRITICAL}\n")):
        (tmp_path / d).mkdir()
        (tmp_path / d / "known_issues.yaml").write_text(ki, encoding="utf-8")
    assert S.main(["--base-dir", str(tmp_path / "base"), "--head-dir",
                   str(tmp_path / "head")]) == 0
    assert "silences 0 finding(s)" in capsys.readouterr().out    # the default, written out
    assert S.main(["--base-dir", str(tmp_path / "base"), "--head-dir",
                   str(tmp_path / "head2")]) == 0
    out = capsys.readouterr().out
    assert "silences 1 finding(s)" in out and "| 1 | pending | CRITICAL |" in out


def test_main_fails_when_a_listed_warning_rises_above_its_entry(tmp_path):
    """Through a component's real main(): a 5.12 WARNING listed at INFO fails the run with the
    got-worse KI ERROR; listed at WARNING it passes."""
    t = E.Tree(tmp_path, "FHS")
    t.write("visit.yaml", [E.visit_block("pht000012", "phv00001559", "FHS ORIGINAL EXAM 10")])
    b = E.fixture_block("fhs_afib_b0.yaml")
    slots = b["class_derivations"]["Condition"]["slot_derivations"]
    for s in ("associated_participant", "associated_visit"):
        slots[s]["expr"] = slots[s]["expr"].replace("phv00001558", "phv00001559")
    slots["associated_visit"]["expr"] = "':A' if {phv00001559} == 1 else ':B'"
    t.write("afib.yaml", [b])
    dump = tmp_path / "dump.jsonl"
    E.phase5(t, extra_env={"HVLINT_DUMP_FINDINGS": str(dump)})
    rows = [json.loads(x) for x in dump.read_text(encoding="utf-8").splitlines()]
    key = next(r["key"] for r in rows if r["check"] == "5.12" and r["severity"] == "WARNING")
    k = K.Key("5.12", *key.split(" | ", 2))
    for sev, rc in (("INFO", 1), ("WARNING", 0)):
        t.ki.write_text(K.entry_line(k, 900, "pending", severity=sev) + "\n", encoding="utf-8")
        res = E.phase5(t)
        assert res.returncode == rc, res.stdout[-2000:]
        assert ("known issue #900 got worse: accepted INFO, now WARNING" in res.stdout) == (rc == 1)


# -- K5: one line per entry ------------------------------------------------------------------

def test_a_block_style_entry_is_rejected_so_prune_cannot_miss_it(tmp_path):
    p = tmp_path / "ki.yaml"
    p.write_text('- rule: "3.9"\n  file: FHS-ingest/a.yaml\n  block: "X@pht000001:phv00000001"\n'
                 '  message: "m"\n  issue: 5\n  status: defect\n', encoding="utf-8")
    with pytest.raises(ValueError, match="on one line as a flow mapping"):
        K.load_entries(p)
    p.write_text('- {rule: "3.9", file: FHS-ingest/a.yaml, block: "X@pht000001:phv00000001",\n'
                 '   message: "m", issue: 5, status: defect}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="line 1"):
        K.load_entries(p)


def test_apply_staged_prune_removes_what_it_reports(tmp_path, monkeypatch):
    """The reviewer's repro, with the entry on one line: the count matches the file."""
    ki = tmp_path / "ki.yaml"
    ki.write_text('- {rule: "3.9", file: FHS-ingest/a.yaml, block: "X@pht000001:phv00000001", '
                  'message: "m", issue: 5, status: defect}\n', encoding="utf-8")
    monkeypatch.setenv("HVLINT_KNOWN_ISSUES", str(ki))
    stage = tmp_path / "stage.jsonl"
    stage.write_text(json.dumps({"entries": [["3.9", "FHS-ingest/a.yaml",
                                              "X@pht000001:phv00000001", "m"]],
                                 "rows": [], "removed": [], "removed_records": []}) + "\n",
                     encoding="utf-8")
    assert K.apply_staged_prune(stage) == (1, 0, [])
    assert K.load_entries() == []


# -- K6: the k-th of k identical blocks --------------------------------------------------------

def test_deleting_one_of_two_identical_blocks_removes_the_second_entry(tree, monkeypatch):
    twin = [_status_block(), _status_block()]
    tree["spec"].write_text(yaml.safe_dump(twin), encoding="utf-8")
    f = F(str(tree["spec"]), 1, "3.9", "ERROR", "m")
    assert _key(f).block.endswith("#2")
    tree["ki"].write_text(K.entry_line(_key(f), 897, "defect") + "\n", encoding="utf-8")
    assert _run(tree, [f]) == [] and f.severity == "INFO"          # control: still listed

    tree["spec"].write_text(yaml.safe_dump(twin[:1]), encoding="utf-8")
    extra = _run(tree, [])
    assert len(extra) == 1 and "not a fix" in extra[0].message
    assert "1 block(s) with identity Condition@pht000001:phv00000001, fewer than the 2" \
        in extra[0].message
    monkeypatch.setenv(K.RUN_ALL_ENV, "1")
    assert any("refusing to prune" in x.message for x in _run(tree, [], mode="prune"))
    assert len(K.load_entries()) == 1


def test_the_first_of_identical_blocks_is_not_removed_by_the_ordinal_rule():
    ids = ["Condition@pht000001:phv00000001"]
    assert K.block_removed_why("FHS-ingest/x.yaml", "Condition@pht000001:phv00000001#2", ids,
                               {"phv00000001"}).startswith("block removed")
    assert K.block_removed_why("FHS-ingest/x.yaml", "Condition@pht000001:phv00000001#2",
                               ids + ["Condition@pht000001:phv00000001#2"], {"phv00000001"}) \
        is None


# -- empty state files -----------------------------------------------------------------------

@pytest.mark.parametrize("text", ["", "\n", "  \n"])
def test_empty_known_issues_and_baseline_files_read_as_empty(tree, text):
    tree["ki"].write_text(text, encoding="utf-8")
    tree["bl"].write_text(text, encoding="utf-8")
    assert K.load_entries() == [] and K.load_baseline() == {}
    err = _39(tree["spec"], 200)
    extra = _run(tree, [err])                                     # finalize runs, no crash
    assert err.severity == "ERROR" and extra == []
