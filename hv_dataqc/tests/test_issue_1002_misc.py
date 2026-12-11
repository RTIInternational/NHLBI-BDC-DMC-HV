"""Regression tests for hv-dataqc issues #684, #813 and #929.

All fixtures are aggregate metadata only; no participant-level rows are used.
"""

from __future__ import annotations

import contextlib
import io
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

from hv_dataqc.compare.compare import (  # noqa: E402
    MISSING_CONCEPT_KEY,
    _missing_concept_message,
    drop_incomplete_joint_distributions,
    main as compare_main,
)
from hv_dataqc.compare.yaml_crosswalk import null_condition_concept_sources  # noqa: E402
from hv_dataqc.extract_harmonized import extract_harmonized_summaries as harm  # noqa: E402
from hv_dataqc.extract_source import extract_source_summaries as src  # noqa: E402
from hv_dataqc.tests import test_compare_cli as cli  # noqa: E402
from hv_dataqc.tests.test_known_issues_loader import unreachable_reasons  # noqa: E402

_CONDITION_YAML = """\
- class_derivations:
    Condition:
      populated_from: pht000002
      slot_derivations:
        condition_concept:
          populated_from: phv000010
          value_mappings:
            '1': MONDO:0005148
        condition_status:
          value: PRESENT
- class_derivations:
    Condition:
      populated_from: pht000002
      slot_derivations:
        condition_concept:
          expr: "case(({phv000011} == 1, 'HP:0002140'))"
- class_derivations:
    Condition:
      populated_from: pht000002
      slot_derivations:
        condition_concept:
          value: MONDO:0004981
- class_derivations:
    Condition:
      populated_from: pht000002
      slot_derivations:
        condition_status:
          value: PRESENT
"""


class NullConceptSourcesTests(unittest.TestCase):
    """#684: name the spec blocks that can emit a null condition_concept."""

    def test_dynamic_and_absent_concept_slots_are_sources_static_is_not(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "dx.yaml").write_text(_CONDITION_YAML, encoding="utf-8")
            sources = null_condition_concept_sources(Path(tmp))
        self.assertEqual(
            sources,
            [
                {"yaml_file": "dx.yaml", "phv_ids": ["phv000010"]},
                {"yaml_file": "dx.yaml", "phv_ids": ["phv000011"]},
                {"yaml_file": "dx.yaml", "phv_ids": []},
            ],
        )

    def test_message_names_file_and_phvs(self) -> None:
        msg = _missing_concept_message(
            1234,
            [
                {"yaml_file": "pad.yaml", "phv_ids": ["phv2"]},
                {"yaml_file": "pad.yaml", "phv_ids": ["phv1"]},
                {"yaml_file": "dx.yaml", "phv_ids": []},
            ],
        )
        self.assertIn("1,234 Condition record(s)", msg)
        self.assertIn("null condition_concept", msg)
        self.assertIn("dx.yaml (no condition_concept slot); pad.yaml (phv1, phv2)", msg)
        self.assertNotIn("no YAML block proposed", msg)

    def test_message_says_when_source_is_undeterminable(self) -> None:
        msg = _missing_concept_message(None, [])
        self.assertIn("could not be determined", msg)

    def test_compare_main_reports_null_concept_with_sources(self) -> None:
        """Drive the real C2 reporter, not only the helper."""
        with tempfile.TemporaryDirectory() as tmp:
            paths = cli.CompareCliSmokeTests._write_smoke_inputs(
                cli.CompareCliSmokeTests(), Path(tmp)
            )
            (paths["yaml_dir"] / "dx.yaml").write_text(_CONDITION_YAML, encoding="utf-8")
            harmonized = json.loads(paths["harmonized"].read_text(encoding="utf-8"))
            harmonized["variables"][MISSING_CONCEPT_KEY] = {
                "type": "categorical", "entity": "Condition",
                "condition_concept": "MISSING_CONCEPT",
                "n_total": 7, "n_valid": 7, "n_missing": 0, "pct_missing": 0.0,
            }
            paths["harmonized"].write_text(json.dumps(harmonized), encoding="utf-8")
            argv = [
                "--source", str(paths["source"]),
                "--harmonized", str(paths["harmonized"]),
                "--cohort", "TESTCOHORT",
                "--yaml-dir", str(paths["yaml_dir"]),
                "--cache-dir", str(paths["cache_dir"]),
                "--report", str(paths["report"]),
                "--json-report", str(paths["json_report"]),
            ]
            # The null-concept row is a C2 FAIL, so main exits 1 after writing.
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                compare_main(argv)
            payload = json.loads(paths["json_report"].read_text(encoding="utf-8"))
        hits = [
            r for r in payload["results"]
            if r["check_id"] == "C2" and r["variable"] == MISSING_CONCEPT_KEY
        ]
        self.assertEqual(len(hits), 1)
        self.assertIn("7 Condition record(s)", hits[0]["message"])
        self.assertIn("dx.yaml (no condition_concept slot, phv000010, phv000011)",
                      hits[0]["message"])
        self.assertEqual(len(hits[0]["detail"]["null_concept_sources"]), 3)


class UnreachableKnownIssueKeysTests(unittest.TestCase):
    """#813: the tightened reachability rule rejects the keys the issue lists."""

    def test_issue_813_pseudo_keys_are_rejected(self) -> None:
        for key in (
            "pfta31+pftb31_and_related",
            "aric_ecg_999_sentinel",
            "aric_bp_0_sentinel",
            "hmta01+hmtc5+hmtb01+hfaa38b+cbc6+hfaa38a_and_related_cbc_pools",
        ):
            with self.subTest(key=key):
                self.assertTrue(unreachable_reasons({"checks": ["C9"], "variable_key": key}))

    def test_other_unreachable_shapes_are_rejected(self) -> None:
        for entry in (
            {"checks": ["C2"], "variable_key": "hr [phv000001 / pht000001]"},
            {"checks": ["C2"], "variable_key": "a+ +b"},
            {"checks": ["c2"], "variable_key": "hr"},
            {"checks": ["C18"], "variable_key": "hr"},
            {"checks": [], "variable_key": "hr"},
        ):
            with self.subTest(entry=entry):
                self.assertTrue(unreachable_reasons(entry))

    def test_real_variable_keys_pass(self) -> None:
        for key in ("a11mstrk", "crp+crp_1+crp_7+crp_8", "stroke_type+stroketia_type", "_total"):
            with self.subTest(key=key):
                self.assertEqual(unreachable_reasons({"checks": ["C2"], "variable_key": key}), [])


class S4EmptyCacheGuardTests(unittest.TestCase):
    """#929 (1): a scoped extract with an empty dbGaP cache fails and writes nothing."""

    def test_scope_to_yaml_with_empty_cache_exits_without_extract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            consent = root / "src" / "testco_phs000001_c1"
            consent.mkdir(parents=True)
            (consent / "phs000001.v1.pht000001.v1.p1.c1.Test.txt").write_text(
                "dbGaP_Subject_ID\tHR\n1\t70\n", encoding="utf-8"
            )
            yaml_dir = root / "yaml"
            yaml_dir.mkdir()
            (yaml_dir / "hr.yaml").write_text(
                "- class_derivations:\n"
                "    Observation:\n"
                "      populated_from: pht000001\n"
                "      slot_derivations:\n"
                "        value_decimal:\n"
                "          populated_from: phv000001\n",
                encoding="utf-8",
            )
            cache = root / "cache"
            (cache / "pheno_variable_summaries").mkdir(parents=True)
            out = root / "out"
            argv = [
                "--cohort", "TESTCO",
                "--source-dirs", str(consent),
                "--output-dir", str(out),
                "--yaml-dir", str(yaml_dir),
                "--cache-dir", str(cache),
                "--scope-to-yaml",
                "--no-joint-distributions",
            ]
            # The run's latest_source symlink is irrelevant here and needs
            # privileges on Windows.
            with mock.patch.object(Path, "symlink_to"), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as cm:
                src.main(argv)
            self.assertIn("resolved no PHV names", str(cm.exception.code))
            self.assertEqual(list(out.rglob("*_source_*.json")), [])


class S5LabelMapTests(unittest.TestCase):
    """#929 (2): a missing Table S1 label map is fatal, not a warning."""

    def test_missing_label_map_exits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            argv = [
                "--cohort", "TESTCO",
                "--harmonized-root", tmp,
                "--output-dir", str(Path(tmp) / "out"),
                "--label-map", str(Path(tmp) / "absent.tsv"),
            ]
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as cm:
                harm.main(argv)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("label map not found", err.getvalue())


class JointDistributionCompletenessTests(unittest.TestCase):
    """A crosstab is read as exact row counts, so it must account for every row."""

    def test_cells_that_differ_only_in_dtype_are_summed(self) -> None:
        import pandas as pd

        # Two consent groups' copies of one table: one parsed the codes as
        # integers, the other as strings.
        df = pd.concat([
            pd.DataFrame({"STRK": [0, 0, 1], "STRKTYPE": [" ", " ", "1"]}),
            pd.DataFrame({"STRK": ["0", "1"], "STRKTYPE": [" ", "1"]}),
        ], ignore_index=True)
        joints = src._compute_joint_distributions(
            df, [("phv00000001", "phv00000002")],
            {"phv00000001": "STRK", "phv00000002": "STRKTYPE"},
        )
        cells = joints["phv00000001+phv00000002"]
        self.assertEqual(cells["0"][" "], 3)
        self.assertEqual(cells["1"]["1"], 2)
        self.assertEqual(sum(sum(v.values()) for v in cells.values()), len(df))

    def test_crosstab_short_of_its_table_is_dropped_and_complete_one_kept(self) -> None:
        source = {
            "total_rows_by_pht": {"pht1": 5, "pht2": 3},
            "joint_distributions_by_pht": {
                "pht1": {
                    "phv1+phv2": {"0": {" ": 3}, "1": {"1": 2}},
                    "phv1+phv3": {"0": {" ": 2}, "1": {"1": 2}},
                },
                "pht2": {"phv4+phv5": {"a": {"b": 1}}},
                "pht3": {"phv6+phv7": {"a": {"b": 1}}},
            },
        }
        dropped = drop_incomplete_joint_distributions(source)
        self.assertEqual(dropped, ["pht1:phv1+phv3", "pht2:phv4+phv5"])
        joints = source["joint_distributions_by_pht"]
        self.assertEqual(list(joints["pht1"]), ["phv1+phv2"])
        self.assertEqual(joints["pht2"], {})
        self.assertIn("phv6+phv7", joints["pht3"])  # no row count: kept


if __name__ == "__main__":
    unittest.main()
