"""Source-extractor fixes tracked in HV #1002: numeric moments and ranges for columns typed categorical.

All fixtures are synthetic; summaries are aggregate metadata only.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

HV_DATAQC_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = HV_DATAQC_DIR.parent
for _p in (REPO_ROOT, HV_DATAQC_DIR, HV_DATAQC_DIR / "compare"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import pandas as pd  # noqa: E402

from hv_dataqc.compare.expected_summary import (  # noqa: E402
    _aggregate_source_summaries,
    _expected_summary_for_entry,
    build_expected_summary,
)
from hv_dataqc.compare.expr_eval import source_value_after_spec  # noqa: E402
from hv_dataqc.extract_source.extract_source_summaries import (  # noqa: E402
    apply_quasi_identifier_suppression,
    compute_variable_summary,
    summarize_after_spec,
)
from hv_dataqc.hv_dataqc_common import MAX_CATEGORICAL_KEYS  # noqa: E402

TROP_EXPR = "case(({phv1} == 'U', 0.003), (is_numeric({phv1}), {phv1}))"
TROP_FILTER = "is_numeric({phv1}) or str({phv1}) == 'U'"


def _trop_series() -> pd.Series:
    # ARIC trop_v5 shape: many distinct numbers plus the below-detection code 'U'.
    numbers = [str(round(0.01 * i, 2)) for i in range(1, MAX_CATEGORICAL_KEYS + 30)]
    return pd.Series(numbers + ["U"] * 20 + [None] * 5)


class CategoricalAfterSpecExtractTests(unittest.TestCase):
    """A categorical-typed column a numeric slot reads carries after-spec moments."""

    def test_truncated_mixed_column_gets_moments(self) -> None:
        series = _trop_series()
        summary = compute_variable_summary(series, forced_type="categorical")
        self.assertEqual(summary["type"], "categorical")
        self.assertTrue(summary.get("distribution_truncated"))
        self.assertNotIn("mean", summary)
        apply = source_value_after_spec(TROP_EXPR, TROP_FILTER, "phv1")
        after = summarize_after_spec(series, apply, keep_unchanged=True)
        numbers = pd.to_numeric(series, errors="coerce").dropna().tolist()
        expected = numbers + [0.003] * 20
        self.assertEqual(after["n_valid"], len(expected))
        self.assertAlmostEqual(after["mean"], sum(expected) / len(expected), places=4)
        self.assertEqual(after["min"], 0.003)

    def test_unchanged_numeric_column_kept_when_categorical(self) -> None:
        apply = source_value_after_spec(None, "is_numeric({phv1})", "phv1")
        series = pd.Series(["120", "130", "140"])
        self.assertIsNone(summarize_after_spec(series, apply))
        after = summarize_after_spec(series, apply, keep_unchanged=True)
        self.assertEqual((after["n_valid"], after["mean"], after["rows_changed"]), (3, 130.0, 0))

    def test_mostly_text_column_gets_no_moments(self) -> None:
        apply = source_value_after_spec(None, None, "phv1")
        series = pd.Series(["A", "B", "C", "1"])
        self.assertIsNone(summarize_after_spec(series, apply, keep_unchanged=True))


class CategoricalNumericRangeExtractTests(unittest.TestCase):
    """A truncated categorical column of numbers carries its numeric extremes."""

    def test_truncated_numeric_codes_carry_range(self) -> None:
        values = [str(v) for v in range(80, 80 + MAX_CATEGORICAL_KEYS + 40)] + ["A"]
        summary = compute_variable_summary(pd.Series(values), forced_type="categorical")
        self.assertTrue(summary.get("distribution_truncated"))
        self.assertEqual((summary["numeric_min"], summary["numeric_max"]),
                         (80.0, float(80 + MAX_CATEGORICAL_KEYS + 39)))

    def test_complete_distribution_carries_no_extra_range(self) -> None:
        summary = compute_variable_summary(pd.Series(["1", "2", "9"]), forced_type="categorical")
        self.assertNotIn("numeric_min", summary)

    def test_truncated_text_column_carries_no_range(self) -> None:
        values = [f"code{i}" for i in range(MAX_CATEGORICAL_KEYS + 5)] + ["1", "2"]
        summary = compute_variable_summary(pd.Series(values), forced_type="categorical")
        self.assertNotIn("numeric_min", summary)

    def test_quasi_identifier_column_drops_extremes(self) -> None:
        values = [str(v) for v in range(40, 40 + MAX_CATEGORICAL_KEYS + 10)]
        summary = compute_variable_summary(pd.Series(values), forced_type="categorical")
        summary["after_spec"] = {"n_valid": 3, "mean": 50.0, "min": 40.0, "max": 60.0}
        suppressed = apply_quasi_identifier_suppression(summary, "age_at_visit")
        self.assertNotIn("numeric_min", suppressed)
        self.assertNotIn("numeric_max", suppressed)
        self.assertNotIn("min", suppressed["after_spec"])
        self.assertNotIn("max", suppressed["after_spec"])
        self.assertEqual(suppressed["after_spec"]["mean"], 50.0)


def _trunc_cat(n_valid: int, **extra) -> dict:
    return {
        "type": "categorical", "n_total": n_valid, "n_valid": n_valid, "n_missing": 0, "pct_missing": 0.0,
        "distribution": {"0.01": {"n": n_valid // 2, "pct": 50.0}, "__other__": {"n": n_valid // 2, "pct": 50.0}},
        "distribution_truncated": True, **extra,
    }


class CompareConsumesCategoricalAfterSpecTests(unittest.TestCase):
    """The compare reads after-spec moments and numeric extremes of categorical-typed columns."""

    def test_categorical_after_spec_part_is_a_measurement(self) -> None:
        src = _trunc_cat(140, after_spec={"n_valid": 140, "rows_changed": 20, "mean": 0.05, "sd": 0.02,
                                          "min": 0.003, "max": 0.9, "median": 0.04})
        entry = {"phv_id": "phv1", "value_exprs": [TROP_EXPR], "filter_rows": TROP_FILTER, "_source_summary": src}
        part = _expected_summary_for_entry(entry, {})
        self.assertEqual(part["type"], "continuous")
        self.assertEqual((part["n_valid"], part["mean"], part["min"]), (140, 0.05, 0.003))
        self.assertNotIn("distribution", part)

    def test_pool_counts_categorical_after_spec_part_as_having_a_mean(self) -> None:
        # ARIC troponin pool: trop_v5 (14% of values) is typed categorical.
        trop_v5 = _trunc_cat(140, after_spec={"n_valid": 140, "rows_changed": 20, "mean": 0.05, "sd": 0.02,
                                              "min": 0.003, "max": 0.9, "median": 0.04})
        other = {"type": "continuous", "n_total": 860, "n_valid": 860, "n_missing": 0, "pct_missing": 0.0,
                 "mean": 0.04, "sd": 0.02, "min": 0.001, "max": 1.2}
        entries = [
            {"phv_id": "phv1", "value_exprs": [TROP_EXPR], "filter_rows": TROP_FILTER, "_source_summary": trop_v5},
            {"phv_id": "phv2", "_source_summary": other},
        ]
        expected = build_expected_summary(entries, {})
        self.assertEqual(expected["type"], "continuous")
        self.assertNotIn("_moments_unsupported", expected)
        self.assertNotIn("_moments_partial", expected)
        self.assertAlmostEqual(expected["mean"], (140 * 0.05 + 860 * 0.04) / 1000, places=6)
        self.assertEqual((expected["min"], expected["max"]), (0.001, 1.2))

    def test_categorical_without_after_spec_moments_still_counts_as_missing_mean(self) -> None:
        trop_v5 = _trunc_cat(140)
        other = {"type": "continuous", "n_total": 860, "n_valid": 860, "mean": 0.04, "sd": 0.02}
        pooled = _aggregate_source_summaries([trop_v5, other])
        self.assertIn("_moments_unsupported", pooled)

    def test_truncated_categorical_range_completes_the_pool(self) -> None:
        # ARIC systolic BP pool: one column typed categorical with a truncated distribution.
        sbp_cat = _trunc_cat(500, numeric_min=72.0, numeric_max=230.0)
        sbp_cont = {"type": "continuous", "n_total": 300, "n_valid": 300, "mean": 120.0, "sd": 15.0,
                    "min": 80.0, "max": 210.0}
        pooled = _aggregate_source_summaries([sbp_cat, sbp_cont])
        self.assertNotIn("_range_incomplete", pooled)
        self.assertEqual((pooled["min"], pooled["max"]), (72.0, 230.0))

    def test_truncated_categorical_without_range_stays_incomplete(self) -> None:
        sbp_cont = {"type": "continuous", "n_total": 300, "n_valid": 300, "min": 80.0, "max": 210.0}
        pooled = _aggregate_source_summaries([_trunc_cat(500), sbp_cont])
        self.assertTrue(pooled.get("_range_incomplete"))

    def test_range_survives_build_expected_summary(self) -> None:
        entries = [
            {"phv_id": "phv1", "_source_summary": _trunc_cat(500, numeric_min=72.0, numeric_max=230.0)},
            {"phv_id": "phv2", "_source_summary": {"type": "continuous", "n_total": 300, "n_valid": 300,
                                                   "mean": 120.0, "sd": 15.0, "min": 80.0, "max": 210.0}},
        ]
        expected = build_expected_summary(entries, {})
        self.assertNotIn("_range_incomplete", expected)
        self.assertEqual((expected["min"], expected["max"]), (72.0, 230.0))


if __name__ == "__main__":
    unittest.main()
