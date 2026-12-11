"""N-preservation checks: C1 (participant denominator) and C2 (valid N).

C1 compares harmonized participants to the source participant universe that is
eligible for harmonization.  When available, that universe is the exact union
of participants in YAML-mapped source PHTs.  The all-source union remains in
the result detail as context because source extracts often include roster or
administrative tables that are not clinical harmonization anchors.
"""

from __future__ import annotations

from hv_dataqc.compare._common import CheckResult, fmt_n as _n


# Entities whose participant count the harmonized extractor always takes from a
# participant column.
_DATA_ENTITIES = ("Demography", "MeasurementObservation", "MeasurementObservationSet",
                  "Condition", "Observation")
# Entities counted from a participant column only by extracts that record
# ``participant_count_columns``; older extracts counted their record ids.
_COUNTED_ENTITIES = ("DrugExposure", "Procedure", "SdohObservation")
_PARTICIPANT_COLUMNS = ("associated_participant", "participant", "participant_id")


def check_c1_n_preservation(
    source: dict, harmonized: dict, fail_pct: float = 1.0,
    mapped_phts: set | None = None,
) -> list[CheckResult]:
    """C1: participant counts -- data-bearing participants against the mapped
    source universe (``_total``) and data entities against the Participant
    registry (``_participant_references``)."""
    results = _check_c1_total(source, harmonized, fail_pct, mapped_phts)
    reference = _check_c1_participant_references(harmonized)
    if reference is not None:
        results.append(reference)
    return results


def _registry_and_data_counts(harmonized: dict) -> tuple[int | None, dict[str, int]]:
    metadata = harmonized.get("metadata") or {}
    candidates = metadata.get("participant_count_candidates") or {}
    columns = metadata.get("participant_count_columns") or {}
    registry = candidates.get("Participant")
    entities = (*_DATA_ENTITIES, *(e for e in _COUNTED_ENTITIES if columns.get(e) in _PARTICIPANT_COLUMNS))
    data = {e: int(candidates[e]) for e in entities if candidates.get(e)}
    return (int(registry) if registry else None), data


def _check_c1_participant_references(harmonized: dict) -> CheckResult | None:
    """Every participant a data entity references needs a Participant record.

    Counts alone prove a gap: an entity referencing more distinct participants
    than the Participant table holds references at least the difference with
    no record (MESA: Demography covers tables the Participant block does not).
    """
    registry, data = _registry_and_data_counts(harmonized)
    if not registry or not data:
        return None
    over = {e: n for e, n in data.items() if n > registry}
    detail = {"participant_records": registry, "participants_by_entity": data}
    if over:
        worst = max(over, key=over.get)
        return CheckResult(
            "C1", "_participant_references", "FAIL",
            f"At least {_n(over[worst] - registry)} participant(s) referenced by {worst} "
            f"({_n(over[worst])}) have no Participant record ({_n(registry)}); "
            f"also over: {', '.join(f'{e} {_n(n)}' for e, n in sorted(over.items()) if e != worst) or 'none'}",
            {**detail, "entities_over_registry": over},
        )
    return CheckResult(
        "C1", "_participant_references", "PASS",
        f"No data entity references more participants than the {_n(registry)} Participant records",
        detail,
    )


def _check_c1_total(
    source: dict, harmonized: dict, fail_pct: float = 1.0,
    mapped_phts: set | None = None,
) -> list[CheckResult]:
    """C1 _total: data-bearing participants against the mapped source universe."""
    all_source_n = source.get("total_participants", 0)
    harmonized_n = harmonized.get("total_participants", 0)

    if all_source_n == 0:
        return [CheckResult("C1", "_total", "SKIP", "No source participant count")]
    if harmonized_n == 0:
        return [CheckResult("C1", "_total", "FAIL", "No harmonized participants found")]

    denominators = source.get("participant_denominators") or {}
    expected_n = denominators.get("mapped_source_union_n")
    denominator_basis = "mapped_source_union" if expected_n else "all_source_union"
    if not expected_n:
        expected_n = all_source_n

    detail_base: dict = {
        "source_n": expected_n,
        "harmonized_n": harmonized_n,
        "denominator_basis": denominator_basis,
        "all_source_union_n": all_source_n,
    }
    for key in (
        "max_source_pht", "max_source_pht_n",
        "mapped_source_phts", "mapped_source_union_n",
        "mapped_source_max_pht", "mapped_source_max_pht_n",
    ):
        if key in denominators:
            detail_base[key] = denominators[key]

    pht_note_parts: list[str] = []
    mapped_max_fallback: CheckResult | None = None
    participants_by_pht: dict[str, int] = source.get("participants_by_pht", {})
    if participants_by_pht:
        max_pht_n = max(participants_by_pht.values())
        max_pht_key = max(participants_by_pht, key=participants_by_pht.get)
        detail_base.update({
            "max_single_pht": max_pht_key,
            "max_single_pht_n": max_pht_n,
        })
        pht_note_parts.append(f"all-PHT union={_n(all_source_n)}")
        pht_note_parts.append(f"max single-PHT: {max_pht_key}={_n(max_pht_n)}")
        if denominator_basis == "mapped_source_union":
            pht_note_parts.append(f"mapped-PHT union={_n(expected_n)}")
        if mapped_phts:
            mapped_counts = {
                pht: n for pht, n in participants_by_pht.items()
                if pht in mapped_phts
            }
            if mapped_counts:
                mapped_max_n = max(mapped_counts.values())
                mapped_max_key = max(mapped_counts, key=mapped_counts.get)
                if "mapped_source_max_pht" not in detail_base:
                    detail_base.update({
                        "mapped_pht_max": mapped_max_key,
                        "mapped_pht_max_n": mapped_max_n,
                    })
                pht_note_parts.append(f"mapped-PHT max: {mapped_max_key}={_n(mapped_max_n)}")
                if denominator_basis != "mapped_source_union" and harmonized_n == mapped_max_n:
                    detail = {
                        **detail_base,
                        "source_n": mapped_max_n,
                        "denominator_basis": "mapped_source_max_fallback",
                    }
                    mapped_max_fallback = CheckResult(
                        "C1", "_total", "WARN",
                        "Participant count matches mapped-PHT max, but exact mapped-PHT union is unavailable: "
                        f"{_n(harmonized_n)} [{'; '.join(pht_note_parts)}]",
                        detail,
                    )
    pht_note = f" [{'; '.join(pht_note_parts)}]" if pht_note_parts else ""

    if harmonized_n == expected_n:
        if denominator_basis == "mapped_source_union" and all_source_n != expected_n:
            msg = (
                "Participant count matches mapped source universe: "
                f"{_n(expected_n)}; all-source union is {_n(all_source_n)}"
            )
        else:
            msg = f"Participant count matches: {_n(expected_n)}"
        return [CheckResult("C1", "_total", "PASS",
                             f"{msg}{pht_note}",
                             detail_base)]

    if mapped_max_fallback:
        return [mapped_max_fallback]

    registry, _ = _registry_and_data_counts(harmonized)
    if harmonized_n < expected_n and registry == expected_n:
        # The mapped universe includes the roster table the Participant block
        # reads, so the registry equals it by construction. Only the union of
        # the tables data blocks read says whether the gap is roster-only
        # subjects (CHS pht001447) or lost data.
        data_n = denominators.get("mapped_data_union_n")
        detail_base = {**detail_base, "participant_records": registry}
        if data_n is None:
            return [CheckResult(
                "C1", "_total", "WARN",
                f"{_n(expected_n - harmonized_n)} of {_n(expected_n)} mapped-source participants have "
                f"no data rows (data-bearing participants {_n(harmonized_n)}). The source extract does "
                "not separate roster-only subjects from lost data; re-extract to tell them apart"
                f"{pht_note}",
                {**detail_base, "participants_without_data": expected_n - harmonized_n},
            )]
        detail_base["mapped_data_union_n"] = data_n
        if harmonized_n >= data_n:
            return [CheckResult(
                "C1", "_total", "INFO",
                f"All {_n(expected_n)} mapped-source participants have a Participant record; "
                f"{_n(expected_n - data_n)} appear only in tables no data block reads (data-bearing "
                f"participants {_n(harmonized_n)} of {_n(data_n)} in data tables){pht_note}",
                {**detail_base, "participants_without_data": expected_n - harmonized_n},
            )]
        expected_n, denominator_basis = data_n, "mapped_data_union"
        detail_base.update(source_n=data_n, denominator_basis=denominator_basis)

    if harmonized_n < expected_n:
        loss_pct = round((expected_n - harmonized_n) / expected_n * 100, 1)
        status = "FAIL" if loss_pct > fail_pct else "WARN"
        detail = {**detail_base, "loss_pct": loss_pct}
        return [CheckResult("C1", "_total", status,
                             f"Participant loss from {denominator_basis}: {_n(expected_n)} -> {_n(harmonized_n)}"
                             f" ({loss_pct}%){pht_note}",
                             detail)]

    return [CheckResult("C1", "_total", "WARN",
                         f"Harmonized has MORE participants than {denominator_basis}:"
                         f" {_n(expected_n)} -> {_n(harmonized_n)}{pht_note}",
                         detail_base)]


def check_c2_n_loss(
    src_var: dict, harmonized_var: dict, var_name: str,
    pass_pct: float = 0.5, warn_pct: float = 2.0,
    gain_fail_pct: float | None = None,
    expected_n: int | None = None,
    per_pht_src: list[dict] | None = None,
) -> CheckResult:
    """C2: Per-variable valid-N comparison.

    When *expected_n* is provided (typically by ``_expected_harmonized_n``
    for value_mappings-routed concept slots), it is used as the denominator
    in place of the raw source ``n_valid``.  This makes the check correctly
    handle one-source-to-many-concepts routing where the full source row
    count is not the right comparison target for a single harmonized concept.

    When *per_pht_src* is provided (list of per-PHT source summaries, each
    carrying a ``_pht`` key), a per-PHT breakdown is added to the result
    ``detail`` so reviewers can quickly identify which contributing table
    block is responsible for an N loss without needing external scripts.
    """
    src_n_raw = src_var.get("_effective_n_valid", src_var.get("n_valid", 0))
    src_n = expected_n if expected_n is not None else src_n_raw
    harmonized_n = harmonized_var.get("n_valid", 0)
    confidence = src_var.get("_comparison_confidence")
    limitations = src_var.get("_comparison_limitations") or []

    detail_base = {
        "source_n": src_n,
        "harmonized_n": harmonized_n,
    }
    if confidence:
        detail_base["comparison_confidence"] = confidence
    if limitations:
        detail_base["comparison_limitations"] = limitations
    if expected_n is not None:
        detail_base["source_n_raw"] = src_n_raw
        detail_base["expected_n_for_concept"] = expected_n

    # Per-PHT source breakdown — accelerates FAIL diagnosis by showing each
    # contributing table's source n_valid without requiring external scripts.
    # True-fallback blocks (has (True, <status>) terminal arm) show n_total
    # because they generate a record for every source row including null-PHV rows.
    if per_pht_src:
        pht_rows = [
            {
                "phv": p.get("_phv", ""),
                "pht": p.get("_pht", ""),
                "source_n_valid": (
                    p.get("n_total", 0) if p.get("_expected_n_basis") == "n_total"
                    else p.get("n_valid", 0)
                ),
            }
            for p in per_pht_src
            if p.get("_pht") or p.get("_phv")
        ]
        if len(pht_rows) > 1:
            detail_base["per_pht_src_breakdown"] = pht_rows

    # harmonized n_total vs n_valid — distinguishes "blocks didn't fire"
    # (n_total low) from "value_mappings null failures" (n_total OK, n_valid low).
    h_n_total = harmonized_var.get("n_total")
    if h_n_total is not None and h_n_total != harmonized_n:
        detail_base["harmonized_n_total"] = h_n_total
        detail_base["harmonized_null_status_rows"] = h_n_total - harmonized_n

    if confidence == "unsupported":
        return CheckResult(
            "C2", var_name, "SKIP",
            "Expected N requires row-level joint counts; aggregate comparison not attempted",
            detail_base,
        )
    if src_n == 0:
        return CheckResult("C2", var_name, "SKIP", "No valid source values", detail_base)
    if harmonized_n == src_n:
        return CheckResult("C2", var_name, "PASS", f"N preserved: {_n(src_n)}", detail_base)

    loss_pct = round((src_n - harmonized_n) / src_n * 100, 1) if src_n > 0 else 0
    detail_base["loss_pct"] = loss_pct
    if abs(loss_pct) <= pass_pct:
        return CheckResult("C2", var_name, "PASS",
                           f"N within {pass_pct}%: {_n(src_n)} -> {_n(harmonized_n)}",
                           detail_base)
    if confidence == "partial":
        return CheckResult(
            "C2", var_name, "WARN",
            f"Partial expected N differs from harmonized: {_n(src_n)} -> {_n(harmonized_n)} ({abs(loss_pct)}%); row-level data needed for exact verdict",
            detail_base,
        )
    if 0 < loss_pct <= warn_pct:
        return CheckResult("C2", var_name, "WARN",
                           f"Moderate N loss: {_n(src_n)} -> {_n(harmonized_n)} ({loss_pct}%)",
                           detail_base)
    if loss_pct > warn_pct:
        return CheckResult("C2", var_name, "FAIL",
                           f"Significant N loss: {_n(src_n)} -> {_n(harmonized_n)} ({loss_pct}%)",
                           detail_base)
    gain_pct = round(-loss_pct, 1)
    gain_fail = warn_pct if gain_fail_pct is None else gain_fail_pct
    detail_base["gain_pct"] = gain_pct
    status = "FAIL" if gain_pct > gain_fail else "WARN"
    severity = "Large" if status == "FAIL" else "Moderate"
    return CheckResult("C2", var_name, status,
                       f"{severity} N gain: {_n(src_n)} -> {_n(harmonized_n)} ({gain_pct}%)",
                       detail_base)
