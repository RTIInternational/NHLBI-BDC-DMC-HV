"""Regression tests for HV #1002 C11 measurement typing and T4 declared missing codes.

Fixtures reproduce the shape of the 2026-12-11 findings (FHS BNP / urine
albumin C11, CHS/MESA/ARIC declared missing codes). Aggregate metadata only;
no participant-level rows are used.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import yaml

HV_DATAQC_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = HV_DATAQC_DIR.parent
for _p in (REPO_ROOT, HV_DATAQC_DIR, HV_DATAQC_DIR / "compare"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from hv_dataqc.compare.cache_maps import (  # noqa: E402
    determine_comparison_type,
    load_phv_declared_missing_codes,
)
from hv_dataqc.compare.checks.missing_values import check_c3_missing_accounting  # noqa: E402
from hv_dataqc.compare.expected_summary import build_expected_summary  # noqa: E402
from hv_dataqc.compare.yaml_crosswalk import _extract_crosswalk_from_class_derivations  # noqa: E402

PHV_NAMES = {
    "phv00000001": "pid",
    "phv00369623": "chf052",
    "phv00002422": "fg318",
    "phv00000003": "lab",
}

# FHS bnp.yaml CHF block: a value_concept label map beside a value_decimal case().
BNP_CHF_BLOCK = """
MeasurementObservation:
  populated_from: pht007776
  slot_derivations:
    associated_participant:
      populated_from: phv00000001
    observation_type:
      value: OBA:2045303
    value_quantity:
      class_derivations:
      - Quantity:
          populated_from: pht007776
          slot_derivations:
            value_concept:
              populated_from: phv00369623
              value_mappings:
                '0': Normal (<80 pg/mL)
                '1': Major (>500 pg/mL)
            value_decimal:
              expr: case(({phv00369623} == 0, 80), ({phv00369623} == 1, 500))
            unit:
              value: pg/mL
"""

# FHS albumin_urine.yaml dipstick block: numeric-to-numeric value_mappings.
DIPSTICK_BLOCK = """
MeasurementObservation:
  populated_from: pht000016
  slot_derivations:
    associated_participant:
      populated_from: phv00000001
    observation_type:
      value: OMOP:3000034
    value_quantity:
      class_derivations:
      - Quantity:
          populated_from: pht000016
          slot_derivations:
            value_decimal:
              populated_from: phv00002422
              value_mappings:
                '0': 0
                '10': 100
                '30': 300
            unit:
              value: mg/L
"""

# A measurement whose value slot maps to labels is categorical.
LABEL_BLOCK = """
MeasurementObservation:
  populated_from: pht000099
  slot_derivations:
    associated_participant:
      populated_from: phv00000001
    observation_type:
      value: OMOP:1
    value_quantity:
      class_derivations:
      - Quantity:
          populated_from: pht000099
          slot_derivations:
            value_concept:
              populated_from: phv00000003
              value_mappings:
                '1': Positive
                '2': Negative
"""


def _entries(block: str) -> list[dict]:
    out: list[dict] = []
    _extract_crosswalk_from_class_derivations(yaml.safe_load(block), "t.yaml", PHV_NAMES, out)
    return out


def _expected_type(entries: list[dict]) -> dict:
    match = {**entries[0], "_yaml_entries": entries}
    return determine_comparison_type(match, {"type": "continuous"}, {}, None)


class C11MeasurementValueMapTypeTests(unittest.TestCase):
    def test_value_concept_map_beside_value_decimal_is_continuous(self):
        entries = _entries(BNP_CHF_BLOCK)
        self.assertEqual(entries[0]["value_map_slot"], "value_quantity.value_concept")
        detail = _expected_type(entries)
        self.assertEqual(detail["expected_type"], "continuous")
        self.assertEqual(detail["basis"], "yaml_transform_intent")

    def test_numeric_to_numeric_map_is_continuous(self):
        detail = _expected_type(_entries(DIPSTICK_BLOCK))
        self.assertEqual(detail["expected_type"], "continuous")

    def test_pooled_with_numeric_blocks_stays_continuous(self):
        detail = _expected_type(_entries(BNP_CHF_BLOCK) + _entries(DIPSTICK_BLOCK))
        self.assertEqual(detail["expected_type"], "continuous")

    def test_label_map_without_numeric_slot_is_categorical(self):
        detail = _expected_type(_entries(LABEL_BLOCK))
        self.assertEqual(detail["expected_type"], "categorical")


def _cat_summary(counts: dict[str, int], n_total: int) -> dict:
    n_valid = sum(counts.values())
    return {
        "type": "categorical",
        "n_total": n_total,
        "n_valid": n_valid,
        "n_missing": n_total - n_valid,
        "pct_missing": round((n_total - n_valid) / n_total * 100, 2),
        "distribution": {
            k: {"n": n, "pct": round(n / n_valid * 100, 2)} for k, n in counts.items()
        },
    }


def _entry(summary: dict, codes: set[str] | None, **extra) -> dict:
    return {
        "yaml_file": "t.yaml",
        "phv_id": "phv00273567",
        "entity_class": "Observation",
        "_source_summary": summary,
        "_declared_missing_codes": codes,
        "value_exprs": [],
        **extra,
    }


class T4DeclaredMissingCodeTests(unittest.TestCase):
    def test_loader_reads_sentinel_labels_only(self):
        xml = (
            '<data_table id="pht005981.v1">'
            '<variable id="phv00273567.v1"><name>vtpehx01</name><type>coded</type>'
            '<value code="-99">Missing</value><value code="0">No</value>'
            '<value code="1">Yes</value></variable>'
            '<variable id="phv00084803.v2"><name>lsten1</name><type>NUMERIC</type>'
            '<value code="1">1 - 24%</value><value code="8">CAN\'T TELL</value></variable>'
            '<variable id="phv00000009.v1"><name>x</name><type>integer</type></variable>'
            "</data_table>"
        )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            pheno = Path(tmp) / "pheno_variable_summaries"
            pheno.mkdir()
            (pheno / "phs1.pht005981.v1.t.data_dict.xml").write_text(xml, encoding="utf-8")
            codes = load_phv_declared_missing_codes(Path(tmp))
        self.assertEqual(codes, {"phv00273567": {"-99"}, "phv00084803": {"8"}})

    def test_unmapped_declared_missing_code_leaves_n_valid(self):
        src = _cat_summary({"0": 900, "1": 60, "-99": 40}, n_total=1100)
        expected = build_expected_summary([_entry(src, {"-99"})], {})
        self.assertEqual(expected["n_valid"], 960)
        self.assertNotIn("-99", expected["distribution"])
        self.assertAlmostEqual(expected["pct_missing"], 12.73)
        # C3 consumer: a harmonized side emitting only the 960 answers passes.
        harmonized = {"n_total": 960, "n_valid": 960, "pct_missing": 0.0}
        self.assertNotEqual(check_c3_missing_accounting(expected, harmonized, "v").status, "FAIL")

    def test_value_mapped_declared_missing_code_stays_counted(self):
        # CHS ven_thromb.yaml vtpehx01: '-99' -> UNKNOWN is an emitted record.
        src = _cat_summary({"0": 900, "1": 60, "-99": 40}, n_total=1000)
        entry = _entry(
            src, {"-99"},
            entity_class="Condition",
            value_map={"0": "ABSENT", "1": "PRESENT", "-99": "UNKNOWN"},
            filter_rows="str({phv00273567}) in ['0', '1', '-99']",
        )
        expected = build_expected_summary([entry], {})
        self.assertEqual(expected["n_valid"], 1000)
        self.assertEqual(expected["distribution"]["UNKNOWN"]["n"], 40)

    @staticmethod
    def _status_counts(counts: dict[str, int]) -> dict:
        # MESA hist_hrtdis.yaml fhxhd2: a numeric status column with per-value
        # counts, whose case() the aggregates cannot evaluate (source_direct).
        n = sum(counts.values())
        return {
            "type": "continuous", "n_total": n, "n_valid": n, "n_missing": 0,
            "pct_missing": 0.0, "value_counts": counts,
        }

    def test_case_arm_naming_the_code_keeps_it(self):
        src = self._status_counts({"0": 900, "9": 3, "-9": 5})
        entry = _entry(
            src, {"-9"}, entity_class="Condition",
            value_exprs=["case(({phv00273567} == 0, 'ABSENT'), ({phv00273567} == -9, 'UNKNOWN'))"],
        )
        self.assertEqual(build_expected_summary([entry], {})["n_valid"], 908)

    def test_case_arm_on_other_code_does_not_keep_it(self):
        # Arms on 0/1/9; -9 = Missing has no arm and emits no record.
        src = self._status_counts({"0": 900, "9": 3, "-9": 5})
        entry = _entry(
            src, {"-9"}, entity_class="Condition",
            value_exprs=[
                "case(({phv00273567} == 0, 'ABSENT'), ({phv00273567} == 1, 'PRESENT'), "
                "({phv00273567} == 9, 'UNKNOWN'))"
            ],
        )
        expected = build_expected_summary([entry], {})
        self.assertEqual(expected["_comparison_basis"], "source_direct")
        self.assertEqual(expected["n_valid"], 903)

    def test_continuous_moments_recomputed_from_value_counts(self):
        src = {
            "type": "continuous", "n_total": 10, "n_valid": 10, "n_missing": 0,
            "pct_missing": 0.0, "mean": -7.0, "sd": 40.0, "min": -99.0, "max": 3.0,
            "median": 2.0, "p25": 1.0,
            "value_counts": {"1": 4, "3": 4, "-99": 2},
        }
        expected = build_expected_summary([_entry(src, {"-99"})], {})
        self.assertEqual(expected["n_valid"], 8)
        self.assertEqual(expected["mean"], 2.0)
        self.assertEqual(expected["min"], 1.0)
        self.assertEqual(expected["median"], 2.0)
        self.assertNotIn("p25", expected)

    def test_no_declared_codes_is_unchanged(self):
        src = _cat_summary({"0": 900, "-99": 40}, n_total=940)
        self.assertEqual(build_expected_summary([_entry(src, None)], {})["n_valid"], 940)


if __name__ == "__main__":
    unittest.main()
