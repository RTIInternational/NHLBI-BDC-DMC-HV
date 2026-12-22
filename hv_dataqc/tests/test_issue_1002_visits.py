"""Regression tests for HV #1002 T8: the C8 visit crosswalk.

- Visits emitted for non-attendees: an age/attendance table holds one row per
  participant for every exam, and a Visit block populated from it with no
  attendance filter emits a Visit per participant even where the exam's age
  column is empty (FHS).
- Concatenated labels: ``case(IDTYPE...) + ' EXAM N'`` names are expanded
  into per-label counts from the routing column's distribution (FHS).
- Distinct visits: a participant-keyed Visit id collapses a participant's
  rows, within a table and across tables, into one Visit (ARIC EXAM 1,
  CHS BASELINE 2, event tables).

All fixtures are aggregate metadata only; no participant-level rows are used.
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

import pandas as pd  # noqa: E402

from hv_dataqc.compare.checks.visit_n import (  # noqa: E402
    _attended_upper_bounds,
    _synthesize,
    check_c8_visit_distribution,
)
from hv_dataqc.extract_harmonized.extract_harmonized_summaries import (  # noqa: E402
    count_distinct_visits_per_label,
)

_PHV_NAMES = {"phv1": "IDTYPE", "phv2": "AGE31", "phv3": "AGE32", "phv4": "AGE1"}

_VISIT_YAML = """\
- class_derivations:
    Visit:
      populated_from: pht9
      filter_rows: '{phv1} == 0'
      slot_derivations:
        name:
          value: FHS ORIGINAL EXAM 31
        age_at_visit_start:
          expr: '{phv2} * 365'
---
- class_derivations:
    Visit:
      populated_from: pht9
      filter_rows: '{phv1} == 0'
      slot_derivations:
        name:
          value: FHS ORIGINAL EXAM 32
        age_at_visit_start:
          expr: '{phv3} * 365'
---
- class_derivations:
    Visit:
      populated_from: pht9
      filter_rows: '{phv1} == 0'
      slot_derivations:
        name:
          value: FHS ORIGINAL EXAM 1
        age_at_visit_start:
          expr: '({pht8.phv4} * 365) + {phv4}'
"""


def _source(age31_valid: int, age32_valid: int) -> dict:
    return {
        "total_rows_by_pht": {"pht9": 150},
        "variables_by_pht": {"pht9": {
            "idtype": {"n_valid": 150, "distribution": {"0": {"n": 100}, "1": {"n": 50}}},
            "age31": {"n_valid": age31_valid},
            "age32": {"n_valid": age32_valid},
            "age1": {"n_valid": 100},
        }},
    }


_HARMONIZED = {"rows_per_visit": {
    "FHS ORIGINAL EXAM 31": 100, "FHS ORIGINAL EXAM 32": 100, "FHS ORIGINAL EXAM 1": 100,
}}


def _yaml_dir(tmp: str) -> Path:
    path = Path(tmp)
    (path / "visit.yaml").write_text(_VISIT_YAML, encoding="utf-8")
    return path


def _c8(results: list) -> dict[str, tuple[str, str]]:
    return {r.variable: (r.status, r.message) for r in results}


class TestT8AttendanceBound(unittest.TestCase):
    def test_bound_is_age_column_n_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bounds = _attended_upper_bounds(_source(70, 2), _yaml_dir(tmp), _PHV_NAMES)
        self.assertEqual(bounds, {"FHS ORIGINAL EXAM 31": 70, "FHS ORIGINAL EXAM 32": 2})

    def test_table_qualified_age_leaves_label_unbounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bounds = _attended_upper_bounds(_source(70, 2), _yaml_dir(tmp), _PHV_NAMES)
        self.assertNotIn("FHS ORIGINAL EXAM 1", bounds)

    def test_unattended_visits_fail_or_warn_despite_matching_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = _c8(check_c8_visit_distribution(
                _source(70, 2), _HARMONIZED, yaml_dir=_yaml_dir(tmp), phv_names=_PHV_NAMES,
            ))
        self.assertEqual(res["visit_FHS ORIGINAL EXAM 32"][0], "FAIL")
        self.assertIn("at most 2 source rows", res["visit_FHS ORIGINAL EXAM 32"][1])
        self.assertEqual(res["visit_FHS ORIGINAL EXAM 31"][0], "WARN")
        self.assertEqual(res["visit_FHS ORIGINAL EXAM 1"][0], "PASS")

    def test_attended_visits_stay_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = _c8(check_c8_visit_distribution(
                _source(95, 100), _HARMONIZED, yaml_dir=_yaml_dir(tmp), phv_names=_PHV_NAMES,
            ))
        self.assertEqual(res["visit_FHS ORIGINAL EXAM 31"][0], "PASS")
        self.assertEqual(res["visit_FHS ORIGINAL EXAM 32"][0], "PASS")

    def test_column_based_source_is_not_bounded(self) -> None:
        source = _source(2, 2)
        source["rows_per_visit"] = {"FHS ORIGINAL EXAM 32": 100}
        with tempfile.TemporaryDirectory() as tmp:
            res = _c8(check_c8_visit_distribution(
                source, {"rows_per_visit": {"FHS ORIGINAL EXAM 32": 100}},
                yaml_dir=_yaml_dir(tmp), phv_names=_PHV_NAMES,
            ))
        self.assertEqual(res["visit_FHS ORIGINAL EXAM 32"][0], "PASS")



_ROUTE = "case(({phv1} == 0, 'FHS ORIGINAL'), ({phv1} == 1, 'FHS OFFSPRING'), (True, 'FHS UNKNOWN VISIT'))"


def _expr_block(suffix: str, flt: str | None = None, age: str = "{phv5} * 365") -> str:
    filter_line = f"      filter_rows: '{flt}'\n" if flt else ""
    return (
        "- class_derivations:\n"
        "    Visit:\n"
        "      populated_from: pht9\n"
        f"{filter_line}"
        "      slot_derivations:\n"
        "        id:\n"
        f"          expr: \"uuid5('V', str({{phv0}}) + ':' + {_ROUTE} + ' {suffix}')\"\n"
        "        name:\n"
        f"          expr: \"{_ROUTE} + ' {suffix}'\"\n"
        "        associated_participant:\n"
        "          expr: \"uuid5('P', str({phv0}) + ':FHS')\"\n"
        "        age_at_visit_start:\n"
        f"          expr: '{age}'\n"
    )


_EXPR_NAMES = {"phv0": "SHAREID", "phv1": "IDTYPE", "phv5": "AGE2", "phv6": "ATT1", "phv7": "ATT4"}


def _expr_source(age2_valid: int = 140) -> dict:
    return {
        "total_rows_by_pht": {"pht9": 150},
        "participants_by_pht": {"pht9": 150},
        "variables_by_pht": {"pht9": {
            "idtype": {"n_valid": 150, "n_missing": 0, "distribution": {"0": {"n": 100}, "1": {"n": 50}}},
            "att1": {"n_valid": 150, "n_missing": 0, "distribution": {"1": {"n": 150}}},
            "att4": {"n_valid": 150, "n_missing": 0, "distribution": {"1": {"n": 60}, "0": {"n": 90}}},
            "age2": {"n_valid": age2_valid},
        }},
    }


def _write(tmp: str, text: str) -> Path:
    path = Path(tmp)
    (path / "visit.yaml").write_text(text, encoding="utf-8")
    return path


class TestT8ConcatenatedLabels(unittest.TestCase):
    def _rows(self, yaml_text: str, source: dict | None = None) -> dict[str, int]:
        with tempfile.TemporaryDirectory() as tmp:
            return _synthesize(source or _expr_source(), _write(tmp, yaml_text), _EXPR_NAMES).distinct

    def test_routing_column_splits_rows_into_labels(self) -> None:
        self.assertEqual(
            self._rows(_expr_block("EXAM 2")),
            {"FHS ORIGINAL EXAM 2": 100, "FHS OFFSPRING EXAM 2": 50},
        )

    def test_filter_on_routing_column_is_applied(self) -> None:
        self.assertEqual(self._rows(_expr_block("EXAM 3", "{phv1} == 0")), {"FHS ORIGINAL EXAM 3": 100})

    def test_filter_keeping_every_row_of_another_column_is_exact(self) -> None:
        self.assertEqual(
            self._rows(_expr_block("EXAM 1", "{phv6} == 1")),
            {"FHS ORIGINAL EXAM 1": 100, "FHS OFFSPRING EXAM 1": 50},
        )

    def test_partial_filter_on_another_column_is_not_estimated(self) -> None:
        self.assertEqual(self._rows(_expr_block("EXAM 4", "{phv7} == 1")), {})

    def test_truncated_routing_distribution_is_not_estimated(self) -> None:
        source = _expr_source()
        source["variables_by_pht"]["pht9"]["idtype"]["distribution_truncated"] = True
        self.assertEqual(self._rows(_expr_block("EXAM 2"), source), {})

    def test_quoted_numeric_literal_is_not_estimated(self) -> None:
        self.assertEqual(self._rows(_expr_block("EXAM 2").replace("== 0", "== '0'")), {})

    def test_unexpanded_labels_stay_info_and_expanded_ones_compare(self) -> None:
        harmonized = {"rows_per_visit": {
            "FHS ORIGINAL EXAM 2": 100, "FHS OFFSPRING EXAM 2": 50, "FHS ORIGINAL EXAM 4": 60,
        }}
        with tempfile.TemporaryDirectory() as tmp:
            yaml_dir = _write(tmp, _expr_block("EXAM 2") + "---\n" + _expr_block("EXAM 4", "{phv7} == 1"))
            res = _c8(check_c8_visit_distribution(_expr_source(), harmonized, yaml_dir=yaml_dir,
                                                  phv_names=_EXPR_NAMES))
        self.assertEqual(res["visit_FHS ORIGINAL EXAM 2"][0], "PASS")
        self.assertEqual(res["visit_FHS OFFSPRING EXAM 2"][0], "PASS")
        self.assertEqual(res["visit_FHS ORIGINAL EXAM 4"][0], "INFO")

    def test_attendance_bound_applies_to_expanded_labels(self) -> None:
        harmonized = {"rows_per_visit": {"FHS ORIGINAL EXAM 2": 100, "FHS OFFSPRING EXAM 2": 50}}
        with tempfile.TemporaryDirectory() as tmp:
            res = _c8(check_c8_visit_distribution(_expr_source(age2_valid=30), harmonized,
                                                  yaml_dir=_write(tmp, _expr_block("EXAM 2")),
                                                  phv_names=_EXPR_NAMES))
        self.assertEqual(res["visit_FHS ORIGINAL EXAM 2"][0], "FAIL")
        self.assertEqual(res["visit_FHS OFFSPRING EXAM 2"][0], "WARN")


def _keyed_block(pht: str, pid: str, label: str) -> str:
    return (
        "- class_derivations:\n"
        "    Visit:\n"
        f"      populated_from: {pht}\n"
        "      slot_derivations:\n"
        "        id:\n"
        f"          expr: \"uuid5('V', str({{{pid}}}) + ':{label}')\"\n"
        "        name:\n"
        f"          value: {label}\n"
        "        associated_participant:\n"
        f"          expr: \"uuid5('P', str({{{pid}}}) + ':X')\"\n"
    )


_KEYED_YAML = (
    _keyed_block("pht10", "phv101", "X EXAM 1") + "---\n"
    + _keyed_block("pht11", "phv102", "X EXAM 1") + "---\n"
    + _keyed_block("pht12", "phv103", "X AFU")
)
_KEYED_SOURCE = {
    "total_rows_by_pht": {"pht10": 100, "pht11": 100, "pht12": 500},
    "participants_by_pht": {"pht10": 100, "pht11": 100, "pht12": 50},
    "total_participants": 120,
}


class TestT8DistinctVisits(unittest.TestCase):
    def _c8(self, harmonized: dict, source: dict | None = None) -> dict[str, tuple[str, str]]:
        with tempfile.TemporaryDirectory() as tmp:
            return _c8(check_c8_visit_distribution(source or _KEYED_SOURCE, harmonized,
                                                   yaml_dir=_write(tmp, _KEYED_YAML), phv_names={}))

    def test_label_fed_by_two_tables_is_a_range_not_a_sum(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            syn = _synthesize(_KEYED_SOURCE, _write(tmp, _KEYED_YAML), {})
        self.assertEqual(syn.rows["X EXAM 1"], 200)
        self.assertEqual(syn.distinct_range["X EXAM 1"], (100, 120))
        self.assertEqual(syn.distinct["X AFU"], 50)

    def test_doubled_visit_rows_fail(self) -> None:
        res = self._c8({"rows_per_visit": {"X EXAM 1": 200, "X AFU": 500}})
        self.assertEqual(res["visit_X EXAM 1"][0], "FAIL")
        self.assertIn("repeat a Visit id", res["visit_X EXAM 1"][1])
        self.assertEqual(res["visit_X AFU"][0], "FAIL")
        self.assertIn("500 source rows collapse to 50", res["visit_X AFU"][1])

    def test_distinct_counts_are_preferred_when_present(self) -> None:
        res = self._c8({
            "rows_per_visit": {"X EXAM 1": 200, "X AFU": 500},
            "distinct_visits_per_visit": {"X EXAM 1": 110, "X AFU": 50},
        })
        self.assertEqual(res["visit_X EXAM 1"][0], "INFO")
        self.assertIn("between 100 and 120", res["visit_X EXAM 1"][1])
        self.assertEqual(res["visit_X AFU"][0], "PASS")

    def test_distinct_count_above_the_range_fails(self) -> None:
        res = self._c8({"distinct_visits_per_visit": {"X EXAM 1": 130, "X AFU": 50}})
        self.assertEqual(res["visit_X EXAM 1"][0], "FAIL")

    def test_without_participant_counts_rows_are_compared(self) -> None:
        source = {k: v for k, v in _KEYED_SOURCE.items() if k != "participants_by_pht"}
        res = self._c8({"rows_per_visit": {"X EXAM 1": 200, "X AFU": 500}}, source)
        self.assertEqual(res["visit_X EXAM 1"][0], "PASS")
        self.assertEqual(res["visit_X AFU"][0], "PASS")


class TestT8HarmonizedDistinctVisits(unittest.TestCase):
    def test_repeated_visit_id_counts_once(self) -> None:
        df = pd.DataFrame({"id": ["a", "a", "b", "c"], "name": ["L1", "L1", "L1", None]})
        self.assertEqual(count_distinct_visits_per_label(df, "name"), {"L1": 2, "_MISSING": 1})

    def test_no_id_column_gives_nothing(self) -> None:
        self.assertEqual(count_distinct_visits_per_label(pd.DataFrame({"name": ["L1"]}), "name"), {})


if __name__ == "__main__":
    unittest.main()
