"""Rule 5.11, the participant-ID seed (new in #885 part 3), pinned on known cases (fixtures
copied from main 731984f5) and on synthetic dbGaP detail indexes: the study's participant ID is
derived from the cache, and every identity seed must read it from the block's own table.

The other #885 part 3 rules (2.14, 2.7, 3.10, 3.16, 1.13) are in test_slot_value_rules.py.

Run: python -m pytest hv-lint/tests/test_participant_ids.py
"""

import gzip
import json
import sys
from pathlib import Path

import yaml

HVLINT = Path(__file__).resolve().parent.parent
for sub in ("", "phase-5"):
    sys.path.insert(0, str(HVLINT / sub) if sub else str(HVLINT))

import validate_visit_structure as vvs  # noqa: E402

FIX = HVLINT / "tests" / "fixtures" / "known_cases"
CACHE = HVLINT / "dbgap-cache"


def case(name: str) -> dict:
    return yaml.safe_load((FIX / f"{name}.yaml").read_text(encoding="utf-8"))


def _write(tmp_path: Path, name: str, blocks: list) -> Path:
    path = tmp_path / "priority_variables_transform" / "FHS-ingest" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(blocks), encoding="utf-8")
    return path


_fhs_detail = None


def fhs_detail() -> dict:
    global _fhs_detail
    if _fhs_detail is None:
        with gzip.open(CACHE / "phs000007.v35_detail.json.gz", "rt", encoding="utf-8") as fh:
            _fhs_detail = json.load(fh)
    return _fhs_detail


# -- 5.11 ----------------------------------------------------------------------------------------

def _511(tmp_path, block):
    path = _write(tmp_path, "x.yaml", [block])
    return vvs.check_5_11_participant_seed([path], tmp_path, fhs_detail())


def test_511_idtype_seed_is_flagged(tmp_path):
    f = _511(tmp_path, case("fhs_afib_b0"))
    assert [(x.check, x.severity) for x in f] == [("5.11", "ERROR")]
    assert "idtype" in f[0].message and "not a participant ID" in f[0].message


def test_511_other_tables_shareid_is_flagged(tmp_path):
    f = _511(tmp_path, case("fhs_bdy_hgt_b42"))
    assert len(f) == 1 and "another table" in f[0].message


def test_511_correct_shareid_block_is_quiet(tmp_path):
    """FHS albumin_bld b0: shareid seeds in its own table, a dotted age reference."""
    assert _511(tmp_path, case("fhs_albumin_bld_b0")) == []


def test_511_visit_seed_must_equal_participant_seed(tmp_path):
    b = case("fhs_albumin_bld_b0")
    (cls,) = b["class_derivations"].values()
    part = cls["slot_derivations"]["associated_participant"]
    seed = part["expr"].split("{")[1].split("}")[0]
    part["expr"] = part["expr"].replace(seed, "phv00001363")
    f = _511(tmp_path, b)
    # One finding per reason: phv00001363 is not a participant ID, and the seeds differ.
    assert len(f) == 2 and all(x.check == "5.11" for x in f)
    assert sum("differs from participant seed" in x.message for x in f) == 1


# 5.11 against an unseen study: the participant ID comes from the cache, not from a name list.

def _novel_detail(*, tables: int = 4, id_name: str = "PARTID") -> dict:
    """A study whose every table carries ``id_name``; pht000001 also holds a cohort code, and
    pht000099 (a dbGaP Subject table) keys by ``SUBJ_KEY`` and holds an id-sounding code."""
    d: dict = {}
    n = 0
    for t in range(1, tables + 1):
        pht = f"pht{t:06d}"
        for name, desc in ((id_name, "Participant identifier"), (f"VAR{t}", "a measurement")):
            n += 1
            d[f"phv{n:08d}"] = {"name": name, "pht": pht, "description": desc}
    d["phv00000901"] = {"name": "STUDYCODE", "pht": "pht000001", "description": "cohort code"}
    d["phv00000902"] = {"name": "SUBJ_KEY", "pht": "pht000099", "description": "Subject ID"}
    d["phv00000903"] = {"name": "ARM_TYPE", "pht": "pht000099",
                        "description": "Study arm identifier"}
    return d


def _seed_block(pht: str, seed: str) -> dict:
    return {"class_derivations": {"MeasurementObservation": {
        "populated_from": pht,
        "slot_derivations": {
            "associated_participant": {
                "expr": f'uuid5("https://w3id.org/bdchm/Participant", str({{{seed}}}) + ":NEW")'},
            "associated_visit": {
                "expr": f'uuid5("https://w3id.org/bdchm/Visit", str({{{seed}}}) + ":NEW V1")'},
        }}}}


def _511_novel(tmp_path, block, detail):
    path = _write(tmp_path, "x.yaml", [block])
    return vvs.check_5_11_participant_seed([path], tmp_path, detail)


def test_511_novel_study_id_name_is_derived_from_the_cache():
    ids = vvs.participant_ids(_novel_detail())
    assert ids.name == "partid" and ids.fallback is None
    assert "partid" not in vvs.FALLBACK_PARTICIPANT_ID_NAMES   # not the list doing the work


def test_511_novel_study_id_seed_is_accepted(tmp_path):
    """PARTID is in no fixed list: before the metadata derivation this block was a false ERROR."""
    assert _511_novel(tmp_path, _seed_block("pht000002", "phv00000003"), _novel_detail()) == []


def test_511_novel_study_cohort_code_seed_still_errors(tmp_path):
    f = _511_novel(tmp_path, _seed_block("pht000001", "phv00000901"), _novel_detail())
    assert [(x.check, x.severity) for x in f] == [("5.11", "ERROR")]
    assert "STUDYCODE" in f[0].message and "not a participant ID" in f[0].message


def test_511_table_without_the_study_id_accepts_its_own_subject_id(tmp_path):
    """A Subject / GENEVA-style table has no PARTID; its own subject identifier keys it."""
    assert _511_novel(tmp_path, _seed_block("pht000099", "phv00000902"), _novel_detail()) == []


def test_511_table_without_the_study_id_rejects_a_code_that_reads_as_an_identifier(tmp_path):
    """FHS idtype reads "cohort identifier": an id-sounding code in such a table is still not a
    participant."""
    f = _511_novel(tmp_path, _seed_block("pht000099", "phv00000903"), _novel_detail())
    assert len(f) == 1 and "ARM_TYPE" in f[0].message and f[0].severity == "ERROR"


def test_511_fhs_idtype_is_rejected_even_in_a_table_without_shareid():
    ids = vvs.participant_ids(fhs_detail())
    assert ids.name == "shareid"
    assert not ids.accepts("idtype", "pht999999", "Framingham Heart Study cohort identifier")


def test_511_fallback_is_used_and_reported_when_the_cache_names_no_id(tmp_path):
    """Two tables that share no name: the metadata does not answer. The fixed list decides, and
    a WARNING says so -- a fallback is not a metadata-verified pass."""
    detail = {"phv00000001": {"name": "SUBJECT_ID", "pht": "pht000001", "description": ""},
              "phv00000002": {"name": "PARTID", "pht": "pht000002", "description": ""}}
    ids = vvs.participant_ids(detail)
    assert ids.name is None and ids.fallback
    ok = _511_novel(tmp_path, _seed_block("pht000001", "phv00000001"), detail)
    assert [(x.check, x.severity) for x in ok] == [("5.11", "WARNING")]
    assert "fixed fallback list" in ok[0].message
    bad = _511_novel(tmp_path, _seed_block("pht000002", "phv00000002"), detail)
    assert sorted(x.severity for x in bad) == ["ERROR", "WARNING"]


def test_511_every_current_cohort_derives_its_id_from_metadata():
    """The measurement the 5.11 reference entry records: no current cohort needs the fallback."""
    import _cohorts
    want = {"ARIC": "subject_id", "CARDIA": "individual_id", "CHS": "individual_id",
            "COPDGene": "subject_id", "FHS": "shareid", "HCHS": "subject_id",
            "JHS": "subject_id", "LTRC": "subject_id", "MESA": "sidno",
            "SPIROMICS": "subject_id", "WHI": "subjid"}
    got = {}
    for cohort in want:
        key = _cohorts.cache_key_for(cohort, str(CACHE))
        got[cohort] = vvs.participant_ids(
            _cohorts.load_cache_artifact(CACHE, key, "_detail")).name  # type: ignore[arg-type]
    assert got == want


def _nested(nested_pht):
    """A MeasurementObservationSet on pht000012 whose nested observation is seeded from
    pht000011's shareid (phv00001363)."""
    seed = 'uuid5("https://w3id.org/bdchm/Participant", str({phv00001363}) + ":FHS")'
    inner = {"slot_derivations": {"associated_participant": {"expr": seed}}}
    if nested_pht:
        inner["populated_from"] = nested_pht
    return {"class_derivations": {"MeasurementObservationSet": {
        "populated_from": "pht000012", "slot_derivations": {
            "associated_participant": {"expr": seed.replace("phv00001363", "phv00001559")},
            "observations": {"class_derivations": [{"MeasurementObservation": inner}]}}}}}


def test_511_nested_class_reads_its_own_table_as_35_does(tmp_path):
    """Review round 1 B 9d: a nested populated_from makes that table reachable for the seed."""
    assert _511(tmp_path, _nested("pht000011")) == []
    f = _511(tmp_path / "b", _nested(None))
    assert len(f) == 1 and "pht000011 is another table" in f[0].message


def _nested_seed_block(nested_pht, seed: str) -> dict:
    obs = {"slot_derivations": {
        "associated_participant": {
            "expr": f'uuid5("https://w3id.org/bdchm/Participant", str({{{seed}}}) + ":NEW")'},
        "observation_type": {"value": "OBA:1"}}}
    if nested_pht:
        obs["populated_from"] = nested_pht
    return {"class_derivations": {"MeasurementObservationSet": {
        "populated_from": "pht000001", "slot_derivations": {
            "associated_participant": {
                "expr": 'uuid5("https://w3id.org/bdchm/Participant", str({phv00000001}) + ":NEW")'},
            "observations": {"class_derivations": [{"MeasurementObservation": obs}]}}}}}


def test_511_bare_enclosing_table_seed_in_a_nested_class_on_another_table(tmp_path):
    """A nested row carries the enclosing table's columns (``_merge_rows``), so the enclosing
    PARTID read bare in a nested class on another table resolves, as its own table's does and
    as an inherited table's does (rule shared with 3.5)."""
    for nested_pht, seed in (("pht000002", "phv00000001"), ("pht000002", "phv00000003"),
                             (None, "phv00000001")):
        assert _511_novel(tmp_path, _nested_seed_block(nested_pht, seed), _novel_detail()) == []


# 5.11 per-row visit keys: one Visit per contact on a table with several rows per participant
# (JHS AFU: SUBJECT_ID + ':JHS AFU n:' + str({TIME})). The participant seed must stay in the
# visit seed; an extra must come from the class's own table and must not be a participant ID.

def _per_row_detail() -> dict:
    d = _novel_detail()
    d["phv00000904"] = {"name": "TIME", "pht": "pht000001", "description": "Time from V1DATE"}
    d["phv00000905"] = {"name": "TIME2", "pht": "pht000002", "description": "Time from V1DATE"}
    return d


def _per_row_block(visit_expr: str, part_seed: str = "phv00000001") -> dict:
    return {"class_derivations": {"MeasurementObservation": {
        "populated_from": "pht000001",
        "slot_derivations": {
            "associated_participant": {
                "expr": (f'uuid5("https://w3id.org/bdchm/Participant", '
                         f'str({{{part_seed}}}) + ":NEW")')},
            "associated_visit": {"expr": visit_expr},
        }}}}


_V = 'uuid5("https://w3id.org/bdchm/Visit", '


def test_511_a_per_row_key_from_the_own_table_is_accepted_and_reported_once(tmp_path):
    expr = _V + 'str({phv00000001}) + ":NEW AFU:" + str({phv00000904}))'
    path = _write(tmp_path, "x.yaml", [_per_row_block(expr), _per_row_block(expr)])
    f = vvs.check_5_11_participant_seed([path], tmp_path, _per_row_detail())
    assert [(x.check, x.severity) for x in f] == [("5.11", "WARNING")]
    assert "phv00000904" in f[0].message and "2 block(s)" in f[0].message


def test_511_fhs_idtype_as_a_per_row_key_errors(tmp_path):
    """FHS idtype is the cohort code, the case 5.11 exists for: never a per-row key."""
    b = case("fhs_albumin_bld_b0")
    (cls,) = b["class_derivations"].values()
    pht = cls["populated_from"]
    idtype = next(p for p, r in fhs_detail().items()
                  if r.get("pht") == pht and (r.get("name") or "").casefold() == "idtype")
    visit = cls["slot_derivations"]["associated_visit"]
    visit["expr"] = visit["expr"].replace(" + ", f" + str({{{idtype}}}) + ", 1)
    f = _511(tmp_path, b)
    assert [x.severity for x in f] == ["ERROR"] and "is a code" in f[0].message


def test_511_a_measurement_as_a_per_row_key_is_a_warning_to_review(tmp_path):
    d = _per_row_detail()
    d["phv00000906"] = {"name": "SBP", "pht": "pht000001", "description": "Systolic pressure"}
    expr = _V + 'str({phv00000001}) + ":NEW AFU:" + str({phv00000906}))'
    f = _511_novel(tmp_path, _per_row_block(expr), d)
    assert [x.severity for x in f] == ["WARNING"]


def test_511_a_per_row_key_without_the_participant_seed_still_errors(tmp_path):
    expr = _V + 'str({phv00000904}) + ":NEW AFU")'
    f = _511_novel(tmp_path, _per_row_block(expr), _per_row_detail())
    assert {x.severity for x in f} == {"ERROR"}
    assert any("not a participant ID" in x.message for x in f)
    assert any("must contain it" in x.message for x in f)


def test_511_a_per_row_key_from_another_table_errors(tmp_path):
    expr = _V + 'str({phv00000001}) + ":NEW AFU:" + str({pht000002.phv00000905}))'
    f = _511_novel(tmp_path, _per_row_block(expr), _per_row_detail())
    assert [x.severity for x in f] == ["ERROR"]
    assert "another table" in f[0].message


def test_511_a_second_participant_id_as_per_row_key_errors(tmp_path):
    expr = _V + 'str({phv00000001}) + ":NEW AFU:" + str({dbGaP_Subject_ID}))'
    f = _511_novel(tmp_path, _per_row_block(expr), _per_row_detail())
    assert [x.severity for x in f] == ["ERROR"]
    assert "second participant ID" in f[0].message
