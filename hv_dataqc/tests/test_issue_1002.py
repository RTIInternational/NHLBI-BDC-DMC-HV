"""Regression tests for the compare-tool fixes tracked in HV #1002.

Each test class names the fix (T1-T16) and reproduces the shape of the
2026-12-10 finding it addresses. All fixtures are aggregate metadata only;
no participant-level rows are used.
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

from hv_dataqc.compare.checks.consent_boundary import check_c18_consent_boundary  # noqa: E402
from hv_dataqc.compare.known_issues import apply_known_issues  # noqa: E402
from hv_dataqc.compare.checks.cross_variable import check_c12_value_mapping_coverage  # noqa: E402
from hv_dataqc.compare.checks.distributions import check_c4_mean_preservation  # noqa: E402
from hv_dataqc.compare.expr_eval import combines_columns  # noqa: E402
from hv_dataqc.compare.checks.missing_values import check_c3_missing_accounting  # noqa: E402
from hv_dataqc.compare.expected_summary import (  # noqa: E402
    _expected_summary_from_case_entry,
    build_expected_summary,
)
from hv_dataqc.compare.yaml_crosswalk import (  # noqa: E402
    _extract_conversion_factor,
    _unit_conversion_factor,
)
from hv_dataqc.compare.expr_eval import (  # noqa: E402
    codes_passing,
    parse_filters,
)


def _cat(counts: dict[str, int], **extra) -> dict:
    total = sum(counts.values())
    return {
        "type": "categorical", "n_total": total, "n_valid": total, "n_missing": 0,
        "pct_missing": 0.0,
        "distribution": {k: {"n": v, "pct": round(v / total * 100, 2)} for k, v in counts.items()},
        **extra,
    }


class T4MissingAnswersEmitNoRecordTests(unittest.TestCase):
    """C3 on a harmonized side with no null rows judges n_valid, not the rate."""

    def test_no_row_for_missing_with_n_valid_preserved_is_info(self) -> None:
        # WHI atrial fibrillation shape: source 9.41% missing, harmonized emits
        # no record for blank answers, n_valid unchanged.
        src = {"n_total": 10000, "n_valid": 9059, "pct_missing": 9.41}
        out = {"n_total": 9059, "n_valid": 9059, "pct_missing": 0.0}
        result = check_c3_missing_accounting(src, out, "atrialfb")
        self.assertEqual(result.status, "INFO")
        self.assertIn("emit no record", result.message)

    def test_no_row_for_missing_but_n_valid_lost_still_fails(self) -> None:
        src = {"n_total": 10000, "n_valid": 9000, "pct_missing": 10.0}
        out = {"n_total": 8000, "n_valid": 8000, "pct_missing": 0.0}
        result = check_c3_missing_accounting(src, out, "lossy")
        self.assertEqual(result.status, "FAIL")
        self.assertIn("n_valid mismatch", result.message)

    def test_no_row_for_missing_small_n_valid_shift_warns(self) -> None:
        src = {"n_total": 10000, "n_valid": 9000, "pct_missing": 10.0}
        out = {"n_total": 8900, "n_valid": 8900, "pct_missing": 0.0}
        result = check_c3_missing_accounting(src, out, "shift")
        self.assertEqual(result.status, "WARN")

    def test_partial_confidence_keeps_partial_message(self) -> None:
        src = {"n_total": 10000, "n_valid": 9000, "pct_missing": 10.0,
               "_comparison_confidence": "partial"}
        out = {"n_total": 8000, "n_valid": 8000, "pct_missing": 0.0}
        result = check_c3_missing_accounting(src, out, "partial")
        self.assertEqual(result.status, "WARN")
        self.assertIn("Partial expected", result.message)

    def test_harmonized_with_null_rows_keeps_rate_comparison(self) -> None:
        # Harmonized still carries null rows -> the rate is meaningful.
        src = {"n_total": 1000, "n_valid": 900, "pct_missing": 10.0}
        out = {"n_total": 1000, "n_valid": 700, "pct_missing": 30.0}
        result = check_c3_missing_accounting(src, out, "real change")
        self.assertEqual(result.status, "FAIL")
        self.assertIn("Large missing rate change", result.message)

    def test_source_without_missing_unchanged(self) -> None:
        src = {"n_total": 1000, "n_valid": 1000, "pct_missing": 0.0}
        out = {"n_total": 1000, "n_valid": 1000, "pct_missing": 0.0}
        result = check_c3_missing_accounting(src, out, "complete")
        self.assertEqual(result.status, "PASS")



class FilterRowsIntegrationTests(unittest.TestCase):
    """Expression evaluation for case()/filter codes, the truncation guard, and C12."""

    def test_membership_filter_keeps_listed_codes(self) -> None:
        parsed = parse_filters("str({phv00000001}) in ['0', '1', '9']")
        self.assertEqual(codes_passing(parsed, "phv00000001", ["0", "1", "2", "9", "Q"]), {"0", "1", "9"})

    def test_numeric_equality_matches_decimal_code(self) -> None:
        # MESA afib flutter block: {phv00090305} == 427.32
        parsed = parse_filters("{phv00090305} == 427.32")
        self.assertEqual(codes_passing(parsed, "phv00090305", ["427.3", "427.31", "427.32"]), {"427.32"})

    def test_or_chain_of_equalities(self) -> None:
        parsed = parse_filters("{phv00177928} == 0 or {phv00177928} == 1 or {phv00177928} == 7")
        self.assertEqual(codes_passing(parsed, "phv00177928", ["0", "1", "2", "7.0"]), {"0", "1", "7.0"})

    def test_truncated_distribution_is_not_filtered_by_code(self) -> None:
        # A kept code may be folded into __other__, so subtracting by code is
        # not exact: only blank rows are removed and the result is partial.
        summary = _cat({"1": 10, "2": 5, "__other__": 50}, distribution_truncated=True)
        summary.update(n_total=70, n_valid=65, n_missing=5, pct_missing=7.14)
        entry = {
            "yaml_file": "x.yaml", "phv_id": "phv00000001", "entity_class": "Condition",
            "_source_summary": summary, "filter_rows": "str({phv00000001}) in ['1']",
        }
        expected = build_expected_summary([entry], {"phv00000001": summary})
        self.assertEqual(expected["n_total"], 65)
        self.assertEqual(expected["_comparison_confidence"], "partial")
        self.assertEqual(expected["_filter_rows_removed"][0]["basis"], "missing_only")

    def test_expected_n_uses_filtered_rows(self) -> None:
        # MESA afib flutter shape with a categorical source summary: 240 coded
        # rows, of which 17 are 427.32; the block emits only those.
        summary = _cat({"427.3": 2, "427.31": 221, "427.32": 17})
        entry = {
            "yaml_file": "afib.yaml", "phv_id": "phv00090305", "entity_class": "Condition",
            "_source_summary": summary, "filter_rows": "{phv00090305} == 427.32",
        }
        expected = build_expected_summary([entry], {"phv00090305": summary})
        self.assertEqual(expected["n_valid"], 17)
        self.assertEqual(expected["_comparison_confidence"], "exact")

    def test_unevaluable_filter_marks_partial(self) -> None:
        summary = _cat({"0": 30, "1": 20})
        entry = {
            "yaml_file": "fhx.yaml", "phv_id": "phv00000001", "entity_class": "Condition",
            "_source_summary": summary,
            "filter_rows": "{phv00000002} == 1 and str({phv00000001}) in ['0', '1']",
        }
        expected = build_expected_summary([entry], {"phv00000001": summary})
        self.assertEqual(expected["_comparison_confidence"], "partial")

    def test_c12_codes_excluded_by_filter_are_info(self) -> None:
        # CHS positive-only block: filter keeps '1'; code 0 is deliberately dropped.
        match = {
            "_yaml_entries": [{
                "yaml_file": "hosp.yaml", "phv_id": "phv00101492",
                "value_map": {"1": "PRESENT"}, "filter_rows": "str({phv00101492}) in ['1']",
            }],
            "_source_summaries_by_phv": {"phv00101492": _cat({"0": 12, "1": 40})},
        }
        [result] = check_c12_value_mapping_coverage(match, {"phv00101492": {"0", "1", "9"}})
        self.assertEqual(result.status, "INFO")
        self.assertIn("excluded by the block's filter_rows", result.message)

    def test_c12_unfiltered_gap_still_warns(self) -> None:
        # CHS ahiov50 shape: code 8 observed, not mapped, not filtered -> real gap.
        match = {
            "_yaml_entries": [{
                "yaml_file": "ahi.yaml", "phv_id": "phv00199979", "value_map": {"1": "< 50", "2": ">50"},
            }],
            "_source_summaries_by_phv": {"phv00199979": _cat({"1": 10, "2": 5, "8": 478})},
        }
        [result] = check_c12_value_mapping_coverage(match, {"phv00199979": {"1", "2", "8"}})
        self.assertEqual(result.status, "WARN")



def _harmonized_with_groups(rows: dict[str, int], dup: dict[str, int]) -> dict:
    return {
        "consent_group_file_status": {
            g: {"Participant": {"status": "loaded", "rows": n}, "Person": {"status": "loaded", "rows": n}}
            for g, n in rows.items()
        },
        "duplicate_stats": {
            e: {"n_total_rows": sum(rows.values()), "n_duplicate_rows": dup["rows"],
                "n_duplicate_groups": dup["groups"]}
            for e in ("Participant", "Person")
        },
    }


class T3ConsentBoundaryTests(unittest.TestCase):
    """C18 FAILs when a subject appears in more than one consent group."""

    def test_aric_shape_fails(self) -> None:
        # ARIC 2026-12-10: 15,162 Participant rows in each of two groups, all duplicated.
        harmonized = _harmonized_with_groups({"c1": 15162, "c2": 15162}, {"rows": 30324, "groups": 15162})
        results = {r.variable: r for r in check_c18_consent_boundary(harmonized)}
        self.assertEqual(results["Participant_consent_boundary"].status, "FAIL")
        self.assertEqual(results["Participant_consent_boundary"].detail["n_extra_copies"], 15162)

    def test_scaled_groups_pass(self) -> None:
        harmonized = _harmonized_with_groups({"c1": 13163, "c2": 1926}, {"rows": 0, "groups": 0})
        statuses = {r.variable: r.status for r in check_c18_consent_boundary(harmonized)}
        self.assertEqual(statuses, {"Participant_consent_boundary": "PASS", "Person_consent_boundary": "PASS"})

    def test_single_group_skips(self) -> None:
        harmonized = _harmonized_with_groups({"c1": 100}, {"rows": 0, "groups": 0})
        [result] = check_c18_consent_boundary(harmonized)
        self.assertEqual(result.status, "SKIP")

    def test_known_issue_cannot_suppress_c18(self) -> None:
        harmonized = _harmonized_with_groups({"c1": 10, "c2": 10}, {"rows": 20, "groups": 10})
        results = check_c18_consent_boundary(harmonized)
        known = [{"checks": ["C18"], "variable_key": "Participant_consent_boundary", "summary": "x"}]
        out, suppressed = apply_known_issues(results, known)
        self.assertEqual(suppressed, 0)
        self.assertIn("FAIL", {r.status for r in out})



class T5ConversionFactorTests(unittest.TestCase):
    """Scalar factors are read from every branch of a value expression."""

    def test_conditional_branch_scalar_is_not_a_global_factor(self) -> None:
        # COPDGene spo2: only values <= 1 are scaled; the rest are copied.
        expr = "case(({phv00159589} <= 1, {phv00159589} * 100), (True, {phv00159589}))"
        self.assertIsNone(_extract_conversion_factor(expr))

    def test_compound_product(self) -> None:
        # FHS height: hundredths of an inch to cm.
        self.assertAlmostEqual(_extract_conversion_factor("({phv00001367} / 100) * 2.54"), 0.0254)

    def test_case_arms_with_same_scalar_and_null_guard_on_other_column(self) -> None:
        # FHS hs-cTnI: pg/mL -> ng/mL in both value branches; the None branch tests CTNI_I.
        expr = ("case(({phv00141866} >= 0.79, ({phv00141866} / 1000)), "
                "({phv00141868} == 1, None), (True, {phv00141866} / 1000))")
        self.assertAlmostEqual(_extract_conversion_factor(expr), 0.001)

    def test_top_code_constant_branch_is_ignored(self) -> None:
        # FHS weight: lb -> kg, values >= 300 lb top-coded to a constant.
        expr = "case(({phv00370148} < 300, {phv00370148} * 0.453592), ({phv00370148} >= 300, 136.0776))"
        self.assertAlmostEqual(_extract_conversion_factor(expr), 0.453592)

    def test_simple_and_copy(self) -> None:
        self.assertEqual(_extract_conversion_factor("{phv00105771} * 7"), 7.0)
        self.assertIsNone(_extract_conversion_factor("{phv00105771}"))
        self.assertIsNone(_extract_conversion_factor("0.0 + {phv00000001} + {phv00000002}"))

    def test_mass_concentration_unit_pair(self) -> None:
        # JHS urine albumin unit_conversion mg/dL -> mg/L.
        self.assertEqual(_unit_conversion_factor({"source_unit": "mg/dL", "target_unit": "mg/L"}), 10.0)



class T6MultiColumnValueTests(unittest.TestCase):
    """A value computed from several columns skips mean/SD, keeps N."""

    def test_combines_columns(self) -> None:
        # CARDIA alcohol: wine + beer + liquor drinks per week.
        self.assertTrue(combines_columns("0.0 + {phv00000001} + {phv00000002} + {phv00000003}"))
        self.assertTrue(combines_columns("{phv00403004} / {phv00403006} * 1000"))
        self.assertFalse(combines_columns("case(({phv00000002} == 1, None), (True, {phv00000001} / 1000))"))

    def test_pool_with_multi_column_block_skips_c4(self) -> None:
        cont = {"type": "continuous", "n_total": 100, "n_valid": 90, "n_missing": 10,
                "mean": 0.85, "sd": 2.6, "min": 0.0, "max": 40.0}
        entry = {"yaml_file": "alcohol.yaml", "phv_id": "phv00000001", "_source_summary": cont,
                 "value_combines_columns": True}
        expected = build_expected_summary([entry], {"phv00000001": cont})
        self.assertEqual(expected["n_valid"], 90)
        out = {"type": "continuous", "n_valid": 90, "mean": 5.44, "sd": 10.2}
        self.assertEqual(check_c4_mean_preservation(expected, out, "wine").status, "SKIP")


if __name__ == "__main__":
    unittest.main()


class T7CaseFirstMatchTests(unittest.TestCase):
    """case() branches are counted first-match, as linkml-map evaluates them."""

    def test_earlier_null_branch_claims_rows(self) -> None:
        # WHI diabetes shape: code 9 is sent to None first, so the later
        # catch-all on the same column must not count it again.
        src = _cat({"0": 50, "1": 30, "9": 20}, _pht="pht000001")
        entry = {"value_exprs": [
            'case(({phv00000001} == 9, None), ({phv00000001} >= 1, "PRESENT"), ({phv00000001} == 0, "ABSENT"))'
        ]}
        out = _expected_summary_from_case_entry(entry, src, {"phv00000001": src})
        self.assertEqual(out["distribution"]["PRESENT"]["n"], 30)
        self.assertEqual(out["distribution"]["ABSENT"]["n"], 50)

    def test_disjoint_two_column_branches_stay_exact(self) -> None:
        # HCHS cig_smok shape: (A==1 and B==1), (A==1 and B==2), (A==1 and B==3)
        # share A==1 but are disjoint cells of the A x B crosstab.
        src = _cat({"0": 60, "1": 40}, _pht="pht000002")
        joint = {"pht000002": {"phv00000001+phv00000002": {"1": {"1": 10, "2": 5, "3": 25}}}}
        entry = {"value_exprs": [
            'case(({phv00000001} == 1 and {phv00000002} == 1, "CURRENT"), '
            '({phv00000001} == 1 and {phv00000002} == 2, "CURRENT"), '
            '({phv00000001} == 1 and {phv00000002} == 3, "FORMER"), (True, None))'
        ]}
        out = _expected_summary_from_case_entry(entry, src, {"phv00000001": src}, joint)
        self.assertEqual(out["_comparison_confidence"], "exact")
        self.assertEqual(out["distribution"]["CURRENT"]["n"], 15)
        self.assertEqual(out["distribution"]["FORMER"]["n"], 25)

    def test_overlapping_two_column_branch_is_unsupported(self) -> None:
        src = _cat({"0": 60, "1": 40}, _pht="pht000002")
        joint = {"pht000002": {"phv00000001+phv00000002": {"1": {"1": 10, "2": 5, "3": 25}}}}
        entry = {"value_exprs": [
            'case(({phv00000001} == 1 and {phv00000002} == 1, "CURRENT"), '
            '({phv00000001} == 1 and {phv00000002} == 1, "OTHER"))'
        ]}
        out = _expected_summary_from_case_entry(entry, src, {"phv00000001": src}, joint)
        self.assertEqual(out["_comparison_confidence"], "unsupported")

    def test_single_column_branch_after_joint_cell_subtracts_it(self) -> None:
        # WHI ven_thromb shape: A==0 ABSENT; A==1 and B==1 PRESENT; A==1 HISTORICAL.
        src = _cat({"0": 60, "1": 40}, _pht="pht000003")
        joint = {"pht000003": {"phv00000001+phv00000002": {"1": {"1": 15, "0": 25}}}}
        entry = {"value_exprs": [
            'case(({phv00000001} == 0, "ABSENT"), ({phv00000001} == 1 and {phv00000002} == 1, "PRESENT"), '
            '({phv00000001} == 1, "HISTORICAL"))'
        ]}
        out = _expected_summary_from_case_entry(entry, src, {"phv00000001": src}, joint)
        self.assertEqual(out["_comparison_confidence"], "exact")
        self.assertEqual(
            {k: v["n"] for k, v in out["distribution"].items()},
            {"ABSENT": 60, "PRESENT": 15, "HISTORICAL": 25},
        )



from hv_dataqc.compare.checks.clinical_ranges import check_c9_clinical_range  # noqa: E402
from hv_dataqc.compare.checks.cross_variable import (  # noqa: E402
    check_c10_cross_variable,
    sibling_mapped_codes,
)
from hv_dataqc.compare.checks.distributions import (  # noqa: E402
    check_c6_sd_preservation,
    check_c7_categorical_distribution,
)
from hv_dataqc.compare.checks.visit_n import (  # noqa: E402
    _synthesize_source_visit_counts,
    check_c8_visit_distribution,
)
from hv_dataqc.compare.expr_eval import nulls_rows_by_other_column  # noqa: E402

_VISIT_YAML = """
- class_derivations:
    Visit:
      populated_from: pht000010
      filter_rows: '{phv00000011} == 3 and {phv00000012} == 2'
      slot_derivations:
        name:
          value: YEAR 2
---
- class_derivations:
    Visit:
      populated_from: pht000020
      filter_rows: '{phv00000021} == 4'
      slot_derivations:
        name:
          value: NON-ROUTINE
---
- class_derivations:
    Visit:
      populated_from: pht000030
      slot_derivations:
        name:
          value: EXAM 1
---
- class_derivations:
    Visit:
      populated_from: pht000030
      slot_derivations:
        name:
          value: EXAM 2
"""


def _write_visit_yaml(tmp: str) -> Path:
    yaml_dir = Path(tmp)
    (yaml_dir / "visit.yaml").write_text(_VISIT_YAML, encoding="utf-8")
    return yaml_dir


_VISIT_SOURCE = {
    "total_rows_by_pht": {"pht000010": 615565, "pht000020": 15801, "pht000030": 100},
    "joint_distributions_by_pht": {
        "pht000010": {"phv00000011+phv00000012": {"1": {"0": 143184}, "3": {"1": 57939, "2": 55243}}},
    },
    "variables_by_pht": {"pht000020": {"corevtyp": _cat({"1": 15000, "4": 763, "2": 38})}},
}


class T2VisitFilterTests(unittest.TestCase):
    """C8 synthesis counts only the rows a Visit block's filter_rows keeps (WHI YEAR 2, NON-ROUTINE)."""

    def test_filters_counted_from_crosstab_and_distribution(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            counts, _, unsupported = _synthesize_source_visit_counts(
                _VISIT_SOURCE, _write_visit_yaml(tmp), {"phv00000021": "COREVTYP"},
            )
        self.assertEqual(counts["YEAR 2"], 55243)
        self.assertEqual(counts["NON-ROUTINE"], 763)
        self.assertEqual(unsupported, [])

    def test_uncountable_filter_is_unsupported_not_full_table(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            counts, _, unsupported = _synthesize_source_visit_counts(_VISIT_SOURCE, _write_visit_yaml(tmp), {})
        self.assertNotIn("NON-ROUTINE", counts)
        self.assertEqual(unsupported[0]["pht"], "pht000020")


class T8VisitLabelTests(unittest.TestCase):
    """C8 visit synthesis and label handling."""

    def test_unfiltered_blocks_each_count_every_row(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            counts, _, _ = _synthesize_source_visit_counts(_VISIT_SOURCE, _write_visit_yaml(tmp), {})
        self.assertEqual((counts["EXAM 1"], counts["EXAM 2"]), (100, 100))

    def test_mismatched_auto_detected_column_falls_back_to_synthesis(self) -> None:
        import tempfile
        source = {**_VISIT_SOURCE, "rows_per_visit": {"1": 50, "6": 30, "9": 20}}
        harmonized = {"rows_per_visit": {"EXAM 1": 100, "EXAM 2": 100}}
        with tempfile.TemporaryDirectory() as tmp:
            results = check_c8_visit_distribution(source, harmonized, yaml_dir=_write_visit_yaml(tmp), phv_names={})
        by_var = {r.variable: r for r in results}
        self.assertEqual(by_var["visit_EXAM 1"].status, "PASS")
        self.assertNotIn("visit_TOTAL", by_var)


class T5NullArmOnOtherColumnTests(unittest.TestCase):
    """FHS troponin: a case() that nulls rows on another column makes moments approximate."""

    EXPR = "case(({phv00141866} >= 0.79, ({phv00141866} / 1000)), ({phv00141868} == 1, None), (True, {phv00141866} / 1000))"

    def test_detects_null_arm_on_other_column(self) -> None:
        self.assertTrue(nulls_rows_by_other_column(self.EXPR, "phv00141866"))
        self.assertFalse(nulls_rows_by_other_column("case(({phv00000001} == 9999, None), (True, {phv00000001}))", "phv00000001"))

    def test_partial_moments_soften_fail_to_warn_but_still_pass(self) -> None:
        src = {"type": "continuous", "mean": 0.329281, "sd": 8.7, "_moments_partial": "rows dropped by another column"}
        result = check_c4_mean_preservation(src, {"type": "continuous", "mean": 0.4023}, "ctni")
        self.assertEqual(result.status, "WARN")
        self.assertIn("partial", result.message)
        result = check_c6_sd_preservation(src, {"type": "continuous", "sd": 8.7}, "ctni")
        self.assertEqual(result.status, "PASS")


class T7StatusAliasTests(unittest.TestCase):
    """Status aliases are per block; an unevaluable status case() is partial."""

    def test_each_block_maps_its_own_codes(self) -> None:
        # HCHS asthma shape: block A 1 -> PRESENT, block B 1 -> ABSENT.
        entries = [
            {"entity_class": "Condition", "phv_id": "phv1", "value_map": {"0": "ABSENT", "1": "PRESENT"},
             "_source_summary": _cat({"0": 90, "1": 10})},
            {"entity_class": "Condition", "phv_id": "phv2", "value_map": {"1": "ABSENT", "3": "PRESENT"},
             "_source_summary": _cat({"1": 80, "3": 20})},
        ]
        expected = build_expected_summary(entries, {})
        self.assertEqual(expected["distribution"]["PRESENT"]["n"], 30)
        self.assertEqual(expected["distribution"]["ABSENT"]["n"], 170)

    def test_unevaluable_status_case_is_partial(self) -> None:
        entry = {
            "entity_class": "Condition", "phv_id": "phv00000001", "yaml_file": "asthma.yaml",
            "value_exprs": ["case(({phv00000001} == 0, 'ABSENT'), ({phv00000009} > 0, 'HISTORICAL'), (True, 'UNKNOWN'))"],
            "_source_summary": _cat({"0": 60, "1": 40}),
        }
        expected = build_expected_summary([entry], {})
        self.assertEqual(expected["_comparison_confidence"], "partial")

    def test_partial_missing_rate_difference_warns(self) -> None:
        src = {"n_total": 100, "n_valid": 39, "pct_missing": 61.2, "_comparison_confidence": "partial"}
        harmonized = {"n_total": 100, "n_valid": 50, "pct_missing": 49.81}
        self.assertEqual(check_c3_missing_accounting(src, harmonized, "trop").status, "WARN")


class T13EnumTitleTests(unittest.TestCase):
    """A spec value written as an enum title matches the code the output carries."""

    def test_title_folds_onto_code(self) -> None:
        src = _cat({"NOT_HISPANIC_OR_LATINO": 22022})
        harmonized = _cat({"OMOP:38003564": 22022})
        self.assertEqual(check_c7_categorical_distribution(src, harmonized, "ethnic").status, "PASS")

    def test_title_naming_several_codes_uses_the_one_present(self) -> None:
        src = _cat({"UNKNOWN": 11831})
        harmonized = _cat({"OMOP:45877986": 11831})
        self.assertEqual(check_c7_categorical_distribution(src, harmonized, "race").status, "PASS")


class T14CrossVariablePairingTests(unittest.TestCase):
    """C10 pairs SBP with DBP measured the same way instead of giving up."""

    RANGES = {
        "sbp": {"omop_codes": ["OMOP:S"]}, "dbp": {"omop_codes": ["OMOP:D"]},
        "_cross_variable_rules": {"sbp_gt_dbp": {"check": "mean(SBP) > mean(DBP)", "variables": ["sbp", "dbp"], "severity": "ERROR"}},
    }

    def test_pairs_on_method_suffix(self) -> None:
        harmonized = {
            "measurement_OMOP:S|auscultatory": {"observation_type": "OMOP:S", "mean": 131.8},
            "measurement_OMOP:S": {"observation_type": "OMOP:S", "mean": 125.5},
            "measurement_OMOP:D|auscultatory": {"observation_type": "OMOP:D", "mean": 78.7},
            "measurement_OMOP:D": {"observation_type": "OMOP:D", "mean": 73.9},
        }
        [result] = check_c10_cross_variable(harmonized, self.RANGES)
        self.assertEqual(result.status, "PASS")
        self.assertIn("2 pair(s) pass", result.message)

    def test_failing_pair_uses_rule_severity(self) -> None:
        harmonized = {
            "measurement_OMOP:S|a": {"observation_type": "OMOP:S", "mean": 60.0},
            "measurement_OMOP:D|a": {"observation_type": "OMOP:D", "mean": 80.0},
            "measurement_OMOP:S|b": {"observation_type": "OMOP:S", "mean": 120.0},
            "measurement_OMOP:D|b": {"observation_type": "OMOP:D", "mean": 80.0},
        }
        [result] = check_c10_cross_variable(harmonized, self.RANGES)
        self.assertEqual(result.status, "FAIL")
        self.assertIn("1 of 2", result.message)


class T15SiblingSlotTests(unittest.TestCase):
    """C12 counts a code mapped by another slot of the same spec for the same PHV."""

    def test_race_code_mapped_by_ethnicity_slot_is_covered(self) -> None:
        crosswalk = [
            {"_yaml_entries": [{"yaml_file": "demography.yaml", "phv_id": "phv00000001", "value_map": {"1": "WHITE", "2": "BLACK"}}]},
            {"_yaml_entries": [{"yaml_file": "demography.yaml", "phv_id": "phv00000001", "value_map": {"3": "HISPANIC"}}]},
        ]
        match = {**crosswalk[0], "_source_summaries_by_phv": {"phv00000001": _cat({"1": 5, "2": 4, "3": 1})}}
        [result] = check_c12_value_mapping_coverage(match, {}, sibling_mapped_codes(crosswalk))
        self.assertEqual(result.status, "PASS")


class T16RangeAndRoundingTests(unittest.TestCase):
    """C9 does not claim the transform introduced an extreme it cannot see in the source; C4 ignores display rounding."""

    def test_unknown_source_range_is_tagged(self) -> None:
        ranges = {"hct": {"oba_codes": ["OBA:H"], "omop_codes": [], "plausible_lo": 20, "plausible_hi": 65,
                          "red_flag_lo": 5, "red_flag_hi": 75}}
        harmonized = {"type": "continuous", "observation_type": "OBA:H", "min": 2.1, "max": 60.0}
        src = {"type": "continuous", "min": 17.3, "max": 61.6, "_range_incomplete": True}
        result = check_c9_clinical_range(harmonized, "hct", ranges, src_var=src)
        self.assertIn("[src range unknown]", result.message)
        self.assertNotIn("[out only]", result.message)

    def test_rounding_difference_passes(self) -> None:
        result = check_c4_mean_preservation({"type": "continuous", "mean": 0.024168}, {"type": "continuous", "mean": 0.0242}, "baso")
        self.assertEqual(result.status, "PASS")


class T7CaseCellTests(unittest.TestCase):
    """A status case() that switches columns is evaluated cell by cell on the crosstab."""

    def test_jhs_angina_shape_counts_exactly(self) -> None:
        # A = phv00400917 (ever), B = phv00400918 (current); blank cells included.
        joint = {"pht008725": {"phv00400917+phv00400918": {
            "N": {"nan": 10513}, "U": {"nan": 60},
            "Y": {"N": 235, "U": 5, "Y": 55, "nan": 2},
            "nan": {"K": 1, "N": 16374, "U": 7, "Y": 270, "nan": 53951},
        }}}
        entry = {
            "entity_class": "Condition", "phv_id": "phv00400917", "yaml_file": "angina.yaml",
            "value_exprs": ["case(({phv00400918} == 'Y', 'PRESENT'), ({phv00400917} == 'Y', 'HISTORICAL'), "
                            "({phv00400917} == 'N', 'ABSENT'), (str({phv00400917}) in ['U', 'K', 'R'], 'UNKNOWN'), "
                            "(str({phv00400918}) in ['U', 'K', 'R'], 'UNKNOWN'))"],
            "_source_summary": {**_cat({"N": 10513, "U": 60, "Y": 297}), "_pht": "pht008725"},
        }
        expected = build_expected_summary([entry], {}, joint)
        dist = {k: v["n"] for k, v in expected["distribution"].items()}
        self.assertEqual(dist, {"PRESENT": 325, "HISTORICAL": 242, "ABSENT": 10513, "UNKNOWN": 68})
        self.assertEqual(expected["_comparison_confidence"], "exact")


import tempfile  # noqa: E402
import xml.etree.ElementTree as ET  # noqa: E402

import pandas as pd  # noqa: E402

from hv_dataqc.compare.checks.duplicate_rows import (  # noqa: E402
    check_c14_duplicate_rows,
    check_c14_repeated_mappings,
)
from hv_dataqc.compare.cache_maps import determine_comparison_type, load_phv_value_codes_map  # noqa: E402
from hv_dataqc.compare.expr_eval import scalar_factor, source_value_after_spec  # noqa: E402
from hv_dataqc.extract_harmonized.extract_harmonized_summaries import compute_duplicate_stats  # noqa: E402
from hv_dataqc.extract_source.extract_source_summaries import (  # noqa: E402
    infer_variable_type,
    load_source_data,
    summarize_after_spec,
)
from hv_dataqc.extract_source.scan_yaml_phv_pairs import scan_yaml_for_value_rules  # noqa: E402
from hv_dataqc.hv_dataqc_common import dbgap_variable_type  # noqa: E402


class T1SourceReadTests(unittest.TestCase):
    """A '#' inside a free-text field no longer truncates the row."""

    def test_hash_in_data_keeps_later_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "c1"
            d.mkdir()
            (d / "phs1.pht000001.v1.p1.c1.Table.txt").write_text(
                "# Study accession: phs1\n# Table accession: pht000001\n\n"
                "dbGaP_Subject_ID\tNOTE\tVALUE\n1\tsee item #4\t7\n2\tok\t8\n",
                encoding="latin-1",
            )
            [(pht, df)] = list(load_source_data([d]))
        self.assertEqual(pht, "pht000001")
        self.assertEqual(df["VALUE"].tolist(), [7, 8])


class T9TypeTests(unittest.TestCase):
    """dbGaP type and value-based inference stop forcing measurements to categorical."""

    def _var(self, xml: str) -> ET.Element:
        return ET.fromstring(xml)

    def test_string_without_codes_is_not_authoritative(self) -> None:
        self.assertIsNone(dbgap_variable_type(self._var("<variable><type>string</type></variable>")))

    def test_sentinel_only_code_list_is_not_authoritative(self) -> None:
        var = self._var('<variable><type>encoded value</type><value code="999">Missing</value></variable>')
        self.assertIsNone(dbgap_variable_type(var))

    def test_sentinel_only_code_list_does_not_make_c11_expect_categorical(self) -> None:
        # FHS lab values declare only '. = Unknown' (BA_NUM, phv00172197).
        with tempfile.TemporaryDirectory() as tmp:
            pheno = Path(tmp) / "pheno_variable_summaries"
            pheno.mkdir()
            (pheno / "phs1.v1.pht000001.v1.lab.data_dict.xml").write_text(
                '<data_table><variable id="phv00000001.v1"><name>BA_NUM</name>'
                '<value code=".">Unknown</value></variable>'
                '<variable id="phv00000002.v1"><name>FLAG</name>'
                '<value code="1">Yes</value><value code="9">Unknown</value></variable></data_table>',
                encoding="utf-8",
            )
            codes = load_phv_value_codes_map(Path(tmp))
        self.assertEqual(set(codes), {"phv00000002"})
        detail = determine_comparison_type(
            {"phv_id": "phv00000001", "_yaml_entries": [{"entity_class": "MeasurementObservation"}]},
            {"type": "continuous"}, {}, codes)
        self.assertEqual(detail["expected_type"], "continuous")

    def test_real_code_list_stays_categorical(self) -> None:
        var = self._var('<variable><type>encoded value</type><value code="1">Yes</value><value code="0">No</value></variable>')
        self.assertEqual(dbgap_variable_type(var), "categorical")

    def test_fractional_low_cardinality_values_are_continuous(self) -> None:
        self.assertEqual(infer_variable_type(pd.Series([0.08, 0.1, 0.12, 0.08])), "continuous")
        self.assertEqual(infer_variable_type(pd.Series([0, 1, 9, 1])), "categorical")

    def test_pool_missing_means_is_not_compared(self) -> None:
        entries = [
            {"phv_id": "phv1", "_source_summary": {"type": "continuous", "n_total": 50, "n_valid": 50, "mean": 40.0, "sd": 3.0}},
            {"phv_id": "phv2", "_source_summary": {**_cat({"40": 30, "41": 20}), "distribution_truncated": True}},
        ]
        expected = build_expected_summary(entries, {})
        self.assertIn("no mean", expected["_moments_unsupported"])


class T11AfterSpecTests(unittest.TestCase):
    """Source moments are computed after the spec's own filter, null guards and remaps."""

    def test_mesa_tnfri1_shape(self) -> None:
        apply = source_value_after_spec(
            "case((is_numeric({phv00085029}) and {phv00085029} != -888 and {phv00085029} != -555, {phv00085029}), "
            "({phv00085029} == -555, 5000.0))", None, "phv00085029")
        summary = summarize_after_spec(pd.Series([1000.0, 2000.0, -888.0, -555.0]), apply)
        self.assertEqual(summary["n_valid"], 3)
        self.assertAlmostEqual(summary["mean"], 8000.0 / 3, places=3)

    def test_filter_drops_values(self) -> None:
        apply = source_value_after_spec(None, "is_numeric({phv1}) and {phv1} > 0", "phv1")
        summary = summarize_after_spec(pd.Series([4.0, 4.4, -9.0]), apply)
        self.assertEqual((summary["n_valid"], summary["min"]), (2, 4.0))

    def test_constant_converted_back_to_source_units(self) -> None:
        apply = source_value_after_spec("case(({phv1} >= 300, 136.0776), (True, {phv1} * 0.453592))", None, "phv1")
        self.assertAlmostEqual(apply(310.0), 300.0, places=3)

    def test_scaling_alone_changes_nothing(self) -> None:
        apply = source_value_after_spec("{phv1} * 10", None, "phv1")
        self.assertIsNone(summarize_after_spec(pd.Series([1.0, 2.0]), apply))

    def test_ternary_range_guard_drops_sentinels(self) -> None:
        # ARIC QT interval (qt_ekg.yaml): seconds -> ms with a range guard.
        expr = ('None if {phv1} is None or str({phv1}) == "" or not (0 < float({phv1}) < 9.99) '
                'else round(float({phv1}) * 1000)')
        self.assertEqual(scalar_factor(expr, "phv1"), 1000.0)
        apply = source_value_after_spec(expr, None, "phv1")
        summary = summarize_after_spec(pd.Series([0.38, 0.40, 9.999]), apply)
        self.assertEqual(summary["n_valid"], 2)
        self.assertAlmostEqual(summary["mean"], 0.39, places=6)

    def test_text_code_substituted_by_a_number_enters_the_moments(self) -> None:
        # ARIC troponin (troponin.yaml): 'U' (below detection) -> 0.003 ng/mL.
        apply = source_value_after_spec(
            "case(({phv1} == 'U', 0.003), (is_numeric({phv1}), {phv1}))",
            "is_numeric({phv1}) or str({phv1}) == 'U'", "phv1")
        summary = summarize_after_spec(pd.Series(["1.0", "U", "2.0", "U", None]), apply)
        self.assertEqual(summary["n_valid"], 4)
        self.assertAlmostEqual(summary["mean"], 3.006 / 4, places=6)

    def test_scanner_keeps_single_rule_columns(self) -> None:
        spec = """
- class_derivations:
    MeasurementObservation:
      populated_from: pht000001
      filter_rows: "is_numeric({phv00000001}) and {phv00000001} > 0"
      slot_derivations:
        value_quantity:
          class_derivations:
          - Quantity:
              slot_derivations:
                value_decimal:
                  populated_from: phv00000001
"""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "k.yaml").write_text(spec, encoding="utf-8")
            rules = scan_yaml_for_value_rules(Path(tmp))
        self.assertEqual(rules["phv00000001"], (None, "(is_numeric({phv00000001}) and {phv00000001} > 0)", ()))


class T10DuplicateTests(unittest.TestCase):
    """C14 counts excess copies, shared ids, cross-group copies and ABSENT+PRESENT pairs."""

    def test_extractor_counts(self) -> None:
        df = pd.DataFrame({
            "id": ["a", "b", "c", "c", "d"],
            "associated_participant": ["p1", "p1", "p2", "p2", "p3"],
            "associated_visit": ["v1", "v1", "v1", "v1", "v1"],
            "condition_concept": ["X", "X", "X", "X", "X"],
            "condition_status": ["PRESENT", "PRESENT", "ABSENT", "PRESENT", "ABSENT"],
        })
        groups = pd.Series(["g1", "g2", "g1", "g1", "g1"])
        stats = compute_duplicate_stats(df, "Condition", groups=groups)
        self.assertEqual((stats["n_duplicate_rows"], stats["n_excess_rows"]), (2, 1))
        self.assertEqual(stats["n_ids_with_conflicting_rows"], 1)
        self.assertEqual(stats["n_rows_in_several_groups"], 2)
        self.assertEqual(stats["n_absent_and_present"], 1)

    def test_c14_reports_new_counts(self) -> None:
        harmonized = {"duplicate_stats": {"Visit": {
            "n_total_rows": 10, "n_duplicate_rows": 0, "n_ids_with_conflicting_rows": 3, "n_shared_id_rows": 9,
        }}}
        [result] = check_c14_duplicate_rows(harmonized)
        self.assertEqual(result.variable, "Visit_id_uniqueness")

    def test_same_column_and_concept_in_two_spec_files(self) -> None:
        crosswalk = [{"_yaml_entries": [
            {"phv_id": "phv1", "harmonized_key": "condition_MONDO:1", "yaml_file": "chf.yaml"},
            {"phv_id": "phv1", "harmonized_key": "condition_MONDO:1", "yaml_file": "hist_hrtfail.yaml"},
        ]}]
        [result] = check_c14_repeated_mappings(crosswalk)
        self.assertIn("2 spec files", result.message)


from hv_dataqc.compare.expected_summary import (  # noqa: E402
    _aggregate_source_summaries,
    _expected_summary_for_entry,
)
from hv_dataqc.compare.expr_eval import case_outputs_by_cell  # noqa: E402


class Dec11RunTests(unittest.TestCase):
    """Defects the 2026-12-11 SBG run exposed once source summaries had means and per-value counts."""

    def test_passthrough_arm_is_not_dropped_from_the_count(self) -> None:
        # ARIC troponin: ('U' -> 0.003) then (is_numeric(x), x); the passthrough arm emits rows too.
        entry = {
            "phv_id": "phv1",
            "value_exprs": ["case(({phv1} == 'U', 0.003), (is_numeric({phv1}), {phv1}))"],
            "_source_summary": _cat({"0.01": 50, "0.02": 30, "U": 20}),
        }
        self.assertIsNone(_expected_summary_from_case_entry(entry, entry["_source_summary"], {}))

    def test_nested_case_arm_is_evaluated_by_cell(self) -> None:
        # CHS asthma: 0 -> ABSENT, 1 -> (onset 0 -> HISTORICAL, else PRESENT), else UNKNOWN.
        expr = ('case(({phv1} == 0, "ABSENT"), ({phv1} == 1, case(({phv2} == 0, "HISTORICAL"), '
                '(True, "PRESENT"))), (True, "UNKNOWN"))')
        cells = {("0", "nan"): 10, ("1", "0"): 4, ("1", "1"): 6, ("8", "nan"): 2}
        out = case_outputs_by_cell(expr, ["phv1", "phv2"], cells)
        self.assertEqual(out, {"ABSENT": 10, "HISTORICAL": 4, "PRESENT": 6, "UNKNOWN": 2})

    def test_after_spec_count_replaces_the_raw_count(self) -> None:
        # FHS NT-proBNP: values set to the assay floor (4) are nulled by the spec.
        src = {"type": "continuous", "n_total": 5000, "n_valid": 4025, "n_missing": 975, "mean": 90.0,
               "after_spec": {"n_valid": 3706, "rows_changed": 319, "mean": 97.4, "sd": 1.0, "min": 5.0,
                              "max": 900.0, "median": 50.0}}
        expected = _expected_summary_for_entry({"phv_id": "phv1", "_source_summary": src}, {})
        self.assertEqual((expected["n_valid"], expected["mean"]), (3706, 97.4))

    def test_range_pooled_when_largest_contributor_is_categorical(self) -> None:
        # ARIC diastolic BP: the largest column is typed categorical with a text code ('A').
        pooled = _aggregate_source_summaries([
            _cat({"10": 1, "80": 300, "A": 2}),
            {"type": "continuous", "n_total": 100, "n_valid": 100, "mean": 75.0, "sd": 9.0, "min": 40.0, "max": 168.0},
        ])
        self.assertEqual((pooled["min"], pooled["max"]), (10.0, 168.0))
        self.assertNotIn("_range_incomplete", pooled)




class Issue706SdAfterSuspectedConversionTests(unittest.TestCase):
    """C6 scales the source SD by the unit conversion C4 recognises from the means."""

    def _vars(self, src_sd: float, out_sd: float) -> tuple[dict, dict]:
        # COPDGene resting_sao2: ×0.01 not declared in the spec.
        return ({"type": "continuous", "mean": 9614.74, "sd": src_sd},
                {"type": "continuous", "mean": 96.1474, "sd": out_sd})

    def test_sd_scaled_by_the_suspected_factor_warns(self) -> None:
        src, out = self._vars(286.73, 2.8673)
        result = check_c6_sd_preservation(src, out, "resting_sao2")
        self.assertEqual(result.status, "WARN")
        self.assertIn("×0.01", result.message)

    def test_sd_that_does_not_scale_still_fails(self) -> None:
        src, out = self._vars(286.73, 5.0)
        self.assertEqual(check_c6_sd_preservation(src, out, "resting_sao2").status, "FAIL")

    def test_c4_still_names_the_suspected_conversion(self) -> None:
        src, out = self._vars(286.73, 2.8673)
        result = check_c4_mean_preservation(src, out, "resting_sao2")
        self.assertEqual(result.status, "WARN")
        self.assertIn("×0.01", result.message)


from hv_dataqc.compare.checks.n_preservation import check_c1_n_preservation  # noqa: E402


class C1ParticipantRegistryTests(unittest.TestCase):
    """C1 separates roster-only participants from loss, and checks references against the registry."""

    def _source(self, union: int) -> dict:
        return {"total_participants": union,
                "participant_denominators": {"mapped_source_union_n": union},
                "participants_by_pht": {"pht_roster": union, "pht_data": union - 81}}

    def _harmonized(self, data_n: int, registry: int, **extra: int) -> dict:
        candidates = {"Demography": data_n, "Participant": registry, **extra}
        return {"total_participants": data_n, "metadata": {"participant_count_candidates": candidates}}

    def test_roster_only_participants_are_info_not_loss(self) -> None:
        # CHS: 81 subjects appear only in the subject file the Participant block reads.
        source = self._source(5612)
        source["participant_denominators"]["mapped_data_union_n"] = 5531
        results = {r.variable: r for r in check_c1_n_preservation(source, self._harmonized(5531, 5612))}
        self.assertEqual(results["_total"].status, "INFO")
        self.assertIn("81 appear only in tables no data block reads", results["_total"].message)
        self.assertEqual(results["_participant_references"].status, "PASS")

    def test_loss_from_data_tables_is_not_excused_by_the_roster(self) -> None:
        # The registry equals the mapped universe by construction; a shortfall
        # against the tables data blocks read is still a loss.
        source = self._source(5612)
        source["participant_denominators"]["mapped_data_union_n"] = 5612
        results = {r.variable: r for r in check_c1_n_preservation(source, self._harmonized(5531, 5612))}
        self.assertEqual(results["_total"].status, "FAIL")
        self.assertIn("mapped_data_union", results["_total"].message)

    def test_without_the_data_union_the_gap_is_a_warning(self) -> None:
        results = {r.variable: r for r in check_c1_n_preservation(self._source(5612), self._harmonized(5531, 5612))}
        self.assertEqual(results["_total"].status, "WARN")
        self.assertIn("re-extract", results["_total"].message)

    def test_data_participants_without_a_record_fail(self) -> None:
        # MESA: Demography references 8,296 participants, Participant holds 6,429.
        results = {r.variable: r for r in check_c1_n_preservation(
            self._source(8296), self._harmonized(8296, 6429, MeasurementObservation=8296))}
        self.assertEqual(results["_total"].status, "PASS")
        self.assertEqual(results["_participant_references"].status, "FAIL")
        self.assertIn("At least 1,867", results["_participant_references"].message)

    def test_real_loss_still_fails(self) -> None:
        results = {r.variable: r for r in check_c1_n_preservation(self._source(5612), self._harmonized(5531, 5531))}
        self.assertEqual(results["_total"].status, "FAIL")
