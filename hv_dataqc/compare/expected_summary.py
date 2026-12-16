"""Expected post-transform summary builders for source-side aggregate comparison.

These functions translate a YAML transform entry's semantics (value_mappings,
case() expressions, scalar conversion, concept routing) into an expected
harmonized distribution or continuous summary that C2/C3/C4/C6/C7 can
compare against the actual harmonized extractor output.
"""

from __future__ import annotations

import ast
import itertools
import math
import re
from typing import Any

from hv_dataqc.compare.helpers import (
    _canonical_phv_id,
    _distribution_count_map,
    _normalize_code,
)
from hv_dataqc.compare.expr_eval import (
    OTHER_BUCKET,
    ParsedFilter,
    case_arm_count,
    FILTERED_OUT,
    case_outputs_by_cell,
    codes_passing,
    parse_filters,
)
from hv_dataqc.hv_dataqc_common import normalize_category_key


# ---------------------------------------------------------------------------
# Case-expression parsing
# ---------------------------------------------------------------------------

_CASE_BRANCH_RE = re.compile(
    r"\((?P<condition>[^,]+),\s*"
    r"(?P<value>None|True|False|'[^']*'|\"[^\"]*\"|[A-Za-z0-9_:.-]+)\)"
)
_PHV_EQ_RE = re.compile(
    r"\{(?P<phv>phv\d+)\}\s*==\s*"
    r"(?P<value>'[^']*'|\"[^\"]*\"|-?\d+(?:\.\d+)?|[A-Za-z0-9_:.-]+)",
    re.IGNORECASE,
)
# Matches {phv} in (val1, val2, ...) set-membership tests in case() conditions
_PHV_IN_RE = re.compile(
    r"\{(?P<phv>phv\d+)\}\s+in\s+\((?P<values>[^)]+)\)",
    re.IGNORECASE,
)


def _strip_expr_literal(value: str) -> str:
    """Return a case() branch literal without surrounding quotes."""
    text = str(value).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        return text[1:-1]
    return text


def _case_branches(expr: str) -> list[tuple[str, str]]:
    """Extract simple ``case((condition, value), ...)`` branches.

    The compare engine only needs aggregate metadata, so this intentionally
    supports the common YAML subset used for categorical routing: comma-free
    boolean conditions and scalar string/number outputs.  Unsupported branches
    are ignored by callers rather than guessed.
    """
    if not isinstance(expr, str) or "case" not in expr:
        return []
    branches: list[tuple[str, str]] = []
    for match in _CASE_BRANCH_RE.finditer(expr):
        branches.append(
            (
                match.group("condition").strip().strip("() "),
                _strip_expr_literal(match.group("value")),
            )
        )
    return branches


def _has_true_catchall(expr: str) -> bool:
    """Return True if a case() expression ends with a ``(True, <non-null>)`` terminal arm.

    A True catch-all causes the block to emit a harmonized record for **every**
    source row, including rows where the driving PHV is null.  The correct
    expected harmonized N for such a block is ``n_total`` (all rows), not
    ``n_valid`` (non-null coded-value rows).

    The arm ``(True, None)`` is explicitly excluded: it maps unmatched rows to
    null so those rows produce no harmonized record, and ``n_valid`` remains
    the correct expected N.

    Note: arms whose value is a PHV reference ``(True, {phv...})`` are NOT
    matched by ``_case_branches`` (the regex excludes ``{...}`` syntax), so
    this function correctly returns False for those — they are handled
    separately by ``_true_arm_output_phvs``.
    """
    branches = _case_branches(expr)
    if not branches:
        return False
    last_cond, last_val = branches[-1]
    return last_cond.strip() == "True" and last_val not in ("None", "none", "")


def _true_arm_output_phvs(expr: str) -> set[str]:
    """Return all PHV accessions referenced in the value of the ``(True, ...)`` terminal arm.

    When a case() expression ends with ``(True, {phvXXX})`` or an arithmetic
    expression like ``(True, {phvA} * 30.48 + {phvB} * 2.54)``, the PHVs in
    the output position drive almost all harmonized records yet do not appear
    in any condition branch.  They are therefore absent from the normal
    ``comparison_phvs`` pool and must be added explicitly for correct C2 source
    N attribution (issue #663).

    Returns an empty set when no ``(True,`` arm is present or when the True arm
    contains no PHV references (e.g. literal-value arms like ``(True, 'ABSENT')``
    are handled by ``_has_true_catchall`` instead).
    """
    true_idx = expr.find("(True,")
    if true_idx < 0:
        return set()
    rest = expr[true_idx + len("(True,"):]
    return set(re.findall(r"\{(phv\d+)\}", rest))


def _distribution_count_for_code(summary: dict | None, code: str) -> int | None:
    """Return the aggregate count for *code* in a source summary distribution."""
    if not summary:
        return None
    dist = summary.get("distribution") or summary.get("values")
    if not isinstance(dist, dict):
        return None
    target = normalize_category_key(_normalize_code(code))
    for raw_code, info in dist.items():
        if normalize_category_key(_normalize_code(raw_code)) != target:
            continue
        if isinstance(info, dict):
            return int(info.get("n", info.get("count", 0)) or 0)
        try:
            return int(info)
        except (TypeError, ValueError):
            return None
    return None


def _unsupported_joint_summary(src_summary: dict | None, basis: str, limitation: str) -> dict:
    """Return a source-shaped summary that tells checks to skip exact verdicts."""
    summary = dict(src_summary or {})
    summary.setdefault("type", (src_summary or {}).get("type", "categorical"))
    summary.setdefault("n_total", int((src_summary or {}).get("n_total", 0) or 0))
    summary.setdefault("n_valid", int((src_summary or {}).get("n_valid", 0) or 0))
    summary.setdefault("n_missing", int((src_summary or {}).get("n_missing", 0) or 0))
    summary["_comparison_basis"] = basis
    summary["_comparison_confidence"] = "unsupported"
    summary["_comparison_limitations"] = [limitation]
    return summary


def _extract_phv_conditions(condition: str) -> dict[str, list[str]]:
    """Extract per-PHV value lists from a case() branch condition string.

    Handles both ``{phv} == value`` equality comparisons and
    ``{phv} in (v1, v2, ...)`` set-membership patterns.

    Returns ``{canonical_phv_id: [value, ...]}`` where multiple values arise
    from ``in (...)`` lists.  A single ``==`` test contributes one value.
    PHVs referenced only by inequality (``!=``) or comparison operators
    (``<``, ``>``) are intentionally excluded — they constrain the population
    but the compare engine cannot compute the residual count from marginals.

    Parameters
    ----------
    condition:
        A single case() branch condition string, e.g.
        ``"{phv00001} == 1 and {phv00002} in (2, 3)"``.

    Returns
    -------
    dict
        ``{phv_id: [val, ...]}`` for each PHV with deterministic value tests.
    """
    phv_vals: dict[str, list[str]] = {}
    for m in _PHV_EQ_RE.finditer(condition):
        phv = _canonical_phv_id(m.group("phv"))
        val = _strip_expr_literal(m.group("value"))
        phv_vals.setdefault(phv, []).append(val)
    for m in _PHV_IN_RE.finditer(condition):
        phv = _canonical_phv_id(m.group("phv"))
        vals = [_strip_expr_literal(v.strip()) for v in m.group("values").split(",")]
        phv_vals.setdefault(phv, []).extend(vals)
    return phv_vals


def _count_from_joint_dist(
    joint_dists_by_pht: dict[str, dict],
    pht: str,
    phv_a: str,
    vals_a: list[str],
    phv_b: str,
    vals_b: list[str],
) -> int | None:
    """Look up and sum joint counts for a two-PHV condition from a pre-computed crosstab.

    The joint distribution is keyed by canonical sorted PHV pair
    (``"phv_smaller+phv_larger"``), with the smaller PHV's values as the outer
    dict keys and the larger PHV's values as inner keys.  This function handles
    the orientation transparently — the caller does not need to know which PHV
    is "outer".

    Parameters
    ----------
    joint_dists_by_pht:
        ``{pht: {pair_key: {outer_val: {inner_val: count}}}}`` from the source
        extract JSON's ``joint_distributions_by_pht`` field.
    pht:
        PHT accession for the source table (e.g. ``"pht001234"``).
    phv_a, phv_b:
        Canonical PHV accession IDs for the two PHVs in the condition.
    vals_a, vals_b:
        Value strings to match for *phv_a* and *phv_b* respectively.

    Returns
    -------
    int or None
        Summed count of rows satisfying the joint condition, or ``None`` if
        the crosstab for this pair/PHT is not available in *joint_dists_by_pht*.
    """
    sorted_pair = sorted([phv_a, phv_b])
    pair_key = "+".join(sorted_pair)
    joint_dist = joint_dists_by_pht.get(pht, {}).get(pair_key)
    if joint_dist is None:
        return None

    # Determine which vals are "outer" (sorted_pair[0]) vs "inner" (sorted_pair[1])
    if phv_a == sorted_pair[0]:
        outer_vals, inner_vals = vals_a, vals_b
    else:
        outer_vals, inner_vals = vals_b, vals_a

    # Normalize target values using the same normalization as the distribution lookup
    norm_outer = {normalize_category_key(_normalize_code(v)) for v in outer_vals}
    norm_inner = {normalize_category_key(_normalize_code(v)) for v in inner_vals}

    count = 0
    for outer_key, inner_dict in joint_dist.items():
        if normalize_category_key(_normalize_code(outer_key)) not in norm_outer:
            continue
        for inner_key, n in inner_dict.items():
            if normalize_category_key(_normalize_code(inner_key)) in norm_inner:
                count += int(n)
    return count


def _expected_summary_from_case_value_exprs(
    entries: list[dict],
    summaries_by_phv: dict[str, dict],
    joint_dists_by_pht: dict[str, dict] | None = None,
) -> dict | None:
    """Build expected harmonized categorical distribution from YAML case() values.

    Some transforms intentionally split one harmonized variable across multiple
    YAML blocks to avoid null propagation or to combine multiple source PHVs.
    When those blocks use simple single-PHV ``case()`` value expressions,
    aggregate source distributions can provide the correct comparison basis
    without adding any metadata to the YAML.  Multi-PHV branch conditions
    require joint counts, which are pre-computed crosstabs if *joint_dists_by_pht*
    is provided; otherwise they yield an unsupported summary.
    """
    expected_counts: dict[str, int] = {}
    contributing_phvs: set[str] = set()

    for entry in entries:
        for expr in entry.get("value_exprs") or []:
            for condition, output in _case_branches(expr):
                output_key = normalize_category_key(output)
                if output_key in {"", "None"}:
                    continue
                if condition == "True":
                    # A non-null else/default branch requires row-level or
                    # complement counts.  A partial distribution would make C2
                    # look like a loss, so leave this comparison on the normal
                    # pooled-source path.
                    return None

                # Extract all PHV references including == and in() patterns
                phv_conds = _extract_phv_conditions(condition)
                distinct_phvs = sorted(phv_conds.keys())

                if len(distinct_phvs) == 0:
                    return None

                elif len(distinct_phvs) == 1:
                    # Single PHV — use marginal distribution (existing behaviour)
                    phv = distinct_phvs[0]
                    vals = phv_conds[phv]
                    # For a single == test, try values in reverse order (matches
                    # original behaviour for compound conditions on one PHV)
                    counted = False
                    for val in reversed(vals):
                        count = _distribution_count_for_code(summaries_by_phv.get(phv), val)
                        if count is None:
                            continue
                        expected_counts[output_key] = expected_counts.get(output_key, 0) + count
                        contributing_phvs.add(phv)
                        counted = True
                        break
                    if not counted:
                        return None

                elif len(distinct_phvs) == 2 and joint_dists_by_pht is not None:
                    # Two-PHV condition — attempt joint distribution lookup
                    phv_a, phv_b = distinct_phvs[0], distinct_phvs[1]
                    # Get PHT from either PHV's source summary
                    pht = (
                        (summaries_by_phv.get(phv_a) or {}).get("_pht")
                        or (summaries_by_phv.get(phv_b) or {}).get("_pht")
                        or ""
                    )
                    count = _count_from_joint_dist(
                        joint_dists_by_pht, pht,
                        phv_a, phv_conds[phv_a],
                        phv_b, phv_conds[phv_b],
                    ) if pht else None
                    if count is None:
                        return _unsupported_joint_summary(
                            None,
                            "yaml_case_value_expr",
                            "case() branch references multiple PHVs; aggregate summaries cannot compute joint counts",
                        )
                    expected_counts[output_key] = expected_counts.get(output_key, 0) + count
                    contributing_phvs.update([phv_a, phv_b])

                else:
                    return _unsupported_joint_summary(
                        None,
                        "yaml_case_value_expr",
                        "case() branch references multiple PHVs; aggregate summaries cannot compute joint counts",
                    )

    total = sum(expected_counts.values())
    if total <= 0:
        return None

    distribution = {
        category: {"n": count, "pct": round(count / total * 100, 2)}
        for category, count in sorted(expected_counts.items())
    }
    return {
        "type": "categorical",
        "n_total": total,
        "n_valid": total,
        "n_missing": 0,
        "pct_missing": 0.0,
        "distribution": distribution,
        "_comparison_basis": "yaml_case_value_expr",
        "_comparison_confidence": "exact",
        "_comparison_phvs": sorted(contributing_phvs),
    }


# ---------------------------------------------------------------------------
# Status-alias normalization
# ---------------------------------------------------------------------------

_STATUS_CATEGORY_ALIASES: dict[str, str] = {
    "NO": "ABSENT",
    "N": "ABSENT",
    "FALSE": "ABSENT",
    "F": "ABSENT",
    "YES": "PRESENT",
    "Y": "PRESENT",
    "TRUE": "PRESENT",
    "T": "PRESENT",
    "U": "UNKNOWN",
    "UNK": "UNKNOWN",
    "UNKNOWN": "UNKNOWN",
}


def _status_alias_map(entries: list[dict]) -> dict[str, str]:
    """Return canonical status aliases implied by the YAML entries.

    Called with one block's entry, so that block's value_mappings decide what
    its own raw codes mean; with no entries only the generic aliases apply.
    """
    aliases = dict(_STATUS_CATEGORY_ALIASES)
    for entry in entries:
        value_map = entry.get("value_map")
        if not isinstance(value_map, dict):
            continue
        for raw_code, mapped_value in value_map.items():
            mapped = normalize_category_key(mapped_value).upper()
            if mapped in {"PRESENT", "ABSENT", "UNKNOWN", "HISTORICAL"}:
                aliases[normalize_category_key(_normalize_code(raw_code)).upper()] = mapped
    return aliases


def _is_status_transform_entry(entry: dict) -> bool:
    """Whether an entry is expected to emit status-like categorical values."""
    if entry.get("entity_class") == "Condition":
        return True
    value_map = entry.get("value_map")
    if isinstance(value_map, dict):
        mapped_values = {normalize_category_key(v).upper() for v in value_map.values()}
        if mapped_values & {"PRESENT", "ABSENT", "UNKNOWN", "HISTORICAL"}:
            return True
    for expr in entry.get("value_exprs") or []:
        for _, output in _case_branches(expr):
            if normalize_category_key(output).upper() in {"PRESENT", "ABSENT", "UNKNOWN", "HISTORICAL"}:
                return True
    return False


# ---------------------------------------------------------------------------
# Categorical summary builders
# ---------------------------------------------------------------------------

def _categorical_summary_from_counts(
    counts: dict[str, int], *, basis: str, confidence: str = "exact", raw: dict | None = None,
    limitations: list[str] | None = None,
) -> dict | None:
    """Build a categorical aggregate summary from category counts."""
    total = sum(counts.values())
    if total <= 0:
        return None
    n_total = int((raw or {}).get("n_total", total) or total)
    distribution = {
        category: {"n": count, "pct": round(count / total * 100, 2)}
        for category, count in sorted(counts.items())
    }
    return {
        "type": "categorical",
        "n_total": n_total,
        "n_valid": total,
        "n_missing": max(n_total - total, 0),
        "pct_missing": round(max(n_total - total, 0) / n_total * 100, 2) if n_total else 0.0,
        "distribution": distribution,
        "_comparison_basis": basis,
        "_comparison_confidence": confidence,
        "_comparison_limitations": limitations or [],
    }


def _normalize_status_distribution(
    summary: dict, entries: list[dict], *, block_aliases: bool = True,
) -> dict:
    """Merge raw Y/N/T/0/1 status codes into PRESENT/ABSENT/UNKNOWN when appropriate.

    With *block_aliases* the entries' value_mappings extend the generic
    aliases. Apply it per block: in a pool, one block's ``1 -> ABSENT`` must
    not decide what another block's ``1`` means.
    """
    if summary.get("type") != "categorical" or not any(_is_status_transform_entry(e) for e in entries):
        return summary
    dist = summary.get("distribution")
    if not isinstance(dist, dict) or not dist:
        return summary

    aliases = _status_alias_map(entries if block_aliases else [])
    merged_counts: dict[str, int] = {}
    changed = False
    for category, stats in dist.items():
        mapped = aliases.get(normalize_category_key(_normalize_code(category)).upper())
        output_category = mapped or normalize_category_key(category)
        if mapped and mapped != normalize_category_key(category):
            changed = True
        count = int((stats or {}).get("n", 0) or 0) if isinstance(stats, dict) else 0
        merged_counts[output_category] = merged_counts.get(output_category, 0) + count
    if not changed:
        return summary
    normalized = _categorical_summary_from_counts(
        merged_counts,
        basis=summary.get("_comparison_basis", "yaml_status_aliases"),
        confidence=summary.get("_comparison_confidence", "exact"),
        raw={**summary, "n_total": summary.get("n_total", sum(merged_counts.values()))},
        limitations=summary.get("_comparison_limitations") or [],
    ) or summary
    normalized["_comparison_status_aliases_applied"] = True
    return normalized


def _looks_like_unresolved_expr(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return "case(" in text or "{phv" in text or text.startswith("uuid5(")


def _expected_summary_from_value_map(entry: dict, src_summary: dict) -> dict | None:
    """Build exact expected categorical output for value_mappings on a value slot."""
    value_map = entry.get("value_map")
    if not isinstance(value_map, dict) or not value_map:
        return None
    src_counts = _distribution_count_map(src_summary)
    if not src_counts:
        return None
    normalized_map = {
        normalize_category_key(_normalize_code(code)): normalize_category_key(value)
        for code, value in value_map.items()
    }
    expected_counts: dict[str, int] = {}
    for code, count in src_counts.items():
        mapped = normalized_map.get(code)
        if mapped is None:
            continue
        expected_counts[mapped] = expected_counts.get(mapped, 0) + count
    return _categorical_summary_from_counts(
        expected_counts,
        basis="yaml_value_mappings",
        confidence="exact",
        raw=src_summary,
    )


def _code_key(code: Any) -> str:
    return normalize_category_key(_normalize_code(code))


def _is_missing_code(code: Any) -> bool:
    return _code_key(code).lower() in _MISSING_TOKENS


def _concept_router(entry: dict):
    """Return ``code -> concept CURIE or None`` for a value_mappings concept slot.

    Mirrors linkml-map: a blank routing value takes ``value_if_missing``, a
    value absent from value_mappings takes ``value_if_unmapped``, and with no
    default the row gets no concept.
    """
    mapping = {
        _code_key(code): str(target).strip()
        for code, target in (entry.get("concept_value_map") or {}).items()
    }
    if_missing = entry.get("concept_if_missing")
    if_unmapped = entry.get("concept_if_unmapped")

    def route(code: Any) -> str | None:
        if _is_missing_code(code):
            return if_missing
        return mapping.get(_code_key(code), if_unmapped)

    return route


def _expected_summary_from_concept_value_map(entry: dict, src_summary: dict) -> dict | None:
    """Build exact expected summary for concept-slot value_mappings when PHVs align."""
    concept_value_map = entry.get("concept_value_map")
    concept_code = entry.get("concept_code")
    if not isinstance(concept_value_map, dict) or not concept_code:
        return None
    concept_phv = _canonical_phv_id(entry.get("concept_phv", ""))
    primary_phv = _canonical_phv_id(entry.get("phv_id", ""))
    if concept_phv and primary_phv and concept_phv != primary_phv:
        return None
    src_counts = _distribution_count_map(src_summary)
    if not src_counts:
        return None
    value_map = entry.get("value_map") if isinstance(entry.get("value_map"), dict) else {}
    value_map = {_code_key(k): v for k, v in value_map.items()}
    route = _concept_router(entry)
    target_code = str(concept_code).strip()
    expected_counts: dict[str, int] = {}
    for code, count in src_counts.items():
        if count <= 0 or route(code) != target_code:
            continue
        output = normalize_category_key(value_map.get(code, concept_code))
        expected_counts[output] = expected_counts.get(output, 0) + count
    # Rows with no value at all are not in the distribution.
    blank = int(src_summary.get("n_total", 0) or 0) - sum(src_counts.values())
    if blank > 0 and route("") == target_code:
        output = normalize_category_key(concept_code)
        expected_counts[output] = expected_counts.get(output, 0) + blank
    return _categorical_summary_from_counts(
        expected_counts,
        basis="yaml_concept_value_mappings",
        confidence="exact",
        raw=src_summary,
    )


def _joint_cells(
    joint_dists_by_pht: dict[str, dict] | None, pht: str, phv_a: str, phv_b: str,
) -> dict[tuple[str, str], int] | None:
    """Crosstab of two PHVs of one table as ``{(code_a, code_b): rows}``, or None."""
    if not joint_dists_by_pht or not pht or phv_a == phv_b:
        return None
    outer, inner = sorted([phv_a, phv_b])
    joint = (joint_dists_by_pht.get(pht) or {}).get(f"{outer}+{inner}")
    if not isinstance(joint, dict):
        return None
    cells: dict[tuple[str, str], int] = {}
    for outer_code, inner_map in joint.items():
        if not isinstance(inner_map, dict):
            return None
        for inner_code, n in inner_map.items():
            key = (outer_code, inner_code) if outer == phv_a else (inner_code, outer_code)
            cells[key] = cells.get(key, 0) + int(n)
    return cells


def _expected_summary_from_routed_concept(
    entry: dict,
    src_summary: dict,
    summaries_by_phv: dict[str, dict],
    joint_dists_by_pht: dict[str, dict] | None,
) -> dict | None:
    """Expected summary for a block whose concept is routed by another column.

    The block emits one record per row that passes its filter and has a
    status (*src_summary* is the value column after the filter). The concept
    comes from the routing column of the same table, so the rows under this
    concept are counted from the value x routing crosstab when there is one:
    exact, with the status distribution. Without a crosstab only the routing
    column's marginal is known: the count assumes the rows the block drops are
    rows with no routing value, so it is partial, within that many rows, and
    has no status distribution.
    """
    concept_code = str(entry.get("concept_code") or "").strip()
    route_phv = _canonical_phv_id(entry.get("concept_phv", ""))
    value_phv = _canonical_phv_id(entry.get("phv_id", ""))
    if not concept_code or not route_phv or not value_phv or route_phv == value_phv:
        return None
    if any(e for e in entry.get("value_exprs") or []):
        return None
    pht = str(src_summary.get("_pht", "") or "")
    route_summary = summaries_by_phv.get(route_phv)
    if not pht or not route_summary or str(route_summary.get("_pht", "") or "") != pht:
        return None
    value_counts = _source_value_counts(src_summary)
    if not value_counts or OTHER_BUCKET in value_counts or src_summary.get("distribution_truncated"):
        return None
    value_map = entry.get("value_map") if isinstance(entry.get("value_map"), dict) else None
    status_map = {_code_key(k): normalize_category_key(v) for k, v in (value_map or {}).items()}

    def status(code: str) -> str | None:
        if _is_missing_code(code):
            return None
        if value_map is None:
            return _code_key(code)
        mapped = status_map.get(_code_key(code))
        return None if mapped in (None, "", "None") else mapped

    kept = {_code_key(c): n for c, n in value_counts.items() if n > 0 and status(c) is not None}
    route = _concept_router(entry)
    basis = "yaml_concept_value_mappings"

    cells = _joint_cells(joint_dists_by_pht, pht, value_phv, route_phv)
    if cells is not None:
        counts: dict[str, int] = {}
        for (value_code, route_code), n in cells.items():
            if _code_key(value_code) not in kept or route(route_code) != concept_code:
                continue
            out = status(value_code)
            if out is not None:
                counts[out] = counts.get(out, 0) + n
        total = sum(counts.values())
        return _categorical_summary_from_counts(
            counts, basis=basis, confidence="exact", raw={"n_total": total},
        ) or _empty_categorical_summary(basis, "exact", [])

    route_counts = _complete_code_counts(route_summary)
    if route_counts is None:
        return None
    route_total = int(route_summary.get("n_total", 0) or 0)
    route_counts[""] = route_counts.get("", 0) + max(route_total - sum(route_counts.values()), 0)
    missing = sum(n for code, n in route_counts.items() if _is_missing_code(code))
    dropped = route_total - sum(kept.values())
    if dropped < 0 or missing < dropped:
        return _unsupported_joint_summary(
            src_summary, basis,
            f"no {value_phv} x {route_phv} crosstab; the concept routing cannot be counted from marginals",
        )
    count = sum(n for code, n in route_counts.items() if route(code) == concept_code)
    if route("") == concept_code:
        count -= dropped
    limitation = (
        f"no {value_phv} x {route_phv} crosstab in {pht}: the {dropped:,} rows the block drops are assumed "
        f"to have no {route_phv} value (count exact to within {dropped:,} rows); statuses per concept unknown"
    )
    summary = _empty_categorical_summary(basis, "partial", [limitation])
    summary.pop("distribution")
    summary.update(n_total=count, n_valid=count)
    return summary


def _empty_categorical_summary(basis: str, confidence: str, limitations: list[str]) -> dict:
    return {
        "type": "categorical", "n_total": 0, "n_valid": 0, "n_missing": 0, "pct_missing": 0.0,
        "distribution": {},
        "_comparison_basis": basis,
        "_comparison_confidence": confidence,
        "_comparison_limitations": limitations,
    }


def _complete_code_counts(summary: dict | None) -> dict[str, int] | None:
    """Per-code counts of a categorical summary, or None if any code is folded away."""
    if not summary or summary.get("type") != "categorical" or summary.get("distribution_truncated"):
        return None
    counts = _distribution_count_map(summary)
    if not counts or OTHER_BUCKET in counts:
        return None
    return counts


def _case_summary_from_cells(
    entry: dict,
    src_summary: dict,
    summaries_by_phv: dict[str, dict],
    joint_dists_by_pht: dict[str, dict] | None,
) -> dict | None:
    """Expected summary for a status ``case()`` evaluated cell by cell.

    A case() over one column with a complete distribution, or over two
    columns of one table with a crosstab in ``joint_distributions_by_pht``
    (blank cells included), is evaluated first-match on every combination of
    codes, so arms that switch columns (JHS angina: ``B == 'Y'`` then
    ``A == 'Y'``) are counted exactly. Rows no arm matches emit no record.
    """
    exprs = [e for e in entry.get("value_exprs") or [] if e and "case(" in e]
    if len(exprs) != 1:
        return None
    phvs = sorted({_canonical_phv_id(m) for m in re.findall(r"\{(?:pht\d+\.)?(phv\d+)\}", exprs[0])})
    cells: dict[tuple[str, ...], int] | None = None
    if len(phvs) == 1:
        summary = summaries_by_phv.get(phvs[0])
        if summary is None and _canonical_phv_id(entry.get("phv_id", "")) == phvs[0]:
            summary = src_summary
        counts = _complete_code_counts(summary)
        if counts is None or summary is None:
            return None
        cells = {(code,): n for code, n in counts.items()}
        blank = int(summary.get("n_total", 0) or 0) - sum(counts.values())
        if blank > 0:
            cells[("nan",)] = blank
    elif len(phvs) == 2 and joint_dists_by_pht:
        pht = str(src_summary.get("_pht", "") or "")
        joint = (joint_dists_by_pht.get(pht) or {}).get("+".join(phvs))
        if not isinstance(joint, dict):
            return None
        cells = {
            (outer, inner): int(n)
            for outer, inner_map in joint.items() if isinstance(inner_map, dict)
            for inner, n in inner_map.items()
        }
    if not cells:
        return None
    filter_rows = entry.get("filter_rows")
    outputs = case_outputs_by_cell(
        exprs[0], phvs, cells, filter_rows if isinstance(filter_rows, str) else None,
        separate_filtered=True,
    )
    if outputs is None:
        return None
    filtered_out = int(outputs.pop(FILTERED_OUT, 0) or 0)
    counts_out = {normalize_category_key(k): n for k, n in outputs.items() if k is not None and n > 0}
    if not counts_out:
        return None
    return _categorical_summary_from_counts(
        counts_out,
        basis="yaml_case_cells",
        confidence="exact",
        raw={**src_summary, "n_total": sum(cells.values()) - filtered_out},
    )


def _expected_summary_from_case_entry(
    entry: dict,
    src_summary: dict,
    summaries_by_phv: dict[str, dict],
    joint_dists_by_pht: dict[str, dict] | None = None,
) -> dict | None:
    """Build expected summary for a single value-slot case expression.

    Branches are evaluated first-match, as linkml-map does: rows a branch
    claims (including a ``None`` branch) are not available to later
    branches. ``claimed`` records, per (PHV, code), how many rows earlier
    branches took, so a later single-column branch on the same code counts
    only the rest (a two-column cell is a subset of each column's code, so
    its rows subtract from both marginals). A later two-column branch is
    exact when its crosstab cells are disjoint from earlier cells
    (``joint_cells``) and from codes a single-column branch took
    (``single_keys``); otherwise the aggregates cannot count it.
    A branch on one categorical column with a complete distribution is
    evaluated exactly, code by code (any comparison: ``==``, ``in``, ``>``).
    """
    counts: dict[str, int] = {}
    explicit_count = 0
    unknown_claims = False
    saw_branch = False
    table_total = int(src_summary.get("n_total", 0) or src_summary.get("n_valid", 0) or 0)
    pht = str(src_summary.get("_pht", "") or "")
    # Track PHVs used in explicit (non-True) branches.  Once a branch
    # accumulates counts from PHV-A, a subsequent branch using PHV-B cannot
    # use PHV-B's marginal distribution as a proxy for the conditional count
    # P(phv_b=v | phv_a was not matched) — the two marginals overlap.
    explicit_phvs: set[str] = set()
    claimed: dict[tuple[str, str], int] = {}
    joint_cells: set[tuple[tuple[str, str], tuple[str, str]]] = set()
    single_keys: set[tuple[str, str]] = set()

    def _claim(phv: str, code: str, n: int) -> None:
        claimed[(phv, code)] = claimed.get((phv, code), 0) + n

    for expr in entry.get("value_exprs") or []:
        branches = _case_branches(expr)
        arm_count = case_arm_count(expr) if branches else None
        if arm_count is not None and arm_count != len(branches):
            # An arm the scalar-output parser skips (``(is_numeric(x), {x})``
            # passes the column through) still emits rows; counting only the
            # parsed arms drops them (ARIC troponin: 183 of 5,833 rows kept).
            return None
        for condition, output in branches:
            output_key = normalize_category_key(output)
            is_null_branch = output_key in {"", "None"}
            if not is_null_branch:
                saw_branch = True
            if condition == "True":
                if is_null_branch:
                    continue
                if table_total <= 0 or unknown_claims:
                    return None
                default_count = max(table_total - explicit_count, 0)
                counts[output_key] = counts.get(output_key, 0) + default_count
                continue

            parsed = parse_filters(condition)
            single = parsed.single_phv if parsed is not None else None
            code_counts = _complete_code_counts(summaries_by_phv.get(single)) if single else None
            if single and code_counts is not None and (not explicit_phvs or single in explicit_phvs):
                passing = codes_passing(parsed, single, list(code_counts))
                if passing is not None:
                    n = 0
                    for code in passing:
                        n += max(code_counts[code] - claimed.get((single, code), 0), 0)
                        claimed[(single, code)] = code_counts[code]
                        single_keys.add((single, normalize_category_key(_normalize_code(code))))
                    explicit_phvs.add(single)
                    # A null arm's rows are claimed too: a later True arm
                    # must not count them.
                    explicit_count += n
                    if not is_null_branch:
                        counts[output_key] = counts.get(output_key, 0) + n
                    continue

            if is_null_branch:
                # A null branch we cannot evaluate claims an unknown number
                # of rows: a later True arm's count is then unknown.
                unknown_claims = True
                continue

            # Extract all PHV references including == and in() patterns
            phv_conds = _extract_phv_conditions(condition)
            distinct_phvs = sorted(phv_conds.keys())

            if len(distinct_phvs) == 0:
                return None

            elif len(distinct_phvs) == 1:
                # Single PHV — use marginal distribution.
                # Guard: if this branch introduces a NEW PHV that differs from
                # PHVs already seen in prior branches, the marginal count for
                # this PHV cannot substitute for the conditional count
                # P(phv=v | prior branches did not fire).  Returning unsupported
                # prevents inflated expected counts from cross-PHV cascade
                # patterns (e.g. ABSENT on phv_a then HISTORICAL on phv_b).
                phv = distinct_phvs[0]
                if explicit_phvs and phv not in explicit_phvs:
                    return _unsupported_joint_summary(
                        src_summary,
                        "yaml_case_value_expr",
                        f"case() branches reference different PHVs ({sorted(explicit_phvs)[0]} vs {phv}); "
                        "marginal count cannot substitute for conditional count — joint distribution required",
                    )
                vals = phv_conds[phv]
                counted = False
                for val in reversed(vals):
                    count = _distribution_count_for_code(summaries_by_phv.get(phv), val)
                    if count is None:
                        continue
                    code = normalize_category_key(_normalize_code(val))
                    count = max(count - claimed.get((phv, code), 0), 0)
                    _claim(phv, code, count)
                    single_keys.add((phv, code))
                    counts[output_key] = counts.get(output_key, 0) + count
                    explicit_count += count
                    counted = True
                    break
                if not counted:
                    return None
                explicit_phvs.add(phv)

            elif len(distinct_phvs) == 2 and joint_dists_by_pht is not None and pht:
                # Two-PHV condition — attempt joint distribution lookup
                phv_a, phv_b = distinct_phvs[0], distinct_phvs[1]
                keys_a = [(phv_a, normalize_category_key(_normalize_code(v))) for v in phv_conds[phv_a]]
                keys_b = [(phv_b, normalize_category_key(_normalize_code(v))) for v in phv_conds[phv_b]]
                cells = {(ka, kb) for ka in keys_a for kb in keys_b}
                if any(k in single_keys for k in keys_a + keys_b) or cells & joint_cells:
                    # Earlier branches already took some of these rows; the
                    # joint crosstab cannot say which.
                    return _unsupported_joint_summary(
                        src_summary,
                        "yaml_case_value_expr",
                        "case() branch overlaps rows claimed by an earlier branch; joint first-match counts unavailable",
                    )
                count = 0
                for (ka, kb) in cells:
                    cell_n = _count_from_joint_dist(joint_dists_by_pht, pht, phv_a, [ka[1]], phv_b, [kb[1]])
                    if cell_n is None:
                        return _unsupported_joint_summary(
                            src_summary,
                            "yaml_case_value_expr",
                            "case() branch references multiple PHVs; aggregate summaries cannot compute joint counts",
                        )
                    _claim(ka[0], ka[1], cell_n)
                    _claim(kb[0], kb[1], cell_n)
                    count += cell_n
                joint_cells.update(cells)
                counts[output_key] = counts.get(output_key, 0) + count
                explicit_count += count
                explicit_phvs.update([phv_a, phv_b])

            else:
                return _unsupported_joint_summary(
                    src_summary,
                    "yaml_case_value_expr",
                    "case() branch references multiple PHVs; aggregate summaries cannot compute joint counts",
                )

    if not saw_branch:
        return None
    return _categorical_summary_from_counts(
        counts,
        basis="yaml_case_value_expr",
        confidence="exact",
        raw={**src_summary, "n_total": table_total},
    )


# ---------------------------------------------------------------------------
# filter_rows
# ---------------------------------------------------------------------------

# One clause of a filter the aggregate comparison can apply exactly: a test of
# a single PHV against literal values, e.g. ``str({phv}) in ['0', '1']`` or
# ``{phv} == 1``.
_FILTER_CLAUSE_RE = re.compile(
    r"^(?:str\(\{(?P<str_phv>phv\d+)\}\)|\{(?P<phv>phv\d+)\})\s*"
    r"(?:in\s*[\[(](?P<values>[^\[\]()]*)[\])]"
    r"|==\s*(?P<value>'[^']*'|\"[^\"]*\"|-?\d+(?:\.\d+)?))$",
    re.IGNORECASE,
)


# Literals a filter might list that stand for "no value" in a source table.
_MISSING_TOKENS = {"", ".", "na", "nan", "none", "null"}


def _strip_outer_parens(text: str) -> str:
    """Drop parentheses that wrap the whole of *text*."""
    text = text.strip()
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        for i, ch in enumerate(text):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and i < len(text) - 1:
                return text
        text = text[1:-1].strip()
    return text


def _parse_simple_filter(filter_rows: str) -> tuple[str, list[str]] | None:
    """Parse a filter_rows that only tests one PHV against literal values.

    Returns ``(canonical_phv_id, allowed_values)`` for an ``or``-joined list of
    membership/equality clauses on a single PHV.  Returns ``None`` for anything
    else (``and``, several PHVs, joined-table references, function calls):
    those need row-level data to evaluate.
    """
    phvs: set[str] = set()
    allowed: list[str] = []
    for clause in re.split(r"\s+or\s+", _strip_outer_parens(filter_rows)):
        m = _FILTER_CLAUSE_RE.match(_strip_outer_parens(clause))
        if not m:
            return None
        phvs.add(_canonical_phv_id(m.group("str_phv") or m.group("phv")))
        if m.group("values") is not None:
            allowed.extend(
                _strip_expr_literal(v.strip()) for v in m.group("values").split(",") if v.strip()
            )
        else:
            allowed.append(_strip_expr_literal(m.group("value")))
    if len(phvs) != 1:
        return None
    return phvs.pop(), allowed


def _spec_references_code(entry: dict, code: str) -> bool:
    """Whether the block's spec names *code*: a mapping key, or a literal in an expr or filter."""
    for mapping in (entry.get("value_map"), entry.get("concept_value_map")):
        if isinstance(mapping, dict) and any(
            normalize_category_key(_normalize_code(k)) == code for k in mapping
        ):
            return True
    token = re.compile(rf"(?<![\w.-]){re.escape(code)}(?![\w.])")
    texts = [
        entry.get("filter_rows"),
        *(entry.get("value_exprs") or []),
        *(entry.get("concept_exprs") or []),
    ]
    return any(isinstance(t, str) and token.search(t) for t in texts)


def _moments_from_value_counts(counts: dict) -> dict | None:
    """Mean, SD, min, max and median of complete per-value counts; None if a value is not a number."""
    try:
        pairs = sorted((float(code), int(n)) for code, n in counts.items() if int(n) > 0)
    except (TypeError, ValueError):
        return None
    total = sum(n for _, n in pairs)
    if not pairs:
        return None
    mean = sum(v * n for v, n in pairs) / total
    var = (sum(n * (v - mean) ** 2 for v, n in pairs) / (total - 1)) if total > 1 else 0.0

    def _at(pos: int) -> float:
        run = 0
        for v, n in pairs:
            run += n
            if pos < run:
                return v
        return pairs[-1][0]

    median = (_at((total - 1) // 2) + _at(total // 2)) / 2
    return {
        "mean": round(mean, 4), "sd": round(math.sqrt(var), 4),
        "min": pairs[0][0], "max": pairs[-1][0], "median": round(median, 4), "_n": total,
    }


def strip_declared_missing_codes(summary: dict, codes: set[str] | None, entry: dict) -> dict:
    """Count source rows holding a dictionary-declared missing code as missing.

    ``-99 = Missing`` is not a valid answer, so its rows leave ``n_valid`` and
    the distribution.  A code the block's spec names (a value_mappings key, a
    case() literal, a filter_rows literal) stays: the spec decides what it
    emits.  Only codes present in the per-value counts are removed; a
    continuous summary's moments are recomputed from its complete
    ``value_counts``, and quantiles that cannot be recomputed are dropped.
    """
    if not codes or not isinstance(summary, dict):
        return summary
    drop = {c for c in codes if not _spec_references_code(entry, c)}
    if not drop:
        return summary

    def _key(code: Any) -> str:
        return normalize_category_key(_normalize_code(code))

    def _n(info: Any) -> int:
        return int((info.get("n", info.get("count", 0)) if isinstance(info, dict) else info) or 0)

    removed: dict[str, int] = {}
    for field in ("distribution", "values", "value_counts"):
        counts = summary.get(field)
        if isinstance(counts, dict):
            for code, info in counts.items():
                if _key(code) in drop and _n(info) > 0:
                    removed[_key(code)] = max(removed.get(_key(code), 0), _n(info))
    if not removed:
        return summary

    out = dict(summary)
    n_removed = sum(removed.values())
    n_total = int(out.get("n_total", 0) or 0)
    n_valid = max(int(out.get("n_valid", 0) or 0) - n_removed, 0)
    out["n_valid"] = n_valid
    out["n_missing"] = max(n_total - n_valid, 0)
    out["pct_missing"] = round((n_total - n_valid) / n_total * 100, 2) if n_total else 0.0
    for field in ("distribution", "values"):
        dist = out.get(field)
        if isinstance(dist, dict):
            out[field] = {
                code: {**info, "pct": round(_n(info) / n_valid * 100, 2) if n_valid else 0.0}
                if isinstance(info, dict) else info
                for code, info in dist.items()
                if _key(code) not in removed
            }
    value_counts = out.get("value_counts")
    if isinstance(value_counts, dict):
        kept = {code: _n(n) for code, n in value_counts.items() if _key(code) not in removed}
        out["value_counts"] = kept
        if out.get("type") == "continuous":
            for stale in ("p5", "p25", "p75", "p95", "q1", "q3"):
                out.pop(stale, None)
            out["n_distinct"] = len(kept)
            moments = _moments_from_value_counts(kept)
            if moments and moments["_n"] == n_valid:
                moments.pop("_n")
                out.update(moments)
    out["_declared_missing_removed"] = removed
    return out


def _source_value_counts(src_summary: dict) -> dict[str, int] | None:
    """Per-value row counts for a source variable, or ``None`` when it has none.

    Categorical summaries carry them as ``distribution``; numerically typed
    variables with few distinct values carry them as ``value_counts``.
    """
    dist = src_summary.get("distribution") or src_summary.get("values")
    if src_summary.get("type") != "categorical" or not isinstance(dist, dict) or not dist:
        dist = src_summary.get("value_counts")
    if not isinstance(dist, dict) or not dist:
        return None
    counts: dict[str, int] = {}
    for code, info in dist.items():
        n = info.get("n", info.get("count", 0)) if isinstance(info, dict) else info
        counts[str(code)] = int(n or 0)
    return counts


def _filter_conjuncts_by_phv(filter_rows: str) -> dict[str, ParsedFilter] | None:
    """Split an ``and`` of single-column tests into one filter per column.

    None when the filter is anything else: a clause over two columns, an
    ``or`` across columns, another table, or syntax that does not parse.
    """
    parsed = parse_filters(filter_rows)
    if parsed is None or parsed.tree is None or parsed.cross_table:
        return None
    clauses: list[ast.expr] = []
    pending: list[ast.expr] = [parsed.tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
            pending.extend(node.values)
        else:
            clauses.append(node)
    by_phv: dict[str, list[ast.expr]] = {}
    for clause in clauses:
        names = {n.id for n in ast.walk(clause) if isinstance(n, ast.Name) and n.id.startswith("__phv")}
        if len(names) != 1:
            return None
        by_phv.setdefault(names.pop().strip("_"), []).append(clause)
    return {
        phv: ParsedFilter(
            filter_rows,
            nodes[0] if len(nodes) == 1 else ast.BoolOp(op=ast.And(), values=nodes),
            {phv},
        )
        for phv, nodes in by_phv.items()
    }


def _filter_rows_kept_from_joints(
    filter_rows: str, value_phv: str, src_summary: dict, joint_dists_by_pht: dict[str, dict] | None,
) -> int | None:
    """Rows a three-column ``filter_rows`` keeps, when pairwise crosstabs fix it exactly.

    With X, Y, Z the three column tests, ``n(XYZ) = n(XY) - n(XY, not Z)``;
    the last term lies in ``[max(0, n(X, not Z) + n(Y, not Z) - n(not Z)),
    min(n(X, not Z), n(Y, not Z))]``. When those bounds meet for some choice
    of Z the count is exact; otherwise None, never an estimate. Every
    crosstab must cover all of the table's rows, and the block's own column
    test must reject a blank, so each kept row has a value.
    """
    if not joint_dists_by_pht:
        return None
    tests = _filter_conjuncts_by_phv(filter_rows)
    if tests is None or len(tests) != 3 or value_phv not in tests:
        return None
    if codes_passing(tests[value_phv], value_phv, ["", "nan"]) != set():
        return None
    pht = str(src_summary.get("_pht", "") or "")
    n_total = int(src_summary.get("n_total", 0) or 0)
    phvs = sorted(tests)
    tables: dict[tuple[str, str], dict[tuple[bool, bool], int]] = {}
    for a, b in itertools.combinations(phvs, 2):
        cells = _joint_cells(joint_dists_by_pht, pht, a, b)
        if cells is None or sum(cells.values()) != n_total:
            return None
        pass_a = codes_passing(tests[a], a, sorted({ca for ca, _ in cells}))
        pass_b = codes_passing(tests[b], b, sorted({cb for _, cb in cells}))
        if pass_a is None or pass_b is None:
            return None
        table: dict[tuple[bool, bool], int] = {}
        for (ca, cb), n in cells.items():
            key = (ca in pass_a, cb in pass_b)
            table[key] = table.get(key, 0) + n
        tables[(a, b)] = table

    def n(p: str, tp: bool, q: str, tq: bool) -> int:
        if (p, q) in tables:
            return tables[(p, q)].get((tp, tq), 0)
        return tables[(q, p)].get((tq, tp), 0)

    for z in phvs:
        x, y = (p for p in phvs if p != z)
        x_not_z, y_not_z = n(x, True, z, False), n(y, True, z, False)
        not_z = x_not_z + n(x, False, z, False)
        low = max(0, x_not_z + y_not_z - not_z)
        if low == min(x_not_z, y_not_z):
            return n(x, True, y, True) - low
    return None


def _apply_filter_rows(
    entry: dict, src_summary: dict, joint_dists_by_pht: dict[str, dict] | None = None,
) -> tuple[dict, str | None, dict | None]:
    """Restrict *src_summary* to the rows the block's ``filter_rows`` keeps.

    A row that fails the filter emits no harmonized record at all, so it must
    not count toward the expected N, missing rate or distribution.

    Returns ``(summary, limitation, removed)``.

    * The filter tests only the block's own source PHV against literal values
      and that PHV has per-value counts: the summary is restricted exactly and
      ``limitation`` is ``None``.
    * Same filter, no per-value counts: only the rows where that PHV is missing
      are removed, and a limitation says so.
    * An ``and`` of tests on three columns of the table, one of them the
      block's, whose row count the pairwise crosstabs fix exactly: N is set
      to that count and the per-value counts are dropped (the kept rows'
      values are not known), with a limitation.
    * Any other filter: the summary is returned unchanged with a limitation.

    The caller marks a comparison that carries a limitation partial.
    ``removed`` records what the filter dropped, for the C17 report; it is
    ``None`` when the block has no filter.
    """
    filter_rows = entry.get("filter_rows")
    if not isinstance(filter_rows, str) or not filter_rows.strip():
        return src_summary, None, None

    yaml_file = entry.get("yaml_file", "?")
    removed: dict = {
        "yaml_file": yaml_file,
        "phv_id": _canonical_phv_id(entry.get("phv_id", "")),
        "filter_rows": filter_rows,
        "basis": "not_evaluated",
        "removed_missing": None,
        "removed_values": None,
    }
    parsed = _parse_simple_filter(filter_rows)
    if parsed is None:
        kept_rows = _filter_rows_kept_from_joints(
            filter_rows, removed["phv_id"], src_summary, joint_dists_by_pht
        )
        if kept_rows is not None:
            counted = {
                k: v for k, v in src_summary.items() if k not in ("distribution", "values", "value_counts")
            }
            counted.update(n_total=kept_rows, n_valid=kept_rows, n_missing=0, pct_missing=0.0)
            removed["removed_rows"] = max(int(src_summary.get("n_total", 0) or 0) - kept_rows, 0)
            return counted, (
                f"filter_rows in {yaml_file} spans three columns: its row count is exact from "
                "pairwise crosstabs, the values the kept rows hold are not"
            ), removed
        return src_summary, (
            f"filter_rows in {yaml_file} needs row-level data to evaluate; "
            "expected counts include rows the filter drops"
        ), removed
    filter_phv, allowed = parsed
    if filter_phv != removed["phv_id"]:
        return src_summary, (
            f"filter_rows in {yaml_file} tests {filter_phv}, not the compared variable; "
            "expected counts include rows the filter drops"
        ), removed

    n_total = int(src_summary.get("n_total", 0) or 0)
    counts = _source_value_counts(src_summary)
    if counts is not None and (OTHER_BUCKET in counts or src_summary.get("distribution_truncated")):
        # A truncated distribution folds rare codes into one bucket, so a code
        # the filter keeps may be hiding in it: subtracting by code is not exact.
        counts = None
    if counts is None:
        # No per-value counts, so rows holding a value the filter does not list
        # cannot be subtracted.  Rows where the variable is missing can: a
        # missing value never equals a listed literal, so none of them emit a
        # record.  That holds unless the filter lists a missing-value token.
        if any(str(v).strip().lower() in _MISSING_TOKENS for v in allowed):
            return src_summary, (
                f"filter_rows in {yaml_file} cannot be applied without per-value source counts; "
                "expected counts include rows the filter drops"
            ), removed
        n_valid = int(src_summary.get("n_valid", 0) or 0)
        filtered = dict(src_summary)
        filtered["n_total"] = n_valid
        filtered["n_missing"] = 0
        filtered["pct_missing"] = 0.0
        removed.update(basis="missing_only", removed_missing=max(n_total - n_valid, 0))
        return filtered, (
            f"filter_rows in {yaml_file} applied to missing rows only (no per-value source counts); "
            "expected counts include rows holding a value the filter does not list"
        ), removed

    allowed_keys = {normalize_category_key(_normalize_code(v)) for v in allowed}
    kept = {
        code: n for code, n in counts.items()
        if normalize_category_key(_normalize_code(code)) in allowed_keys
    }
    dropped = {code: n for code, n in counts.items() if code not in kept and n > 0}
    total = sum(kept.values())

    filtered = dict(src_summary)
    filtered.pop("values", None)
    if src_summary.get("type") == "categorical":
        filtered["distribution"] = {
            code: {"n": n, "pct": round(n / total * 100, 2) if total else 0.0}
            for code, n in kept.items()
        }
    else:
        filtered["value_counts"] = kept
        # The moments must describe the kept rows too, or an exact N would
        # carry the whole column's mean and SD.
        for stale in ("p5", "p25", "p75", "p95", "q1", "q3", "mean", "sd", "min", "max", "median"):
            filtered.pop(stale, None)
        moments = _moments_from_value_counts(kept)
        if moments:
            moments.pop("_n")
            filtered.update(moments)
    filtered["n_total"] = total
    filtered["n_valid"] = total
    filtered["n_missing"] = 0
    filtered["pct_missing"] = 0.0
    removed.update(
        basis="exact",
        removed_missing=max(n_total - sum(counts.values()), 0),
        removed_values=dropped,
    )
    return filtered, None, removed


def _apply_conversion_factor_to_summary(src_summary: dict, factor: float | None) -> dict:
    """Return a continuous summary in expected harmonized units."""
    if not factor or src_summary.get("type") != "continuous":
        return src_summary
    converted = dict(src_summary)
    for key in ("mean", "min", "max"):
        if converted.get(key) is not None:
            converted[key] = round(float(converted[key]) * factor, 6)
    if converted.get("sd") is not None:
        converted["sd"] = round(abs(float(converted["sd"]) * factor), 6)
    converted["_comparison_basis"] = "yaml_scalar_conversion"
    converted["_comparison_confidence"] = "exact"
    return converted


def _expected_summary_for_entry(
    entry: dict,
    summaries_by_phv: dict[str, dict],
    joint_dists_by_pht: dict[str, dict] | None = None,
) -> dict | None:
    """Build the best available expected post-transform summary for one YAML block."""
    src_summary = entry.get("_source_summary") or summaries_by_phv.get(_canonical_phv_id(entry.get("phv_id", "")))
    if not src_summary:
        return None
    after = src_summary.get("after_spec")
    src_type = src_summary.get("type")
    if (
        isinstance(after, dict) and after.get("n_valid") is not None
        and (src_type == "continuous" or (src_type == "categorical" and after.get("mean") is not None))
    ):
        # The extractor applied this column's filter, null guards and constant
        # remaps row by row (T11), so its count and moments are exact: the
        # aggregate filter below must not subtract the same rows a second time,
        # and its "needs row-level data" limitation does not apply. A column
        # typed categorical carries after-spec moments only when its values are
        # mostly numbers a numeric slot emits, so the block emits a measurement
        # and is compared as one; its code distribution describes raw text.
        n_valid = int(after["n_valid"])
        n_total = int(src_summary.get("n_total", 0) or 0)
        # A row the filter drops emits no record, so it is outside the expected
        # total, not missing inside it. Without the extractor's count of kept
        # rows the expected missing rate includes them.
        filter_limitation = None
        if after.get("n_rows_kept") is not None:
            n_total = int(after["n_rows_kept"])
        elif isinstance(entry.get("filter_rows"), str) and entry["filter_rows"].strip():
            filter_limitation = (
                f"filter_rows in {entry.get('yaml_file', '?')}: the source extract does not count "
                "the rows it drops; the expected missing rate includes them"
            )
        raw_summary = src_summary
        if src_type == "categorical":
            src_summary = {
                k: v for k, v in src_summary.items()
                if k not in ("distribution", "distribution_truncated", "numeric_min", "numeric_max")
            }
            src_summary["type"] = "continuous"
        filtered_view = {
            **src_summary,
            **{k: after[k] for k in ("mean", "sd", "min", "max", "median") if after.get(k) is not None},
            "n_total": n_total,
            "n_valid": n_valid,
            "n_missing": max(n_total - n_valid, 0),
            "pct_missing": round((n_total - n_valid) / n_total * 100, 2) if n_total else 0.0,
            "_moments_basis": "after_spec",
        }
        _, _, removed = _apply_filter_rows(entry, raw_summary)
        src_summary = filtered_view
    else:
        src_summary, filter_limitation, removed = _apply_filter_rows(entry, src_summary, joint_dists_by_pht)
        src_summary = strip_declared_missing_codes(
            src_summary, entry.get("_declared_missing_codes"), entry
        )
    part = _expected_summary_from_transform(entry, src_summary, summaries_by_phv, joint_dists_by_pht)
    if part and filter_limitation and part.get("_comparison_confidence") != "unsupported":
        part["_comparison_confidence"] = "partial"
        part["_comparison_limitations"] = [
            *(part.get("_comparison_limitations") or []), filter_limitation,
        ]
    if part and removed:
        part["_filter_rows_removed"] = [removed]
    if part and entry.get("value_combines_columns"):
        # A value computed from several columns (a sum, mean or ratio) has no
        # counterpart in any one column's moments. The first column's N is
        # kept as the N basis; mean and SD are not comparable.
        part["_moments_unsupported"] = (
            "a pooled YAML block computes its value from several source columns"
        )
    elif part and entry.get("value_nulled_by_other_column"):
        # Which values a condition on another column drops is not in any
        # single-column summary, so the kept values' moments are approximate.
        part["_moments_partial"] = (
            "a pooled YAML block's case() drops rows on a condition about another column"
        )
    return part


def _expected_summary_from_transform(
    entry: dict,
    src_summary: dict,
    summaries_by_phv: dict[str, dict],
    joint_dists_by_pht: dict[str, dict] | None = None,
) -> dict | None:
    """Expected summary for one block, given the source rows that reach it."""

    if entry.get("concept_exprs") and len(entry.get("concept_codes") or []) > 1:
        return _unsupported_joint_summary(
            src_summary,
            "yaml_concept_case_expr",
            "concept-slot case() routes one value PHV to multiple concepts; aggregate summaries cannot compute branch-specific counts or moments",
        )

    # Most specific first: value-slot case expressions, then concept routing,
    # then value mappings, then scalar/unit conversion, then direct copy.
    case_summary = _expected_summary_from_case_entry(
        entry, src_summary, summaries_by_phv, joint_dists_by_pht
    )
    if case_summary is None or case_summary.get("_comparison_confidence") == "unsupported":
        cell_summary = _case_summary_from_cells(entry, src_summary, summaries_by_phv, joint_dists_by_pht)
        if cell_summary:
            return cell_summary
    if case_summary:
        return case_summary

    concept_summary = _expected_summary_from_concept_value_map(entry, src_summary)
    if concept_summary:
        return concept_summary
    if entry.get("concept_value_map"):
        concept_phv = _canonical_phv_id(entry.get("concept_phv", ""))
        primary_phv = _canonical_phv_id(entry.get("phv_id", ""))
        if concept_phv and primary_phv and concept_phv != primary_phv:
            return _expected_summary_from_routed_concept(
                entry, src_summary, summaries_by_phv, joint_dists_by_pht
            )

    value_summary = _expected_summary_from_value_map(entry, src_summary)
    if value_summary:
        return value_summary

    converted = _apply_conversion_factor_to_summary(src_summary, entry.get("conversion_factor"))
    if converted is src_summary:
        copied = dict(src_summary)
        copied.setdefault("_comparison_basis", "source_direct")
        copied.setdefault("_comparison_confidence", "exact")
        if any("case(" in (e or "") for e in entry.get("value_exprs") or []) and _is_status_transform_entry(entry):
            # A status case() the aggregates cannot evaluate: every source row
            # still reaches the block, so N stands, but its raw codes are not
            # the statuses the block emits.
            copied["_comparison_confidence"] = "partial"
            copied["_comparison_limitations"] = [
                *(copied.get("_comparison_limitations") or []),
                f"status case() in {entry.get('yaml_file', '?')} not evaluable from aggregates; "
                "its rows are counted but their statuses are unknown",
            ]
        return copied
    return converted


def build_expected_summary(
    entries: list[dict],
    summaries_by_phv: dict[str, dict],
    joint_dists_by_pht: dict[str, dict] | None = None,
) -> dict | None:
    """Build expected harmonized aggregate summary from YAML transform semantics."""
    all_parts: list[dict] = []
    limitations: list[str] = []

    for entry in entries:
        part = _expected_summary_for_entry(entry, summaries_by_phv, joint_dists_by_pht)
        if part:
            part = {**part, **_normalize_status_distribution(part, [entry])}
            all_parts.append(part)
            limitations.extend(part.get("_comparison_limitations") or [])
        else:
            limitations.append(
                f"Unsupported transform in {entry.get('yaml_file', '?')} for {entry.get('phv_id', '?')}"
            )

    if not all_parts:
        return None

    # Separate entries that can contribute a comparable distribution from those
    # that cannot (unsupported entries carry raw source codes, not mapped harmonized
    # values, so mixing them into the aggregate corrupts the distribution).
    comparable_parts = [p for p in all_parts if p.get("_comparison_confidence") != "unsupported"]
    unsupported_parts = [p for p in all_parts if p.get("_comparison_confidence") == "unsupported"]

    if comparable_parts:
        # Aggregate only the entries we can actually compare; record the skipped
        # ones as limitations so the reviewer knows coverage is partial.
        aggregate_parts = comparable_parts
        for p in unsupported_parts:
            for lim in (p.get("_comparison_limitations") or []):
                if lim not in limitations:
                    limitations.append(lim)
        bases: set[str] = {p.get("_comparison_basis", "source_direct") for p in comparable_parts}
        comparable_confidences: set[str] = {p.get("_comparison_confidence", "exact") for p in comparable_parts}
        if unsupported_parts:
            confidence = "partial"
        else:
            confidence = "exact" if comparable_confidences <= {"exact"} and not limitations else "partial"
    else:
        # Every entry is unsupported — nothing useful to compare.
        aggregate_parts = all_parts
        bases = {p.get("_comparison_basis", "source_direct") for p in all_parts}
        confidence = "unsupported"

    expected = _aggregate_source_summaries(aggregate_parts)
    basis = "+".join(sorted(bases)) if bases else "source_direct"
    expected["_comparison_basis"] = basis
    expected["_comparison_confidence"] = confidence
    expected["_comparison_limitations"] = limitations
    expected = _normalize_status_distribution(expected, entries, block_aliases=False)
    if any(p.get("_comparison_status_aliases_applied") for p in all_parts):
        expected["_comparison_status_aliases_applied"] = True
    removed = [r for p in all_parts for r in (p.get("_filter_rows_removed") or [])]
    expected.pop("_filter_rows_removed", None)
    if removed:
        expected["_filter_rows_removed"] = removed
    reasons = [p["_moments_unsupported"] for p in all_parts if p.get("_moments_unsupported")]
    if reasons:
        expected["_moments_unsupported"] = reasons[0]
    partial = [p["_moments_partial"] for p in all_parts if p.get("_moments_partial")]
    if partial:
        expected["_moments_partial"] = partial[0]
    return expected


# ---------------------------------------------------------------------------
# Per-PHT pooling
# ---------------------------------------------------------------------------

def _numeric_code_range(summary: dict) -> tuple[float, float] | None:
    """(min, max) of a summary's numeric codes, or None if any code is folded away or none is numeric.

    A truncated summary whose values are mostly numbers carries its extremes as
    ``numeric_min``/``numeric_max``, computed before the codes were folded.
    """
    if summary.get("numeric_min") is not None and summary.get("numeric_max") is not None:
        return float(summary["numeric_min"]), float(summary["numeric_max"])
    if summary.get("distribution_truncated"):
        return None
    dist = summary.get("distribution") or summary.get("value_counts")
    if not isinstance(dist, dict) or not dist or OTHER_BUCKET in dist:
        return None
    values: list[float] = []
    for code in dist:
        try:
            values.append(float(code))
        except (TypeError, ValueError):
            continue  # a declared text code ('A', 'O') is not a value; it bounds nothing
    return (min(values), max(values)) if values else None


def _aggregate_source_summaries(per_pht: list[dict]) -> dict:
    """Combine per-PHT source variable summaries into a single pooled summary.

    A YAML transform commonly maps a single harmonized variable (e.g.
    ``measurement_OBA:2045381`` for hematocrit) to source columns drawn from
    several dbGaP tables (one per visit / hospital form / etc.).  The
    harmonized extractor concatenates all rows across visits into a single
    long-format frame, so its ``n_valid`` reflects the full pool.  To
    compare apples to apples, the source side must also be pooled.

    Inputs are summary dicts produced by ``compute_variable_summary`` in
    ``extract_source_summaries.py``.  This helper:

      * Sums ``n_valid``, ``n_total``, ``n_missing`` across all PHTs.
      * Recomputes ``pct_missing`` against the pooled denominator.
      * For continuous variables, computes the n_valid-weighted mean and the
        pooled SD using the standard parallel-sample formula:
            SD_pooled = sqrt( ( sum_i (n_i - 1) * SD_i^2
                                + sum_i n_i * (mean_i - mean_pool)^2 ) / (N - 1) )
        and reports the min of mins, max of maxes.
      * For categorical variables, sums per-value counts and recomputes
        per-value ``pct`` against the pooled n_valid.
      * Preserves ``name``, ``type``, and ``_col_original`` from the first
        non-empty contributor.

    Returns an empty dict if *per_pht* is empty.
    """
    if not per_pht:
        return {}
    if len(per_pht) == 1:
        result = dict(per_pht[0])
        if result.get("_expected_n_basis") == "n_total" and result.get("n_total"):
            result["_effective_n_valid"] = int(result["n_total"])
        return result

    # Pooled counts — True-fallback blocks use n_total (they emit a record for
    # every source row, including null-PHV rows); others use n_valid.
    n_valid = sum(int(p.get("n_valid", 0) or 0) for p in per_pht)
    effective_n_valid = sum(
        int(p.get("n_total", 0) or 0) if p.get("_expected_n_basis") == "n_total"
        else int(p.get("n_valid", 0) or 0)
        for p in per_pht
    )
    n_total = sum(int(p.get("n_total", 0) or 0) for p in per_pht)
    n_missing = sum(int(p.get("n_missing", 0) or 0) for p in per_pht)

    # Take the most common type; fall back to the first non-empty
    types = [p.get("type") for p in per_pht if p.get("type")]
    pooled_type: str | None = None
    if types:
        # All same → use it; otherwise prefer the type from the largest contributor
        if len(set(types)) == 1:
            pooled_type = types[0]
        else:
            largest = max(per_pht, key=lambda p: int(p.get("n_valid", 0) or 0))
            pooled_type = largest.get("type")

    pooled: dict = {
        "type": pooled_type,
        "n_total": n_total,
        "n_valid": n_valid,
        "n_missing": n_missing,
        "pct_missing": (
            round(n_missing / n_total * 100, 2) if n_total > 0 else 0.0
        ),
    }
    if effective_n_valid != n_valid:
        pooled["_effective_n_valid"] = effective_n_valid

    # Carry through the first available human-readable name / original column
    for key in ("name", "_col_original"):
        for p in per_pht:
            v = p.get(key)
            if v:
                pooled[key] = v
                break

    if pooled_type == "continuous":
        # n_valid-weighted mean over PHTs that report a mean
        mean_contribs = [
            (int(p.get("n_valid", 0) or 0), p.get("mean"))
            for p in per_pht
            if p.get("mean") is not None and int(p.get("n_valid", 0) or 0) > 0
        ]
        if mean_contribs:
            n_w = sum(n for n, _ in mean_contribs)
            mean_pool = (
                sum(n * float(m) for n, m in mean_contribs) / n_w
                if n_w > 0 else None
            )
            pooled["mean"] = round(mean_pool, 6) if mean_pool is not None else None
        else:
            pooled["mean"] = None
        # A contributor with values but no mean (typed categorical in the source
        # summary) is missing from the pooled moments. Under 1% of values cannot
        # move them past C4/C6 tolerance; up to 5% leaves them approximate;
        # more makes them meaningless.
        n_with_mean = sum(n for n, _ in mean_contribs)
        n_all = sum(int(p.get("n_valid", 0) or 0) for p in per_pht)
        share = 1 - n_with_mean / n_all if n_all else 0.0
        if share >= 0.01:
            reason = (
                f"{share:.1%} of the pooled source values come from columns the "
                "source summary has no mean for"
            )
            pooled["_moments_unsupported" if share > 0.05 else "_moments_partial"] = reason

        # Pooled SD via parallel-samples formula.  Contributors with n=1 have
        # no within-group SD, but still contribute to between-group variance.
        sd_contribs = [
            (int(p.get("n_valid", 0) or 0), p.get("mean"), p.get("sd"))
            for p in per_pht
            if p.get("mean") is not None and int(p.get("n_valid", 0) or 0) > 0
        ]
        if sd_contribs and pooled.get("mean") is not None:
            mean_pool_val = pooled["mean"]
            n_total_for_sd = sum(n for n, _, _ in sd_contribs)
            if n_total_for_sd > 1:
                within = sum(
                    (n - 1) * float(sd) ** 2
                    for n, _, sd in sd_contribs
                    if sd is not None and n > 1
                )
                between = sum(
                    n * (float(m) - mean_pool_val) ** 2
                    for n, m, _ in sd_contribs
                )
                pooled_var = (within + between) / (n_total_for_sd - 1)
                pooled["sd"] = (
                    round(math.sqrt(pooled_var), 6) if pooled_var >= 0 else None
                )
            else:
                pooled["sd"] = None
        else:
            pooled["sd"] = None

    elif pooled_type == "categorical":
        # Sum per-value counts across PHTs, then recompute pct.  The source
        # extractor emits distribution: {code: {n, pct}}; accept legacy
        # values/count defensively, but write the canonical distribution schema
        # consumed by check_c7_categorical_distribution().
        merged_distribution: dict[str, dict] = {}
        for p in per_pht:
            dist = p.get("distribution") or p.get("values") or {}
            if not isinstance(dist, dict):
                continue
            for code, info in dist.items():
                if not isinstance(info, dict):
                    continue
                cnt = int(info.get("n", info.get("count", 0)) or 0)
                slot = merged_distribution.setdefault(code, {"n": 0})
                slot["n"] += cnt
        for code, slot in merged_distribution.items():
            slot["pct"] = (
                round(slot["n"] / n_valid * 100, 2) if n_valid > 0 else 0.0
            )
        pooled["distribution"] = merged_distribution

    # The range is pooled whatever the pooled type: a pool whose largest
    # contributor is typed categorical still holds measured values, and C9
    # (its only reader) needs it to tell a source extreme from an introduced one.
    # Min-of-mins, max-of-maxes over every contributor, including the numeric
    # codes of parts typed categorical; a contributor with no known range marks
    # it incomplete rather than letting a source extreme look introduced.
    mins = [p.get("min") for p in per_pht if p.get("min") is not None]
    maxs = [p.get("max") for p in per_pht if p.get("max") is not None]
    for p in per_pht:
        if p.get("min") is None and p.get("max") is None:
            lo_hi = _numeric_code_range(p)
            if lo_hi:
                mins.append(lo_hi[0])
                maxs.append(lo_hi[1])
            elif int(p.get("n_valid", 0) or 0) > 0:
                pooled["_range_incomplete"] = True
    if mins:
        pooled["min"] = min(float(x) for x in mins)
    if maxs:
        pooled["max"] = max(float(x) for x in maxs)

    return pooled
