"""Consent-group boundary: C18.

Each consent group is released separately, so a participant must appear in
exactly one consent group's Participant and Person output. A subject emitted
into a second group is released under a consent it did not give.

The harmonized extractor counts the ids found in more than one consent group
(``n_ids_in_several_groups``), which is exact. Extracts without that count
fall back to pooled exact-duplicate rows less each group's own duplicates;
Person rows can differ between groups where vital status is joined from a
per-consent table, so that fallback is a lower bound for Person. Per-group row
counts come from ``consent_group_file_status``.

C18 results are never suppressed by known_issues: the condition is a release
defect, not a comparison artifact.
"""

from __future__ import annotations

from hv_dataqc.compare._common import CheckResult, fmt_n as _n

BOUNDARY_ENTITIES = ("Participant", "Person")


def check_c18_consent_boundary(harmonized: dict) -> list[CheckResult]:
    """C18: FAIL when Participant/Person ids repeat across consent groups."""
    status = harmonized.get("consent_group_file_status") or {}
    dup_stats = harmonized.get("duplicate_stats") or {}
    loaded_groups = {
        group: info for group, info in status.items() if isinstance(info, dict)
    }
    if len(loaded_groups) < 2:
        return [CheckResult(
            "C18", "_consent_boundary", "SKIP",
            "Fewer than two consent groups loaded; nothing to cross-check",
        )]

    results: list[CheckResult] = []
    for entity in BOUNDARY_ENTITIES:
        rows_by_group = {
            group: int((info.get(entity) or {}).get("rows", 0) or 0)
            for group, info in sorted(loaded_groups.items())
            if (info.get(entity) or {}).get("status") == "loaded"
        }
        if len(rows_by_group) < 2:
            continue
        stats = dup_stats.get(entity)
        if not isinstance(stats, dict):
            results.append(CheckResult(
                "C18", f"{entity}_consent_boundary", "SKIP",
                f"{entity}: duplicate_stats absent; re-run extract_harmonized_summaries.py",
            ))
            continue
        n_total = int(stats.get("n_total_rows", 0) or 0)
        if "n_ids_in_several_groups" in stats:
            n_subjects = int(stats["n_ids_in_several_groups"] or 0)
            extra_copies = int(stats.get("n_extra_group_copies_by_id", 0) or 0)
            basis, lower_bound = "id", False
        else:
            # Exact copies inside one group are not boundary crossings.
            within = sum(
                int(g.get("n_excess_rows", 0) or 0)
                for g in (stats.get("per_consent_group") or {}).values() if isinstance(g, dict)
            )
            excess = stats.get("n_excess_rows")
            if excess is None:
                excess = int(stats.get("n_duplicate_rows", 0) or 0) - int(stats.get("n_duplicate_groups", 0) or 0)
            extra_copies = max(int(excess or 0) - within, 0)
            n_subjects = min(int(stats.get("n_duplicate_groups", 0) or 0), extra_copies)
            basis, lower_bound = "row_content", entity == "Person"
        group_bits = "; ".join(f"{g} {_n(n)}" for g, n in rows_by_group.items())
        detail = {
            "entity": entity,
            "rows_by_consent_group": rows_by_group,
            "n_total_rows": n_total,
            "n_subjects_in_more_than_one_group": n_subjects,
            "n_extra_copies": extra_copies,
            "basis": basis,
        }
        if extra_copies <= 0:
            results.append(CheckResult(
                "C18", f"{entity}_consent_boundary", "PASS",
                f"{entity}: no record appears in more than one consent group ({group_bits})",
                detail,
            ))
            continue
        bound = "at least " if lower_bound else ""
        results.append(CheckResult(
            "C18", f"{entity}_consent_boundary", "FAIL",
            f"{entity}: {bound}{_n(n_subjects)} subject(s) appear in more than one consent "
            f"group ({_n(extra_copies)} extra copies; rows per group: {group_bits}). "
            "Each group's release carries subjects outside its consent.",
            detail,
        ))
    return results or [CheckResult(
        "C18", "_consent_boundary", "SKIP",
        "Participant/Person not loaded in two or more consent groups",
    )]
