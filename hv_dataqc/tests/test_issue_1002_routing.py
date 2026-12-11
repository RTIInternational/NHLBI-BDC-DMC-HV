"""Regression tests for concept routing by a second column and three-column filters (HV #1002).

Shapes come from MESA stroke.yaml: a condition_concept routed by strktype
while condition_status comes from strk, and the family-history blocks whose
filter_rows tests three columns. All fixtures are aggregate metadata only;
no participant-level rows are used.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

HV_DATAQC_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = HV_DATAQC_DIR.parent
for _p in (REPO_ROOT, HV_DATAQC_DIR, HV_DATAQC_DIR / "compare"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from hv_dataqc.compare.expected_summary import (  # noqa: E402
    _apply_filter_rows,
    _expected_summary_from_concept_value_map,
    _filter_rows_kept_from_joints,
    build_expected_summary,
)
from hv_dataqc.compare.yaml_crosswalk import (  # noqa: E402
    _extract_crosswalk_from_class_derivations,
)
from hv_dataqc.extract_source.extract_source_summaries import (  # noqa: E402
    _compute_joint_distributions,
)
from hv_dataqc.extract_source.scan_yaml_phv_pairs import (  # noqa: E402
    scan_yaml_for_phv_pairs,
)

PHT = "pht001123"
STRK = "phv00087876"
STRKTYPE = "phv00087877"
CVM = {
    "1": "MONDO:0005099", "2": "MONDO:0013792", "3": "MONDO:1060199",
    "4": "MONDO:0005394", "5": "MONDO:0005098", "9": "MONDO:0005098",
}


def _strk_summary() -> dict:
    return {
        "type": "continuous", "n_total": 6429, "n_valid": 6424, "n_missing": 5,
        "value_counts": {"0": 6254, "1": 170, "": 5}, "_pht": PHT,
    }


def _strktype_summary() -> dict:
    counts = {"": 6259, "4": 134, "2": 24, "9": 7, "1": 4, "5": 1}
    return {
        "type": "categorical", "n_total": 6429, "n_valid": 6429, "n_missing": 0,
        "distribution": {k: {"n": v} for k, v in counts.items()}, "_pht": PHT,
    }


def _routed_entry(concept_code: str) -> dict:
    return {
        "yaml_file": "stroke.yaml", "phv_id": STRK, "concept_phv": STRKTYPE,
        "concept_code": concept_code, "entity_class": "Condition",
        "value_map": {"0": "ABSENT", "1": "PRESENT"},
        "concept_value_map": CVM,
        "concept_if_missing": "MONDO:0005098", "concept_if_unmapped": "MONDO:0005098",
        "value_exprs": [""], "filter_rows": f"str({{{STRK}}}) in ['0', '1']",
        "_source_summary": _strk_summary(),
    }


def _summaries() -> dict:
    return {STRK: _strk_summary(), STRKTYPE: _strktype_summary()}


class RoutedConceptWithoutCrosstabTests(unittest.TestCase):
    """No strk x strktype crosstab: counts from the routing marginal, partial."""

    def test_default_concept_gets_blank_and_unmapped_routing_rows(self) -> None:
        expected = build_expected_summary([_routed_entry("MONDO:0005098")], _summaries())
        # 6,259 blank - 5 rows the filter drops + 1 (code 5) + 7 (code 9).
        self.assertEqual(expected["n_valid"], 6262)
        self.assertEqual(expected["_comparison_confidence"], "partial")
        self.assertTrue(any("within 5 rows" in lim for lim in expected["_comparison_limitations"]))

    def test_subtype_concept_counts_its_routing_code(self) -> None:
        expected = build_expected_summary([_routed_entry("MONDO:0005394")], _summaries())
        self.assertEqual(expected["n_valid"], 134)
        self.assertNotIn("distribution", expected)

    def test_too_few_blank_routing_rows_is_unsupported(self) -> None:
        summaries = _summaries()
        summaries[STRKTYPE]["distribution"] = {"4": {"n": 6427}, "": {"n": 2}}
        expected = build_expected_summary([_routed_entry("MONDO:0005394")], summaries)
        self.assertEqual(expected["_comparison_confidence"], "unsupported")


class RoutedConceptWithCrosstabTests(unittest.TestCase):
    """A strk x strktype crosstab makes each concept's count and statuses exact."""

    JOINT = {PHT: {f"{STRK}+{STRKTYPE}": {
        "0": {" ": 6254},
        "1": {"4": 134, "2": 24, "9": 7, "1": 4, "5": 1},
        " ": {" ": 5},
    }}}

    def test_default_concept_is_exact_with_statuses(self) -> None:
        expected = build_expected_summary([_routed_entry("MONDO:0005098")], _summaries(), self.JOINT)
        self.assertEqual(expected["_comparison_confidence"], "exact")
        self.assertEqual(expected["n_valid"], 6262)
        self.assertEqual(expected["distribution"]["ABSENT"]["n"], 6254)
        self.assertEqual(expected["distribution"]["PRESENT"]["n"], 8)

    def test_subtype_concept_is_exact(self) -> None:
        expected = build_expected_summary([_routed_entry("MONDO:0013792")], _summaries(), self.JOINT)
        self.assertEqual(expected["n_valid"], 24)
        self.assertEqual(set(expected["distribution"]), {"PRESENT"})


class SameColumnRoutingDefaultsTests(unittest.TestCase):
    """value_if_missing / value_if_unmapped apply when one column routes and is counted."""

    def test_unmapped_and_blank_rows_take_the_defaults(self) -> None:
        entry = {
            "phv_id": "phv00000001", "concept_phv": "phv00000001", "concept_code": "MONDO:0000002",
            "concept_value_map": {"1": "MONDO:0000001"},
            "concept_if_missing": "MONDO:0000002", "concept_if_unmapped": "MONDO:0000002",
        }
        src = {
            "type": "categorical", "n_total": 100, "n_valid": 90,
            "distribution": {"1": {"n": 60}, "7": {"n": 30}},
        }
        expected = _expected_summary_from_concept_value_map(entry, src)
        self.assertEqual(expected["n_valid"], 40)  # 30 unmapped + 10 blank

    def test_without_defaults_only_mapped_codes_count(self) -> None:
        entry = {
            "phv_id": "phv00000001", "concept_phv": "phv00000001", "concept_code": "MONDO:0000001",
            "concept_value_map": {"1": "MONDO:0000001"},
        }
        src = {"type": "categorical", "n_total": 100, "n_valid": 90,
               "distribution": {"1": {"n": 60}, "7": {"n": 30}}}
        self.assertEqual(_expected_summary_from_concept_value_map(entry, src)["n_valid"], 60)


class CrosswalkCapturesRoutingDefaultsTests(unittest.TestCase):
    def test_value_if_missing_is_threaded_and_emitted_as_a_concept(self) -> None:
        derivs = {"Condition": {
            "populated_from": PHT,
            "slot_derivations": {
                "condition_concept": {
                    "populated_from": STRKTYPE,
                    "value_if_missing": "MONDO:0000009",
                    "value_mappings": {"1": "MONDO:0005099"},
                },
                "condition_status": {"populated_from": STRK, "value_mappings": {"1": "PRESENT"}},
            },
        }}
        crosswalk: list[dict] = []
        _extract_crosswalk_from_class_derivations(
            derivs, "stroke.yaml", {STRK: "strk", STRKTYPE: "strktype"}, crosswalk,
        )
        keys = {e["harmonized_key"] for e in crosswalk}
        self.assertIn("condition_MONDO:0000009", keys)
        self.assertEqual(crosswalk[0]["concept_if_missing"], "MONDO:0000009")
        self.assertIsNone(crosswalk[0]["concept_if_unmapped"])


# MESA family history (pht001117): fhxbrel2 (A), fhxrel2 (B), fhxstk2 (C).
FHX_PHT = "pht001117"
A, B, C = "phv00085753", "phv00085752", "phv00085760"
FHX_FILTER = (
    f"{{{A}}} == 1 and ({{{B}}} == 2 or {{{B}}} == 3 or {{{B}}} == 4 or {{{B}}} == 5) "
    f"and str({{{C}}}) in ['0', '1', '9']"
)
FHX_JOINTS = {FHX_PHT: {
    f"{B}+{A}": {
        "-9": {" ": 1, "1": 46, "9": 3}, "1": {"-9": 4420, "0": 1},
        "2": {" ": 4, "0": 7, "1": 5782, "9": 2}, "3": {" ": 10, "0": 19, "1": 5700, "9": 8},
        "4": {" ": 83, "-9": 8, "0": 17, "1": 21170, "9": 2}, "5": {" ": 40, "0": 35, "1": 13846, "9": 3},
    },
    f"{B}+{C}": {
        "-9": {"0": 49, "9": 1}, "1": {"0": 4140, "1": 237, "9": 44},
        "2": {"0": 4569, "1": 950, "9": 276}, "3": {"0": 4331, "1": 858, "9": 548},
        "4": {"-9": 5, "0": 19430, "1": 769, "9": 1076}, "5": {"0": 13811, "1": 52, "9": 61},
    },
    f"{A}+{C}": {
        " ": {"0": 120, "1": 4, "9": 14}, "-9": {"-9": 2, "0": 4145, "1": 237, "9": 44},
        "0": {"0": 70, "1": 2, "9": 7}, "1": {"-9": 3, "0": 41986, "1": 2623, "9": 1932},
        "9": {"0": 9, "9": 9},
    },
}}


def _fhx_summary() -> dict:
    return {
        "type": "continuous", "n_total": 51207, "n_valid": 51207, "n_missing": 0,
        "value_counts": {"0": 46330, "1": 2866, "9": 2006, "-9": 5}, "_pht": FHX_PHT,
    }


class ThreeColumnFilterTests(unittest.TestCase):
    def test_exact_when_pairwise_bounds_meet(self) -> None:
        # Every fhxstk2 = -9 row has fhxrel2 = 4, so n(A, B, not C) = n(A, not C) = 3.
        kept = _filter_rows_kept_from_joints(FHX_FILTER, C, _fhx_summary(), FHX_JOINTS)
        self.assertEqual(kept, 46495)

    def test_filtered_summary_drops_unknown_per_value_counts(self) -> None:
        entry = {"yaml_file": "stroke.yaml", "phv_id": C, "filter_rows": FHX_FILTER}
        filtered, limitation, _ = _apply_filter_rows(entry, _fhx_summary(), FHX_JOINTS)
        self.assertEqual(filtered["n_valid"], 46495)
        self.assertNotIn("value_counts", filtered)
        self.assertIn("three columns", limitation)

    def test_no_count_when_bounds_do_not_meet(self) -> None:
        # One row in each of the 8 cells of three yes/no columns: every pair
        # looks the same, and n(X, Y, Z) could be anything from 0 to 2.
        pair = {"0": {"0": 2, "1": 2}, "1": {"0": 2, "1": 2}}
        joints = {FHX_PHT: {f"{B}+{A}": pair, f"{B}+{C}": pair, f"{A}+{C}": pair}}
        summary = {"type": "categorical", "n_total": 8, "n_valid": 8, "_pht": FHX_PHT}
        flt = f"{{{A}}} == 1 and {{{B}}} == 1 and str({{{C}}}) in ['1']"
        self.assertIsNone(_filter_rows_kept_from_joints(flt, C, summary, joints))

    def test_no_count_without_all_three_crosstabs(self) -> None:
        joints = {FHX_PHT: {k: v for k, v in FHX_JOINTS[FHX_PHT].items() if k != f"{A}+{C}"}}
        self.assertIsNone(_filter_rows_kept_from_joints(FHX_FILTER, C, _fhx_summary(), joints))

    def test_no_count_when_the_value_column_test_keeps_blanks(self) -> None:
        loose = FHX_FILTER.replace(
            f"str({{{C}}}) in ['0', '1', '9']", f"({{{C}}} is None or str({{{C}}}) in ['0', '1', '9'])"
        )
        self.assertIsNone(_filter_rows_kept_from_joints(loose, C, _fhx_summary(), FHX_JOINTS))

    def test_a_blank_is_none_so_str_of_it_matches_no_listed_code(self) -> None:
        # linkml-map: a blank cell is None and str(None) is None, so even a
        # list holding '' rejects it.
        loose = FHX_FILTER.replace("['0', '1', '9']", "['0', '1', '9', '']")
        self.assertIsNotNone(_filter_rows_kept_from_joints(loose, C, _fhx_summary(), FHX_JOINTS))


ROUTED_YAML = f"""
- class_derivations:
    Condition:
      populated_from: {PHT}
      filter_rows: "str({{{STRK}}}) in ['0', '1']"
      slot_derivations:
        condition_concept:
          populated_from: {STRKTYPE}
          value_if_missing: MONDO:0005098
          value_mappings:
            '4': MONDO:0005394
        condition_status:
          populated_from: {STRK}
          value_mappings:
            '0': ABSENT
            '1': PRESENT
- class_derivations:
    Condition:
      populated_from: {PHT}
      slot_derivations:
        condition_concept:
          value: MONDO:0005264
        condition_status:
          populated_from: phv00087879
"""


class ScannerEmitsRoutingPairTests(unittest.TestCase):
    """The extractor pre-computes the value x routing crosstab the compare needs."""

    def _pairs(self, text: str) -> list[tuple[str, str]]:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "stroke.yaml").write_text(text, encoding="utf-8")
            return scan_yaml_for_phv_pairs(Path(tmp))

    def test_routed_block_yields_its_pair_and_only_that(self) -> None:
        self.assertEqual(self._pairs(ROUTED_YAML), [(STRK, STRKTYPE)])

    def test_concept_slot_without_value_mappings_yields_no_pair(self) -> None:
        text = ROUTED_YAML.replace("          value_mappings:\n            '4': MONDO:0005394\n", "")
        self.assertEqual(self._pairs(text), [])

    def test_compare_uses_the_extracted_crosstab(self) -> None:
        import pandas as pd

        # Synthetic table: 3 strk = 0 rows, 2 strk = 1 rows typed 4 and 9, 1 blank.
        df = pd.DataFrame({
            "strk": [0, 0, 0, 1, 1, None],
            "strktype": [None, None, None, 4, 9, None],
        })
        pairs = self._pairs(ROUTED_YAML)
        joint = {PHT: _compute_joint_distributions(df, pairs, {STRK: "strk", STRKTYPE: "strktype"})}
        self.assertIn(f"{STRK}+{STRKTYPE}", joint[PHT])
        summaries = {
            STRK: {"type": "continuous", "n_total": 6, "n_valid": 5,
                   "value_counts": {"0": 3, "1": 2, "": 1}, "_pht": PHT},
            STRKTYPE: {"type": "categorical", "n_total": 6, "n_valid": 2,
                       "distribution": {"4": {"n": 1}, "9": {"n": 1}}, "_pht": PHT},
        }
        entry = {**_routed_entry("MONDO:0005098"), "_source_summary": summaries[STRK]}
        expected = build_expected_summary([entry], summaries, joint)
        self.assertEqual(expected["_comparison_confidence"], "exact")
        self.assertEqual(expected["distribution"]["ABSENT"]["n"], 3)
        self.assertEqual(expected["distribution"]["PRESENT"]["n"], 1)


if __name__ == "__main__":
    unittest.main()
