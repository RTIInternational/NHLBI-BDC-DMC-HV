#!/usr/bin/env python3
"""HV-Lint Phase 2: BDC-HM Model Conformance Checks.

Validates transformation YAML files against the linkml-map transformer model
and the BDCHM LinkML schema.

Checks:
    2.1  LinkML-Map key validation (unknown keys at any nesting level)
    2.2  BDCHM slot name validation (per-class)
    2.3  BDCHM class name validation
    2.4  Required/recommended slot enforcement (schema-driven): a required slot that is absent;
         one that is present but can come out null is 2.12's
    2.5  Object derivation structure validation
    2.5b Nested class range validation (class must match slot's schema range)
    2.6  CURIE format validation
         ext: Known-bad OMOP identifiers (380035630 ethnicity typo)
    2.7  Enum / value set membership validation (static values, value_mappings targets,
         value_if_missing / value_if_unmapped fallbacks and case() arm results, read from the
         parse tree): the value linkml-map writes -- resolved through the spec's ``range:`` or
         the schema slot's enum, by linkml-map's own EnumIndex -- must be a key of the schema
         slot's enum (ERROR)
    2.10 Unconditional age_at_condition_start on binary Condition blocks (an age written
         ``None if <own status test> else ...`` is guarded)
    2.12 Required slot that can come out null on a row the block emits
    2.14 Bare ``None`` as a value_mappings target, ``value``, ``value_if_missing`` or
         ``value_if_unmapped``, in any slot at any depth, and a case() arm returning ``'None'``
         on a slot 2.7 does not judge (linkml-map writes the string "None")
    2.15 Identifier slot neither derived nor minted (linkml-map refuses the class: no
         records), and the cohort's ``_ids.yaml`` settings it depends on

    2.11 is not checked: an observed code a block drops is rule 3.9's. 2.13 is reserved for
    range value validation (HV-Lint-Reference.md, planned rules).

Usage:
    python hv-lint/phase-2/validate_model_conformance.py
    python hv-lint/phase-2/validate_model_conformance.py --bdchm-ref <tag-or-sha> --cohort ARIC
    python hv-lint/phase-2/validate_model_conformance.py --bdchm-schema path/to/bdchm.yaml

Extracted from hv-lint/validate_yaml_quality.py (HV branch feature/392-hv-lint).
Phase 1 checks (expression syntax, duplicate detection) are in phase-1/.
Phase 3 checks (PHV/PHT accession format, dbGaP cross-ref) are in validate_dbgap_crossref.py.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Callable
from pathlib import Path

import yaml

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _paths import cohort_of_path, find_transform_dir, spec_files, study_dir_name  # noqa: E402
import _known_issues  # noqa: E402
from _derivations import classify_derivation_item, iter_class_derivations  # noqa: E402
import _expr  # noqa: E402

# Check 2.12 evaluates expressions with linkml-map, which cannot be imported
# everywhere (Python 3.14). It is loaded on first use so --help and the other
# checks still run; main() reports 2.12 as an ERROR when it could not run.
find_issues = None
_FIND_ISSUES_ERROR: str | None = None


def _load_find_issues():
    global find_issues, _FIND_ISSUES_ERROR
    if find_issues is None and _FIND_ISSUES_ERROR is None:
        try:
            from _required_nulls import find_issues as _find_issues
            find_issues = _find_issues
        except Exception as exc:  # noqa: BLE001 - linkml-map's import raises KeyError on 3.14
            _FIND_ISSUES_ERROR = f"{type(exc).__name__}: {exc}"
    return find_issues

TRANSFORM_DIR = find_transform_dir()


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# The BDC-HM schema every Phase 2 run checks against, pinned to one commit of
# RTIInternational/NHLBI-BDC-DMC-HM: Phase 2 is enforced and its WARNINGs are ratcheted, so a live
# `main` would let an upstream schema commit fail every HV PR. The value is the full SHA of an HM
# release tag, not the tag name, so a moved tag cannot change the result. This constant is the
# only place the schema version is written: the workflow and the docs defer to it. To bump it:
# change this value in an HV PR, run
# `HVLINT_UPDATE_BASELINE=1 python hv-lint/run_all.py --cohort all`, and review the
# known_issues.yaml / warning_baseline.json changes in that PR. `--bdchm-ref` overrides it per run.
BDCHM_REF = "29e1e8e7f05caea811a2f88afa1417a5fcb911d0"

BDCHM_URL_TEMPLATE = (
    "https://raw.githubusercontent.com/RTIInternational/"
    "NHLBI-BDC-DMC-HM/{ref}/src/bdchm/schema/bdchm.yaml"
)

# Valid keys for each linkml-map model level.
# See HV-Lint-Reference.md Assumption A2 for rationale.
#
# The frozen sets below are the model_fields of the linkml-map version
# hv-lint/requirements-lint.in pins. _derive_valid_keys() returns them, with the reason, when
# linkml_map cannot be imported (not installed, or an import-time crash such as ucumvert/pint's
# KeyError: 'millimeter_Hg' on Python 3.14). Under GITHUB_ACTIONS that fallback is an ERROR
# (Assumption A2). hv-lint/tests/test_model_keys.py fails if they fall behind the installed model.
#
# HV-specific extensions ('value', 'object_derivations') are added to the live
# sets manually -- see Assumption A3.
_TS_FROZEN = frozenset({
    "author", "class_defaults", "class_derivations", "comments", "content_url",
    "copy_directives", "creator", "description", "documentation",
    "enum_derivations", "id", "implements", "license", "mapping_method",
    "mint_ids", "prefixes", "publication_date", "reviewer", "slot_derivations",
    "source_schema", "source_schema_patches", "target_schema", "title", "version",
})
_CD_FROZEN = frozenset({
    "comments", "copy_directives", "description", "expression_mappings",
    "expression_to_expression_mappings", "expression_to_value_mappings",
    "filter_rows", "implements", "is_a", "joins", "mint_ids", "mirror_source",
    "mixins", "name", "overrides", "pivot_operation", "populated_from", "required_slots",
    "slot_derivations", "sources", "target_definition", "value_mappings",
})
_SD_FROZEN = frozenset({
    "aggregation_operation", "cast_collection_as", "class_derivations",
    "comments", "copy_directives", "derived_from", "description",
    "dictionary_key", "expr", "expression_mappings",
    "expression_to_expression_mappings", "expression_to_value_mappings", "hide",
    "implements", "inverse_of", "is_a", "mirror_source", "missing_values",
    "mixins", "name", "object_derivations", "offset", "overrides",
    "pivot_operation", "populated_from", "range", "sources", "stringification",
    "target_definition", "type_designator", "unit_conversion", "value",
    "value_if_missing", "value_if_unmapped", "value_mappings",
})


def _derive_valid_keys():
    """Derive valid key sets from the installed linkml-map model.

    Returns ``(ts_keys, cd_keys, sd_keys, fallback_reason)``. Tries a live import
    first; when it fails, returns the frozen linkml-map sets and the real
    exception as ``fallback_reason`` (None on a live import -- Assumption A2).
    """
    try:
        from linkml_map.datamodel.transformer_model import (
            TransformationSpecification, ClassDerivation, SlotDerivation,
        )
        ts_keys = frozenset(TransformationSpecification.model_fields.keys())
        cd_keys = frozenset(ClassDerivation.model_fields.keys())
        sd_keys = frozenset(SlotDerivation.model_fields.keys()) | {
            "value",
            "class_derivations",
            "object_derivations",
        }
        return ts_keys, cd_keys, sd_keys, None
    except Exception as exc:  # noqa: BLE001 - any import failure means the fallback
        reason = f"linkml_map import failed: {type(exc).__name__}: {exc}"
        print(
            f"WARNING: {reason}. Using frozen key sets from linkml-map.",
            file=sys.stderr,
        )
        return _TS_FROZEN, _CD_FROZEN, _SD_FROZEN, reason



# Populated lazily in main() so --help works without linkml_map installed.
VALID_TRANSFORMATION_SPEC_KEYS: frozenset = frozenset()
VALID_CLASS_DERIVATION_KEYS: frozenset = frozenset()
VALID_SLOT_DERIVATION_KEYS: frozenset = frozenset()

# An enum with any of these is not indexed by linkml-map (enum_index._DYNAMIC_ENUM_SLOTS):
# its output values are not resolved through titles or aliases (rule 2.7).
_LINKML_MAP_OPEN_ENUM_SLOTS = ("reachable_from", "matches", "concepts", "include", "minus", "inherits")


@dataclass(frozen=True)
class _SpellingIndex:
    """Rule 2.7's stand-in for linkml-map's ``EnumIndex`` where linkml-map cannot be imported.

    Same ``resolve`` contract, on a closed enum only: a key resolves to itself, then a meaning,
    then a title or alias that names exactly one key. Meanings are compared as written, not as
    expanded URIs.
    """
    enum_name: str
    keys: frozenset[str]
    by_meaning: dict[str, frozenset[str]]
    by_spelling: dict[str, str]

    @classmethod
    def build(cls, enum_name: str, edef, unique_spellings: frozenset[str]) -> "_SpellingIndex | None":
        if edef is None or not edef.permissible_values or any(
                getattr(edef, s, None) for s in _LINKML_MAP_OPEN_ENUM_SLOTS):
            return None
        by_meaning: dict[str, set[str]] = {}
        by_spelling: dict[str, str] = {}
        for key, pv in edef.permissible_values.items():
            if getattr(pv, "meaning", None):
                by_meaning.setdefault(str(pv.meaning), set()).add(str(key))
            for spelling in [getattr(pv, "title", None), *(getattr(pv, "aliases", None) or [])]:
                if spelling in unique_spellings:
                    by_spelling[spelling] = str(key)
        return cls(enum_name, frozenset(str(k) for k in edef.permissible_values),
                   {m: frozenset(k) for m, k in by_meaning.items()}, by_spelling)

    def resolve(self, value: str) -> tuple[str | None, str | None]:
        if value in self.keys:
            return value, None
        keys = self.by_meaning.get(value)
        if keys and len(keys) == 1:
            return next(iter(keys)), None
        if keys:
            return None, (f"{value!r} matches more than one permissible value of enum "
                          f"{self.enum_name}: {sorted(keys)}")
        if value in self.by_spelling:
            return self.by_spelling[value], None
        return None, f"{value!r} is not a permissible value of enum {self.enum_name}"

# CURIE prefix -> (compiled regex for identifier part, human description)
CURIE_RULES: dict[str, tuple[re.Pattern, str]] = {
    "OMOP":  (re.compile(r"^\d{4,9}$"), "numeric, 4-9 digits"),
    "OBA":   (re.compile(r"^(\d{7}|VT\d{7})$"), "7 digits, or VT followed by 7 digits"),
    "MONDO": (re.compile(r"^\d{7}$"),   "exactly 7 digits"),
    "HP":    (re.compile(r"^\d{7}$"),   "exactly 7 digits"),
    "NCIT":  (re.compile(r"^C\d+$"),    "C followed by digits"),
    "LOINC": (re.compile(r"^\d+-\d$"),  "digits-dash-digit"),
    "RxCUI": (re.compile(r"^\d{3,8}$"), "numeric, 3-8 digits"),
}

# Prefixes HV specs use that the BDC-HM schema's prefix map does not declare: the drug
# vocabularies of DrugExposure.drug_concept (ATC, RxCUI, NDFRT, VANDF, MeSH), NCBITaxon (the
# schema declares lower-case `ncbitaxon`) and LOINC (CURIE_RULES checks its format). Any
# other undeclared prefix is an ERROR [2.6]: `MOND:0005015` is a typo, not a vocabulary.
HV_EXTRA_PREFIXES = frozenset({"ATC", "LOINC", "MeSH", "NCBITaxon", "NDFRT", "RxCUI", "VANDF"})

# Precompiled regexes for CURIE extraction
_CURIE_PREFIX_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_]*:')
_CURIE_IN_EXPR_RE = re.compile(r"['\"]([A-Za-z][A-Za-z0-9_]*:\S+?)['\"]")

# Severity ranking for --fail-on filtering
SEVERITY_RANK = {"CRITICAL": 5, "ERROR": 4, "HIGH": 3, "WARNING": 2, "INFO": 1}


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class Finding:
    file: str
    block: int
    check: str       # e.g., "2.1"
    severity: str    # CRITICAL, ERROR, HIGH, WARNING, INFO
    message: str

    def terminal_line(self) -> str:
        sev = self.severity[:5].ljust(5)
        return f"  {sev}  block {self.block:>3}  [{self.check}] {self.message}"

    def gh_annotation(self) -> str:
        level = {
            "CRITICAL": "error", "ERROR": "error", "HIGH": "warning",
            "WARNING": "warning", "INFO": "notice",
        }.get(self.severity, "notice")
        file_esc = (self.file.replace("%", "%25").replace("\r", "%0D")
                    .replace("\n", "%0A").replace(":", "%3A").replace(",", "%2C"))
        msg_esc = self.message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        return f"::{level} file={file_esc}::HV-Lint [{self.check}] {msg_esc} (block {self.block})"


@dataclass
class ValidationContext:
    valid_classes: set[str] = field(default_factory=set)
    class_slots: dict[str, set[str]] = field(default_factory=dict)
    required_slots: dict[str, set[str]] = field(default_factory=dict)
    recommended_slots: dict[str, set[str]] = field(default_factory=dict)
    # Check 2.5b: slot range -> expected nested class (including ancestors)
    slot_ranges: dict[str, dict[str, str]] = field(default_factory=dict)  # {class: {slot: range_class}}
    class_ancestors: dict[str, set[str]] = field(default_factory=dict)  # {class: {self, parent, ...}}
    # Check 2.7: {class: {slot: frozenset(valid_enum_values)}} -- only static enums
    slot_enum_values: dict[str, dict[str, frozenset[str]]] = field(default_factory=dict)
    # Check 2.7: {enum: valid values}, for a spec-level `range:` override; None = dynamic (skip)
    enum_values: dict[str, frozenset[str] | None] = field(default_factory=dict)
    # Check 2.7: {enum: {title or alias: hint}} for an enum linkml-map does not index (it
    # passes the value through), so a PV's title there is written as text, not as its key
    unresolved_spellings: dict[str, dict[str, str]] = field(default_factory=dict)
    # Check 2.7: {class: {slot: enum name}}
    slot_enums: dict[str, dict[str, str]] = field(default_factory=dict)
    # Check 2.7: {enum: index linkml-map resolves an output value through}, None for an enum it
    # does not index (the value passes through unchanged). The index is linkml-map's own
    # EnumIndex, or _SpellingIndex where linkml-map cannot be imported.
    enum_indexes: dict[str, object | None] = field(default_factory=dict)
    # Check 2.7: {enum: its static PV keys, inherited and included ones too}
    enum_keys: dict[str, frozenset[str]] = field(default_factory=dict)
    # Check 2.7: {enum: PV keys and meanings}; None = dynamic (reachable_from), which cannot be
    # validated locally. A value written unresolved must be one of enum_keys, not a meaning.
    enum_raw_values: dict[str, frozenset[str] | None] = field(default_factory=dict)
    # Check 2.7: {enum: {meaning: the one static PV key it belongs to}}, the key to write in
    # place of a meaning linkml-map writes unchanged
    enum_meaning_keys: dict[str, dict[str, str]] = field(default_factory=dict)
    # Check 2.15: {class: identifier slot} for a class whose records need an identifier
    identifier_slots: dict[str, str] = field(default_factory=dict)
    # Check 2.6: the schema's declared CURIE prefixes, plus HV_EXTRA_PREFIXES
    prefixes: frozenset[str] = frozenset()
    # Check 2.6 runs only on these {class: {slot}}: a slot whose range takes a CURIE. None (a
    # context built without the schema) checks every slot -- over-reporting, never silence.
    curie_slots: dict[str, set[str]] | None = None

    def takes_curie(self, class_name: str, slot_name: str) -> bool:
        if self.curie_slots is None:
            return True
        return slot_name in self.curie_slots.get(class_name, ())


# ---------------------------------------------------------------------------
# Schema loading
# ---------------------------------------------------------------------------

def load_bdchm_schema(bdchm_ref: str, bdchm_schema: str | None) -> ValidationContext:
    """Load BDCHM schema and extract validation context."""
    from linkml_runtime.utils.schemaview import SchemaView

    if bdchm_schema:
        print(f"Loading BDCHM schema from local file: {bdchm_schema}")
        sv = SchemaView(bdchm_schema)
    else:
        url = BDCHM_URL_TEMPLATE.format(ref=bdchm_ref)
        print(f"Loading BDCHM schema from: {url}")
        sv = SchemaView(url)

    ctx = ValidationContext()
    ctx.valid_classes = set(sv.all_classes().keys())

    for cls_name in ctx.valid_classes:
        slots = sv.class_induced_slots(cls_name)
        ctx.class_slots[cls_name] = {s.name for s in slots}
        ctx.required_slots[cls_name] = {s.name for s in slots if s.required}
        ctx.recommended_slots[cls_name] = {s.name for s in slots if s.recommended}
        # Check 2.5b: collect slot ranges that point to classes
        ctx.slot_ranges[cls_name] = {
            s.name: s.range for s in slots
            if s.range in ctx.valid_classes
        }
        # Class ancestry (self + all ancestors) for subclass checking
        ctx.class_ancestors[cls_name] = set(sv.class_ancestors(cls_name)) | {cls_name}

    # Check 2.7: resolve enum permissible values for static enums
    all_enums = sv.all_enums()
    enum_pvs: dict[str, frozenset[str] | None] = {}  # None = dynamic (skip)

    def _resolve_enum_pvs(enum_name: str) -> frozenset[str] | None:
        """Recursively resolve an enum's permissible values.

        Returns None if the enum (or any ancestor) has reachable_from
        (dynamic, cannot be validated locally).  Includes both PV key
        names and their ``meaning`` CURIEs (if present) so that YAML
        files using either form are accepted.
        """
        if enum_name in enum_pvs:
            return enum_pvs[enum_name]
        edef = all_enums.get(enum_name)
        if edef is None:
            enum_pvs[enum_name] = None
            return None
        # Dynamic enums cannot be validated locally
        if getattr(edef, "reachable_from", None):
            enum_pvs[enum_name] = None
            return None
        values: set[str] = set()
        if edef.permissible_values:
            values.update(edef.permissible_values.keys())
            # Also accept the meaning CURIE as a valid value
            for pv in edef.permissible_values.values():
                if getattr(pv, "meaning", None):
                    values.add(pv.meaning)
        # include is a list of AnonymousEnumExpression objects
        if edef.include:
            for inc_expr in edef.include:
                inc_pvs = getattr(inc_expr, "permissible_values", None)
                if isinstance(inc_pvs, dict):
                    values.update(inc_pvs.keys())
                    for pv in inc_pvs.values():
                        if getattr(pv, "meaning", None):
                            values.add(pv.meaning)
        if edef.inherits:
            for parent_name in edef.inherits:
                parent_pvs = _resolve_enum_pvs(parent_name)
                if parent_pvs is None:
                    # Parent is dynamic -> this enum is effectively dynamic
                    enum_pvs[enum_name] = None
                    return None
                values.update(parent_pvs)
        result = frozenset(values) if values else None
        enum_pvs[enum_name] = result
        return result

    enum_names = set(all_enums.keys())
    for enum_name in enum_names:
        _resolve_enum_pvs(enum_name)

    # linkml-map resolves an output value to its permissible-value KEY through the
    # target enum's title and aliases as well (utils/enum_index.py, after key and meaning), so
    # `value: ONESELF` is written as OMOP:45884467. It does so only for a closed enum -- one with
    # no reachable_from / matches / concepts / include / minus / inherits; on any other a value
    # passes through unchanged, so only a key or meaning is valid there. A title or alias shared
    # by two keys does not resolve (strict mode raises) and stays a 2.7 ERROR.
    def _enum_spellings(enum_name: str) -> frozenset[str]:
        edef = all_enums.get(enum_name)
        if edef is None or not edef.permissible_values or any(
                getattr(edef, s, None) for s in _LINKML_MAP_OPEN_ENUM_SLOTS):
            return frozenset()
        keys_by_spelling: dict[str, set[str]] = {}
        for key, pv in edef.permissible_values.items():
            for spelling in [getattr(pv, "title", None), *(getattr(pv, "aliases", None) or [])]:
                if spelling:
                    keys_by_spelling.setdefault(spelling, set()).add(key)
        return frozenset(s for s, keys in keys_by_spelling.items() if len(keys) == 1)

    # An enum linkml-map does not index (inherits, include, ...) still has static values when
    # they resolve. A unique title or alias among them is written out as text, not as its key:
    # the 2.7 message names the key to write instead.
    def _pv_items(enum_name: str, seen: frozenset = frozenset()) -> list[tuple[str, object]]:
        edef = all_enums.get(enum_name)
        if edef is None or enum_name in seen:
            return []
        items = list((edef.permissible_values or {}).items())
        for inc_expr in edef.include or []:
            inc_pvs = getattr(inc_expr, "permissible_values", None)
            if isinstance(inc_pvs, dict):
                items.extend(inc_pvs.items())
        for parent in edef.inherits or []:
            items.extend(_pv_items(parent, seen | {enum_name}))
        return items

    def _unresolved_spellings(enum_name: str) -> dict[str, str]:
        edef = all_enums.get(enum_name)
        reason = next((s for s in _LINKML_MAP_OPEN_ENUM_SLOTS if getattr(edef, s, None)), None)
        if edef is None or reason is None or enum_pvs.get(enum_name) is None:
            return {}
        keys_by_spelling: dict[tuple[str, str], set[str]] = {}
        for key, pv in _pv_items(enum_name):
            for kind, spellings in (("titles", [getattr(pv, "title", None)]),
                                    ("aliases", getattr(pv, "aliases", None) or [])):
                for spelling in spellings:
                    if spelling:
                        keys_by_spelling.setdefault((spelling, kind), set()).add(key)
        hints: dict[str, str] = {}
        for (spelling, kind), keys in sorted(keys_by_spelling.items()):
            if len(keys) == 1 and spelling not in hints:
                hints[spelling] = (f"linkml-map does not resolve {kind} on an {reason} enum; "
                                   f"write '{next(iter(keys))}'")
        return hints

    try:
        from linkml_map.utils.enum_index import enum_index as _linkml_map_enum_index
    except Exception:  # noqa: BLE001 - linkml-map may not import (Python 3.14)
        _linkml_map_enum_index = None

    for enum_name in enum_names:
        pvs = enum_pvs.get(enum_name)
        ctx.enum_values[enum_name] = None if pvs is None else pvs | _enum_spellings(enum_name)
        ctx.enum_raw_values[enum_name] = pvs
        ctx.enum_keys[enum_name] = frozenset(str(k) for k, _ in _pv_items(enum_name))
        keys_by_meaning: dict[str, set[str]] = {}
        for key, pv in _pv_items(enum_name):
            if getattr(pv, "meaning", None):
                keys_by_meaning.setdefault(str(pv.meaning), set()).add(str(key))
        ctx.enum_meaning_keys[enum_name] = {
            m: next(iter(k)) for m, k in keys_by_meaning.items() if len(k) == 1}
        if _linkml_map_enum_index is not None:
            ctx.enum_indexes[enum_name] = _linkml_map_enum_index(sv, enum_name)
        else:
            ctx.enum_indexes[enum_name] = _SpellingIndex.build(
                enum_name, all_enums.get(enum_name), _enum_spellings(enum_name))
        hints = _unresolved_spellings(enum_name)
        if hints:
            ctx.unresolved_spellings[enum_name] = hints

    # Map class.slot -> valid enum values (only for static enums with values)
    for cls_name in ctx.valid_classes:
        slots = sv.class_induced_slots(cls_name)
        for s in slots:
            if s.range in enum_names:
                ctx.slot_enums.setdefault(cls_name, {})[s.name] = s.range
                pvs = ctx.enum_values.get(s.range)
                if pvs is not None:
                    if cls_name not in ctx.slot_enum_values:
                        ctx.slot_enum_values[cls_name] = {}
                    ctx.slot_enum_values[cls_name][s.name] = pvs

    # Check 2.15: the identifier slot of each class whose records need one, as linkml-map
    # decides it (content_id.ContentIdSynthesizer.identifier_slot): none for an abstract
    # or mixin class.
    try:
        from linkml_map.transformer.content_id import ContentIdSynthesizer
        _identifier_slot = ContentIdSynthesizer(sv).identifier_slot
    except Exception:  # noqa: BLE001 - linkml-map may not import (Python 3.14); same rule
        def _identifier_slot(cls_name: str) -> str | None:
            cdef = sv.all_classes().get(cls_name)
            if cdef is None or cdef.abstract or cdef.mixin:
                return None
            slot = sv.get_identifier_slot(cls_name)
            return str(slot.name) if slot else None
    for cls_name in ctx.valid_classes:
        id_slot = _identifier_slot(cls_name)
        if id_slot:
            ctx.identifier_slots[cls_name] = id_slot

    # Check 2.6 scope: a slot takes a CURIE when its range is a uriorcurie/uri/curie type, or an
    # enum that is open (no static values: reachable_from, or inherits one) or whose values are
    # CURIEs. A free-text string slot is out of scope: `Questionnaire: self-report` in
    # associated_evidence is correct text, not a malformed CURIE.
    curie_types = {"uriorcurie", "uri", "curie"}
    all_types = sv.all_types()

    def _is_curie_type(name: str) -> bool:
        seen = set()
        while name and name not in seen:
            if name in curie_types:
                return True
            seen.add(name)
            tdef = all_types.get(name)
            name = getattr(tdef, "typeof", None) if tdef is not None else None
        return False

    def _enum_takes_curie(name: str) -> bool:
        pvs = enum_pvs.get(name)
        return pvs is None or any(_CURIE_PREFIX_RE.match(v) for v in pvs)

    ctx.curie_slots = {}
    for cls_name in ctx.valid_classes:
        ctx.curie_slots[cls_name] = {
            s.name for s in sv.class_induced_slots(cls_name)
            if (s.range in enum_names and _enum_takes_curie(s.range))
            or (s.range in all_types and _is_curie_type(s.range))
        }

    ctx.prefixes = frozenset(sv.schema.prefixes or {}) | HV_EXTRA_PREFIXES

    enum_count = sum(1 for v in enum_pvs.values() if v is not None)
    print(f"  Loaded {len(ctx.valid_classes)} classes, {enum_count} validatable enums")
    return ctx


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------

def find_yaml_files(base_dir: Path, cohort: str) -> list[Path]:
    """The spec files linkml-map reads for ``cohort`` (or every cohort): ``*.yaml`` and
    ``*.yml``, recursively (``_paths.spec_files``).

    A settings-only ``_`` file (``_ids.yaml``) is not a spec: 2.15 reads it
    (:func:`load_id_settings`). A ``_`` file that carries ``class_derivations`` is translated,
    so it is checked as a spec.
    """
    return spec_files(base_dir, cohort)
# ---------------------------------------------------------------------------

def check_top_level_keys(block: dict, block_idx: int, rel_path: str) -> list[Finding]:
    """Validate top-level TransformationSpecification keys."""
    findings = []
    for key in block:
        if key not in VALID_TRANSFORMATION_SPEC_KEYS:
            findings.append(Finding(
                rel_path, block_idx, "2.1", "CRITICAL",
                f"Unknown TransformationSpecification key '{key}'"
            ))
    return findings


def check_class_derivation_keys(
    class_def: dict, class_name: str, block_idx: int,
    rel_path: str, path_prefix: str
) -> list[Finding]:
    """Validate ClassDerivation-level keys."""
    findings = []
    for key in class_def:
        if key not in VALID_CLASS_DERIVATION_KEYS:
            findings.append(Finding(
                rel_path, block_idx, "2.1", "CRITICAL",
                f"Unknown ClassDerivation key '{key}' on {path_prefix}{class_name}"
            ))
    return findings


def check_slot_derivation_keys(
    slot_def: dict, slot_name: str, class_name: str,
    block_idx: int, rel_path: str, path_prefix: str
) -> list[Finding]:
    """Validate SlotDerivation-level keys."""
    findings = []
    for key in slot_def:
        if key not in VALID_SLOT_DERIVATION_KEYS:
            findings.append(Finding(
                rel_path, block_idx, "2.1", "CRITICAL",
                f"Unknown SlotDerivation key '{key}' on "
                f"{path_prefix}{class_name}.{slot_name}"
            ))
    return findings


# ---------------------------------------------------------------------------
# Check 2.6: CURIE format validation
# ---------------------------------------------------------------------------

def check_curie_value(
    value: str, class_name: str, slot_name: str,
    block_idx: int, rel_path: str, prefixes: frozenset[str] | None = None
) -> list[Finding]:
    """Check 2.6: Validate CURIE format for a static value.

    With ``prefixes`` (the schema's map plus HV_EXTRA_PREFIXES), an undeclared prefix is an
    ERROR."""
    findings = []
    if ":" not in value:
        return findings

    # Skip URLs
    if value.startswith("http"):
        return findings

    # Only validate strings that look like CURIEs: PREFIX:identifier
    if not _CURIE_PREFIX_RE.match(value):
        return findings

    parts = value.split(":", 1)
    prefix, identifier = parts[0].strip(), parts[1].strip()

    # Check for leading whitespace after the colon (e.g. "OMOP: 1234")
    if parts[1] != parts[1].lstrip():
        findings.append(Finding(
            rel_path, block_idx, "2.6", "HIGH",
            f"CURIE has space after colon: '{value}' on {class_name}.{slot_name}"
        ))
        return findings  # Don't double-report format issues

    if value != value.strip() or " " in identifier:
        findings.append(Finding(
            rel_path, block_idx, "2.6", "HIGH",
            f"CURIE has extra whitespace: '{value}' on {class_name}.{slot_name}"
        ))

    if prefixes is not None and prefix not in prefixes:
        findings.append(Finding(
            rel_path, block_idx, "2.6", "ERROR",
            f"Unknown CURIE prefix '{prefix}' in '{value}' on {class_name}.{slot_name}: not "
            f"declared in the pinned BDC-HM schema's prefixes or HV_EXTRA_PREFIXES"
        ))
        return findings

    if prefix in CURIE_RULES:
        pat, desc = CURIE_RULES[prefix]
        if not pat.match(identifier):
            findings.append(Finding(
                rel_path, block_idx, "2.6", "HIGH",
                f"Invalid {prefix} identifier '{identifier}' "
                f"(expected {desc}): '{value}' on {class_name}.{slot_name}"
            ))

    # Known-bad OMOP identifiers (common copy-paste errors)
    if prefix == "OMOP" and identifier == "380035630":
        findings.append(Finding(
            rel_path, block_idx, "2.6", "HIGH",
            f"Known OMOP typo: 380035630 has extra digit "
            f"(should be 38003563 Hispanic or 38003564 Not Hispanic): "
            f"'{value}' on {class_name}.{slot_name}"
        ))

    return findings


def check_curies_in_expr(
    expr: str, class_name: str, slot_name: str,
    block_idx: int, rel_path: str, prefixes: frozenset[str] | None = None
) -> list[Finding]:
    """Check 2.6: Extract and validate CURIEs embedded in expressions."""
    findings = []
    for match in _CURIE_IN_EXPR_RE.finditer(expr):
        curie = match.group(1)
        findings.extend(check_curie_value(
            curie, class_name, slot_name, block_idx, rel_path, prefixes
        ))
    return findings


# ---------------------------------------------------------------------------
# Check 2.7: Enum / Value Set Membership
# ---------------------------------------------------------------------------

def check_enum_membership(
    slot_def: dict, class_name: str, slot_name: str, block_idx: int, rel_path: str,
    path_prefix: str, judge: Callable[[str], str | None],
) -> list[Finding]:
    """Check 2.7: Validate that assigned values are valid enum members.

    Checks four assignment forms:
      1. value: "STATIC_VALUE"
      2. value_mappings: {source_code: "TARGET_VALUE", ...}
      3. value_if_missing / value_if_unmapped: "TARGET_VALUE"
      4. expr: "case((..., 'VALUE1'), (..., 'VALUE2'))", a conditional
         "'VALUE1' if ... else 'VALUE2'", or a bare constant "'VALUE1'"

    ``judge`` returns None for a value linkml-map writes as a valid member, else the message
    tail that says why not (:func:`_enum_judge`).

    One finding per written spelling: a target that several source codes map to is one defect
    with one fix. The message names the first form that writes it; the source codes (and any
    further form) go through ``_known_issues.with_example``, so adding or removing a code that
    maps to the same target does not re-key the finding.

    The string ``None`` in ``value``, a mapping target or a fallback is rule 2.14's, which sees
    every slot; reporting it here too would count one defect twice. A ``case()`` arm that
    returns ``'None'``, ``'null'`` or ``''`` writes that string, so it is checked like any other.
    """
    findings: list[Finding] = []
    fqname = f"{path_prefix}{class_name}.{slot_name}"
    # spelling -> (first form that writes it, source codes, further forms)
    written: dict[str, tuple[str, list[str], list[str]]] = {}

    def _add(form: str, val: str, source=None) -> None:
        first, sources, forms = written.setdefault(val, (form, [], []))
        if source is not None:
            sources.append(f"'{source}'")
        elif form != first and form not in forms:
            forms.append(form)

    # 1. Static value
    value = slot_def.get("value")
    if isinstance(value, str) and value and value != "None":
        _add("Value", value)

    # 2. value_mappings targets
    vm = slot_def.get("value_mappings")
    if isinstance(vm, dict):
        for source_key, target_val in vm.items():
            if not isinstance(target_val, str) or target_val == "None":
                continue
            _add("value_mappings target", target_val, source_key)

    # 3. Fallbacks: linkml-map writes them into the slot like a mapping target.
    for key in ("value_if_missing", "value_if_unmapped"):
        fallback = slot_def.get(key)
        if isinstance(fallback, str) and fallback and fallback != "None":
            _add(key, fallback)

    # 4. Expression results: element [1] of each case() arm, both branches of a conditional
    # and a bare constant, read from the parse tree, so a membership tuple such as
    # `in ("1", "2")` or a comparison operand is never taken for a result.
    expr = slot_def.get("expr")
    if isinstance(expr, str):
        if "case(" in expr:
            for result_val in _expr.case_result_literals(expr) or []:
                _add("case() result", result_val)
        for result_val in _returned_literals(_expr.parse(expr)):
            _add("expr result", result_val)

    for val, (form, sources, forms) in written.items():
        tail = judge(val)
        if tail is None:
            continue
        example = "; ".join(
            ([f"from source {', '.join(sources)}"] if sources else [])
            + ([f"also {', '.join(forms)}"] if forms else []))
        findings.append(Finding(
            rel_path, block_idx, "2.7", "ERROR", _known_issues.with_example(
                f"{form} '{val}' is not a valid member of the enum for {fqname}{tail}",
                example)))
    return findings


def _returned_literals(node) -> list[str]:
    """The string constants an expression returns as its whole value: the expression itself, or
    either branch of a conditional (``'A' if ... else 'B'``), recursively. A ``case()`` arm is
    :func:`_expr.case_result_literals`'s; the test of a conditional is never a result."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _returned_literals(node.body) + _returned_literals(node.orelse)
    return []


def _enum_judge(ctx: ValidationContext, class_name: str, slot_name: str, override
                ) -> tuple[str, Callable[[str], str | None]] | None:
    """``(slot label, judge)`` for rule 2.7 on one slot, or None when nothing the slot is given
    can be judged.

    linkml-map resolves an output value through the index of the spec's ``range:`` when
    one is set, else of the schema slot's range (``transformer._target_enum_index``): a closed
    enum's index turns a key, meaning, title or alias into its key, and a value it cannot
    resolve raises in strict mode; any other range, an open enum or a non-enum, writes the value
    unchanged. BDC-HM validates the record against the SCHEMA slot's range:

    - a ``range:`` naming a closed enum is judged with that enum's index whatever the schema
      slot is (a string, a dynamic enum): a value it does not resolve is an ERROR;
    - the resolved key must also be a key of the schema slot's enum when that enum has static
      values; a string or dynamic schema range takes any key;
    - a value written unchanged must be a KEY of the schema slot's static enum: linkml-map
      writes a meaning, title or alias as that text, which is not a permissible value.
    """
    schema_enum = ctx.slot_enums.get(class_name, {}).get(slot_name)
    raw_values = ctx.enum_raw_values.get(schema_enum) if schema_enum else None
    shown = ctx.slot_enum_values.get(class_name, {}).get(slot_name)
    static = schema_enum is not None and raw_values is not None and shown is not None
    schema_keys = ctx.enum_keys.get(schema_enum, frozenset()) if static else None
    has_override = isinstance(override, str) and bool(override)
    range_name = override if has_override else schema_enum
    index = ctx.enum_indexes.get(range_name) if range_name else None
    if not static and index is None:
        # the value is written unchanged into a slot with no static enum to hold it against
        return None
    hints = {} if has_override else ctx.unresolved_spellings.get(schema_enum, {})
    label = f"{slot_name} (range {override})" if has_override else slot_name
    valid = f" (valid: {_format_pvs(shown)})" if shown is not None else ""
    valid_keys = f" (valid: {_format_pvs(schema_keys)})" if schema_keys else ""
    meaning_keys = ctx.enum_meaning_keys.get(schema_enum, {}) if static else {}

    def judge(val: str) -> str | None:
        if index is None:
            # written unchanged: only a key of the schema enum is a permissible value
            if val in schema_keys:
                return None
            if val in hints:
                return f": {hints[val]}"
            if has_override:
                kind = ("not a closed enum" if override in ctx.enum_indexes
                        else "not an enum")
                why = f"the spec's range {override} is {kind}, so linkml-map writes the value unchanged"
            else:
                why = None
            key = meaning_keys.get(val)
            if key is not None:
                written = (f"linkml-map writes '{val}' unchanged, a meaning of {schema_enum} "
                           f"and not one of its keys; write '{key}'")
                return f": {why}; {written}" if why else f": {written}"
            return f": {why}{valid_keys}" if why else valid_keys
        key, problem = index.resolve(val)
        if key is None:
            if has_override:
                return (f": it does not resolve in {override}, the spec's range for the slot "
                        f"({problem}); strict linkml-map raises")
            if "more than one" in (problem or ""):
                return f": {problem}"
            return valid
        if schema_keys is None or key in schema_keys:
            return None
        return (f": linkml-map writes '{key}' (resolved in the spec's range {override}), which "
                f"is not a key of {schema_enum}{valid}")

    return label, judge


def _format_pvs(pvs: frozenset[str], max_show: int = 8) -> str:
    """Format permissible values for display, truncating if too many."""
    sorted_pvs = sorted(pvs)
    if len(sorted_pvs) <= max_show:
        return ", ".join(sorted_pvs)
    return ", ".join(sorted_pvs[:max_show]) + f", ... ({len(pvs)} total)"


# ---------------------------------------------------------------------------
# Check 2.15: identifier slot neither derived nor minted
# ---------------------------------------------------------------------------

# dm-bip maps a cohort with `linkml-map map-data -T <study folder>/`, which merges every YAML
# file under the directory into one specification (linkml_map.utils.spec_merge): `mint_ids` is
# the first one set (fragments must agree) and `class_defaults` the union by class name. The
# cohort's `_ids.yaml` holds those settings; any spec block may set them too.
ID_SETTINGS_FILE = "_ids.yaml"
_ID_SETTING_KEYS = ("mint_ids", "class_defaults")
_CLASS_DEFAULT_KEYS = frozenset({"name", "mint_ids"})
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _mints_ids(spec_mint_ids, default_mint_ids, class_mint_ids) -> bool:
    """linkml-map's precedence (content_id.mints_ids): the class derivation's own
    mint_ids, then its target class's class_defaults entry, then the specification's; off when
    none is set."""
    try:
        from linkml_map.transformer.content_id import mints_ids
    except Exception:  # noqa: BLE001 - linkml-map may not import (Python 3.14); same rule
        for setting in (class_mint_ids, default_mint_ids, spec_mint_ids):
            if setting is not None:
                return setting
        return False
    return mints_ids(spec_mint_ids, default_mint_ids, class_mint_ids)


def _merge_id_settings(fragments: list[dict]) -> dict:
    """The merged ``mint_ids`` / ``class_defaults`` of a cohort's fragments, merged by
    linkml-map's own ``merge_spec_dicts``; raises ValueError on a conflict, as it does."""
    try:
        from linkml_map.utils.spec_merge import merge_spec_dicts
    except Exception:  # noqa: BLE001 - linkml-map may not import (Python 3.14); same rule
        merged: dict = {}
        defaults: dict = {}
        for frag in fragments:
            for name, body in (frag.get("class_defaults") or {}).items():
                if name in defaults and defaults[name] != body:
                    raise ValueError(f"Conflicting class_defaults for '{name}'")
                defaults[name] = body
            value = frag.get("mint_ids")
            if value is not None and "mint_ids" in merged and merged["mint_ids"] != value:
                raise ValueError(f"Conflicting values for 'mint_ids' across spec files: "
                                 f"{merged['mint_ids']!r} and {value!r}")
            if value is not None:
                merged.setdefault("mint_ids", value)
        if defaults:
            merged["class_defaults"] = defaults
        return merged
    return merge_spec_dicts(fragments) if fragments else {}


@dataclass
class IdSettings:
    """The specification-level id settings one cohort's blocks are mapped with."""
    cohort_dir: Path
    spec_mint_ids: bool | None = None
    class_defaults: dict[str, bool | None] = field(default_factory=dict)
    # False when a setting could not be read (a file that does not parse, a conflict, a
    # non-boolean value): the cohort-level ERROR stands and no block is judged on a guess.
    known: bool = True
    ids_file: str = "present"  # "present" | "absent" | "unparseable"
    needs_minting: bool = False  # some class derivation has an identifier it does not derive
    findings: list[Finding] = field(default_factory=list)


def cohort_dir_of(path: Path) -> Path | None:
    """The study folder ``path`` sits in (``_paths.cohort_of_path``), or None."""
    cohort = cohort_of_path(path)
    if cohort is None:
        return None
    return next((d for d in Path(path).parents if d.name == study_dir_name(cohort)), None)


def load_id_settings(cohort_dir: Path, valid_classes: set[str]) -> IdSettings:
    """Read the id settings of every YAML file under ``cohort_dir``, as dm-bip merges them.

    Records a cohort-level 2.15 ERROR for a ``_``-prefixed file that does not parse, a
    ``class_defaults`` entry that is not a BDC-HM class, a ``mint_ids`` that is not a boolean,
    or fragments that conflict. A spec file that does not parse is 2.0's.
    """
    st = IdSettings(cohort_dir)
    cohort_path = cohort_dir.as_posix()
    files = spec_files(cohort_dir, specs_only=False)
    ids_path = cohort_dir / ID_SETTINGS_FILE
    if ids_path not in files:
        st.ids_file = "absent"

    def bad(file: Path, idx: int, message: str, unrun: bool = False) -> None:
        st.known = False
        config = file.name.startswith("_")
        f = Finding(cohort_path if config else file.as_posix(), -1 if config else idx, "2.15",
                    "ERROR", f"{file.relative_to(cohort_dir).as_posix()}: {message}" if config
                    else message)
        st.findings.append(_known_issues.mark_unrun(f) if unrun else f)

    fragments: list[dict] = []
    for file in files:
        try:
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            if file.name.startswith("_"):
                if file == ids_path:
                    st.ids_file = "unparseable"
                bad(file, 0, f"could not be read ({exc}); dm-bip merges it with every spec of "
                             f"the cohort, so its settings were not checked", unrun=True)
            continue
        # A setting is a mapping key, so a file that never spells one sets none.
        if not file.name.startswith("_") and not any(k in text for k in _ID_SETTING_KEYS):
            continue
        try:
            data = yaml.load(text, Loader=_YAML_LOADER)
        except yaml.YAMLError as exc:
            if file.name.startswith("_"):
                if file == ids_path:
                    st.ids_file = "unparseable"
                bad(file, 0, f"does not parse ({type(exc).__name__}); dm-bip merges it with "
                             f"every spec of the cohort, so its settings were not checked",
                    unrun=True)
            continue
        for idx, block in enumerate(data if isinstance(data, list) else [data]):
            if not isinstance(block, dict):
                continue
            frag = {k: block[k] for k in _ID_SETTING_KEYS if block.get(k) is not None}
            if not frag:
                continue
            mint = frag.get("mint_ids")
            if mint is not None and not isinstance(mint, bool):
                bad(file, idx, f"mint_ids is {mint!r}, not true or false")
                continue
            defaults = frag.get("class_defaults")
            if defaults is not None and not isinstance(defaults, dict):
                bad(file, idx, f"class_defaults is a {type(defaults).__name__}, not a mapping of "
                               f"class name to settings (linkml-map's merge drops it)")
                continue
            for name, body in (defaults or {}).items():
                if name not in valid_classes:
                    bad(file, idx, f"class_defaults names '{name}', which is not a BDC-HM "
                                   f"class: its setting reaches no class derivation")
                if isinstance(body, dict):
                    extra = sorted(set(body) - _CLASS_DEFAULT_KEYS, key=str)
                    if extra:
                        bad(file, idx, f"class_defaults '{name}' has unknown key(s) "
                                       f"{', '.join(map(repr, extra))} (valid: mint_ids)")
                    value = body.get("mint_ids")
                    if value is not None and not isinstance(value, bool):
                        bad(file, idx, f"class_defaults '{name}' mint_ids is {value!r}, not "
                                       f"true or false")
                elif body is not None and not isinstance(body, bool):
                    bad(file, idx, f"class_defaults '{name}' is {body!r}, not true, false or "
                                   f"a mapping with mint_ids")
            fragments.append(frag)
    if not st.known:
        return st
    try:
        merged = _merge_id_settings(fragments)
    except ValueError as exc:
        bad(ids_path, 0, f"the cohort's mint_ids settings conflict across files: {exc}")
        return st
    st.spec_mint_ids = merged.get("mint_ids")
    st.class_defaults = {
        name: body if body is None or isinstance(body, bool) else body.get("mint_ids")
        for name, body in (merged.get("class_defaults") or {}).items()}
    return st


def check_identifier(
    class_name: str, class_def: dict, block_idx: int, rel_path: str,
    ctx: ValidationContext, st: IdSettings, path_prefix: str = ""
) -> list[Finding]:
    """Check 2.15 on one class derivation: its target class's identifier slot must be derived
    or minted. linkml-map checks every class derivation of an entity, nested ones too,
    before it writes anything (cli._require_identifiers), so one gap fails the whole entity."""
    id_slot = ctx.identifier_slots.get(class_name)
    sds = class_def.get("slot_derivations")
    if not id_slot or (isinstance(sds, dict) and id_slot in sds):
        return []
    where = f"{path_prefix}{class_name}"
    own = class_def.get("mint_ids")
    default = st.class_defaults.get(class_name)
    entity = path_prefix.split(".", 1)[0] if path_prefix else class_name
    refused = (f"{where} does not derive its identifier slot '{id_slot}' and does not mint one "
               f"({{decided}}): linkml-map refuses to map {entity} for the cohort, so it "
               f"produces no records -- derive '{id_slot}', or {{fix}}")
    # A derivation's own boolean mint_ids outranks class_defaults and the specification's
    # (content_id.mints_ids), so it decides alone, even when the cohort's settings could not be
    # read. needs_minting drives the cohort's "no _ids.yaml" ERROR.
    if isinstance(own, bool):
        if own:
            return []
        st.needs_minting = True
        return [Finding(rel_path, block_idx, "2.15", "ERROR", refused.format(
            decided="its own mint_ids is false", fix="set its own mint_ids true"))]
    # Settings that could not be read count as not minting, so the cohort-level ERROR stands.
    if own is None and st.known and _mints_ids(st.spec_mint_ids, default, own):
        return []
    st.needs_minting = True
    if own is not None:
        return [Finding(rel_path, block_idx, "2.15", "ERROR",
                        f"{where} mint_ids is {own!r}, not true or false")]
    if not st.known:
        return []
    decided = (f"class_defaults '{class_name}' sets mint_ids false" if default is not None
               else "the specification's mint_ids is false" if st.spec_mint_ids is not None
               else "no mint_ids is set")
    return [Finding(rel_path, block_idx, "2.15", "ERROR", refused.format(
        decided=decided,
        fix=f"set mint_ids true for {class_name} in the cohort's {ID_SETTINGS_FILE}"))]


# ---------------------------------------------------------------------------
# Checks 2.2, 2.3, 2.4, 2.5, 2.6, 2.7 -- recursive class_derivations walk
# ---------------------------------------------------------------------------

def validate_class_derivations(
    class_derivs: dict, block_idx: int, rel_path: str,
    ctx: ValidationContext, path_prefix: str = "",
    id_settings: IdSettings | None = None
) -> list[Finding]:
    """Recursively validate class_derivations at any nesting level.

    Covers checks 2.1 (keys), 2.2 (slot names), 2.3 (class names),
    2.4 (required/recommended), 2.5 (object_derivation structure),
    2.6 (CURIEs).

    NOTE: PHV/PHT accession format (Phase 3, check 3.1) and expression
    syntax (Phase 1, check 1.1) are NOT performed here.
    """
    findings: list[Finding] = []

    # linkml-map loads class_derivations as a mapping or as a list; a list item it cannot read
    # is reported, never skipped silently
    if isinstance(class_derivs, dict):
        items = []
        for class_name, class_def in class_derivs.items():
            if class_def is None or isinstance(class_def, dict):
                # a null body loads as a class with no slots, so it is checked like one
                items.append((class_name, class_def or {}))
            else:
                findings.append(Finding(
                    rel_path, block_idx, "2.5", "ERROR",
                    f"{path_prefix}{class_name} class derivation body is "
                    f"{type(class_def).__name__}, expected a mapping: linkml-map fails to load "
                    f"the cohort"))
    elif isinstance(class_derivs, list):
        for cd_idx, cd in enumerate(class_derivs):
            if not isinstance(cd, dict) or classify_derivation_item(cd)[0] is None:
                findings.append(Finding(
                    rel_path, block_idx, "2.5", "ERROR",
                    f"{path_prefix}class_derivations item {cd_idx} is not a recognized "
                    f"derivation: expected `- name: X` or a single class-keyed mapping "
                    f"`- X: {{...}}`"))
        items = list(iter_class_derivations(class_derivs))
    else:
        return findings

    for class_name, class_def in items:
        # -- Check 2.3: BDCHM class name --
        if class_name not in ctx.valid_classes:
            findings.append(Finding(
                rel_path, block_idx, "2.3", "ERROR",
                f"Unknown BDCHM class '{path_prefix}{class_name}'"
            ))

        if not isinstance(class_def, dict):
            continue

        # -- Check 2.1: ClassDerivation keys --
        findings.extend(check_class_derivation_keys(
            class_def, class_name, block_idx, rel_path, path_prefix
        ))

        # -- Check 2.15: identifier derived or minted --
        if id_settings is not None:
            findings.extend(check_identifier(
                class_name, class_def, block_idx, rel_path, ctx, id_settings, path_prefix))

        # -- Slot derivations --
        slot_derivs = class_def.get("slot_derivations")
        if not isinstance(slot_derivs, dict):
            if "slot_derivations" in class_def and slot_derivs is None:
                # linkml-map calls .items() on it while normalizing the spec
                # (normalize_transform_spec), so no spec of the cohort loads
                findings.append(Finding(
                    rel_path, block_idx, "2.4", "ERROR",
                    f"{path_prefix}{class_name} slot_derivations is null: linkml-map fails to "
                    f"load the cohort; list the slots or delete the key"))
            elif isinstance(slot_derivs, list):
                findings.append(Finding(
                    rel_path, block_idx, "2.4", "ERROR",
                    f"{path_prefix}{class_name} slot_derivations is a list: HV-Lint reads only "
                    f"the mapping form `slot_name: {{...}}`, so none of these slots is checked; "
                    f"write it as a mapping"))
            elif slot_derivs is not None:
                # Key exists but wrong type -- structural error
                findings.append(Finding(
                    rel_path, block_idx, "2.4", "ERROR",
                    f"{path_prefix}{class_name} slot_derivations is "
                    f"{type(slot_derivs).__name__}, expected mapping"
                ))
            elif class_name in ctx.class_slots:
                # Check 2.4: Missing slot_derivations entirely
                findings.append(Finding(
                    rel_path, block_idx, "2.4", "WARNING",
                    f"{path_prefix}{class_name} has no slot_derivations"
                ))
            # Still check required/recommended slots (all will be missing)
            slot_derivs = {}

        present_slots = set(slot_derivs.keys())

        for slot_name, slot_def in slot_derivs.items():
            # -- Check 2.2: BDCHM slot name --
            if class_name in ctx.class_slots:
                if slot_name not in ctx.class_slots[class_name]:
                    findings.append(Finding(
                        rel_path, block_idx, "2.2", "ERROR",
                        f"Slot '{slot_name}' is not valid for "
                        f"{path_prefix}{class_name}"
                    ))

            if slot_def is None:
                # linkml-map loads a null body as a slot with no source; 2.12 reports it on a
                # required slot, and the rules below see an empty derivation
                slot_def = {}
            elif not isinstance(slot_def, dict):
                findings.append(Finding(
                    rel_path, block_idx, "2.4", "ERROR",
                    f"{path_prefix}{class_name}.{slot_name} slot derivation is "
                    f"{type(slot_def).__name__}, expected a mapping: linkml-map fails to load "
                    f"the cohort"))
                continue

            # -- Check 2.1: SlotDerivation keys --
            findings.extend(check_slot_derivation_keys(
                slot_def, slot_name, class_name,
                block_idx, rel_path, path_prefix
            ))

            # -- Check 2.6: CURIE format on value, expr and value_mappings targets, on a slot
            # whose range takes a CURIE. A mapping target is how a coded variable reaches a
            # concept slot, so it is checked like a static value. Nested derivations are reached
            # by this function's own recursion below.
            if ctx.takes_curie(class_name, slot_name):
                prefixes = ctx.prefixes or None
                value = slot_def.get("value")
                if isinstance(value, str):
                    findings.extend(check_curie_value(
                        value, class_name, slot_name, block_idx, rel_path, prefixes))
                expr = slot_def.get("expr")
                if isinstance(expr, str):
                    findings.extend(check_curies_in_expr(
                        expr, class_name, slot_name, block_idx, rel_path, prefixes))
                vm_targets = slot_def.get("value_mappings")
                if isinstance(vm_targets, dict):
                    for target in vm_targets.values():
                        if isinstance(target, str):
                            findings.extend(check_curie_value(
                                target, class_name, slot_name, block_idx, rel_path, prefixes))

            # -- Check 2.14: bare None as a written value --
            # YAML reads `None` (bare or quoted) as the string "None", and linkml-map
            # writes it as such from a mapping target, `value`, `value_if_missing` or
            # `value_if_unmapped`. YAML null (`null`, `~`) writes no string, so it is not 2.14's.
            vm = slot_def.get("value_mappings")
            if isinstance(vm, dict):
                for src_key, target in vm.items():
                    if target == "None":
                        findings.append(Finding(
                            rel_path, block_idx, "2.14", "ERROR",
                            f"value_mappings '{src_key}' -> None on "
                            f"{path_prefix}{class_name}.{slot_name}: linkml-map writes the "
                            f"string 'None'; map the code to the value it means, or delete the "
                            f"entry only if the code means missing (an unmapped code emits null, "
                            f"and 3.9 reports the rows when the code carried meaning)"
                        ))
            for key, advice in _BARE_NONE_ADVICE.items():
                if slot_def.get(key) == "None":
                    findings.append(Finding(
                        rel_path, block_idx, "2.14", "ERROR",
                        f"{key}: None on {path_prefix}{class_name}.{slot_name}: linkml-map "
                        f"writes the string 'None'; {advice}"))

            # -- Check 2.7: Enum / value set membership (the value linkml-map writes, against
            # the schema slot's enum; a spec-level `range:` changes only how it resolves) --
            judged = _enum_judge(ctx, class_name, slot_name, slot_def.get("range"))
            if judged is not None:
                label, judge = judged
                findings.extend(check_enum_membership(
                    slot_def, class_name, label, block_idx, rel_path, path_prefix, judge))
            else:
                # A case() arm returning 'None' writes that string. Where 2.7 runs it reports
                # the arm as a non-member, so 2.14 reports it only where 2.7 does not.
                expr = slot_def.get("expr")
                if (isinstance(expr, str) and "case(" in expr
                        and "None" in (_expr.case_result_literals(expr) or [])):
                    findings.append(Finding(
                        rel_path, block_idx, "2.14", "ERROR",
                        f"case() result 'None' on {path_prefix}{class_name}.{slot_name}: "
                        f"linkml-map writes the string 'None'; return None unquoted so the arm "
                        f"emits null"))

            # -- Check 2.5: object_derivation structure --
            obj_derivs = slot_def.get("object_derivations")
            if obj_derivs is not None:
                if not isinstance(obj_derivs, list):
                    findings.append(Finding(
                        rel_path, block_idx, "2.5", "ERROR",
                        f"object_derivations must be a list on "
                        f"{path_prefix}{class_name}.{slot_name}"
                    ))
                else:
                    for od_idx, od in enumerate(obj_derivs):
                        if not isinstance(od, dict):
                            findings.append(Finding(
                                rel_path, block_idx, "2.5", "ERROR",
                                f"object_derivation item {od_idx} is not a dict "
                                f"on {path_prefix}{class_name}.{slot_name}"
                            ))
                            continue
                        if "class_derivations" not in od:
                            findings.append(Finding(
                                rel_path, block_idx, "2.5", "ERROR",
                                f"object_derivation item {od_idx} missing "
                                f"'class_derivations' on "
                                f"{path_prefix}{class_name}.{slot_name}"
                            ))
                            continue
                        # -- Check 2.5b: nested class matches slot range --
                        expected_range = ctx.slot_ranges.get(
                            class_name, {}
                        ).get(slot_name)
                        if expected_range:
                            nested_cd = od["class_derivations"]
                            for nested_cls, _ in iter_class_derivations(nested_cd):
                                # Accept the exact range or any subclass
                                ancestors = ctx.class_ancestors.get(
                                    nested_cls, set()
                                )
                                if expected_range not in ancestors:
                                    findings.append(Finding(
                                        rel_path, block_idx, "2.5b",
                                        "ERROR",
                                        f"Nested class '{nested_cls}' in "
                                        f"{path_prefix}{class_name}."
                                        f"{slot_name} does not match "
                                        f"expected range '{expected_range}'"
                                    ))

                        # Recurse into nested class_derivations
                        nested_path = f"{path_prefix}{class_name}.{slot_name}."
                        findings.extend(validate_class_derivations(
                            od["class_derivations"], block_idx, rel_path,
                            ctx, nested_path, id_settings
                        ))

            # -- Check 2.5: nested class_derivations structure --
            # linkml-map loads a slot's class_derivations as a list of `- name: X` / `- X: {...}`
            # items or as a mapping `{X: {...}}`. A mapping entry's body must be a mapping: a null
            # one loads at the top level but not here (_normalize_slot_class_derivations).
            slot_cds = slot_def.get("class_derivations")
            if slot_cds is not None:
                where = f"{path_prefix}{class_name}.{slot_name}"
                nested_path = f"{where}."
                nested: list[tuple[str, dict]] = []
                if isinstance(slot_cds, dict):
                    for nested_cls, nested_spec in slot_cds.items():
                        if isinstance(nested_spec, dict):
                            nested.append((nested_cls, nested_spec))
                        else:
                            findings.append(Finding(
                                rel_path, block_idx, "2.5", "ERROR",
                                f"class_derivations entry '{nested_cls}' on {where} is "
                                f"{type(nested_spec).__name__}, expected a mapping: linkml-map "
                                f"fails to load the cohort"))
                elif isinstance(slot_cds, list):
                    for cd_idx, cd in enumerate(slot_cds):
                        if not isinstance(cd, dict):
                            findings.append(Finding(
                                rel_path, block_idx, "2.5", "ERROR",
                                f"class_derivation item {cd_idx} is not a dict on {where}"))
                            continue
                        nested_cls, nested_spec = classify_derivation_item(cd)
                        if nested_cls is None:
                            # falling through would skip both 2.5b and the recursion unseen
                            body = next(iter(cd.values())) if len(cd) == 1 else None
                            got = (f"class body is {type(body).__name__}, expected a mapping"
                                   if len(cd) == 1 else f"got keys {sorted(cd)}")
                            findings.append(Finding(
                                rel_path, block_idx, "2.5", "ERROR",
                                f"class_derivation item {cd_idx} on {where} is not a "
                                f"recognized derivation: expected `- name: X` or a single "
                                f"class-keyed mapping `- X: {{...}}`, {got}"))
                            continue
                        nested.append((nested_cls, nested_spec))
                else:
                    findings.append(Finding(
                        rel_path, block_idx, "2.5", "ERROR",
                        f"class_derivations on {where} is {type(slot_cds).__name__}, "
                        f"expected a list or a mapping"))
                expected_range = ctx.slot_ranges.get(class_name, {}).get(slot_name)
                for nested_cls, nested_spec in nested:
                    # -- Check 2.5b: nested class matches slot range (or a subclass of it) --
                    if expected_range and expected_range not in ctx.class_ancestors.get(
                            nested_cls, set()):
                        findings.append(Finding(
                            rel_path, block_idx, "2.5b", "ERROR",
                            f"Nested class '{nested_cls}' in {where} does not match expected "
                            f"range '{expected_range}'"))
                    # Recurse per entry: a slot may hold several derivations of the same class
                    # (several MeasurementObservation under `observations`), which one
                    # name-keyed mapping would collapse.
                    findings.extend(validate_class_derivations(
                        {nested_cls: nested_spec}, block_idx, rel_path,
                        ctx, nested_path, id_settings))

        # -- Check 2.4: Required/recommended slots --
        if class_name in ctx.required_slots:
            for req_slot in ctx.required_slots[class_name]:
                # `id` is 2.15's: it is derived, or minted under the cohort's _ids.yaml
                # settings (`mint_ids`, linkml-map; #873).
                if req_slot == "id":
                    continue
                if req_slot not in present_slots:
                    findings.append(Finding(
                        rel_path, block_idx, "2.4", "ERROR",
                        f"{path_prefix}{class_name} missing required slot "
                        f"'{req_slot}'"
                    ))
                # Presence is not population, and that half is 2.12's: it evaluates the block's
                # filter_rows with its derivations, so a case() with no (True, ...) arm behind a
                # filter that admits only matched rows is not flagged. A structural test here
                # cannot see the filter and would contradict 2.12 on correct blocks.
        if class_name in ctx.recommended_slots:
            for rec_slot in ctx.recommended_slots[class_name]:
                if rec_slot not in present_slots:
                    findings.append(Finding(
                        rel_path, block_idx, "2.4", "INFO",
                        f"{path_prefix}{class_name} missing recommended slot "
                        f"'{rec_slot}'"
                    ))

        # -- Check 2.12: required slot that can come out null on an emitted row --
        # Run once per block, from its own class; find_issues walks the nested
        # derivations itself because it has to evaluate them on the same row.
        if not path_prefix and _load_find_issues() is not None:
            for issue in find_issues(class_name, class_def, ctx.required_slots):
                findings.append(Finding(rel_path, block_idx, "2.12", *_required_null_message(
                    class_name, issue)))

        # -- Check 2.10: Unconditional age_at_condition_start on binary Condition --
        if class_name == "Condition" and not path_prefix:
            age_slot = slot_derivs.get("age_at_condition_start") if slot_derivs else None
            cs_slot = slot_derivs.get("condition_status") if slot_derivs else None
            if isinstance(age_slot, dict) and isinstance(cs_slot, dict):
                cs_vm = cs_slot.get("value_mappings")
                has_absent = False
                if isinstance(cs_vm, dict):
                    has_absent = any(
                        v in ("ABSENT", "Condition.ABSENT")
                        for v in cs_vm.values()
                    )
                if has_absent:
                    # Block maps both PRESENT and ABSENT -- age should be guarded
                    age_expr = age_slot.get("expr", "")
                    age_pf = age_slot.get("populated_from", "")
                    age_source = age_expr or age_pf
                    status_phv = cs_slot.get("populated_from")
                    absent = [k for k, v in cs_vm.items() if v in ("ABSENT", "Condition.ABSENT")]
                    present = [k for k, v in cs_vm.items()
                               if v in ("PRESENT", "HISTORICAL", "Condition.PRESENT")]
                    guarded = (isinstance(age_expr, str) and isinstance(status_phv, str)
                               and _expr.guarded_by(age_expr, status_phv, absent, present))
                    if age_source and "case(" not in str(age_source) and not guarded:
                        findings.append(Finding(
                            rel_path, block_idx, "2.10", "WARNING",
                            f"{path_prefix}Condition.age_at_condition_start "
                            f"is unconditional but condition_status maps "
                            f"ABSENT rows -- age should use case() to return "
                            f"None for ABSENT"
                        ))

        # 2.11 (PRESENT without ABSENT) is not checked: it recommended mapping a follow-up's
        # "No" to ABSENT, the defect 3.18 rejects, and an observed code a block drops is 3.9's,
        # which weighs it by rows and skips follow-up questions.

    return findings


# Rule 2.14's advice for the string "None" in a key other than a value_mappings target.
_BARE_NONE_ADVICE = {
    "value": "write the value the slot means, or delete the slot derivation",
    "value_if_missing": "write the value a missing answer means, or delete the key so a "
                        "missing answer emits null",
    "value_if_unmapped": "write the value an unmapped code means, or delete the key so an "
                         "unmapped code emits null",
}

# A cast of a source value that is not a number raises in linkml-map: `float('Z')`.
_CAST_RE = re.compile(r"\b(?:float|int)\s*\(")
_CAST_HINT = ("use linkml-map's null-safe arithmetic ({x} * k, or 0 + {a} + {b}) and filter "
              "non-numeric rows")


def _required_null_message(class_name: str, issue) -> tuple[str, str]:
    """``(severity, message)`` of one 2.12 issue.

    The invented example row depends on search order, so it goes through
    ``_known_issues.with_example`` and stays out of the fingerprint; the exception text and
    the advice are part of the finding.
    """
    shown = ", ".join(
        f"{k}={'blank' if v is None else repr(v)}"
        for k, v in sorted(issue.example, key=lambda kv: (kv[1] == "K1", kv[0]))[:4]
    )
    example = f"e.g. {shown}" if shown else ""
    where = f"{issue.path}{issue.class_name}.{issue.slot}"
    if issue.kind == "null" and not issue.path:
        return "ERROR", _known_issues.with_example(
            f"{where} is required but comes out null for a row the block emits -- add a "
            f"filter_rows that keeps only rows that give a value, or a value_if_missing / "
            f"value_if_unmapped fallback", example)
    if issue.kind == "null":
        return "ERROR", _known_issues.with_example(
            f"{where} is required but comes out null in a nested object that is still emitted "
            f"-- derive its other slots from the same condition so the object is dropped "
            f"whole, or give the slot a fallback", example)
    if issue.kind == "raises":
        # raising on a value the spec itself names (or a blank) is a definite row error; on
        # an invented stray value it is a risk
        core = (f"{where} raises on a row"
                f"{'' if issue.slot == 'filter_rows' else ' the block emits'}: {issue.detail}")
        if issue.stray_only and _CAST_RE.search(getattr(issue, "expr", "") or ""):
            core += f" -- {_CAST_HINT}"
        return ("WARNING" if issue.stray_only else "ERROR"), _known_issues.with_example(
            core, example)
    # an unchecked block must not pass the gate unnoticed
    return "ERROR", (f"{class_name} not evaluated: no invented row passed filter_rows, so its "
                     f"required slots were not checked")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

KNOWN_CHECKS = frozenset(
    ["2.0", "2.1", "2.2", "2.3", "2.4", "2.5", "2.5b", "2.6", "2.7", "2.10", "2.12", "2.14",
     "2.15"]
)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="HV-Lint Phase 2: BDC-HM model conformance checks"
    )
    p.add_argument(
        "--bdchm-ref", default=BDCHM_REF,
        help=f"Git ref (branch/tag/SHA) for BDCHM schema (default: the pinned {BDCHM_REF[:8]})"
    )
    p.add_argument(
        "--bdchm-schema", default=None,
        help="Local path to bdchm.yaml (overrides --bdchm-ref)"
    )
    p.add_argument(
        "--cohort", default="all",
        help="Cohort to validate (e.g., ARIC, CHS) or 'all' (default: all)"
    )
    p.add_argument(
        "--file", default=None,
        help="Validate a single file instead of scanning directories"
    )
    p.add_argument(
        "--fail-on", default="error",
        choices=["critical", "error", "high", "warning", "info"],
        help="Minimum severity to cause non-zero exit (default: error)"
    )
    p.add_argument(
        "--check", action="append", default=None, metavar="ID",
        help="Report only this check (e.g. 2.12); repeat for several. "
             "Lets CI enforce one check while the rest stay advisory."
    )
    p.add_argument(
        "--skip-check", action="append", default=None, metavar="ID",
        help="Leave this check out of the report; repeat for several. "
             "For a run whose findings a separate enforced step already reports."
    )
    p.add_argument(
        "--summary-file", default=None,
        help="Write a Markdown summary table to this file"
    )
    p.add_argument(
        "--summary-limit", type=int, default=50,
        help="Max findings to include in the Markdown summary (default: 50)"
    )
    args = p.parse_args()
    unknown = sorted(set((args.check or []) + (args.skip_check or [])) - KNOWN_CHECKS)
    if unknown:
        p.error(f"unknown check ID(s): {', '.join(unknown)} (known: {', '.join(sorted(KNOWN_CHECKS))})")
    return args


def main() -> int:
    global VALID_TRANSFORMATION_SPEC_KEYS, VALID_CLASS_DERIVATION_KEYS, VALID_SLOT_DERIVATION_KEYS
    args = parse_args()
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"

    # Derive valid linkml-map keys (deferred so --help works without linkml_map).
    # _derive_valid_keys() handles its own fallback -- it never raises.
    (VALID_TRANSFORMATION_SPEC_KEYS, VALID_CLASS_DERIVATION_KEYS, VALID_SLOT_DERIVATION_KEYS,
     fallback) = _derive_valid_keys()
    # In CI the frozen keys would fail a correct spec (2.1 CRITICAL on missing_values), so the
    # lint job must run against the linkml-map it pins.
    if fallback and in_ci:
        print(f"ERROR: {fallback}. CI must import the linkml-map the lint job "
              f"pins (hv-lint/requirements-lint.txt); 2.1 DID NOT RUN against the live model.",
              file=sys.stderr)
        return 1

    # Load BDCHM schema
    try:
        ctx = load_bdchm_schema(args.bdchm_ref, args.bdchm_schema)
    except Exception as e:
        print(f"ERROR: Failed to load BDCHM schema: {e}", file=sys.stderr)
        return 1

    # Discover YAML files
    if args.file:
        yaml_files = [Path(args.file)]
        if not yaml_files[0].exists():
            print(f"File not found: {args.file}", file=sys.stderr)
            return 1
    else:
        base_dir = TRANSFORM_DIR
        if not base_dir.exists():
            print(f"HV repo transform directory not found: {base_dir}", file=sys.stderr)
            return 1
        yaml_files = find_yaml_files(base_dir, args.cohort)

    if not yaml_files:
        print("No YAML files found to validate")
        return 1
    print(f"Found {len(yaml_files)} YAML files to validate")

    # Run checks
    all_findings: list[Finding] = []
    files_checked = 0
    blocks_checked = 0
    # 2.15: the id settings of each cohort directory, read once
    id_settings: dict[Path, IdSettings] = {}

    for file_path in yaml_files:
        rel_path = file_path.as_posix()
        cohort_dir = cohort_dir_of(file_path.resolve())
        settings = None
        if cohort_dir is not None:
            if cohort_dir not in id_settings:
                id_settings[cohort_dir] = load_id_settings(cohort_dir, ctx.valid_classes)
            settings = id_settings[cohort_dir]

        # Load YAML
        try:
            with file_path.open(encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
            all_findings.append(_known_issues.mark_unrun(Finding(
                rel_path, 0, "2.0", "ERROR", f"Failed to parse YAML: {e}"
            )))
            continue

        if data is None:
            all_findings.append(_known_issues.mark_unrun(Finding(
                rel_path, 0, "2.0", "WARNING", "Empty file"
            )))
            continue

        blocks = data if isinstance(data, list) else [data]
        files_checked += 1

        # Per-block checks
        for idx, block in enumerate(blocks):
            blocks_checked += 1
            if not isinstance(block, dict):
                all_findings.append(_known_issues.mark_unrun(Finding(
                    rel_path, idx, "2.0", "ERROR", "Block is not a YAML mapping"
                )))
                continue

            # 2.1: Top-level TransformationSpecification keys
            all_findings.extend(check_top_level_keys(block, idx, rel_path))

            # 2.2-2.6: Class derivation walk (slot names, class names,
            # required/recommended, object derivation, CURIEs)
            class_derivs = block.get("class_derivations")
            if isinstance(class_derivs, (dict, list)):
                all_findings.extend(validate_class_derivations(
                    class_derivs, idx, rel_path, ctx, id_settings=settings
                ))

    # 2.15, per cohort: a settings file that could not be read or holds a bad value, and a
    # cohort with no _ids.yaml whose blocks need ids minted.
    for cohort_dir, st in sorted(id_settings.items()):
        all_findings.extend(st.findings)
        if st.ids_file == "absent" and st.needs_minting:
            all_findings.append(Finding(
                cohort_dir.as_posix(), -1, "2.15", "ERROR",
                f"{cohort_dir.name} has no {ID_SETTINGS_FILE}, and some of its class "
                f"derivations neither derive nor mint their identifier: dm-bip merges "
                f"{ID_SETTINGS_FILE} with every spec of the cohort to set mint_ids"))

    # A known issue is stale only if its check was reported this run: `--check 2.12` must not
    # call every other check's entries stale.
    checks_reported = set(args.check) if args.check else set(KNOWN_CHECKS)
    checks_reported -= set(args.skip_check or [])

    if _load_find_issues() is None:
        # 2.12 did not run, so none of its entries or baseline rows is in scope: they are
        # neither matched nor pruned by this run.
        checks_reported.discard("2.12")
        all_findings.append(_known_issues.mark_unrun(Finding(
            "hv-lint", 0, "2.12", "ERROR",
            f"check 2.12 did not run: linkml-map could not be imported ({_FIND_ISSUES_ERROR})"
        )))
    if args.check:
        all_findings = [f for f in all_findings if f.check in args.check]
    if args.skip_check:
        all_findings = [f for f in all_findings if f.check not in args.skip_check]

    # -----------------------------------------------------------------------
    # Report
    # -----------------------------------------------------------------------
    # Known issues, stale entries and the WARNING ratchet (hv-lint/_known_issues.py).
    all_findings.extend(_known_issues.finalize(
        all_findings, checks=checks_reported, scanned_files=yaml_files, make_finding=Finding,
        partial=bool(args.file)))

    fail_rank = SEVERITY_RANK[args.fail_on.upper()]

    counts: dict[str, int] = {}
    for f in all_findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1

    findings_by_file: dict[str, list[Finding]] = {}
    for f in all_findings:
        findings_by_file.setdefault(f.file, []).append(f)

    print(f"\n{'='*70}")
    print("HV-Lint Phase 2: BDC-HM Model Conformance Results")
    print(f"{'='*70}")
    print(f"Files checked:  {files_checked}")
    print(f"Blocks checked: {blocks_checked}")

    parts = []
    for sev in ("CRITICAL", "ERROR", "HIGH", "WARNING", "INFO"):
        if counts.get(sev, 0) > 0:
            parts.append(f"{counts[sev]} {sev}")
    if parts:
        print(f"Findings:       {', '.join(parts)}")
    else:
        print("Findings:       None -- all checks passed!")

    if findings_by_file:
        print(f"\n{'-'*70}")
        for fpath in sorted(findings_by_file):
            short = fpath.replace("priority_variables_transform/", "")
            if "priority_variables_transform" in short:
                short = short[short.index("priority_variables_transform") + len("priority_variables_transform/"):]
            print(f"\n{short}:")
            for f in sorted(findings_by_file[fpath],
                            key=lambda x: (x.block, x.check)):
                print(f.terminal_line())
                if in_ci:
                    print(f.gh_annotation())

    # Write Markdown summary
    if args.summary_file:
        _write_summary(args.summary_file, files_checked, blocks_checked,
                       counts, all_findings, args.summary_limit)

    # Determine exit code
    blocking = [
        f for f in all_findings
        if SEVERITY_RANK.get(f.severity, 0) >= fail_rank
    ]
    if blocking:
        print(f"\n{'='*70}")
        print(f"FAILED: {len(blocking)} findings at or above '{args.fail_on}' severity")
        return 1
    else:
        if all_findings:
            print(f"\n{'='*70}")
            print(f"PASSED (with {len(all_findings)} advisory findings below fail threshold)")
        return 0


def _write_summary(path: str, files: int, blocks: int,
                   counts: dict[str, int], findings: list[Finding],
                   limit: int) -> None:
    """Write a Markdown summary table for GITHUB_STEP_SUMMARY."""
    lines: list[str] = []
    lines.append("## HV-Lint Phase 2: BDC-HM Model Conformance Results\n")
    lines.append("| Metric | Value |")
    lines.append("|--------|-------|")
    lines.append(f"| Files checked | {files} |")
    lines.append(f"| Blocks checked | {blocks} |")
    for sev in ("CRITICAL", "ERROR", "HIGH", "WARNING", "INFO"):
        if counts.get(sev, 0) > 0:
            lines.append(f"| {sev} | {counts[sev]} |")
    lines.append("")
    if findings:
        sorted_findings = sorted(
            findings,
            key=lambda f: (-SEVERITY_RANK.get(f.severity, 0),
                           f.file, f.block, f.check)
        )
        shown = sorted_findings[:limit]
        lines.append(f"### Findings (showing {len(shown)} of {len(findings)})\n")
        lines.append("| Severity | File | Block | Check | Message |")
        lines.append("|----------|------|-------|-------|---------|")
        for f in shown:
            short = f.file.replace("priority_variables_transform/", "")
            msg = (f.message.replace("\r", " ").replace("\n", " ")
                   .replace("|", "\\|"))
            lines.append(f"| {f.severity} | {short} | {f.block} | {f.check} | {msg} |")
        if len(findings) > limit:
            lines.append(
                f"\n> **{len(findings) - limit} additional findings omitted.** "
                f"Re-run with a higher `summary_limit` or check the raw log."
            )
    else:
        lines.append("All checks passed!\n")
    Path(path).write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
