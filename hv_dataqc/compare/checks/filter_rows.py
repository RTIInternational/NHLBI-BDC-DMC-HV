"""Rows removed by filter_rows: C17.

A block's ``filter_rows`` is generally there to drop source rows that carry no
data: the variable is blank, or holds a code or sentinel the harmonized output
should not carry.  This check reports how many rows each variable's filters
removed and which values those rows held.

Which values a variable is *meant* to drop is a per-variable decision, so it is
recorded in the cohort's known_issues file rather than guessed::

    - checks: [C17]
      variable_key: "asthma1"
      status: expected_behavior
      expected_removed_values: ["8", "9"]
      summary: 8 = refused and 9 = don't know are not captured for asthma.

Values listed there are reported as expected.  Any other removed value is a
WARN, so a filter that starts dropping something new is still surfaced.
"""

from __future__ import annotations

from hv_dataqc.compare._common import CheckResult, fmt_n as _n
from hv_dataqc.compare.helpers import _normalize_code
from hv_dataqc.compare.known_issues import _entry_matches
from hv_dataqc.hv_dataqc_common import normalize_category_key


def _key(code) -> str:
    return normalize_category_key(_normalize_code(str(code)))


def expected_removed_values(known_issues: list[dict] | None, var_name: str) -> set[str]:
    """Values the cohort's known_issues declare *var_name*'s filters should drop."""
    expected: set[str] = set()
    for entry in known_issues or []:
        values = entry.get("expected_removed_values")
        if values and _entry_matches(entry, "C17", var_name):
            expected.update(_key(v) for v in values)
    return expected


def check_c17_filter_rows_removed(
    src_var: dict, var_name: str,
    known_issues: list[dict] | None = None,
) -> list[CheckResult]:
    """C17: what the variable's ``filter_rows`` removed.

    * INFO — every removed row was blank or held a value the cohort's
      known_issues list under ``expected_removed_values``.
    * WARN — some removed rows held another value; they are listed by code.
    * SKIP — none of the variable's filters could be evaluated from aggregate
      summaries.

    Returns an empty list when no contributing block has a filter.
    """
    records = src_var.get("_filter_rows_removed") or []
    if not records:
        return []

    evaluated = [r for r in records if r.get("basis") != "not_evaluated"]
    not_evaluated = len(records) - len(evaluated)
    values_unseen = sum(1 for r in evaluated if r.get("basis") == "missing_only")
    detail: dict = {"filters": records}
    if not evaluated:
        return [CheckResult(
            "C17", var_name, "SKIP",
            f"{len(records)} filter(s) need row-level data; removed rows not counted", detail,
        )]

    expected_keys = expected_removed_values(known_issues, var_name)
    removed_missing = sum(int(r.get("removed_missing") or 0) for r in evaluated)
    expected: dict[str, int] = {}
    unexpected: dict[str, int] = {}
    for r in evaluated:
        for code, n in (r.get("removed_values") or {}).items():
            # A blank cell read as an empty string is still a blank row.
            if not str(code).strip():
                removed_missing += int(n)
                continue
            bucket = expected if _key(code) in expected_keys else unexpected
            bucket[str(code)] = bucket.get(str(code), 0) + int(n)

    def _listing(bucket: dict[str, int]) -> str:
        return ", ".join(f"{code}: {_n(n)}" for code, n in sorted(bucket.items(), key=lambda kv: -kv[1]))

    total = removed_missing + sum(expected.values()) + sum(unexpected.values())
    parts = [f"{_n(removed_missing)} blank"]
    if expected:
        parts.append(f"{_n(sum(expected.values()))} expected values [{_listing(expected)}]")
    if unexpected:
        parts.append(f"{_n(sum(unexpected.values()))} holding another value [{_listing(unexpected)}]")
    message = f"filter_rows removed {_n(total)} rows: " + "; ".join(parts)
    notes = []
    if values_unseen:
        notes.append(f"{values_unseen} filter(s) without per-value source counts: only blank rows counted")
    if not_evaluated:
        notes.append(f"{not_evaluated} filter(s) need row-level data and are not counted")
    if notes:
        message += " (" + "; ".join(notes) + ")"

    detail.update({
        "removed_total": total,
        "removed_missing": removed_missing,
        "removed_expected_values": expected,
        "removed_values": unexpected,
    })
    return [CheckResult("C17", var_name, "WARN" if unexpected else "INFO", message, detail)]
