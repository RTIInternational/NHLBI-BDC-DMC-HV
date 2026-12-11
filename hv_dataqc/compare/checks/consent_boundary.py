"""Consent-group boundary: C18.

Each consent group is released separately, so a participant must appear in
exactly one consent group's Participant and Person output. A subject emitted
into a second group is released under a consent it did not give.

The harmonized extractor pools every consent group before computing
``duplicate_stats``, and Participant/Person rows are one per subject within a
group, so exact duplicate Participant rows in the pooled output are subjects
present in more than one group. Per-group row counts come from
``consent_group_file_status``.

Person rows can differ between groups where vital status is joined from a
per-consent table, so exact duplicates give a lower bound for Person.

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
        n_dup_rows = int(stats.get("n_duplicate_rows", 0) or 0)
        n_dup_groups = int(stats.get("n_duplicate_groups", 0) or 0)
        # duplicate_stats counts every member of a duplicate group.
        n_distinct = n_total - n_dup_rows + n_dup_groups
        extra_copies = n_total - n_distinct
        group_bits = "; ".join(f"{g} {_n(n)}" for g, n in rows_by_group.items())
        detail = {
            "entity": entity,
            "rows_by_consent_group": rows_by_group,
            "n_total_rows": n_total,
            "n_distinct_rows": n_distinct,
            "n_subjects_in_more_than_one_group": n_dup_groups,
            "n_extra_copies": extra_copies,
        }
        if extra_copies <= 0:
            results.append(CheckResult(
                "C18", f"{entity}_consent_boundary", "PASS",
                f"{entity}: no record appears in more than one consent group ({group_bits})",
                detail,
            ))
            continue
        bound = "at least " if entity == "Person" else ""
        results.append(CheckResult(
            "C18", f"{entity}_consent_boundary", "FAIL",
            f"{entity}: {bound}{_n(n_dup_groups)} subject(s) appear in more than one consent "
            f"group ({_n(extra_copies)} extra copies; rows per group: {group_bits}). "
            "Each group's release carries subjects outside its consent.",
            detail,
        ))
    return results or [CheckResult(
        "C18", "_consent_boundary", "SKIP",
        "Participant/Person not loaded in two or more consent groups",
    )]
