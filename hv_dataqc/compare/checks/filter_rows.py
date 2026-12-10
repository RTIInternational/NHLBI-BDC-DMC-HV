"""Rows removed by filter_rows: C17.

A block's ``filter_rows`` is generally there to drop source rows that carry no
data: the variable is blank, or holds a code that means "unknown" or "not
applicable".  This check reports how many rows each variable's filters removed
and whether any of them held a value that does look like data.
"""

from __future__ import annotations

import re

from hv_dataqc.compare._common import CheckResult, fmt_n as _n
from hv_dataqc.compare.helpers import _normalize_code
from hv_dataqc.hv_dataqc_common import normalize_category_key

# dbGaP value labels that mark a code as carrying no data.  A filter that drops
# such a code is doing what filters are for.
_NO_DATA_LABEL_RE = re.compile(
    r"\b(unknown|unk|missing|refused|declined|not applicable|n/a|not asked|not answered|"
    r"no answer|not done|not available|not recorded|not reported|not sure|unsure|"
    r"skipped|don'?t know|do not know|inapplicable)\b",
    re.IGNORECASE,
)


def _is_no_data(code: str, label: str | None) -> bool:
    if str(code).strip().lower() in {"", ".", "na", "nan", "none", "null"}:
        return True
    return bool(label and _NO_DATA_LABEL_RE.search(label))


def check_c17_filter_rows_removed(
    src_var: dict, var_name: str,
    phv_value_labels: dict[str, dict[str, str]] | None = None,
) -> list[CheckResult]:
    """C17: what the variable's ``filter_rows`` removed.

    * INFO — every removed row was blank or held a code the dbGaP dictionary
      labels as no-data (unknown, refused, not applicable, ...).
    * WARN — some removed rows held another value; they are listed by code.
    * SKIP — none of the variable's filters could be evaluated from aggregate
      summaries.

    Returns an empty list when no contributing block has a filter.
    """
    records = src_var.get("_filter_rows_removed") or []
    if not records:
        return []
    phv_value_labels = phv_value_labels or {}

    evaluated = [r for r in records if r.get("basis") != "not_evaluated"]
    not_evaluated = len(records) - len(evaluated)
    values_unseen = sum(1 for r in evaluated if r.get("basis") == "missing_only")
    detail: dict = {"filters": records}
    if not evaluated:
        return [CheckResult(
            "C17", var_name, "SKIP",
            f"{len(records)} filter(s) need row-level data; removed rows not counted", detail,
        )]

    removed_missing = sum(int(r.get("removed_missing") or 0) for r in evaluated)
    no_data: dict[str, int] = {}
    unexpected: dict[str, int] = {}
    for r in evaluated:
        labels = phv_value_labels.get(r.get("phv_id", ""), {})
        for code, n in (r.get("removed_values") or {}).items():
            label = labels.get(normalize_category_key(_normalize_code(code)))
            shown = f"{code} ({label})" if label else str(code)
            bucket = no_data if _is_no_data(code, label) else unexpected
            bucket[shown] = bucket.get(shown, 0) + int(n)

    def _listing(bucket: dict[str, int]) -> str:
        return ", ".join(f"{code}: {_n(n)}" for code, n in sorted(bucket.items(), key=lambda kv: -kv[1]))

    total = removed_missing + sum(no_data.values()) + sum(unexpected.values())
    parts = [f"{_n(removed_missing)} blank"]
    if no_data:
        parts.append(f"{_n(sum(no_data.values()))} no-data codes [{_listing(no_data)}]")
    if unexpected:
        parts.append(f"{_n(sum(unexpected.values()))} holding a value [{_listing(unexpected)}]")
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
        "removed_no_data_codes": no_data,
        "removed_values": unexpected,
    })
    return [CheckResult("C17", var_name, "WARN" if unexpected else "INFO", message, detail)]
