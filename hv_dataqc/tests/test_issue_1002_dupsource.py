"""C14 duplicate-source detection: one set of observations pooled twice.

Fixtures reproduce the FHS hip_circ.yaml shape (pht006026 hip2 and
pht003094 g3b0489 both N 3739, mean 41.4075). Aggregate metadata only.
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

from hv_dataqc.compare.checks.duplicate_rows import check_c14_duplicate_sources  # noqa: E402
from hv_dataqc.compare.yaml_crosswalk import build_yaml_crosswalk  # noqa: E402

KEY = "measurement_OBA:1000032"


def _cont(pht: str, n: int = 3739, mean: float = 41.4075, sd: float = 5.1234) -> dict:
    return {"type": "continuous", "n_valid": n, "mean": mean, "sd": sd, "_pht": pht}


def _cat(pht: str, counts: dict, truncated: bool = False) -> dict:
    out = {"type": "categorical", "n_valid": sum(counts.values()), "_pht": pht,
           "distribution": {k: {"n": v, "pct": 0.0} for k, v in counts.items()}}
    if truncated:
        out["distribution_truncated"] = True
    return out


def _entry(phv: str, summary: dict, visit: str | None = None, entity: str = "MeasurementObservation") -> dict:
    expr = None
    if visit:
        expr = f'uuid5("https://w3id.org/bdchm/Visit", str({{phv1}}) + ":{visit}")'
    return {"phv_id": phv, "yaml_file": "hip_circ.yaml", "entity_class": entity,
            "source_summary": summary, "visit_expr": expr}


def _match(*entries: dict, key: str = KEY) -> list[dict]:
    return [{"harmonized_key": key, "_yaml_entries": list(entries)}]


class DuplicateSourceTests(unittest.TestCase):
    def test_identical_continuous_from_two_tables_warns_with_visits(self) -> None:
        results = check_c14_duplicate_sources(_match(
            _entry("phv00277044", _cont("pht006026"), "FHS GEN3 EXAM 2"),
            _entry("phv00177545", _cont("pht003094"), "FHS GEN3 EXAM 1"),
            _entry("phv00000001", _cont("pht000021", mean=39.8664)),
        ))
        self.assertEqual(len(results), 1)
        r = results[0]
        self.assertEqual((r.check_id, r.status), ("C14", "WARN"))
        self.assertEqual(r.variable, f"phv00177545=phv00277044 [{KEY}]")
        for text in ("phv00177545 (pht003094)", "phv00277044 (pht006026)", "N 3,739", "41.4075",
                     "different visits (FHS GEN3 EXAM 1 vs FHS GEN3 EXAM 2)"):
            self.assertIn(text, r.message)

    def test_same_visit_label_is_reported_as_same(self) -> None:
        results = check_c14_duplicate_sources(_match(
            _entry("phv1", _cont("pht1"), "EXAM 2"), _entry("phv2", _cont("pht2"), "EXAM 2"),
        ))
        self.assertIn("same visit (EXAM 2)", results[0].message)

    def test_case_visit_overlapping_a_fixed_label_gets_no_visit_note(self) -> None:
        pooled = _entry("phv2", _cont("pht009761"))
        pooled["visit_expr"] = (
            'uuid5("https://w3id.org/bdchm/Visit", str({phv3}) + ":" + case(({phv4} == \'1\', '
            '\'FHS OFFSPRING EXAM 2\'), ({phv4} == \'7\', \'FHS OMNI 1 EXAM 2\'), (True, \'FHS UNKNOWN VISIT\')))'
        )
        results = check_c14_duplicate_sources(_match(_entry("phv1", _cont("pht004814"), "FHS OMNI 1 EXAM 2"), pooled))
        self.assertEqual(len(results), 1)
        self.assertNotIn("visit", results[0].message)
        self.assertEqual(results[0].detail["contributors"][1]["visit_labels"],
                         ["FHS OFFSPRING EXAM 2", "FHS OMNI 1 EXAM 2", "FHS UNKNOWN VISIT"])

    def test_near_misses_do_not_warn(self) -> None:
        for other in (_cont("pht2", sd=5.1235), _cont("pht2", n=3738), _cont("pht2", mean=41.4076)):
            self.assertEqual(check_c14_duplicate_sources(_match(_entry("phv1", _cont("pht1")), _entry("phv2", other))), [])

    def test_same_table_small_n_and_demography_do_not_warn(self) -> None:
        self.assertEqual(check_c14_duplicate_sources(_match(_entry("phv1", _cont("pht1")), _entry("phv2", _cont("pht1")))), [])
        small = _match(_entry("phv1", _cont("pht1", n=29)), _entry("phv2", _cont("pht2", n=29)))
        self.assertEqual(check_c14_duplicate_sources(small), [])
        demog = _match(_entry("phv1", _cont("pht1"), entity="Demography"), _entry("phv2", _cont("pht2"), entity="Demography"))
        self.assertEqual(check_c14_duplicate_sources(demog), [])

    def test_categorical_needs_complete_identical_distribution(self) -> None:
        counts = {"0": 4000, "1": 305}
        same = _match(_entry("phv1", _cat("pht1", counts)), _entry("phv2", _cat("pht2", counts)))
        self.assertEqual(len(check_c14_duplicate_sources(same)), 1)
        differ = _match(_entry("phv1", _cat("pht1", counts)), _entry("phv2", _cat("pht2", {"0": 4001, "1": 304})))
        self.assertEqual(check_c14_duplicate_sources(differ), [])
        cut = _match(_entry("phv1", _cat("pht1", counts, True)), _entry("phv2", _cat("pht2", counts, True)))
        self.assertEqual(check_c14_duplicate_sources(cut), [])


_MOS_YAML = """\
- class_derivations:
    MeasurementObservationSet:
      populated_from: pht003094
      slot_derivations:
        associated_visit:
          expr: 'uuid5("https://w3id.org/bdchm/Visit", str({phv00177531}) + ":FHS GEN3 EXAM 1")'
        observations:
          class_derivations:
          - MeasurementObservation:
              populated_from: pht003094
              slot_derivations:
                observation_type:
                  value: OBA:1000032
                value_quantity:
                  class_derivations:
                  - Quantity:
                      populated_from: pht003094
                      slot_derivations:
                        value_decimal:
                          expr: '{phv00177545} * 2.54'
"""


class VisitExprThreadingTests(unittest.TestCase):
    def test_inner_block_inherits_set_visit_expr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "hip_circ.yaml").write_text(_MOS_YAML, encoding="utf-8")
            crosswalk = build_yaml_crosswalk(Path(tmp), {"phv00177545": "g3b0489"})
        self.assertEqual(len(crosswalk), 1)
        self.assertIn(":FHS GEN3 EXAM 1", crosswalk[0]["visit_expr"])


if __name__ == "__main__":
    unittest.main()
