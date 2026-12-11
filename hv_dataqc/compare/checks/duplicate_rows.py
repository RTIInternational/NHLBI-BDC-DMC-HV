"""Exact duplicate row detection: C14.

Checks that the harmonized output contains no exact duplicate rows within
each entity class. Duplicates indicate YAML design issues such as:
  - Multi-block transforms where two blocks cover overlapping source rows
    without a discriminating condition
  - A populated_from table whose scope is broader than intended, producing
    the same participant x visit x concept record from two different blocks
  - Missing deduplication logic in the pipeline

Reads ``duplicate_stats`` from the harmonized JSON, populated by
``extract_harmonized_summaries.py``. When the field is absent (older JSON
artifacts), the check skips gracefully.
"""

from __future__ import annotations

from hv_dataqc.compare._common import CheckResult


def check_c14_duplicate_rows(harmonized: dict) -> list[CheckResult]:
    """C14: Detect exact duplicate rows in harmonized entity output.

    Emits one WARN per entity class that has exact duplicate rows.
    Emits a single PASS when no entity has duplicates.
    Emits SKIP when duplicate_stats data is absent from the harmonized JSON
    (re-run extract_harmonized_summaries.py to populate it).

    A row is a duplicate if ALL non-id columns are identical to another row
    in the same entity TSV. This catches structural YAML issues without
    false-positiving intentional multi-provenance designs where rows differ
    in condition_provenance or associated_evidence.

    Args:
        harmonized: Top-level harmonized summary dict from
            ``extract_harmonized_summaries.py``.

    Returns:
        List of CheckResult objects.
    """
    dup_data: dict[str, dict] = harmonized.get("duplicate_stats", {})
    if not dup_data:
        return [CheckResult(
            "C14", "_duplicate_rows", "SKIP",
            "Duplicate stats not present in harmonized JSON -- "
            "re-run extract_harmonized_summaries.py to populate",
        )]

    results: list[CheckResult] = []
    all_ok = True

    for entity in sorted(dup_data):
        stats = dup_data[entity]
        n_dup = int(stats.get("n_duplicate_rows", 0))
        n_total = int(stats.get("n_total_rows", 0))
        n_groups = int(stats.get("n_duplicate_groups", 0))
        pct = float(stats.get("pct_duplicated", 0.0))

        results.extend(_extra_integrity_results(entity, stats))
        if n_dup == 0:
            continue

        all_ok = False
        top_concepts = stats.get("top_duplicate_concepts", [])
        visit_breakdown = stats.get("visit_breakdown", {})
        # Build a compact inline hint from top concept (if available)
        top_hint = ""
        if top_concepts:
            top_concept = top_concepts[0]["concept"]
            top_hint = f" Top concept: {top_concept}."
        results.append(CheckResult(
            "C14",
            f"{entity}_duplicates",
            "WARN",
            f"{entity}: {n_dup} exact duplicate row(s) in {n_groups} duplicate group(s) "
            f"({pct:.1f}% of {n_total} total rows"
            + (f"; {int(stats['n_excess_rows'])} excess copies, {float(stats.get('pct_excess', 0)):.1f}%"
               if "n_excess_rows" in stats else "")
            + ")."
            f"{top_hint} "
            "Likely cause: multi-block YAML without discriminating condition, or "
            "populated_from table scope wider than intended.",
            {
                "entity": entity,
                "n_total_rows": n_total,
                "n_duplicate_rows": n_dup,
                "n_duplicate_groups": n_groups,
                "pct_duplicated": pct,
                "top_duplicate_concepts": top_concepts,
                "visit_breakdown": visit_breakdown,
            },
        ))

    if all_ok and not results:
        entities = sorted(dup_data.keys())
        results.append(CheckResult(
            "C14",
            "_duplicate_rows",
            "PASS",
            f"No exact duplicate rows found across {len(entities)} entity class(es): "
            f"{', '.join(entities)}",
            {"entities_checked": entities},
        ))

    return results


def _extra_integrity_results(entity: str, stats: dict) -> list[CheckResult]:
    """C14 findings from the extractor's id, consent-group and status counts (T10, T16)."""
    out: list[CheckResult] = []
    conflicting = int(stats.get("n_ids_with_conflicting_rows", 0) or 0)
    if conflicting:
        out.append(CheckResult(
            "C14", f"{entity}_id_uniqueness", "WARN",
            f"{entity}: {conflicting:,} id(s) are shared by rows with different content "
            f"({int(stats.get('n_shared_id_rows', 0)):,} rows); one id must identify one record",
            {"n_ids_with_conflicting_rows": conflicting, "n_shared_id_rows": stats.get("n_shared_id_rows")},
        ))
    in_several = int(stats.get("n_rows_in_several_groups", 0) or 0)
    if in_several:
        out.append(CheckResult(
            "C14", f"{entity}_cross_consent_copies", "WARN",
            f"{entity}: {in_several:,} row(s) appear in more than one consent group",
            {"n_rows_in_several_groups": in_several, "per_consent_group": stats.get("per_consent_group")},
        ))
    both = int(stats.get("n_absent_and_present", 0) or 0)
    if both:
        out.append(CheckResult(
            "C14", f"{entity}_absent_and_present", "WARN",
            f"{entity}: {both:,} participant/visit/concept combination(s) are recorded both ABSENT and PRESENT",
            {"n_absent_and_present": both},
        ))
    return out


def check_c14_repeated_mappings(crosswalk: list[dict]) -> list[CheckResult]:
    """C14: one source column mapped to one concept by spec files that overlap.

    Each block emits its own record for every row it reads, so the same
    (PHV, concept) in two spec files (CARDIA chf.yaml and hist_hrtfail.yaml)
    doubles the records unless their ``filter_rows`` split the rows. Blocks
    within one file are not reported: they are usually a deliberate split by
    case() arms, provenance or derived value, and a true copy there already
    shows as exact duplicate rows.
    """
    blocks: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for match in crosswalk:
        for entry in match.get("_yaml_entries") or []:
            phv = str(entry.get("phv_id") or "")
            key = str(entry.get("harmonized_key") or "")
            if phv and key:
                blocks.setdefault((key, phv), []).append(
                    (str(entry.get("yaml_file") or "?"), str(entry.get("filter_rows") or ""))
                )
    results: list[CheckResult] = []
    for (key, phv), found in sorted(blocks.items()):
        files = sorted({f for f, _ in found})
        if len(files) > 1 and len({flt for _, flt in found}) == 1:
            results.append(CheckResult(
                "C14", f"{phv} [{key}]", "WARN",
                f"{phv} is mapped to {key} by {len(files)} spec files with the same filter "
                f"({', '.join(files)}); each emits a record per row",
                {"phv": phv, "harmonized_key": key, "yaml_files": files, "n_blocks": len(found),
                 "n_redundant_blocks": len(found) - 1},
            ))
    return results
