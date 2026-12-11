"""Focused tests for source TSV summary extraction.

Fixtures are tiny synthetic tables used only to verify aggregate behavior; they
do not contain real participant records or study data.
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

import pandas as pd

from hv_dataqc.extract_source.extract_source_summaries import (
    _compute_joint_distributions,
    _parse_args,
    main,
    apply_quasi_identifier_suppression,
    compute_variable_summary,
    count_rows_per_visit,
    infer_variable_type,
    is_join_unsafe_column,
    is_quasi_identifier_column,
    is_system_column,
    load_source_data,
    load_source_type_map,
    scope_columns_to_yaml_phvs,
)
from hv_dataqc.hv_dataqc_common import MAX_CATEGORICAL_KEYS, categorical_stats


class ExtractSourceSummaryTests(unittest.TestCase):
    def test_load_source_data_groups_pht_and_deduplicates_multi_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c1 = root / "consent_c1"
            c2 = root / "consent_c2"
            c1.mkdir()
            c2.mkdir()
            (c1 / "synthetic.pht000001.MULTI.txt").write_text(
                " synthetic_key \t VALUE \n"
                "A\t10\n"
                "B\t20\n",
                encoding="utf-8",
            )
            (c2 / "synthetic.pht000001.MULTI.txt").write_text(
                " synthetic_key \t VALUE \n"
                "B\t20\n"
                "C\t30\n",
                encoding="utf-8",
            )

            loaded = list(load_source_data([c1, c2], participant_col="synthetic_key"))

        self.assertEqual(len(loaded), 1)
        pht_id, df = loaded[0]
        self.assertEqual(pht_id, "pht000001")
        self.assertEqual(list(df.columns[:2]), ["synthetic_key", "VALUE"])
        self.assertEqual(len(df), 3)
        self.assertEqual(sorted(df["VALUE"].astype(int).tolist()), [10, 20, 30])
        self.assertEqual(set(df["_consent_group"]), {"consent_c1", "consent_c2"})

    def test_multi_dedup_preserves_repeated_measures_rows(self) -> None:
        # Long-format MULTI table: subject B has two distinct measurement rows
        # (different visits). These must be preserved -- H3 regression: dedup on
        # the subject-ID column alone collapsed them to one row per subject.
        with tempfile.TemporaryDirectory() as tmp:
            c1 = Path(tmp) / "consent_c1"
            c1.mkdir()
            (c1 / "synthetic.pht000002.MULTI.txt").write_text(
                " synthetic_key \t VISIT \t VALUE \n"
                "A\t1\t10\n"
                "B\t1\t20\n"
                "B\t2\t25\n",  # same subject, different visit -> distinct row
                encoding="utf-8",
            )
            loaded = list(load_source_data([c1], participant_col="synthetic_key"))

        self.assertEqual(len(loaded), 1)
        _, df = loaded[0]
        # All three distinct rows retained (B's two visits both kept); the old
        # subject-ID dedup would have collapsed this to 2 rows.
        self.assertEqual(len(df), 3)
        self.assertEqual(sorted(df["VALUE"].astype(int).tolist()), [10, 20, 25])

    def test_multi_dedup_still_drops_cross_consent_group_copies(self) -> None:
        # The same data row appearing in two consent groups is a true duplicate
        # and must still collapse to one (differing only by _consent_group).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c1 = root / "consent_c1"
            c2 = root / "consent_c2"
            c1.mkdir()
            c2.mkdir()
            body = " synthetic_key \t VALUE \n" "A\t10\n" "B\t20\n"
            (c1 / "synthetic.pht000003.MULTI.txt").write_text(body, encoding="utf-8")
            (c2 / "synthetic.pht000003.MULTI.txt").write_text(body, encoding="utf-8")
            loaded = list(load_source_data([c1, c2], participant_col="synthetic_key"))

        self.assertEqual(len(loaded), 1)
        _, df = loaded[0]
        self.assertEqual(len(df), 2)  # A/10 and B/20, each once
        self.assertEqual(sorted(df["VALUE"].astype(int).tolist()), [10, 20])

    def test_system_columns_are_excluded_by_exact_and_pattern_rules(self) -> None:
        self.assertTrue(is_system_column("dbgap_subject_id"))
        self.assertTrue(is_system_column("sample.id"))
        self.assertTrue(is_system_column("_internal_flag"))
        self.assertTrue(is_system_column("topmed_flag_status"))
        self.assertFalse(is_system_column("blood_pressure"))

    def test_study_native_participant_ids_are_system_columns(self) -> None:
        # FHS shareid and CARDIA individual_id enumerate individual subjects and
        # must be treated as identifiers (regression: previously uncaught).
        self.assertTrue(is_system_column("shareid"))
        self.assertTrue(is_system_column("SHAREID"))
        self.assertTrue(is_system_column("individual_id"))
        self.assertTrue(is_system_column("Individual_ID"))
        self.assertFalse(is_system_column("idtype"))  # a discriminator, not an ID

    def test_is_quasi_identifier_column_flags_dates_and_ages(self) -> None:
        for name in ("cvddate", "chddate", "EX_DATE", "DATE", "visitdt", "dob", "age_s1", "AGE"):
            self.assertTrue(is_quasi_identifier_column(name), name)
        for name in ("idtype", "a09mdnow", "ffd30", "blood_pressure", "package"):
            self.assertFalse(is_quasi_identifier_column(name), name)

    def test_is_join_unsafe_column_combines_id_and_quasi_identifier(self) -> None:
        self.assertTrue(is_join_unsafe_column("idtype", "shareid"))     # id axis
        self.assertTrue(is_join_unsafe_column("cvd", "cvddate"))        # date axis
        self.assertTrue(is_join_unsafe_column("individual_id", "a09mdnow"))
        self.assertFalse(is_join_unsafe_column("g3a539", "g3a540"))     # both coded

    def test_compute_joint_distributions_excludes_identifier_and_date_pairs(self) -> None:
        df = pd.DataFrame(
            {
                "IDTYPE": [1, 1, 2],
                "shareid": [1001, 1002, 1003],
                "STATUS": [1, 1, 0],
                "cvddate": ["2001-01-01", "2002-02-02", "2003-03-03"],
                "FLAG": ["Y", "Y", "N"],
            }
        )
        names = {
            "phv000001": "IDTYPE",
            "phv000002": "shareid",
            "phv000003": "STATUS",
            "phv000004": "cvddate",
            "phv000005": "FLAG",
        }

        joint = _compute_joint_distributions(
            df,
            [
                ("phv000001", "phv000002"),  # IDTYPE x shareid  -> excluded (id)
                ("phv000003", "phv000004"),  # STATUS x cvddate  -> excluded (date)
                ("phv000003", "phv000005"),  # STATUS x FLAG      -> kept (coded)
            ],
            names,
        )

        # Only the coded-value pair survives; no subject ids or dates appear.
        self.assertEqual(list(joint.keys()), ["phv000003+phv000005"])
        self.assertEqual(joint["phv000003+phv000005"], {"0": {"N": 1}, "1": {"Y": 2}})

    def test_categorical_stats_normalizes_keys_and_sums_collisions(self) -> None:
        # "1" and "1.0" are the same logical value; they must collapse to one
        # key with summed count (H1 — prevents false C7/C12 mismatches).
        summary = categorical_stats(pd.Series(["1", "1.0", "1", "2"]))
        self.assertEqual(summary["distribution"]["1"]["n"], 3)
        self.assertEqual(summary["distribution"]["2"]["n"], 1)
        self.assertNotIn("1.0", summary["distribution"])
        self.assertEqual(summary["n_distinct"], 2)

    def test_categorical_stats_caps_high_cardinality_distribution(self) -> None:
        # A high-cardinality (free-text/date-like) column must not enumerate a
        # long tail of near-unique values (H5). Keep top-K + __other__.
        values = [f"v{i}" for i in range(MAX_CATEGORICAL_KEYS + 25)]
        summary = categorical_stats(pd.Series(values))
        self.assertTrue(summary.get("distribution_truncated"))
        self.assertLessEqual(len(summary["distribution"]), MAX_CATEGORICAL_KEYS + 1)
        self.assertIn("__other__", summary["distribution"])
        self.assertEqual(summary["n_distinct"], MAX_CATEGORICAL_KEYS + 25)
        # Counts still reconcile to n_valid.
        self.assertEqual(
            sum(v["n"] for v in summary["distribution"].values()), summary["n_valid"]
        )

    def test_numeric_variable_with_few_values_keeps_value_counts(self) -> None:
        series = pd.Series([0, 0, 1, 9, None])
        summary = compute_variable_summary(series, forced_type="continuous")

        self.assertEqual(summary["type"], "continuous")
        self.assertEqual(summary["value_counts"], {"0": 2, "1": 1, "9": 1})

    def test_numeric_variable_with_many_values_has_no_value_counts(self) -> None:
        series = pd.Series([float(i) + 0.5 for i in range(40)])
        summary = compute_variable_summary(series, forced_type="continuous")

        self.assertNotIn("value_counts", summary)

    def test_quasi_identifier_suppression_drops_value_counts(self) -> None:
        summary = compute_variable_summary(pd.Series([40, 41, 41]), forced_type="continuous")
        self.assertIn("value_counts", summary)

        suppressed = apply_quasi_identifier_suppression(summary, "AGE_AT_EXAM")

        self.assertNotIn("value_counts", suppressed)
        self.assertEqual(suppressed["distribution_suppressed"], "quasi_identifier")

    def test_apply_quasi_identifier_suppression(self) -> None:
        cat = {"type": "categorical", "n_valid": 3, "distribution": {"2001-01-01": {"n": 1}}}
        # Date column -> distribution emptied, counts retained, flagged.
        out = apply_quasi_identifier_suppression(cat, "exdate")
        self.assertEqual(out["distribution"], {})
        self.assertEqual(out["distribution_suppressed"], "quasi_identifier")
        self.assertEqual(out["n_valid"], 3)
        # Non-QI categorical column -> unchanged (same object).
        self.assertIs(apply_quasi_identifier_suppression(cat, "idtype"), cat)
        # Continuous summary -> never touched even for a QI name.
        cont = {"type": "continuous", "mean": 45.0, "min": 20, "max": 80}
        self.assertIs(apply_quasi_identifier_suppression(cont, "age_s1"), cont)

    def test_infer_variable_type_uses_dtype_and_distinct_threshold(self) -> None:
        self.assertEqual(infer_variable_type(pd.Series(["Y", "N", "Y"])), "categorical")
        self.assertEqual(infer_variable_type(pd.Series([0, 1, 1]), n_distinct_threshold=2), "categorical")
        self.assertEqual(infer_variable_type(pd.Series([1, 2, 3, 4]), n_distinct_threshold=2), "continuous")

    def test_compute_variable_summary_respects_forced_dbgap_type(self) -> None:
        summary = compute_variable_summary(pd.Series([1, 2, 3, 4]), forced_type="categorical")

        self.assertEqual(summary["type"], "categorical")
        self.assertEqual(summary["n_valid"], 4)
        self.assertEqual(summary["distribution"]["1"]["n"], 1)

    def test_load_source_type_map_indexes_phv_and_variable_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pheno_dir = Path(tmp) / "pheno_variable_summaries"
            pheno_dir.mkdir()
            (pheno_dir / "synthetic_pht000001.data_dict.xml").write_text(
                '<?xml version="1.0"?>\n'
                "<data_table>\n"
                '  <variable id="phv000001.v1">\n'
                "    <name>NUMERIC_VAR</name>\n"
                "    <type>continuous integer</type>\n"
                "  </variable>\n"
                '  <variable id="phv000002.v1">\n'
                "    <name>CODE_VAR</name>\n"
                "    <type>encoded value</type>\n"
                "  </variable>\n"
                "</data_table>\n",
                encoding="utf-8",
            )

            type_map = load_source_type_map(Path(tmp))

        self.assertEqual(type_map["phv000001"], "continuous")
        self.assertEqual(type_map["numeric_var"], "continuous")
        self.assertEqual(type_map["phv000002"], "categorical")
        self.assertEqual(type_map["code_var"], "categorical")

    def test_count_rows_per_visit_returns_sorted_string_keys(self) -> None:
        df = pd.DataFrame({"visit": ["year_2", "baseline", "baseline"]})

        self.assertEqual(count_rows_per_visit(df, "visit"), {"baseline": 2, "year_2": 1})
        self.assertEqual(count_rows_per_visit(df, "missing_visit"), {})

    def test_compute_joint_distributions_uses_phv_name_map_and_normalized_keys(self) -> None:
        df = pd.DataFrame(
            {
                "STATUS": [1, 1, 0],
                "FLAG": ["Y", "Y", "N"],
            }
        )

        joint = _compute_joint_distributions(
            df,
            [("phv000001", "phv000002")],
            {"phv000001": "STATUS", "phv000002": "FLAG"},
        )

        self.assertEqual(
            joint,
            {
                "phv000001+phv000002": {
                    "0": {"N": 1},
                    "1": {"Y": 2},
                }
            },
        )


    def test_scope_columns_to_yaml_phvs_resolves_and_lowercases(self) -> None:
        yaml_phvs = {"phv00007567", "phv00172165", "phv99999999"}
        name_map = {"phv00007567": "A40", "phv00172165": "AST"}
        scoped = scope_columns_to_yaml_phvs(yaml_phvs, name_map)
        # Resolved names are lowercased; the unresolved PHV falls back to its id.
        self.assertEqual(scoped, {"a40", "ast", "phv99999999"})

    def test_yaml_dir_alone_does_not_scope_columns(self) -> None:
        # dm-bip's QAQC passes --yaml-dir for crosstabs and needs every
        # column; scoping must stay opt-in.
        args = _parse_args(["--cohort", "X", "--yaml-dir", "specs"])
        self.assertFalse(args.scope_to_yaml)

    def test_scope_to_yaml_requires_yaml_dir(self) -> None:
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            _parse_args(["--cohort", "X", "--scope-to-yaml"])


class ScopedExtractCacheGuardTests(unittest.TestCase):
    """--scope-to-yaml with no resolvable PHV names must fail before any output.

    An extract made against an empty cache is near-empty, and the staleness
    check compares against the PHVs it *attempted*, so every later run would
    reuse it. The source tree below is valid, so a missing guard shows up as a
    run dir and a ``latest_source`` symlink under the output dir.
    """

    PHV = "phv00000001"

    def _fixture(self, root: Path) -> tuple[Path, Path, Path, Path]:
        src = root / "src"
        consent = src / "synth_phs000001_c1"
        consent.mkdir(parents=True)
        (consent / "synthetic.pht000001.MULTI.txt").write_text(
            "dbGaP_Subject_ID\tVALUE\nA\t1\nB\t2\n", encoding="utf-8"
        )
        specs = root / "specs"
        specs.mkdir()
        (specs / "synth.yaml").write_text(
            f"slot: 'source.{self.PHV}.v1.p1'\n", encoding="utf-8"
        )
        return src, specs, root / "out", root / "cache"

    def _run(self, src: Path, specs: Path, out: Path, cache: Path | None) -> None:
        argv = [
            "--cohort", "synth", "--source-root", str(src),
            "--yaml-dir", str(specs), "--output-dir", str(out),
            "--scope-to-yaml", "--no-joint-distributions",
        ]
        if cache is not None:
            argv += ["--cache-dir", str(cache)]
        main(argv)

    def test_empty_cache_exits_and_writes_no_extract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src, specs, out, cache = self._fixture(Path(tmp))
            (cache / "pheno_variable_summaries").mkdir(parents=True)
            with self.assertRaises(SystemExit) as ctx:
                self._run(src, specs, out, cache)
            self.assertIn("resolved no PHV names", str(ctx.exception))
            self.assertFalse(out.exists(), "guard must fire before the run dir exists")

    def test_missing_cache_dir_exits_and_writes_no_extract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src, specs, out, cache = self._fixture(Path(tmp))
            with self.assertRaises(SystemExit) as ctx:
                self._run(src, specs, out, cache)
            self.assertIn("resolved no PHV names", str(ctx.exception))
            self.assertFalse(out.exists())

    def test_populated_cache_passes_the_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src, specs, out, cache = self._fixture(Path(tmp))
            pvs = cache / "pheno_variable_summaries"
            pvs.mkdir(parents=True)
            (pvs / "synth.pht000001.v1.data_dict.xml").write_text(
                f'<data_table><variable id="{self.PHV}.v1"><name>VALUE</name>'
                "</variable></data_table>",
                encoding="utf-8",
            )
            self._run(src, specs, out, cache)
            self.assertTrue((out / "latest_source").exists())


if __name__ == "__main__":
    unittest.main()