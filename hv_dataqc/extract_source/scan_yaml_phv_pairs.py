"""scan_yaml_phv_pairs.py — pre-scan HV transform YAML files for multi-PHV pairs.

Identifies which PHV accession pairs appear together in multi-PHV ``case()``
branch conditions so the source extractor can pre-compute pairwise crosstabs
for those pairs.  Used by ``extract_source_summaries.py --yaml-dir``.

The pre-scan is intentionally line-oriented and does not fully parse YAML —
it only needs to detect whether two or more ``{phvXXXXXX}`` references appear
on the same logical line (a ``when:`` value or inline ``case()`` call).  YAML
multi-line blocks that split a single condition across two physical lines are
not captured; this is acceptable because production HV transforms always keep
a single branch condition on one line.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import yaml

from hv_dataqc.hv_dataqc_common import canonical_phv_id

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hv-lint"))
from _paths import spec_files, study_dirs, study_token  # noqa: E402

# Matches PHV references (case-insensitive, no version suffix).  Braced
# references are used in expressions; plain PHVs appear in populated_from.
_PHV_REF_RE = re.compile(r"\{(phv\d+)\}", re.IGNORECASE)
_PHV_ANY_RE = re.compile(r"\b(phv\d+)\b", re.IGNORECASE)


def _yaml_files(yaml_dir: Path) -> list[Path]:
    """The YAML files every scan reads: the ones linkml-map reads for *yaml_dir*.

    A study folder (``MESA-ingest/``, ``phs001119.v1/``) or a directory holding study folders
    (``priority_variables_transform/``) is read through HV-Lint's ``_paths.spec_files``, so
    ``*.yml`` files count and anything outside a study folder (``_archive/``, ``all_cohort.yaml``)
    does not. Settings-only ``_`` files are included, as linkml-map merges them into every spec.
    Any other directory (a scratch copy of specs) is read the way linkml-map reads a folder it
    is handed: every ``*.yaml`` and ``*.yml``, recursively.
    """
    yaml_dir = Path(yaml_dir)
    if study_token(yaml_dir.resolve().name) or study_dirs(yaml_dir):
        return spec_files(yaml_dir, specs_only=False)
    return sorted(f for pat in ("*.yaml", "*.yml") for f in yaml_dir.rglob(pat) if f.is_file())


def scan_yaml_for_phvs(yaml_dir: Path) -> set[str]:
    """Return all PHV accessions referenced by YAML content under *yaml_dir*.

    YAML comments are intentionally ignored so stale commented-out mappings do
    not inflate the mapped participant denominator.
    """
    phvs: set[str] = set()

    def _walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                _walk(key)
                _walk(item)
        elif isinstance(value, list):
            for item in value:
                _walk(item)
        elif isinstance(value, str):
            phvs.update(m.group(1).lower() for m in _PHV_ANY_RE.finditer(value))

    for yaml_file in _yaml_files(yaml_dir):
        try:
            text = yaml_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        try:
            for doc in yaml.safe_load_all(text):
                _walk(doc)
        except yaml.YAMLError:
            for line in text.splitlines():
                stripped = line.lstrip()
                if stripped.startswith("#"):
                    continue
                phvs.update(m.group(1).lower() for m in _PHV_ANY_RE.finditer(line))

    return phvs


# Blocks that register people, visits or the study: they read the roster and
# visit tables, so a participant they reach need not have any data rows.
_REGISTRY_CLASSES = frozenset({"Participant", "Person", "Visit", "ResearchStudy"})


def scan_yaml_for_data_phvs(yaml_dir: Path) -> set[str]:
    """PHV accessions referenced by data blocks: every top-level class but the registry ones.

    The participants of the tables these PHVs live in are the ones the
    harmonized data entities can hold (C1 ``_total``).
    """
    phvs: set[str] = set()

    def _collect(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                _collect(key)
                _collect(item)
        elif isinstance(value, list):
            for item in value:
                _collect(item)
        elif isinstance(value, str):
            phvs.update(m.group(1).lower() for m in _PHV_ANY_RE.finditer(value))

    for yaml_file in _yaml_files(yaml_dir):
        try:
            docs = list(yaml.safe_load_all(yaml_file.read_text(encoding="utf-8", errors="replace")))
        except (OSError, yaml.YAMLError):
            continue
        for doc in docs:
            for block in doc if isinstance(doc, list) else [doc]:
                derivations = block.get("class_derivations") if isinstance(block, dict) else None
                if not isinstance(derivations, dict):
                    continue
                for class_name, body in derivations.items():
                    if class_name not in _REGISTRY_CLASSES:
                        _collect(body)
    return phvs


def scan_yaml_for_phv_pairs(yaml_dir: Path) -> list[tuple[str, str]]:
    """Return deduplicated canonical (phv_a, phv_b) pairs from multi-PHV conditions.

    Scans the YAML files under *yaml_dir* (:func:`_yaml_files`) for lines that reference two or
    more distinct PHV accessions in the same expression (typically a ``when:``
    branch or an inline ``case()`` call).  Returns every unique pair with PHV
    accessions in alphabetically-sorted canonical order.

    Also returns each block's (concept-routing PHV, value PHV) pair when the
    concept slot is routed by a different column than the value slot
    (``scan_yaml_for_routing_pairs``); a pair across tables yields no crosstab.

    Only pairs (not triples or higher) are returned; three-way joint
    distributions are not yet supported by the compare engine.

    Parameters
    ----------
    yaml_dir:
        A study folder, a directory of study folders, or any directory of specs
        (:func:`_yaml_files`).

    Returns
    -------
    list[tuple[str, str]]
        Sorted, deduplicated list of ``(phv_a, phv_b)`` tuples where
        ``phv_a < phv_b`` lexicographically.
    """
    pairs: set[frozenset[str]] = set()

    for yaml_file in _yaml_files(yaml_dir):
        try:
            text = yaml_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        for line in text.splitlines():
            # Only scan lines that could contain PHV references
            if "{phv" not in line.lower():
                continue

            phvs = [m.group(1).lower() for m in _PHV_REF_RE.finditer(line)]
            distinct = sorted(set(phvs))
            if len(distinct) < 2:
                continue

            # Record every unique pair from this line
            for i in range(len(distinct)):
                for j in range(i + 1, len(distinct)):
                    pairs.add(frozenset({distinct[i], distinct[j]}))

    pairs.update(frozenset(p) for p in scan_yaml_for_routing_pairs(yaml_dir))
    return sorted(tuple(sorted(p)) for p in pairs)


# Entity class -> (concept slot, value slot); the same pairing the compare's
# crosswalk uses to decide which column routes a block's concept.
_ROUTED_CLASS_SLOTS = {
    "Condition": ("condition_concept", "condition_status"),
    "MeasurementObservation": ("observation_type", "value_quantity"),
    "Observation": ("observation_type", "value_enum"),
    "DrugExposure": ("drug_concept", "drug_status"),
    "Procedure": ("procedure_type", "procedure_status"),
}


def _plain_phv(slot: Any) -> str | None:
    source = slot.get("populated_from") if isinstance(slot, dict) else None
    if isinstance(source, str) and re.fullmatch(r"phv\d+", source.strip(), re.IGNORECASE):
        return canonical_phv_id(source.strip().lower())
    return None


def scan_yaml_for_routing_pairs(yaml_dir: Path) -> set[tuple[str, str]]:
    """(phv_a, phv_b) pairs of blocks whose concept is routed by another column.

    A block qualifies when its concept slot reads one column through
    ``value_mappings`` and its value slot reads a different column
    (MESA stroke.yaml: condition_concept from strktype, condition_status
    from strk). The compare counts each concept's rows from their crosstab.
    """
    pairs: set[tuple[str, str]] = set()

    def _walk(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                _walk(item)
            return
        if not isinstance(value, dict):
            return
        for key, item in value.items():
            slots = item.get("slot_derivations") if isinstance(item, dict) else None
            if key in _ROUTED_CLASS_SLOTS and isinstance(slots, dict):
                concept_slot, value_slot = _ROUTED_CLASS_SLOTS[key]
                concept = slots.get(concept_slot)
                route_phv = _plain_phv(concept) if isinstance(concept, dict) and concept.get("value_mappings") else None
                value_phv = _plain_phv(slots.get(value_slot))
                if route_phv and value_phv and route_phv != value_phv:
                    pairs.add((min(route_phv, value_phv), max(route_phv, value_phv)))
            _walk(item)

    for yaml_file in _yaml_files(yaml_dir):
        try:
            for doc in yaml.safe_load_all(yaml_file.read_text(encoding="utf-8", errors="replace")):
                _walk(doc)
        except (OSError, yaml.YAMLError):
            continue
    return pairs


_VALUE_SLOTS = ("value_decimal", "value_integer", "value_quantity_value")


def scan_yaml_for_value_rules(
    yaml_dir: Path,
) -> dict[str, tuple[str | None, str | None, tuple[str, ...]]]:
    """{phv: (value expr, filter_rows, missing_values)} for columns every spec block emits the same way (T11).

    Collects each numeric value slot that reads one column (``populated_from``
    or an ``expr`` on that column alone) with the ``filter_rows`` of its
    enclosing blocks. A column emitted by blocks with different rules is left
    out: no single adjusted summary describes it.
    """
    rules: dict[str, set[tuple[str | None, str | None, tuple[str, ...]]]] = {}

    def _walk(value: Any, filters: tuple[str, ...]) -> None:
        if isinstance(value, list):
            for v in value:
                _walk(v, filters)
            return
        if not isinstance(value, dict):
            return
        own = value.get("filter_rows")
        if isinstance(own, str) and own.strip():
            filters = (*filters, own.strip())
        for key, slot in value.items():
            if key in _VALUE_SLOTS and isinstance(slot, dict):
                expr = slot.get("expr") if isinstance(slot.get("expr"), str) else None
                source = slot.get("populated_from") if isinstance(slot.get("populated_from"), str) else None
                phvs = set(_PHV_REF_RE.findall(expr)) if expr else ({source} if source and source.startswith("phv") else set())
                phvs = {canonical_phv_id(p if isinstance(p, str) else p[-1]) for p in phvs}
                if len(phvs) == 1:
                    phv = next(iter(phvs))
                    flt = " and ".join(f"({f})" for f in filters) if filters else None
                    # linkml-map reads missing_values on a populated_from slot
                    # only; expr and unit_conversion take other branches.
                    raw_mv = None if expr or slot.get("unit_conversion") else slot.get("missing_values")
                    if raw_mv is None:
                        raw_mv = []
                    elif not isinstance(raw_mv, list):
                        raw_mv = [raw_mv]
                    missing = tuple(sorted(str(v) for v in raw_mv))
                    rules.setdefault(phv, set()).add((expr, flt, missing))
            else:
                _walk(slot, filters)

    for path in _yaml_files(yaml_dir):
        try:
            for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
                _walk(doc, ())
        except yaml.YAMLError:
            continue
    return {
        phv: next(iter(variants)) for phv, variants in rules.items()
        if len(variants) == 1 and any(next(iter(variants)))
    }
