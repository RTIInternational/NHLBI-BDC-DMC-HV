"""Visit N distribution: C8.

Per-visit row count preservation. For table-based cohorts where source files
have no visit column, source visit counts are synthesized from
total_rows_by_pht + visit.yaml mappings.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from hv_dataqc.compare._common import CheckResult, fmt_n as _n
from hv_dataqc.compare.expected_summary import (
    _case_branches,
    _PHV_EQ_RE,
    _strip_expr_literal,
)
from hv_dataqc.compare.expr_eval import OTHER_BUCKET, parse_filters, rows_passing


def _code_counts(summary: dict | None) -> dict[str, int] | None:
    """Per-code row counts of a source summary, or None if any code is folded away."""
    if not summary or summary.get("distribution_truncated"):
        return None
    dist = summary.get("distribution") or summary.get("values") or summary.get("value_counts")
    if not isinstance(dist, dict) or not dist or OTHER_BUCKET in dist:
        return None
    return {
        str(code): int((info.get("n", info.get("count", 0)) if isinstance(info, dict) else info) or 0)
        for code, info in dist.items()
    }


def _filtered_rows(source: dict, pht: str, filter_rows: str, phv_names: dict[str, str]) -> int | None:
    """Rows of *pht* that pass a Visit block's ``filter_rows``, or None if not countable.

    A filter on one column is counted from that column's distribution; a
    filter on two columns from their crosstab in ``joint_distributions_by_pht``.
    """
    parsed = parse_filters(filter_rows)
    if parsed is None or parsed.tree is None or parsed.cross_table:
        return None
    phvs = sorted(parsed.phvs)
    if len(phvs) == 1:
        name = (phv_names.get(phvs[0]) or "").lower()
        variables = {k.lower(): v for k, v in (source.get("variables_by_pht", {}).get(pht) or {}).items()}
        counts = _code_counts(variables.get(name)) if name else None
        if counts is None:
            return None
        return rows_passing(parsed, {(code,): n for code, n in counts.items()}, phvs)
    if len(phvs) == 2:
        joint = (source.get("joint_distributions_by_pht", {}).get(pht) or {}).get("+".join(phvs))
        if not isinstance(joint, dict):
            return None
        cells = {
            (outer, inner): n
            for outer, inner_map in joint.items() if isinstance(inner_map, dict)
            for inner, n in inner_map.items()
        }
        return rows_passing(parsed, cells, phvs)
    return None


def _synthesize_source_visit_counts(
    source: dict, yaml_dir: Path, phv_names: dict[str, str] | None = None,
) -> tuple[dict[str, int], list[str], list[dict]]:
    """Build a {visit_label: participant_count} dict for table-based cohorts.

    Table-based cohorts (CHS, ARIC, CARDIA, FHS, etc.) encode visit structure
    through PHT identity rather than a dedicated visit column within each TSV.
    For these cohorts the source extractor cannot auto-detect a visit column, so
    ``rows_per_visit`` stays empty.

    This function derives visit counts from two pieces that are always present:
      - ``total_rows_by_pht`` in the source summary (one row per participant)
      - ``visit.yaml`` in the YAML directory (maps each populated_from PHT to a
        canonical visit ``name`` label)

    If multiple YAML blocks share the same PHT (e.g. pht001451 appears for both
    "CHS BASELINE 2" self-report and ECG blocks), only the *Visit* class
    derivation is used to avoid double-counting.  A PHT with several
    unfiltered Visit blocks emits every row under each block's label, so each
    label gets the table's full row count.

    A Visit block with ``filter_rows`` emits a Visit only for the rows that
    pass it, so its count is the filtered row count (from the column's
    distribution or a two-column crosstab). A PHT whose blocks all carry a
    countable filter can map to several labels; one whose filter cannot be
    counted is reported as unsupported rather than counted in full.

    Returns a tuple of:
      - synthesized {visit_label: count} (PHTs mapped in visit.yaml only)
            - uncovered_phts: list of PHT IDs present in source but absent from visit.yaml
            - unsupported_phts: list of multi-label PHTs that could not be synthesized
    """
    visit_yaml = yaml_dir / "visit.yaml"
    if not visit_yaml.exists():
        return {}, [], []

    rows_by_pht: dict[str, int] = source.get("total_rows_by_pht", {})
    if not rows_by_pht:
        return {}, [], []

    # Parse visit.yaml: each YAML document is a single-element list whose only
    # item is {"class_derivations": {"Visit": {populated_from, slot_derivations}}}
    pht_to_labels: dict[str, list[str]] = {}
    pht_filters: dict[str, list[tuple[str, str | None]]] = {}
    try:
        docs = list(yaml.safe_load_all(visit_yaml.read_text(encoding="utf-8")))
    except yaml.YAMLError:
        return {}, [], []

    for doc in docs:
        if not isinstance(doc, list):
            continue
        for block in doc:
            if not isinstance(block, dict):
                continue
            cd = block.get("class_derivations", {})
            visit_def = cd.get("Visit")
            if not visit_def:
                continue
            pht = visit_def.get("populated_from", "")
            if not pht:
                continue
            slot_defs = visit_def.get("slot_derivations", {}) or {}
            name_slot = slot_defs.get("name", {}) or {}
            label = name_slot.get("value", "")
            if not label:
                continue
            pht_to_labels.setdefault(pht, [])
            if label not in pht_to_labels[pht]:
                pht_to_labels[pht].append(label)
            flt = visit_def.get("filter_rows")
            pht_filters.setdefault(pht, []).append(
                (label, flt.strip() if isinstance(flt, str) and flt.strip() else None)
            )

    synthesized: dict[str, int] = {}
    uncovered: list[str] = []
    unsupported: list[dict] = []
    for pht, n in rows_by_pht.items():
        labels = pht_to_labels.get(pht)
        blocks = pht_filters.get(pht, [])
        if not labels:
            # PHT present in source but absent from visit.yaml — not being harmonized (by design)
            uncovered.append(pht)
        elif any(flt for _, flt in blocks):
            counted = [
                (label, _filtered_rows(source, pht, flt, phv_names or {}) if flt else None)
                for label, flt in blocks
            ]
            if any(n is None for _, n in counted):
                unsupported.append({
                    "pht": pht, "labels": sorted(labels), "rows": int(n),
                    "reason": "visit block filter_rows not countable from aggregates",
                })
            else:
                for label, kept in counted:
                    synthesized[label] = synthesized.get(label, 0) + int(kept or 0)
        else:
            # Each Visit block is its own derivation over every row of its
            # table, so a table with two unfiltered blocks emits each label
            # once per row.
            for label in labels:
                synthesized[label] = synthesized.get(label, 0) + n

    return synthesized, uncovered, unsupported


def _is_bare_case(expr: str) -> bool:
    """True when *expr* is a single ``case(...)`` call and nothing else.

    A name built as ``case(...) + ' EXAM 1'`` does not qualify: its branch
    outputs are fragments of a label, not labels.
    """
    expr = expr.strip()
    if not expr.startswith("case("):
        return False
    depth = 0
    for i, ch in enumerate(expr):
        depth += ch == "("
        depth -= ch == ")"
        if depth == 0 and ch == ")":
            return i == len(expr) - 1
    return False


def _build_visit_label_crosswalk(yaml_dir: Path) -> dict[str, str]:
    """Build a {raw_visit_label: canonical_label} crosswalk from visit.yaml name: expr:.

    Column-based cohorts (e.g. SPIROMICS, COPDGene) store a visit discriminator
    column in their source TSV.  The source extractor reads the raw coded values
    (e.g. ``'VISIT_1'``, ``'P1'``, ``0``) directly into ``rows_per_visit``,
    while the harmonized output uses the canonical labels produced by the
    ``case()`` expression in ``visit.yaml`` (e.g. ``'SPIROMICS Visit 1'``,
    ``'COPDGene P1'``, ``'FHS ORIGINAL'``).

    This function parses every ``name: expr: case(...)`` expression in
    ``visit.yaml`` and returns a mapping of raw value → canonical label so
    C8 can re-key source visit counts before comparing.

    Handles both string comparisons (``{phv} == 'VISIT_1'``) and integer
    comparisons (``{phv} == 0``).  Integer raw values are stored as their
    string representations to match JSON/dict key conventions.

    Only names that are a bare ``case(...)`` contribute.  When the case() is
    one part of a longer expression (FHS: ``case(...) + ' EXAM 1'``) its branch
    outputs are not the labels the harmonized output carries.
    """
    visit_yaml = yaml_dir / "visit.yaml"
    if not visit_yaml.exists():
        return {}
    try:
        docs = list(yaml.safe_load_all(visit_yaml.read_text(encoding="utf-8")))
    except yaml.YAMLError:
        return {}

    crosswalk: dict[str, str] = {}
    for doc in docs:
        if not isinstance(doc, list):
            continue
        for block in doc:
            if not isinstance(block, dict):
                continue
            cd = block.get("class_derivations", {})
            visit_def = cd.get("Visit")
            if not visit_def:
                continue
            slot_defs = visit_def.get("slot_derivations", {}) or {}
            name_slot = slot_defs.get("name", {}) or {}
            expr = name_slot.get("expr", "")
            if not expr or not _is_bare_case(expr):
                continue
            for condition, canonical in _case_branches(expr):
                m = _PHV_EQ_RE.search(condition)
                if m:
                    raw_val = _strip_expr_literal(m.group("value"))
                    if raw_val not in crosswalk:
                        crosswalk[raw_val] = canonical
    return crosswalk


def check_c8_visit_distribution(
    source: dict, harmonized: dict,
    warn_lo_ratio: float = 0.95, warn_hi_ratio: float = 1.05,
    yaml_dir: Path | None = None,
    consent_group_file_status: dict | None = None,
    phv_names: dict[str, str] | None = None,
) -> list[CheckResult]:
    """C8: Visit-stratified row count comparison.

    For column-based cohorts (SPIROMICS, COPDGene) the source extractor
    auto-detects a visit column and populates ``rows_per_visit`` directly.
    For table-based cohorts (CHS, ARIC, CARDIA, FHS) ``rows_per_visit`` is
    empty; when *yaml_dir* is provided this function synthesizes source visit
    counts from ``total_rows_by_pht`` + ``visit.yaml``.

    When source and harmonized use incompatible visit label namespaces (zero
    overlap), falls back to total-count comparison.

    Args:
        source: Source summary dict.
        harmonized: Harmonized summary dict.
        warn_lo_ratio: Lower bound of acceptable harmonized/source ratio (warn).
        warn_hi_ratio: Upper bound of acceptable harmonized/source ratio (warn).
        yaml_dir: HV YAML transform directory; enables table-based synthesis.
        consent_group_file_status: Per-consent-group entity file status from
            the harmonized JSON (``consent_group_file_status`` field).  When
            provided, empty Visit.tsv groups are noted in FAIL result details.
    """
    # Build a short Visit-specific note from consent_group_file_status if present.
    visit_cg_note: str | None = None
    visit_cg_detail: dict | None = None
    if consent_group_file_status and isinstance(consent_group_file_status, dict):
        loaded_groups: list[tuple[str, int]] = []
        failed_groups: list[str] = []
        for cg_label, entity_map in consent_group_file_status.items():
            st = entity_map.get("Visit", {})
            if st.get("status") == "loaded":
                loaded_groups.append((cg_label, int(st.get("rows", 0))))
            elif st.get("status") in ("empty", "missing"):
                failed_groups.append(cg_label)
        if failed_groups and loaded_groups:
            loaded_str = "; ".join(f"{lbl} ({_n(rows)} rows)" for lbl, rows in sorted(loaded_groups))
            visit_cg_note = (
                f"Visit.tsv empty/missing for {len(failed_groups)} consent group(s) "
                f"({', '.join(sorted(failed_groups))}); loaded in: {loaded_str}. "
                f"See C0 for details."
            )
            visit_cg_detail = {
                "visit_tsv_loaded_groups": {lbl: rows for lbl, rows in loaded_groups},
                "visit_tsv_failed_groups": sorted(failed_groups),
                "c0_reference": "See C0 Entity File Coverage check for root cause.",
            }
    results: list[CheckResult] = []
    src_visits = source.get("rows_per_visit", {})
    harmonized_visits = harmonized.get("rows_per_visit", {})

    # For table-based cohorts: synthesize source visit counts from PHT rows + visit.yaml
    synthesized = False
    uncovered_phts: list[str] = []
    unsupported_phts: list[dict] = []
    if not src_visits and yaml_dir:
        src_visits, uncovered_phts, unsupported_phts = _synthesize_source_visit_counts(source, yaml_dir, phv_names)
        if src_visits:
            synthesized = True

    unsupported_results: list[CheckResult] = []
    if unsupported_phts:
        unsupported_results.append(CheckResult(
            "C8", "_unsupported_multi_label_phts", "WARN",
            f"{len(unsupported_phts)} source table(s) map to multiple visit labels; aggregate visit counts cannot be synthesized safely",
            {"comparison_confidence": "unsupported", "multi_label_phts": unsupported_phts},
        ))

    if not src_visits and not harmonized_visits:
        return unsupported_results or [CheckResult("C8", "_visits", "SKIP", "No visit data in either summary")]
    if not src_visits:
        return unsupported_results or [CheckResult("C8", "_visits", "SKIP", "No source visit data")]

    src_label = "synthesized from total_rows_by_pht + visit.yaml" if synthesized else "source"

    src_keys = set(src_visits) - {"_MISSING"}
    harmonized_keys = set(harmonized_visits) - {"_MISSING"}

    # For column-based cohorts (SPIROMICS, COPDGene, …): when source rows_per_visit
    # was populated directly from the TSV visit column, the raw coded values
    # (e.g. 'VISIT_1', 'P1', 0) will not match the canonical labels in harmonized
    # (e.g. 'SPIROMICS Visit 1', 'COPDGene P1', 'FHS ORIGINAL').  Attempt to
    # resolve this by translating source keys via the case() expression in
    # visit.yaml before falling back to total-count comparison.
    if src_keys and harmonized_keys and not (src_keys & harmonized_keys) and yaml_dir and not synthesized:
        crosswalk = _build_visit_label_crosswalk(yaml_dir)
        # The crosswalk is keyed by raw value alone, so it only means something
        # when the source visit column is the one visit.yaml's case() tests.
        # Require it to translate most of the source labels: a column that
        # merely shares a few values with the discriminator (FHS's EXAM number
        # against IDTYPE) must not be re-keyed.
        translated = sum(1 for lbl in src_keys if lbl in crosswalk)
        if crosswalk and translated * 2 > len(src_keys):
            rekeyed: dict[str, int] = {}
            for lbl, n in src_visits.items():
                canonical = crosswalk.get(lbl, lbl)
                rekeyed[canonical] = rekeyed.get(canonical, 0) + int(n)
            rekeyed_keys = set(rekeyed) - {"_MISSING"}
            if rekeyed_keys & harmonized_keys:
                src_visits = rekeyed
                src_keys = rekeyed_keys
                src_label = "source (visit labels translated via visit.yaml case() crosswalk)"

    # The extractor's auto-detected visit column can be a protocol field
    # (JHS VISIT 1/6/9, FHS EXAM) rather than the label visit.yaml builds.
    # When its labels share nothing with the harmonized side, synthesize from
    # total_rows_by_pht + visit.yaml instead, if that does overlap.
    if src_keys and harmonized_keys and not (src_keys & harmonized_keys) and yaml_dir and not synthesized:
        alt_visits, alt_uncovered, alt_unsupported = _synthesize_source_visit_counts(source, yaml_dir, phv_names)
        alt_keys = set(alt_visits) - {"_MISSING"}
        if alt_keys & harmonized_keys:
            src_visits, src_keys = alt_visits, alt_keys
            uncovered_phts, unsupported_phts = alt_uncovered, alt_unsupported
            synthesized = True
            src_label = (
                "synthesized from total_rows_by_pht + visit.yaml; the auto-detected "
                "source visit column does not carry visit.yaml labels"
            )
            if unsupported_phts:
                unsupported_results.append(CheckResult(
                    "C8", "_unsupported_multi_label_phts", "WARN",
                    f"{len(unsupported_phts)} source table(s) map to multiple visit labels; "
                    "aggregate visit counts cannot be synthesized safely",
                    {"comparison_confidence": "unsupported", "multi_label_phts": unsupported_phts},
                ))

    # Namespace mismatch fallback
    if src_keys and harmonized_keys and not (src_keys & harmonized_keys):
        src_total = sum(n for k, n in src_visits.items() if k != "_MISSING")
        harmonized_total = sum(n for k, n in harmonized_visits.items() if k != "_MISSING")
        detail = {
            "note": "Source and harmonized use different visit label namespaces; "
                    "aggregate visit correctness cannot be evaluated safely",
            "source_labels": sorted(src_keys),
            "harmonized_labels": sorted(harmonized_keys),
            "source_total": src_total,
            "harmonized_total": harmonized_total,
        }
        if synthesized:
            detail["synthesis_note"] = (
                "Source visit counts derived from total_rows_by_pht + visit.yaml. "
                "A FAIL may indicate a visit.yaml label mismatch rather than a pipeline issue."
            )
        if harmonized_total == src_total:
            detail["comparison_confidence"] = "unsupported"
            return unsupported_results + [CheckResult("C8", "visit_TOTAL", "WARN",
                                f"Visit labels use incompatible namespaces; totals match N={_n(src_total)} but row-level visit semantics are needed for an exact verdict",
                                detail)]
        detail["comparison_confidence"] = "unsupported"
        return unsupported_results + [CheckResult(
            "C8", "visit_TOTAL", "WARN",
            f"Visit labels use incompatible namespaces; totals differ {_n(src_total)} -> {_n(harmonized_total)} and row-level visit semantics are needed for an exact verdict",
            detail,
        )]

    synthesis_note = (
        "Source visit counts derived from total_rows_by_pht + visit.yaml. "
        "A FAIL may indicate a visit.yaml label mismatch rather than a pipeline issue."
        if synthesized else None
    )

    partial_labels = {label for item in unsupported_phts for label in item.get("labels", [])}

    # Normal label-keyed comparison
    for visit, src_n in sorted(src_visits.items()):
        harmonized_n = harmonized_visits.get(visit, 0)
        detail: dict = {}
        if synthesis_note:
            detail["synthesis_note"] = synthesis_note
        if visit_cg_detail:
            detail.update(visit_cg_detail)
        if harmonized_n == src_n:
            results.append(CheckResult("C8", f"visit_{visit}", "PASS",
                                       f"Visit {visit}: N={_n(src_n)} ({src_label})",
                                       detail or None))
        elif harmonized_n == 0:
            msg = f"Visit {visit}: missing in harmonized (source N={_n(src_n)}, {src_label})"
            if visit_cg_note:
                msg += f" — {visit_cg_note}"
            results.append(CheckResult("C8", f"visit_{visit}", "FAIL", msg, detail or None))
        else:
            ratio = harmonized_n / src_n if src_n > 0 else 0
            status = "WARN" if warn_lo_ratio <= ratio <= warn_hi_ratio else "FAIL"
            detail.update({"source_n": src_n, "harmonized_n": harmonized_n, "ratio": ratio})
            message = f"Visit {visit}: {_n(src_n)} -> {_n(harmonized_n)} ({src_label})"
            if visit in partial_labels and harmonized_n > src_n:
                # A multi-label table also emits this label; its rows are in the
                # harmonized count but could not be synthesized on the source side.
                status = "WARN"
                message += "; partial: a multi-label source table also emits this visit"
                detail["comparison_confidence"] = "partial"
            results.append(CheckResult("C8", f"visit_{visit}", status, message, detail))

    for visit in sorted(set(harmonized_visits) - set(src_visits)):
        results.append(CheckResult("C8", f"visit_{visit}", "INFO",
                                   f"Visit {visit}: only in harmonized (N={_n(harmonized_visits[visit])})"))

    # Uncovered PHTs: in source data but not in visit.yaml — not being harmonized, by design
    if uncovered_phts:
        rows_by_pht = source.get("total_rows_by_pht", {})
        total_uncovered_rows = sum(rows_by_pht.get(p, 0) for p in uncovered_phts)
        results.append(CheckResult(
            "C8", "_uncovered_phts", "INFO",
            f"{len(uncovered_phts)} source table(s) not in visit.yaml (not being harmonized): "
            f"{', '.join(sorted(uncovered_phts))} — {total_uncovered_rows:,} rows not covered",
            {"uncovered_phts": sorted(uncovered_phts), "total_rows": total_uncovered_rows},
        ))

    return unsupported_results + results
