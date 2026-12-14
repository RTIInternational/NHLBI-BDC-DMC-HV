"""Cross-variable checks: C10 (consistency rules) and C12 (value mapping coverage).

C10 validates cross-variable rules from `_cross_variable_rules` in
clinical_ranges.yaml (e.g., SBP > DBP, FEV1 < FVC). It currently supports
simple 2-variable directional comparisons of means; formula-based rules
(e.g., BMI consistency) are not yet implemented.

C12 verifies that YAML value_mappings cover all dbGaP coded values for
the source PHV — a YAML completeness check that runs independently of
before/after preservation.
"""

from __future__ import annotations

import re

from hv_dataqc.compare._common import CheckResult
from hv_dataqc.compare.crosswalk import (
    _canonical_phv_id,
    _distribution_count_map,
    _is_null_sentinel_code,
    _normalize_code,
)
from hv_dataqc.compare.expr_eval import codes_passing, parse_filters
from hv_dataqc.hv_dataqc_common import normalize_category_key


def sibling_mapped_codes(crosswalk: list[dict]) -> dict[tuple[str, str], set[str]]:
    """{(yaml_file, phv): every code any slot in that file maps for that PHV}.

    One PHV often feeds several slots of one spec (race and ethnicity from a
    single column): a code mapped by the ethnicity slot is not a gap in the
    race slot's mapping, because the row still reaches a record.
    """
    index: dict[tuple[str, str], set[str]] = {}
    for match in crosswalk:
        for entry in match.get("_yaml_entries") or []:
            yaml_file = str(entry.get("yaml_file") or "")
            for raw_phv, value_map in (
                (entry.get("phv_id"), entry.get("value_map")),
                (entry.get("concept_phv") or entry.get("phv_id"), entry.get("concept_value_map")),
            ):
                phv = _canonical_phv_id(raw_phv or "")
                if phv and isinstance(value_map, dict):
                    index.setdefault((yaml_file, phv), set()).update(
                        normalize_category_key(_normalize_code(code)) for code in value_map
                    )
    return index


def check_c12_value_mapping_coverage(
    match: dict,
    phv_value_codes: dict[str, set[str]],
    sibling_codes: dict[tuple[str, str], set[str]] | None = None,
) -> list[CheckResult]:
    """C12: Verify YAML value_mappings cover dbGaP/observed source codes.

    *sibling_codes* (from ``sibling_mapped_codes``) counts a code as covered
    when another slot of the same spec maps it for the same PHV.
    """
    results: list[CheckResult] = []
    yaml_entries = match.get("_yaml_entries") or [match]
    source_summaries_by_phv = match.get("_source_summaries_by_phv") or {}
    for entry in yaml_entries:
        mapping_specs = []
        if isinstance(entry.get("value_map"), dict) and entry.get("phv_id"):
            mapping_specs.append(("value_mappings", entry.get("phv_id"), entry.get("value_map")))
        if isinstance(entry.get("concept_value_map"), dict):
            mapping_specs.append((
                "concept_value_mappings",
                entry.get("concept_phv") or entry.get("phv_id"),
                entry.get("concept_value_map"),
            ))

        for mapping_kind, raw_phv, value_map in mapping_specs:
            phv_id = _canonical_phv_id(raw_phv or "")
            if not phv_id:
                continue
            mapped_codes = {
                normalize_category_key(_normalize_code(code))
                for code in value_map
            }
            mapped_codes |= (sibling_codes or {}).get((str(entry.get("yaml_file") or ""), phv_id), set())
            dbgap_codes = phv_value_codes.get(phv_id, set())
            observed_summary = source_summaries_by_phv.get(phv_id) or entry.get("source_summary")
            observed_counts = _distribution_count_map(observed_summary)
            observed_codes = {code for code, count in observed_counts.items() if count > 0}
            expected_codes = dbgap_codes | observed_codes
            if not expected_codes:
                results.append(CheckResult(
                    "C12", f"{phv_id} [{mapping_kind}]", "SKIP",
                    "No dbGaP or observed coded values available for mapping coverage check",
                ))
                continue

            missing_codes = sorted(expected_codes - mapped_codes)
            extra_codes = sorted(mapped_codes - expected_codes)
            # Codes the block's own filter_rows drops never reach the mapping:
            # they emit no record by design, so they are not coverage gaps.
            filtered_out: list[str] = []
            parsed_filter = parse_filters(entry.get("filter_rows"))
            if missing_codes and parsed_filter is not None and parsed_filter.single_phv == phv_id:
                passing = codes_passing(parsed_filter, phv_id, missing_codes)
                if passing is not None:
                    filtered_out = [code for code in missing_codes if code not in passing]
                    missing_codes = [code for code in missing_codes if code in passing]
            detail = {
                "phv_id": phv_id,
                "mapping_kind": mapping_kind,
                "yaml_file": entry.get("yaml_file"),
                "dbgap_codes": sorted(dbgap_codes),
                "observed_codes": sorted(observed_codes),
                "mapped_codes": sorted(mapped_codes),
            }
            if filtered_out:
                detail["codes_excluded_by_filter_rows"] = filtered_out
            if missing_codes:
                detail["missing_codes"] = missing_codes
                sentinel_missing = [code for code in missing_codes if _is_null_sentinel_code(code)]
                # Only WARN for codes that actually appear in the source data —
                # codes defined in dbGaP but never observed cannot cause a
                # harmonization gap in practice.
                semantic_missing = [
                    code for code in missing_codes
                    if code not in sentinel_missing and observed_counts.get(code, 0) > 0
                ]
                # Non-sentinel codes defined in dbGaP but absent from actual data → INFO
                unobserved_missing = [
                    code for code in missing_codes
                    if code not in sentinel_missing and observed_counts.get(code, 0) == 0
                ]
                if sentinel_missing:
                    detail["missing_sentinel_codes"] = sentinel_missing
                if semantic_missing:
                    detail["missing_semantic_codes"] = semantic_missing
                if unobserved_missing:
                    detail["missing_unobserved_codes"] = unobserved_missing
                # All semantic_missing codes are observed by definition
                observed_bits = [
                    f"{code} (n={observed_counts[code]})"
                    for code in semantic_missing
                ]
                suffix = f"; observed: {', '.join(observed_bits)}" if observed_bits else ""
                if semantic_missing:
                    message = (
                        f"YAML mapping does not cover semantic source code(s): "
                        f"{', '.join(semantic_missing)}{suffix}"
                    )
                    status = "WARN"
                else:
                    info_parts = []
                    if sentinel_missing:
                        info_parts.append(
                            f"null/sentinel code(s): {', '.join(sentinel_missing)}"
                        )
                    if unobserved_missing:
                        info_parts.append(
                            f"code(s) defined in dbGaP but absent from source data: "
                            f"{', '.join(unobserved_missing)}"
                        )
                    message = "YAML mapping does not explicitly handle " + "; ".join(info_parts)
                    status = "INFO"
                results.append(CheckResult(
                    "C12", f"{phv_id} [{mapping_kind}]", status,
                    message,
                    detail,
                ))
            elif filtered_out:
                observed_bits = [
                    f"{code} (n={observed_counts[code]})"
                    for code in filtered_out if observed_counts.get(code, 0) > 0
                ]
                suffix = f"; observed: {', '.join(observed_bits)}" if observed_bits else ""
                results.append(CheckResult(
                    "C12", f"{phv_id} [{mapping_kind}]", "INFO",
                    f"Code(s) excluded by the block's filter_rows emit no record: "
                    f"{', '.join(filtered_out)}{suffix} (C17 reports what each filter removed)",
                    detail,
                ))
            elif extra_codes:
                detail["extra_codes"] = extra_codes
                results.append(CheckResult(
                    "C12", f"{phv_id} [{mapping_kind}]", "INFO",
                    f"YAML includes code(s) not present in dbGaP/observed values: {', '.join(extra_codes)}",
                    detail,
                ))
            else:
                results.append(CheckResult(
                    "C12", f"{phv_id} [{mapping_kind}]", "PASS",
                    f"Mapping covers {len(mapped_codes)} source code(s)",
                    detail,
                ))
    return results


# Detects simple 2-variable directional checks: "mean(X) > mean(Y)",
# "mean(X) >= mean(Y)", "mean(X) < mean(Y)", or "mean(X) <= mean(Y)".
# These directional rules are interpreted as non-strict clinical expectations
# (>= / <=) because equal means at aggregate precision should not fail a
# population-level plausibility check when the config uses the strict forms.
_C10_SIMPLE_RE = re.compile(r"mean\([^)]+\)\s*(<=|>=|<|>)\s*mean\([^)]+\)")


def _method_suffix(key: str) -> str:
    """The ``|method`` part of a harmonized variable key, or '' when it has none."""
    return key.split("|", 1)[1].strip() if "|" in key else ""


def check_c10_cross_variable(
    harmonized_vars: dict, clinical_ranges: dict,
) -> list[CheckResult]:
    """C10: Cross-variable consistency driven by _cross_variable_rules in clinical_ranges.

    Rules with exactly 2 variables and a simple mean(X) > mean(Y) or mean(X) < mean(Y)
    check expression are executed automatically.  Complex rules (>=, approximate equality, multi-variable
    formulas) emit SKIP and are intended for future implementation.

    Concept codes are resolved from the per-range definitions in clinical_ranges -
    no concept IDs are hardcoded in this function.
    """
    results: list[CheckResult] = []
    rules = clinical_ranges.get("_cross_variable_rules", {})

    for rule_id, rule in rules.items():
        check_expr = rule.get("check", "")
        variables = rule.get("variables", [])
        severity = "FAIL" if rule.get("severity", "").upper() == "ERROR" else "WARN"
        description = rule.get("description", rule_id)

        if str(rule.get("type", "simple")).lower() == "complex":
            results.append(CheckResult(
                "C10", rule_id, "SKIP",
                f"Complex cross-variable rule declared in config; manual or future rule-engine review required: {description}"
            ))
            continue

        m = _C10_SIMPLE_RE.search(check_expr)
        if not m or len(variables) != 2:
            results.append(CheckResult(
                "C10", rule_id, "SKIP",
                f"Multi-variable or formula rule (not yet implemented): {description}"
            ))
            continue

        operator = m.group(1)  # "<", "<=", ">", or ">="

        # Resolve concept codes from config - no hardcoded IDs here (A2)
        range_a = clinical_ranges.get(variables[0])
        range_b = clinical_ranges.get(variables[1])
        if not range_a or not range_b:
            results.append(CheckResult(
                "C10", rule_id, "SKIP",
                f"Range definition not found for {variables[0]!r} or {variables[1]!r}"
            ))
            continue

        codes_a = set(range_a.get("omop_codes", []) + range_a.get("oba_codes", []))
        codes_b = set(range_b.get("omop_codes", []) + range_b.get("oba_codes", []))

        if not codes_a or not codes_b:
            results.append(CheckResult(
                "C10", rule_id, "SKIP",
                f"No concept codes defined for {variables[0]!r} or {variables[1]!r}"
            ))
            continue

        matches_a = [
            (key, v) for key, v in harmonized_vars.items()
            if v.get("observation_type") in codes_a
        ]
        matches_b = [
            (key, v) for key, v in harmonized_vars.items()
            if v.get("observation_type") in codes_b
        ]

        if not matches_a or not matches_b:
            missing = [v for v, m in ((variables[0], matches_a), (variables[1], matches_b)) if not m]
            results.append(CheckResult(
                "C10", rule_id, "SKIP",
                f"Rule not applicable; required harmonized variable(s) not found: {', '.join(missing)}"
            ))
            continue

        # Several harmonized variables can carry one concept, split by method
        # (``measurement_OMOP:4152194|auscultatory method``). Pair the two
        # sides on that method suffix so SBP is compared with the DBP taken
        # the same way; a lone variable on each side pairs directly.
        # A method shared by exactly one variable on each side pairs; a method
        # carried by two variables on one side (pre/post with no label) is
        # ambiguous and is not guessed.
        if len(matches_a) == 1 and len(matches_b) == 1:
            pairs = [(matches_a[0], matches_b[0])]
        else:
            groups_a: dict[str, list] = {}
            groups_b: dict[str, list] = {}
            for k, v in matches_a:
                groups_a.setdefault(_method_suffix(k), []).append((k, v))
            for k, v in matches_b:
                groups_b.setdefault(_method_suffix(k), []).append((k, v))
            pairs = [(groups_a[s][0], groups_b[s][0]) for s in sorted(groups_a)
                     if s in groups_b and len(groups_a[s]) == 1 and len(groups_b[s]) == 1]
        detail: dict = {}
        if len(matches_a) > 1:
            detail[f"{variables[0]}_matches"] = [k for k, _ in matches_a]
        if len(matches_b) > 1:
            detail[f"{variables[1]}_matches"] = [k for k, _ in matches_b]
        if not pairs:
            results.append(CheckResult(
                "C10", rule_id, "WARN",
                f"Ambiguous cross-variable rule: no {variables[0]} / {variables[1]} variables "
                "pair on a shared method; rule not evaluated",
                detail,
            ))
            continue

        label_a = variables[0].replace("_", " ")
        label_b = variables[1].replace("_", " ")
        display_operator = ">=" if operator in (">", ">=") else "<="
        evaluated: list[str] = []
        failed: list[str] = []
        for (key_a, var_a), (_key_b, var_b) in pairs:
            mean_a = var_a.get("mean")
            mean_b = var_b.get("mean")
            if mean_a is None or mean_b is None:
                continue
            passed = mean_a >= mean_b if display_operator == ">=" else mean_a <= mean_b
            method = _method_suffix(key_a) or "no method"
            text = f"{method}: {label_a} {mean_a:.4g} {display_operator if passed else 'NOT ' + display_operator} {label_b} {mean_b:.4g}"
            evaluated.append(text)
            if not passed:
                failed.append(text)
        detail["pairs_evaluated"] = evaluated
        if not evaluated:
            results.append(CheckResult(
                "C10", rule_id, "SKIP",
                f"Mean missing for one or both variables in rule {rule_id!r}", detail,
            ))
        elif failed:
            results.append(CheckResult(
                "C10", rule_id, severity,
                f"{len(failed)} of {len(evaluated)} pair(s) fail: {'; '.join(failed)} -- {description}",
                detail,
            ))
        else:
            results.append(CheckResult(
                "C10", rule_id, "PASS",
                f"{len(evaluated)} pair(s) pass: {'; '.join(evaluated)}",
                detail,
            ))

    if not results:
        results.append(CheckResult("C10", "_cross", "SKIP",
                                   "No cross-variable pairs found in harmonized data"))

    return results
