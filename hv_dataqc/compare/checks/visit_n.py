"""Visit N distribution: C8.

Per-visit row count preservation. For table-based cohorts where source files
have no visit column, source visit counts are synthesized from
total_rows_by_pht + visit.yaml mappings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from hv_dataqc.compare._common import CheckResult, fmt_n as _n
from hv_dataqc.compare.expected_summary import (
    _case_branches,
    _PHV_EQ_RE,
    _strip_expr_literal,
)
from hv_dataqc.compare.expr_eval import OTHER_BUCKET, case_outputs_by_cell, parse_filters, rows_passing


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


@dataclass
class _VisitBlock:
    """One ``class_derivations: Visit`` block of visit.yaml."""

    pht: str
    label: str
    name_expr: str
    filter_rows: str | None
    id_expr: str
    participant_expr: str
    age_expr: str


def _visit_blocks(yaml_dir: Path) -> list[_VisitBlock] | None:
    """Every Visit block of ``visit.yaml``, or None when it is absent or unparseable."""
    visit_yaml = yaml_dir / "visit.yaml"
    if not visit_yaml.exists():
        return None
    try:
        docs = list(yaml.safe_load_all(visit_yaml.read_text(encoding="utf-8")))
    except yaml.YAMLError:
        return None
    blocks: list[_VisitBlock] = []
    for doc in docs:
        if not isinstance(doc, list):
            continue
        for block in doc:
            if not isinstance(block, dict):
                continue
            visit_def = (block.get("class_derivations") or {}).get("Visit")
            if not visit_def or not visit_def.get("populated_from"):
                continue
            slots = visit_def.get("slot_derivations", {}) or {}

            def _slot(name: str, key: str = "expr") -> str:
                return str((slots.get(name) or {}).get(key) or "").strip()

            label, name_expr = _slot("name", "value"), _slot("name")
            if not label and not name_expr:
                continue
            flt = visit_def.get("filter_rows")
            blocks.append(_VisitBlock(
                pht=str(visit_def["populated_from"]),
                label=label,
                name_expr="" if label else name_expr,
                filter_rows=flt.strip() if isinstance(flt, str) and flt.strip() else None,
                id_expr=_slot("id"),
                participant_expr=_slot("associated_participant"),
                age_expr=_slot("age_at_visit_start"),
            ))
    return blocks


_CASE_SUFFIX_RE = re.compile(r"^\+\s*(?:'([^']*)'|\"([^\"]*)\")$")
# A quoted numeric literal compares as a string in the pipeline but the
# aggregate evaluator types distribution codes as numbers, so the two disagree.
_QUOTED_NUMBER_RE = re.compile(r"""==\s*(['"])-?\d+(?:\.\d+)?\1""")


def _split_case_label(expr: str) -> tuple[str, str] | None:
    """Split ``case(...)`` or ``case(...) + ' SUFFIX'`` into (case expr, suffix)."""
    expr = expr.strip()
    if not expr.startswith("case("):
        return None
    depth = 0
    for i, ch in enumerate(expr):
        depth += ch == "("
        depth -= ch == ")"
        if depth == 0 and ch == ")":
            rest = expr[i + 1:].strip()
            if not rest:
                return expr, ""
            m = _CASE_SUFFIX_RE.match(rest)
            return (expr[: i + 1], m.group(1) if m.group(1) is not None else m.group(2)) if m else None
    return None


def _column_cells(source: dict, pht: str, phv: str, phv_names: dict[str, str]) -> dict[tuple[str, ...], int] | None:
    """{(code,): rows} over every row of *pht*, blanks under ``nan``; None if incomplete."""
    name = (phv_names.get(phv) or "").lower()
    variables = {k.lower(): v for k, v in (source.get("variables_by_pht", {}).get(pht) or {}).items()}
    summary = variables.get(name) if name else None
    counts = _code_counts(summary)
    if counts is None:
        return None
    cells = {(code,): n for code, n in counts.items()}
    n_missing = int((summary or {}).get("n_missing") or 0)
    if n_missing:
        cells[("nan",)] = n_missing
    return cells


def _expand_name_expr(
    source: dict, block: _VisitBlock, phv_names: dict[str, str],
) -> dict[str, int] | None:
    """{label: rows} a ``name: expr:`` case() label emits, or None if not exactly countable.

    The routing column's complete distribution (or a complete two-column
    crosstab) is run through the case() and the block's ``filter_rows``.  A
    filter on a column the routing does not read is applied only when its own
    distribution shows it keeps every row or none.  Truncated distributions,
    crosstabs missing blank cells and quoted numeric literals give None.
    """
    split = _split_case_label(block.name_expr)
    rows = int(source.get("total_rows_by_pht", {}).get(block.pht, 0))
    if split is None or not rows:
        return None
    case_expr, suffix = split
    flt = block.filter_rows
    if _QUOTED_NUMBER_RE.search(case_expr) or (flt and _QUOTED_NUMBER_RE.search(flt)):
        return None
    case_parsed = parse_filters(case_expr)
    if case_parsed is None or case_parsed.cross_table:
        return None
    route_phvs = sorted(case_parsed.phvs)
    if flt:
        parsed_flt = parse_filters(flt)
        if parsed_flt is None or parsed_flt.tree is None or parsed_flt.cross_table:
            return None
        extra = sorted(parsed_flt.phvs - set(route_phvs))
        if len(extra) > 1 or (extra and len(route_phvs) > 1):
            return None
        if extra and not (source.get("joint_distributions_by_pht", {}).get(block.pht) or {}).get(
            "+".join(sorted(route_phvs + extra))
        ):
            only = _column_cells(source, block.pht, extra[0], phv_names)
            if only is None or ("nan",) in only:
                return None
            kept = rows_passing(parsed_flt, only, extra)
            if kept == 0:
                return {}
            if kept != rows:
                return None
            flt = None
        elif extra:
            route_phvs = sorted(route_phvs + extra)
    if len(route_phvs) == 1:
        cells = _column_cells(source, block.pht, route_phvs[0], phv_names)
    elif len(route_phvs) == 2:
        joint = (source.get("joint_distributions_by_pht", {}).get(block.pht) or {}).get("+".join(route_phvs))
        cells = {
            (outer, inner): int(n)
            for outer, inner_map in (joint or {}).items() if isinstance(inner_map, dict)
            for inner, n in inner_map.items()
        } or None
    else:
        cells = None
    if cells is None or sum(cells.values()) != rows:
        return None
    outputs = case_outputs_by_cell(case_expr, route_phvs, cells, flt)
    if outputs is None:
        return None
    return {f"{out}{suffix}": n for out, n in outputs.items() if out is not None and n}


def _value_block_rows(
    source: dict, blocks: list[_VisitBlock], rows: int, phv_names: dict[str, str],
) -> list[int | None]:
    """Rows each fixed-label block of one table emits, None where a filter is not countable.

    A table whose blocks carry no filter emits every row under each block's
    label.  Once any block of the table is filtered, an unfiltered sibling is
    not counted, because the table no longer maps one row to one label.
    """
    if not any(b.filter_rows for b in blocks):
        return [rows for _ in blocks]
    return [
        _filtered_rows(source, b.pht, b.filter_rows, phv_names) if b.filter_rows else None
        for b in blocks
    ]


def _participant_keyed(block: _VisitBlock) -> bool:
    """True when the block's Visit id is built from the participant id alone.

    Every row of one participant then gets the same Visit id under a label,
    so the label holds one Visit per participant however many rows feed it.
    """
    id_phvs = set(_PHV_REF_RE.findall(block.id_expr))
    participant_phvs = set(_PHV_REF_RE.findall(block.participant_expr))
    name_phvs = set(_PHV_REF_RE.findall(block.name_expr))
    return bool(id_phvs & participant_phvs) and id_phvs <= participant_phvs | name_phvs


_PHV_REF_RE = re.compile(r"\{(?:pht\d+\.)?(phv\d+)\}")
_SINGLE_COLUMN_AGE_RE = re.compile(r"^\{(phv\d+)\}(?:\s*[*/+-]\s*\d+(?:\.\d+)?)*$")

# Harmonized Visits per source row with an age at that visit: below WARN the
# label emits Visits for participants who did not attend; below FAIL most of
# its Visits are unattended.
ATTENDANCE_WARN_RATIO = 0.8
ATTENDANCE_FAIL_RATIO = 0.5


@dataclass
class _Synthesis:
    """Source-side visit expectations synthesized from tables + visit.yaml."""

    rows: dict[str, int] = field(default_factory=dict)
    distinct: dict[str, int] = field(default_factory=dict)
    distinct_range: dict[str, tuple[int, int]] = field(default_factory=dict)
    range_reason: dict[str, str] = field(default_factory=dict)
    attended: dict[str, int] = field(default_factory=dict)
    uncovered: list[str] = field(default_factory=list)
    unsupported: list[dict] = field(default_factory=list)


def _synthesize(source: dict, yaml_dir: Path, phv_names: dict[str, str] | None = None) -> _Synthesis:
    """Per-label source expectations for table-based cohorts.

    ``rows`` is the rows each label's blocks emit (``total_rows_by_pht``, cut
    by ``filter_rows``; a ``name: expr:`` case() label split by its routing
    column).  ``distinct`` is the Visits those rows make once Visit ids are
    taken into account: a participant-keyed id collapses a participant's rows
    in one table, and the same participant across several tables, into one
    Visit.  Where aggregates cannot give that count exactly, ``distinct_range``
    holds (lowest, highest) instead.  ``attended`` bounds the participants
    seen at a label by the ``n_valid`` of a single-column age at the visit.
    """
    out = _Synthesis()
    blocks = _visit_blocks(yaml_dir)
    rows_by_pht: dict[str, int] = source.get("total_rows_by_pht", {})
    if not blocks or not rows_by_pht:
        return out
    names = phv_names or {}
    participants_by_pht: dict[str, int] = source.get("participants_by_pht") or {}
    total_participants = source.get("total_participants")

    value_blocks: dict[str, list[_VisitBlock]] = {}
    for b in blocks:
        if b.label:
            value_blocks.setdefault(b.pht, []).append(b)

    contributions: list[tuple[_VisitBlock, str, int]] = []
    unexpanded: set[str] = set()
    for pht, n in rows_by_pht.items():
        table_blocks = [b for b in blocks if b.pht == pht]
        if not table_blocks:
            out.uncovered.append(pht)
            continue
        fixed = value_blocks.get(pht, [])
        if fixed:
            kept = _value_block_rows(source, fixed, int(n), names)
            if any(k is None for k in kept):
                out.unsupported.append({
                    "pht": pht, "labels": sorted({b.label for b in fixed}), "rows": int(n),
                    "reason": "visit block filter_rows not countable from aggregates",
                })
            else:
                contributions += [(b, b.label, int(k or 0)) for b, k in zip(fixed, kept)]
        for b in table_blocks:
            if b.label:
                continue
            expanded = _expand_name_expr(source, b, names)
            if expanded is None:
                # Its labels stay unsynthesized (INFO) even where another block also emits them.
                split = _split_case_label(b.name_expr)
                if split:
                    unexpanded.update(f"{v}{split[1]}" for _, v in _case_branches(split[0]))
                continue
            contributions += [(b, label, k) for label, k in expanded.items()]

    by_label: dict[str, list[tuple[_VisitBlock, int]]] = {}
    for b, label, k in contributions:
        if label not in unexpanded:
            by_label.setdefault(label, []).append((b, k))

    for label, parts in by_label.items():
        out.rows[label] = sum(k for _, k in parts)
        lows: list[int] = []
        highs: list[int] = []
        unkeyed_high = 0
        keyed = False
        for b, k in parts:
            participants = participants_by_pht.get(b.pht)
            table_rows = int(rows_by_pht.get(b.pht, 0))
            if participants is None or not _participant_keyed(b):
                lows.append(k)
                unkeyed_high += k
                continue
            keyed = True
            if int(participants) == table_rows:
                lows.append(k)
                highs.append(k)
            elif k == table_rows:
                lows.append(int(participants))
                highs.append(int(participants))
            else:
                lows.append(1 if k else 0)
                highs.append(min(k, int(participants)))
        if not keyed:
            out.distinct[label] = out.rows[label]
            continue
        lo = max(lows)
        hi = sum(highs)
        # The participant cap bounds participant-keyed Visit ids only; ids of
        # other blocks are counted in rows, not participants.
        if len(parts) > 1 and isinstance(total_participants, int):
            hi = min(hi, total_participants)
        hi = max(hi + unkeyed_high, lo)
        if lo == hi:
            out.distinct[label] = lo
        elif any(not b.label for b, _ in parts):
            # A case()-routed label is reported only when it is exact.
            del out.rows[label]
        else:
            out.distinct_range[label] = (lo, hi)
            out.range_reason[label] = (
                f"{len(parts)} source tables share a participant-keyed Visit id and aggregates "
                "cannot give the union of their participants"
                if len({b.pht for b, _ in parts}) > 1 else
                "filtered rows of a table with several rows per participant share a "
                "participant-keyed Visit id and aggregates cannot give their distinct participants"
            )

    attended: dict[str, int] = {}
    unbounded: set[str] = set()
    for b, label, _ in contributions:
        m = _SINGLE_COLUMN_AGE_RE.match(b.age_expr)
        col = (names.get(m.group(1)) or "").lower() if m else ""
        variables = {k.lower(): v for k, v in (source.get("variables_by_pht", {}).get(b.pht) or {}).items()}
        n_valid = (variables.get(col) or {}).get("n_valid") if col else None
        if isinstance(n_valid, int):
            attended[label] = attended.get(label, 0) + n_valid
        else:
            unbounded.add(label)
    out.attended = {label: n for label, n in attended.items() if label not in unbounded and label in out.rows}
    return out


def _expected_visits(syn: _Synthesis) -> dict[str, int]:
    """{label: expected distinct Visits}; a label known only as a range carries its upper end."""
    return {**syn.distinct, **{label: hi for label, (_, hi) in syn.distinct_range.items()}}


def _synthesize_source_visit_counts(
    source: dict, yaml_dir: Path, phv_names: dict[str, str] | None = None,
) -> tuple[dict[str, int], list[str], list[dict]]:
    """({visit_label: rows}, uncovered PHTs, unsupported PHTs) for table-based cohorts.

    Table-based cohorts (CHS, ARIC, CARDIA, FHS, etc.) encode visit structure
    through PHT identity rather than a visit column, so the counts come from
    ``total_rows_by_pht`` and the Visit blocks of ``visit.yaml``; see
    ``_synthesize``.  A PHT with no Visit block is uncovered (not harmonized);
    one whose ``filter_rows`` cannot be counted is unsupported rather than
    counted in full.
    """
    syn = _synthesize(source, yaml_dir, phv_names)
    return syn.rows, syn.uncovered, syn.unsupported


def _attended_upper_bounds(
    source: dict, yaml_dir: Path, phv_names: dict[str, str] | None,
) -> dict[str, int]:
    """{visit_label: most source rows that can hold an age at that visit}.

    A Visit block whose ``age_at_visit_start`` is plain arithmetic on one
    column of its own table yields an age only where that column is present,
    so the column's ``n_valid`` bounds the participants seen at the visit.
    A label is bounded only when every block emitting it is.
    """
    return _synthesize(source, yaml_dir, phv_names).attended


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
    # Distinct Visit ids per label when the extractor records them; Visit rows
    # otherwise, which count a repeated Visit id once per row.
    harmonized_distinct = bool(harmonized.get("distinct_visits_per_visit"))
    harmonized_visits = harmonized.get("distinct_visits_per_visit") or harmonized.get("rows_per_visit", {})
    harmonized_basis = "distinct Visit ids" if harmonized_distinct else "Visit rows"

    # For table-based cohorts: synthesize source visit counts from PHT rows + visit.yaml
    synthesized = False
    syn = _Synthesis()
    uncovered_phts: list[str] = []
    unsupported_phts: list[dict] = []
    if not src_visits and yaml_dir:
        syn = _synthesize(source, yaml_dir, phv_names)
        src_visits, uncovered_phts, unsupported_phts = _expected_visits(syn), syn.uncovered, syn.unsupported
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
        alt = _synthesize(source, yaml_dir, phv_names)
        alt_visits = _expected_visits(alt)
        alt_keys = set(alt_visits) - {"_MISSING"}
        if alt_keys & harmonized_keys:
            src_visits, src_keys, syn = alt_visits, alt_keys, alt
            uncovered_phts, unsupported_phts = alt.uncovered, alt.unsupported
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
    # Synthesized counts are table rows, not attendance: a table holding one row
    # per participant for every exam matches the harmonized count exactly even
    # when most of its Visits are for participants who did not attend.
    attended = syn.attended if synthesized else {}

    # Normal label-keyed comparison
    for visit, src_n in sorted(src_visits.items()):
        harmonized_n = harmonized_visits.get(visit, 0)
        detail: dict = {}
        if synthesis_note:
            detail["synthesis_note"] = synthesis_note
        if visit_cg_detail:
            detail.update(visit_cg_detail)
        src_range = syn.distinct_range.get(visit) if synthesized else None
        if src_range and harmonized_n:
            lo, hi = src_range
            detail.update({"source_distinct_low": lo, "source_distinct_high": hi,
                           "harmonized_n": harmonized_n, "harmonized_basis": harmonized_basis,
                           "comparison_confidence": "partial"})
            # Inside the range the aggregates cannot decide; C14's Visit id
            # duplicate stats are the check that can. Outside it is a defect.
            status = "INFO" if lo <= harmonized_n <= hi else "FAIL"
            message = (
                f"Visit {visit}: between {_n(lo)} and {_n(hi)} distinct Visits expected "
                f"({syn.range_reason.get(visit, '')}), harmonized {_n(harmonized_n)} "
                f"{harmonized_basis} ({src_label})"
            )
            if harmonized_n > hi:
                message += "; more than the most distinct Visits possible"
                if not harmonized_distinct:
                    message += ", so Visit rows above that repeat a Visit id"
        elif harmonized_n == src_n:
            status, message = "PASS", f"Visit {visit}: N={_n(src_n)} ({src_label})"
        elif harmonized_n == 0:
            status = "FAIL"
            message = f"Visit {visit}: missing in harmonized (source N={_n(src_n)}, {src_label})"
            if visit_cg_note:
                message += f" — {visit_cg_note}"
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
        src_rows = syn.rows.get(visit, src_n) if synthesized else src_n
        if src_rows > src_n and harmonized_n > src_n and not harmonized_distinct and not src_range:
            # Rows of one participant share a participant-keyed Visit id, so
            # Visit rows above the distinct count repeat a Visit id.
            message += (
                f"; {_n(src_rows)} source rows collapse to {_n(src_n)} distinct "
                "participant-keyed Visit ids, so harmonized Visit rows above that repeat a Visit id"
            )
            detail.update({"source_rows": src_rows, "harmonized_basis": harmonized_basis})
        bound = attended.get(visit)
        if bound is not None and harmonized_n > 0 and bound / harmonized_n < ATTENDANCE_WARN_RATIO:
            attended_status = "FAIL" if bound / harmonized_n < ATTENDANCE_FAIL_RATIO else "WARN"
            if status != "FAIL":
                status = attended_status
            message += (
                f"; {_n(harmonized_n)} harmonized Visits but at most {_n(bound)} source rows "
                "carry an age at this visit (Visits emitted for non-attendees)"
            )
            detail.update({
                "harmonized_n": harmonized_n,
                "attended_upper_bound": bound,
                "attended_ratio": bound / harmonized_n,
                "attendance_note": "Upper bound is n_valid of the age_at_visit_start column; "
                                   "the Visit block does not filter to rows with visit data.",
            })
        results.append(CheckResult("C8", f"visit_{visit}", status, message, detail or None))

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
