"""Extractor regression tests: SdohObservation/ResearchStudy coverage (HV #896)
and the source-extractor MULTI dedup and quasi-identifier fixes (HV #747 F3/F4).

All fixtures are synthetic; no participant-level data is used.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HV_DATAQC_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = HV_DATAQC_DIR.parent
for _p in (REPO_ROOT, HV_DATAQC_DIR, HV_DATAQC_DIR / "compare"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from hv_dataqc.compare.checks.column_coverage import check_c15_column_coverage  # noqa: E402
from hv_dataqc.compare.checks.consent_boundary import check_c18_consent_boundary  # noqa: E402
from hv_dataqc.compare.checks.duplicate_rows import check_c14_duplicate_rows  # noqa: E402
from hv_dataqc.compare.checks.entity_completeness import check_c0_entity_file_coverage  # noqa: E402
from hv_dataqc.extract_harmonized import extract_harmonized_summaries as ehs  # noqa: E402
from hv_dataqc.extract_source.extract_source_summaries import (  # noqa: E402
    is_quasi_identifier_column,
    load_source_data,
)

_P1 = "11111111-1111-4111-8111-111111111111"
_P2 = "22222222-2222-4222-8222-222222222222"
_P3 = "33333333-3333-4333-8333-333333333333"

_STUDY = "id\tname\tname_shortened\nphs000001\tSynthetic Study\tSYN\n"


def _write_group(root: Path, label: str, files: dict[str, str]) -> Path:
    mapped = root / label / "run" / "mapped-data"
    mapped.mkdir(parents=True)
    for name, body in files.items():
        (mapped / name).write_text(body, encoding="utf-8")
    return mapped


def _run_extract(root: Path, mapped_dirs: list[Path]) -> dict:
    out_dir = root / "out"
    # The latest_harmonized symlink needs a privilege Windows test hosts lack.
    with mock.patch.object(Path, "symlink_to"):
        _main(out_dir, mapped_dirs)
    (out_json,) = out_dir.glob("harmonized_*/h.json")
    return json.loads(out_json.read_text(encoding="utf-8"))


def _main(out_dir: Path, mapped_dirs: list[Path]) -> None:
    ehs.main([
        "--cohort", "SYN",
        "--mapped-data-dirs", *[str(d) for d in mapped_dirs],
        "--output-dir", str(out_dir),
        "--output", "h.json",
        "--label-map", "",
    ])


class SdohAndResearchStudyExtractTests(unittest.TestCase):
    """#896: both entities get file status, counts and duplicate stats."""

    def test_entity_files_list_both_entities(self) -> None:
        self.assertEqual(ehs.ENTITY_FILES["SdohObservation"], "SdohObservation.tsv")
        self.assertEqual(ehs.ENTITY_FILES["ResearchStudy"], "ResearchStudy.tsv")
        config = ehs.load_harmonized_extract_config()
        self.assertEqual(config["entity_files"]["SdohObservation"], "SdohObservation.tsv")
        self.assertEqual(config["entity_files"]["ResearchStudy"], "ResearchStudy.tsv")

    def test_main_records_both_entities_and_compare_reads_them(self) -> None:
        sdoh_c1 = (
            "associated_participant\tobservation_type\tvalue_enum\n"
            f"{_P1}\tOMOP:4022643\tHIGH_SCHOOL\n"
            f"{_P1}\tOMOP:4022643\tHIGH_SCHOOL\n"
        )
        sdoh_c2 = (
            "associated_participant\tobservation_type\tvalue_enum\n"
            f"{_P2}\tOMOP:4022643\tCOLLEGE\n"
        )
        part = "id\n{}\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dirs = [
                _write_group(root, "DMC_c1", {
                    "SdohObservation.tsv": sdoh_c1, "ResearchStudy.tsv": _STUDY,
                    "Participant.tsv": part.format(_P1),
                }),
                _write_group(root, "DMC_c2", {
                    "SdohObservation.tsv": sdoh_c2, "ResearchStudy.tsv": _STUDY,
                    "Participant.tsv": part.format(_P2),
                }),
            ]
            out = _run_extract(root, dirs)

        self.assertEqual(out["entity_counts"]["SdohObservation"], 3)
        self.assertEqual(out["entity_counts"]["ResearchStudy"], 2)
        self.assertNotIn("ResearchStudy", out["metadata"]["participant_count_candidates"])
        for group in ("DMC_c1", "DMC_c2"):
            self.assertEqual(out["consent_group_file_status"][group]["SdohObservation"]["status"], "loaded")
            self.assertEqual(out["consent_group_file_status"][group]["ResearchStudy"]["rows"], 1)

        dup = out["duplicate_stats"]
        self.assertEqual(dup["SdohObservation"]["n_excess_rows"], 1)
        # One study record per consent group is the release shape, not a duplicate.
        self.assertEqual(dup["ResearchStudy"]["n_duplicate_rows"], 0)
        self.assertNotIn("n_rows_in_several_groups", dup["ResearchStudy"])

        c0 = check_c0_entity_file_coverage(out)
        self.assertFalse([r for r in c0 if r.status == "FAIL"], c0)
        c14 = check_c14_duplicate_rows(out)
        warned = {r.variable for r in c14 if r.status == "WARN"}
        self.assertIn("SdohObservation_duplicates", warned)
        self.assertFalse({v for v in warned if v.startswith("ResearchStudy")}, warned)
        c15 = check_c15_column_coverage(out)
        self.assertFalse([r for r in c15 if r.status == "FAIL"], c15)
        c18 = check_c18_consent_boundary(out)
        self.assertEqual({r.status for r in c18}, {"PASS"})

    def test_absent_entities_are_info_not_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dirs = [
                _write_group(root, label, {"Participant.tsv": f"id\n{pid}\n"})
                for label, pid in (("DMC_c1", _P1), ("DMC_c2", _P3))
            ]
            out = _run_extract(root, dirs)

        c0 = {r.variable: r.status for r in check_c0_entity_file_coverage(out)}
        self.assertEqual(c0["SdohObservation_file_coverage"], "INFO")
        self.assertEqual(c0["ResearchStudy_file_coverage"], "INFO")
        self.assertNotIn("FAIL", c0.values())

    def test_research_study_copy_within_one_group_is_still_a_duplicate(self) -> None:
        import pandas as pd

        df = pd.DataFrame({"id": ["phs1"] * 3, "name": ["S"] * 3})
        groups = pd.Series(["c1", "c1", "c2"])
        stats = ehs.compute_within_group_duplicate_stats(df, "ResearchStudy", groups=groups)
        self.assertEqual(stats["n_total_rows"], 3)
        self.assertEqual(stats["n_duplicate_rows"], 2)
        self.assertEqual(stats["n_excess_rows"], 1)
        self.assertEqual(stats["n_ids_with_conflicting_rows"], 0)


class MultiDedupConsentColumnTests(unittest.TestCase):
    """#747 F3: a bare per-group consent column does not defeat MULTI dedup."""

    def test_cross_group_copy_differing_only_in_consent_is_collapsed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c1, c2 = root / "c1", root / "c2"
            c1.mkdir()
            c2.mkdir()
            (c1 / "syn.pht000009.MULTI.txt").write_text(
                "synthetic_key\tCONSENT\tVISIT\tVALUE\nA\t1\t1\t10\nB\t1\t1\t20\nB\t1\t2\t21\n",
                encoding="utf-8",
            )
            (c2 / "syn.pht000009.MULTI.txt").write_text(
                "synthetic_key\tCONSENT\tVISIT\tVALUE\nB\t2\t1\t20\nC\t2\t1\t30\n",
                encoding="utf-8",
            )
            ((_, df),) = list(load_source_data([c1, c2], participant_col="synthetic_key"))

        # A, B@1, B@2, C -- B@1's c2 copy is dropped, B's second visit is kept.
        self.assertEqual(len(df), 4)
        self.assertEqual(sorted(df["synthetic_key"]), ["A", "B", "B", "C"])


class QuasiIdentifierDateTests(unittest.TestCase):
    """#747 F4: words that merely contain 'date' are not date columns."""

    def test_real_date_and_age_columns_stay_suppressed(self) -> None:
        for name in (
            "cvddate", "chddate", "EX_DATE", "DATE", "date_v1", "visitdt", "dob",
            "candidate_date", "update", "lastupdate", "updatedt", "age_group", "age_s1",
            "AGE", "birthyr",
        ):
            self.assertTrue(is_quasi_identifier_column(name), name)

    def test_non_date_words_are_not_suppressed(self) -> None:
        for name in ("candidate", "tx_candidate", "validated", "mandated", "accommodate", "sedated"):
            self.assertFalse(is_quasi_identifier_column(name), name)


if __name__ == "__main__":
    unittest.main()
