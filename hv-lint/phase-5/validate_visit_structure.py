#!/usr/bin/env python3
"""HV-Lint Phase 5: Visit Structure Validation.

Cross-file validation of a cohort's Visit blocks against all measurement and condition
transform files within each cohort. Builds a per-cohort visit registry
from the Visit blocks of every spec file (visit.yaml by convention, but any
file, name or subdirectory counts) and validates referential integrity, uniqueness, age
formula structure, multi-visit coverage, and orphan detection.

Checks:
  5.1  Visit ID Uniqueness -- no duplicate visit IDs within a cohort
  5.2  Visit ID Referential Integrity -- associated_visit references resolve
  5.3  Visit <-> PHT Consistency -- visit block PHTs exist in the dbGaP PHV index
  5.4  Age Formula Structural Check -- age expressions reference valid PHVs
  5.6  Orphan Visit References -- visit IDs defined but never referenced
  5.8  Collection Interval Mismatch -- data PHV coll_interval vs the visit case arms the block's
       filter_rows can reach, for every associated_visit at any depth
  5.9  Visit uuid5 Format Compliance -- visit IDs must use uuid5 expressions
  5.10 Visit uuid5 Namespace -- every uuid5 namespace must equal the canonical bdchm namespace
       URL, for Visit ids and every associated_visit at any depth
  5.11 Participant / visit seed -- the variable that seeds a participant or visit id must be
       the table's participant ID, the same one for both, and in the block's own table
  5.12 Id expression coverage -- an id / associated_visit / associated_participant expression
       the shared enumerator cannot parse was not checked by 1.8, 5.1, 5.2 or 5.11: WARNING.
       (5.2 also reports a fallback id that observed codes reach and that no Visit block of the
       same table, reading the same rows, defines.)

Checks 5.5 (Multi-Visit Table Coverage) and 5.7 (Visit PHT/Label Alignment) were REMOVED on
2026-09-10. Both rested entirely on a visit cache produced by regex-matching dbGaP variable
names and table descriptions (`update_data.py` step 5: six name patterns such as `^VISIT$`,
`VTYP$`, `^visitnum$`, plus a description pattern). That is an inference, not a published visit
list, so validating a transform spec against it is one heuristic agreeing with another -- and a
PASS from it reads as verification. Neither could gate anyway: their severities topped out at
WARNING, and over the 11-cohort fleet they produced 1,982 INFO + 15 WARNING + 0 ERROR.

The signal is still useful as a LEAD -- it is how WHI's 37 `*VTYP` columns across 40 multi-visit
tables were spotted -- so the extraction now lives as an instrument in the AI-harmonization repo,
where a guess is allowed to be a guess. `data/visit-cache/` is not an authoritative alternative:
it holds the same generated regex results in a different shape.

Data source:
  --cache-dir     Directory holding the release-keyed .json.gz indexes -- the PHV index for
                  checks 5.3 and 5.4, the detail index for 5.8. Effectively REQUIRED: without
                  it those checks cannot run, and a check that cannot run is reported as an
                  ERROR against the cohort rather than skipped.

Usage:
    python validate_visit_structure.py --cohort FHS --cache-dir hv-lint/dbgap-cache
    python validate_visit_structure.py --cohort all --cache-dir hv-lint/dbgap-cache
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _paths import cohort_of_path, find_transform_dir, spec_files, study_dir_name  # noqa: E402
import _cohorts  # noqa: E402
import _known_issues  # noqa: E402
import _visit_ids  # noqa: E402
import _expr  # noqa: E402
from _derivations import (  # noqa: E402
    bare_reference_problem, iter_class_derivations, iter_nested_class_derivs,
    walk_slot_derivations,
)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "phase-3"))
import check_status_semantic as _css  # noqa: E402  (the one reader of the value-count index)

import yaml




# -- Severity -----------------------------------------------------------------

SEVERITY_RANK = {"CRITICAL": 5, "ERROR": 4, "HIGH": 3, "WARNING": 2, "INFO": 1}

# -- Cohort mapping -----------------------------------------------------------


# -- Regex patterns -----------------------------------------------------------

# Matches PHV accessions (with or without braces)
PHV_RE = re.compile(r'(phv\d{8})')

# Matches PHT accessions
PHT_RE = re.compile(r'^pht\d{6}$')

# Detects case() usage in expressions
CASE_USAGE_RE = re.compile(r'\bcase\s*\(')


# -- Data structures ----------------------------------------------------------

@dataclass
class Finding:
    file: str
    block: int
    check: str
    severity: str
    message: str

    @staticmethod
    def _esc_prop(text: str) -> str:
        return (text.replace("%", "%25").replace("\r", "%0D")
                .replace("\n", "%0A").replace(":", "%3A").replace(",", "%2C"))

    @staticmethod
    def _esc_msg(text: str) -> str:
        return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")

    def gh_annotation(self) -> str:
        level = {
            "CRITICAL": "error", "ERROR": "error",
            "WARNING": "warning", "HIGH": "warning", "INFO": "notice",
        }.get(self.severity, "notice")
        file_prop = self._esc_prop(self.file)
        msg = self._esc_msg(self.message)
        block_str = f" (block {self.block})" if self.block >= 0 else ""
        return f"::{level} file={file_prop}::HV-Lint [{self.check}] {msg}{block_str}"

    def terminal_line(self) -> str:
        sev = self.severity[:5].ljust(5)
        block_str = f"block {self.block:>3}" if self.block >= 0 else "  cohort "
        return f"  {sev}  {block_str}  [{self.check}] {self.message}"


@dataclass
class VisitBlock:
    """A single Visit class_derivation block, from any spec file of the cohort."""
    block_index: int
    visit_id: str | None          # from value:, or None if dynamic
    visit_labels: set[str]        # human-readable labels
    pht: str | None               # populated_from
    id_is_dynamic: bool           # True if uses uuid5/complex expr
    id_expr: str | None           # raw id expression (for 5.7 discriminator check)
    age_start_expr: str | None
    age_end_expr: str | None
    age_phvs: set[str]            # PHVs referenced in age expressions
    all_phvs: set[str]            # PHVs referenced in ANY expression in this block
    has_participant: bool
    identity: str = ""            # known-issue block identity (_known_issues.file_identities)
    filter_rows: str | None = None
    # Every value the id expression emits, fallback arms included; None when it does not parse.
    id_values: tuple | None = None
    file: str = ""                # the spec file (relative path) that holds this block


@dataclass
class VisitRegistry:
    """All Visit blocks of a cohort, from every spec file that holds one."""
    cohort: str
    file_path: str                # the relative path(s) of those files, comma-separated
    blocks: list[VisitBlock]
    static_ids: set[str]          # All value-based visit IDs
    all_labels: set[str]          # Union of all labels across all blocks
    uses_dynamic_ids: bool        # True if any block uses uuid5


@dataclass
class VisitReference:
    """A reference to a visit from a measurement/condition file."""
    file: str
    block_index: int
    class_name: str
    visit_id: str | None
    visit_labels: set[str]
    is_dynamic: bool
    # The exact ids the reference emits (:attr:`_visit_ids.IdValue.key`), each with its value.
    visit_keys: dict = field(default_factory=dict)


@dataclass
class TransformBlock:
    """Info about a class_derivation block."""
    file: str
    block_index: int
    class_name: str
    pht: str | None


# -- Visit label extraction ---------------------------------------------------

def extract_visit_labels_from_expr(expr: str) -> tuple[set[str], bool]:
    """The visit labels an id or associated_visit expression can emit, and whether it is dynamic.

    Delegates to the shared enumerator (``_visit_ids``), the parser 1.8 and 5.11 also use: case()
    arms are enumerated, comparison operands are never labels, a nested case() inside a uuid5
    seed composes with the text around it (FHS visit.yaml's ``case(...) + ' EXAM 7'``), and a
    ``(True, ...)`` fallback arm is dropped. An expression the enumerator cannot model yields no
    labels.

    Returns (set_of_labels, is_dynamic), where is_dynamic means the id is a uuid5.
    """
    is_dynamic = "uuid5" in str(expr)
    try:
        return _visit_ids.labels(_visit_ids.enumerate_ids(str(expr))), is_dynamic
    except _visit_ids.Unparsed:
        return set(), is_dynamic


def visit_keys_of(source: str, visit_slot: dict) -> dict:
    """The exact ids (:func:`_visit_ids.keyed`) a ``value`` or ``expr`` visit slot emits: a
    static value is one plain-string id, an unparsed expression none."""
    if source == "value":
        text = str(visit_slot["value"])
        iv = _visit_ids.IdValue(None, (text,))
        return {iv.key: iv} if text else {}
    try:
        return _visit_ids.keyed(_visit_ids.enumerate_ids(str(visit_slot["expr"])))
    except _visit_ids.Unparsed:
        return {}


def extract_phvs_from_expr(expr: str) -> set[str]:
    """Extract all PHV accessions from an expression."""
    return set(PHV_RE.findall(str(expr)))


# -- YAML parsing -------------------------------------------------------------

def find_yaml_files(base_dir: Path, cohort: str) -> list[Path]:
    """The spec files linkml-map reads for ``cohort`` (or every cohort with ``"all"``).

    A cohort's settings-only file (``_ids.yaml``) holds no class derivations, so no Phase 5 rule
    reads it (``_paths.spec_files``).
    """
    return spec_files(base_dir, cohort)


def detect_cohort(file_path: Path) -> str:
    """The study token of the folder that holds ``file_path`` (:func:`_paths.cohort_of_path`), or
    ``UNKNOWN`` outside every study folder."""
    return cohort_of_path(file_path) or "UNKNOWN"


def yaml_parse_error(file_path: Path) -> str | None:
    """The first line of the reason ``file_path`` cannot be read as YAML, or None if it can."""
    try:
        with file_path.open(encoding="utf-8") as f:
            yaml.safe_load(f)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        return str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
    return None


def parse_yaml_safe(file_path: Path) -> list[dict] | None:
    """Parse a YAML file and return its block list, or None on error."""
    try:
        with file_path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    if data is None:
        return None
    return data if isinstance(data, list) else [data]


# -- Visit registry construction ----------------------------------------------

def visit_derivation(block) -> dict | None:
    """The ``Visit`` class derivation of a top-level block, or None when it has none."""
    if not isinstance(block, dict):
        return None
    for name, spec in iter_class_derivations(block.get("class_derivations")):
        if name == "Visit" and isinstance(spec, dict):
            return spec
    return None


def visit_files(yaml_files: list[Path]) -> list[Path]:
    """The spec files that define Visits: every file holding a Visit block, whatever its name or
    directory. linkml-map merges a cohort's spec files, so a Visit is defined wherever its block
    is."""
    return [f for f in yaml_files
            if any(visit_derivation(b) is not None for b in parse_yaml_safe(f) or [])]


def build_visit_registry(visit_file: Path | list[Path], hv_root: Path) -> VisitRegistry | None:
    """The VisitRegistry of the Visit blocks in ``visit_file`` (one spec file, or several), or
    None when they hold no Visit block."""
    paths = [visit_file] if isinstance(visit_file, Path) else list(visit_file)
    visit_blocks: list[VisitBlock] = []
    static_ids: set[str] = set()
    all_labels: set[str] = set()
    uses_dynamic = False
    rel_paths: list[str] = []
    for path in paths:
        before = len(visit_blocks)
        uses_dynamic |= _registry_blocks(path, hv_root, visit_blocks, static_ids, all_labels)
        if len(visit_blocks) > before:
            rel_paths.append(path.relative_to(hv_root).as_posix())

    if not visit_blocks:
        return None

    return VisitRegistry(
        cohort=detect_cohort(paths[0]),
        file_path=", ".join(rel_paths),
        blocks=visit_blocks,
        static_ids=static_ids,
        all_labels=all_labels,
        uses_dynamic_ids=uses_dynamic,
    )


def _registry_blocks(visit_file: Path, hv_root: Path, visit_blocks: list[VisitBlock],
                     static_ids: set[str], all_labels: set[str]) -> bool:
    """Append the Visit blocks of one spec file; True when one has a uuid5 id."""
    rel_path = visit_file.relative_to(hv_root).as_posix()
    blocks_data = parse_yaml_safe(visit_file)
    if not blocks_data:
        return False

    uses_dynamic = False
    identities = _known_issues.file_identities(blocks_data)

    for idx, block in enumerate(blocks_data):
        visit_cd = visit_derivation(block)
        if visit_cd is None:
            continue
        pht = visit_cd.get("populated_from")
        slot_derivs = visit_cd.get("slot_derivations", {})

    # -- Extract visit ID --
        id_slot = slot_derivs.get("id", {})
        visit_id = None
        visit_labels_set: set[str] = set()
        id_is_dynamic = False
        id_expr: str | None = None
        id_values = None

        if isinstance(id_slot, dict):
            source = _visit_ids.winning_source(id_slot)
            if source == "value":
                visit_id = str(id_slot["value"])
                visit_labels_set = {visit_id}
                static_ids.add(visit_id)
            elif source == "expr":
                id_expr = str(id_slot["expr"])
                labels, is_dyn = extract_visit_labels_from_expr(id_expr)
                try:
                    id_values = tuple(_visit_ids.enumerate_ids(id_expr))
                except _visit_ids.Unparsed:
                    id_values = None
                visit_labels_set = labels
                id_is_dynamic = is_dyn
                if is_dyn:
                    uses_dynamic = True

        all_labels.update(visit_labels_set)

        # -- Extract age expressions and PHVs --
        age_start = slot_derivs.get("age_at_visit_start", {})
        age_end = slot_derivs.get("age_at_visit_end", {})

        age_start_expr = (
            str(age_start.get("expr")) if isinstance(age_start, dict) and "expr" in age_start else None
        )
        age_end_expr = (
            str(age_end.get("expr")) if isinstance(age_end, dict) and "expr" in age_end else None
        )

        age_phvs: set[str] = set()
        if age_start_expr:
            age_phvs.update(extract_phvs_from_expr(age_start_expr))
        if age_end_expr:
            age_phvs.update(extract_phvs_from_expr(age_end_expr))
        # Also check populated_from for age slots
        for age_slot in (age_start, age_end):
            if isinstance(age_slot, dict) and "populated_from" in age_slot:
                pfrom = str(age_slot["populated_from"])
                phvs = PHV_RE.findall(pfrom)
                age_phvs.update(phvs)

        # -- Check for associated_participant --
        participant_slot = slot_derivs.get("associated_participant", {})
        has_participant = bool(
            isinstance(participant_slot, dict)
            and (participant_slot.get("populated_from") or participant_slot.get("expr"))
        )

        # -- Collect ALL PHVs from all expressions in this block --
        all_block_phvs: set[str] = set(age_phvs)
        for sd_name, sd_val in slot_derivs.items():
            if not isinstance(sd_val, dict):
                continue
            for key in ("expr", "populated_from"):
                raw = sd_val.get(key)
                if isinstance(raw, str):
                    all_block_phvs.update(PHV_RE.findall(raw))

        visit_blocks.append(VisitBlock(
            block_index=idx,
            visit_id=visit_id,
            visit_labels=visit_labels_set,
            pht=pht,
            id_is_dynamic=id_is_dynamic,
            id_expr=id_expr,
            age_start_expr=age_start_expr,
            age_end_expr=age_end_expr,
            age_phvs=age_phvs,
            all_phvs=all_block_phvs,
            has_participant=has_participant,
            identity=identities[idx],
            filter_rows=visit_cd.get("filter_rows") or None,
            id_values=id_values,
            file=rel_path,
        ))

    return uses_dynamic


# -- Transform file scanning -------------------------------------------------

def scan_transform_file(
    yaml_file: Path, hv_root: Path,
) -> tuple[list[VisitReference], list[TransformBlock]]:
    """Extract visit references and block info from a single YAML file.

    Returns (visit_refs, transform_blocks).
    """
    rel_path = yaml_file.relative_to(hv_root).as_posix()
    blocks_data = parse_yaml_safe(yaml_file)
    if not blocks_data:
        return [], []

    visit_refs: list[VisitReference] = []
    transform_blocks: list[TransformBlock] = []

    for idx, block in enumerate(blocks_data):
        if not isinstance(block, dict):
            continue
        for class_name, class_def in iter_class_derivations(block.get("class_derivations")):
            if class_name == "Visit":
                continue

            pht = class_def.get("populated_from")
            slot_derivs = class_def.get("slot_derivations", {})
            visit_slot = slot_derivs.get("associated_visit", {})

            source = _visit_ids.winning_source(visit_slot)
            if source in ("value", "expr"):
                visit_id = None
                visit_labels_set: set[str] = set()
                is_dynamic = False

                if source == "value":
                    visit_id = str(visit_slot["value"])
                    visit_labels_set = {visit_id}
                else:
                    expr_str = str(visit_slot["expr"])
                    labels, is_dyn = extract_visit_labels_from_expr(expr_str)
                    visit_labels_set = labels
                    is_dynamic = is_dyn

                if visit_labels_set or visit_id:
                    visit_refs.append(VisitReference(
                        file=rel_path,
                        block_index=idx,
                        class_name=class_name,
                        visit_id=visit_id,
                        visit_labels=visit_labels_set,
                        is_dynamic=is_dynamic,
                        visit_keys=visit_keys_of(source, visit_slot),
                    ))

            transform_blocks.append(TransformBlock(
                file=rel_path,
                block_index=idx,
                class_name=class_name,
                pht=pht,
            ))

            # Also scan nested object_derivations for visit references
            _scan_nested_visit_refs(
                class_def, idx, class_name, rel_path, visit_refs
            )

    return visit_refs, transform_blocks


def _scan_nested_visit_refs(
    class_def: dict,
    block_idx: int,
    parent_class: str,
    file: str,
    refs: list[VisitReference],
) -> None:
    """Extract visit references from object_derivations (nested classes)."""
    for slot_name, slot_def in class_def.get("slot_derivations", {}).items():
        if not isinstance(slot_def, dict):
            continue
        for nested_name, nested_def in iter_nested_class_derivs(slot_def):
            if not isinstance(nested_def, dict):
                continue
            nested_slots = nested_def.get("slot_derivations", {})
            visit_slot = nested_slots.get("associated_visit", {})
            source = _visit_ids.winning_source(visit_slot)
            if source in ("value", "expr"):
                visit_id = None
                visit_labels_set: set[str] = set()
                is_dynamic = False
                if source == "value":
                    visit_id = str(visit_slot["value"])
                    visit_labels_set = {visit_id}
                else:
                    labels, is_dyn = extract_visit_labels_from_expr(
                        str(visit_slot["expr"])
                    )
                    visit_labels_set = labels
                    is_dynamic = is_dyn
                refs.append(VisitReference(
                    file=file,
                    block_index=block_idx,
                    class_name=f"{parent_class}.{slot_name}.{nested_name}",
                    visit_id=visit_id,
                    visit_labels=visit_labels_set,
                    is_dynamic=is_dynamic,
                    visit_keys=visit_keys_of(source, visit_slot),
                ))


# -- Checks -------------------------------------------------------------------


def repr_age(expr: str) -> str:
    """An age expression quoted for a finding message: the known-issue fingerprint masks
    unquoted numbers, and a multiplier (`* 365` vs `* 12`) is the part that must not be masked.

    The quote must not occur inside the expression, or it ends the quoted run early and the
    numbers after it are masked (CARDIA YEAR 20: `... == 'M' else float(...) * 365`). An
    expression holding a single quote is wrapped in double quotes, with any double quote inside
    it shown as a single quote."""
    if expr == "no age":
        return expr
    if "'" not in expr:
        return f"'{expr}'"
    return '"' + expr.replace('"', "'") + '"'


_QUALIFIED_REF_RE = re.compile(r"\{pht\d{6}\.(phv\d{8})\}")


def unqualified_form(expr: str | None) -> str | None:
    """``expr`` with every ``{phtX.phvY}`` written ``{phvY}``.

    A dbGaP PHV belongs to one table, so the qualifier names no other column: ``{phvY}`` on
    the block's own table, ``{phtX.phvY}`` on that same table, and ``{phtX.phvY}`` read through
    a join from another table's block all read the same variable, and must not make two ages
    differ (5.1).
    """
    return expr if expr is None else _QUALIFIED_REF_RE.sub(r"{\g<1>}", expr)


def _age_of(vb: VisitBlock) -> tuple[str | None, str | None]:
    """The (start, end) age expressions of a Visit block, in unqualified form: the 5.1 key."""
    return unqualified_form(vb.age_start_expr), unqualified_form(vb.age_end_expr)


def _show_age(vb: VisitBlock) -> str:
    """A Visit block's age as written: the start, and the end when it differs."""
    start, end = vb.age_start_expr, vb.age_end_expr
    shown = repr_age(start or "no age")
    if end is not None and unqualified_form(end) != unqualified_form(start):
        shown += f" to {repr_age(end)}"
    return shown


def _block_key(vb: VisitBlock) -> tuple[str, int]:
    return vb.file, vb.block_index


def _block_ref(anchor: VisitBlock, at: VisitBlock) -> str:
    """How a finding on ``at`` names ``anchor``: ``block N``, with the file when it is another."""
    if anchor.file == at.file:
        return f"block {anchor.block_index}"
    return f"block {anchor.block_index} of {anchor.file}"


def _multi_table_message(label: str, tables: list[VisitBlock]) -> str:
    """5.1's message for one Visit id emitted by blocks of several tables.

    Same age on every table: the tables emit duplicate rows of one Visit. Different ages: the
    rows disagree on when the visit happened, and the message names each table's age.
    """
    where = (f"Visit id '{label}' emitted by {len(tables)} tables "
             f"({', '.join(str(x.pht) for x in tables)}); first in block "
             f"{tables[0].block_index}")
    if len({_age_of(vb) for vb in tables}) == 1:
        return (f"duplicate Visit rows: same id and same age from {len(tables)} tables -- "
                f"{where}; age expression: {_show_age(tables[0])}")
    return (f"conflicting Visit rows: same id with different ages -- {where}; age "
            f"expressions: {'; '.join(f'{x.pht} {_show_age(x)}' for x in tables)}")


def check_5_1_uniqueness(registry: VisitRegistry, counts_for=None) -> list[Finding]:
    """5.1: one Visit id per (participant, label).

    Two blocks of one table emitting the same label is an ERROR: the table yields two Visit
    records with one id. Blocks of DIFFERENT tables emitting one label is a multi-table visit by
    design (ARIC's exam tables, CHS annual and phone contacts), reported as a WARNING of one of
    two kinds: duplicate Visit rows when every table gives the same age (compared with table
    qualifiers dropped, so ``{pht.phv}`` equals ``{phv}``), and conflicting Visit rows, naming
    each table's age as written, when they differ.
    A (True, ...) fallback arm is compared by the rows that reach it (:func:`_fallback_duplicates`):
    two blocks of one table that may both emit its id on one observed code of the switch
    variable (``counts_for(phv)`` gives ``{code: rows}``) are the same-table ERROR. When the
    reach cannot be evaluated (no counts, conditions on several variables) the shared id is
    reported, since that cannot be told apart from a duplicate.
    """
    findings: list[Finding] = []

    if registry.uses_dynamic_ids:
        findings.extend(_fallback_duplicates(registry, counts_for))
        # Grouped by exact id, not label: two blocks whose seeds differ only in spacing or the
        # ``:`` separator emit two different ids, so they are not duplicates.
        by_key: dict = {}
        for vb in registry.blocks:
            for key, label in _block_keys(vb).items():
                by_key.setdefault(key, (label, []))[1].append(vb)
        for _key, (label, vbs) in sorted(by_key.items(), key=lambda kv: (kv[1][0], repr(kv[0]))):
            if len(vbs) < 2:
                continue
            # Each table's anchor is its block with the smallest known-issue identity, not its
            # first in file order (as 1.2 anchors a duplicate group): the same-table ERROR is
            # reported on every other block of the table, and the anchor carries any
            # multi-table WARNING, so reordering visit.yaml re-keys neither, even when the two
            # blocks emit different label sets and so have different identities.
            by_pht: dict = {}
            for vb in vbs:
                by_pht.setdefault(vb.pht, []).append(vb)
            first_of: dict = {}
            for pht, members in by_pht.items():
                anchor = min(members, key=lambda v: v.identity)
                first_of[pht] = anchor
                for vb in members:
                    if vb is anchor:
                        continue
                    findings.append(Finding(
                        file=vb.file, block=vb.block_index, check="5.1",
                        severity="ERROR",
                        message=(f"Duplicate visit label '{label}' -- also in "
                                 f"{_block_ref(anchor, vb)}, from the same table {pht}"),
                    ))
            # Sorted by table, not file order: reordering Visit blocks must not move the WARNING
            # to another block or reorder the message, which would re-key its baseline row.
            tables = sorted(first_of.values(), key=lambda v: str(v.pht))
            if len(tables) > 1:
                message = _multi_table_message(label, tables)
                for vb in tables[1:]:
                    findings.append(Finding(
                        file=vb.file, block=vb.block_index, check="5.1",
                        severity="WARNING", message=message,
                    ))
    else:
        # Static IDs -- check exact ID uniqueness
        seen_ids: dict[str, VisitBlock] = {}
        for vb in registry.blocks:
            vid = vb.visit_id
            if vid is None:
                continue
            if vid in seen_ids:
                findings.append(Finding(
                    file=vb.file,
                    block=vb.block_index,
                    check="5.1",
                    severity="ERROR",
                    message=(
                        f"Duplicate visit ID '{vid}' -- "
                        f"also in {_block_ref(seen_ids[vid], vb)}"
                    ),
                ))
            else:
                seen_ids[vid] = vb

    return findings


def _block_keys(vb: VisitBlock) -> dict:
    """``{exact id key: label}`` of the ids a Visit block emits through non-fallback arms
    (:attr:`_visit_ids.IdValue.key`); a static ``value`` id is one plain-string id. A block
    carrying labels but no enumerated ids is keyed by label."""
    if vb.id_values is not None:
        return {k: iv.label for k, iv in _visit_ids.keyed(vb.id_values).items()}
    if vb.visit_id is not None:
        iv = _visit_ids.IdValue(None, (vb.visit_id,))
        return {iv.key: vb.visit_id}
    return {("label", label): label for label in vb.visit_labels}


def _visit_admits(vb: VisitBlock):
    """``vb``'s ``filter_rows`` verdict on a row ``{phv: code}``, or None with no filter."""
    if not vb.filter_rows:
        return None
    return lambda row: _expr.filter_admits(vb.filter_rows, row)


def _fallback_reach(vb: VisitBlock, counts_for):
    """``(switch phv, {code: (rows, {IdValue})})`` for the fallback arms of ``vb``'s id, the codes
    its own filter certainly rejects dropped (:func:`_visit_ids.fallback_ids`). Raises
    :class:`_visit_ids.Unparsed` when the reach cannot be evaluated, including with no counts."""
    if counts_for is None:
        raise _visit_ids.Unparsed("no value counts")
    return _visit_ids.fallback_ids(vb.id_expr, counts_for, _visit_admits(vb))


def _fallback_duplicates(registry: VisitRegistry, counts_for) -> list[Finding]:
    """5.1 for ids a (True, ...) fallback arm emits: the same-table ERROR when another Visit block
    of the table may emit the same id on a row that reaches the fallback.

    For each observed code that reaches a fallback of block A, block B duplicates it when B's
    filter may admit the code and B's id may take the same ``(namespace, parts)`` there. A label
    that both blocks emit through non-fallback arms is the label comparison's, not reported
    twice.
    """
    by_pht: dict = {}
    for vb in registry.blocks:
        if vb.id_expr and vb.id_values:
            by_pht.setdefault(vb.pht, []).append(vb)
    hits: dict[tuple, dict] = {}     # (pht, label) -> {"blocks": set, "codes": set, "why": str}
    for pht, members in by_pht.items():
        if len(members) < 2:
            continue
        for a in members:
            fallbacks = [iv for iv in a.id_values if iv.fallback and iv.label]
            if not fallbacks:
                continue
            try:
                phv, per_code = _fallback_reach(a, counts_for)
                why = None
            except _visit_ids.Unparsed as exc:
                phv, per_code, why = None, None, str(exc)
            for b in members:
                if b is a:
                    continue
                for f in fallbacks:
                    if f.key in _block_keys(a) and f.key in _block_keys(b):
                        continue
                    key = _untabled(f)
                    if per_code is None:
                        if not any(_untabled(iv) == key for iv in b.id_values):
                            continue
                        codes = set()
                    else:
                        codes = {code for code, (_, ids) in per_code.items()
                                 if any(_untabled(iv) == key for iv in ids)
                                 and _expr.filter_admits(b.filter_rows, {phv: code}) is not False
                                 and _may_emit(b, phv, code, key)}
                        if not codes:
                            continue
                    hit = hits.setdefault((pht, f.label), {"blocks": set(), "codes": set(),
                                                           "why": None, "phv": phv})
                    hit["blocks"] |= {_block_key(a), _block_key(b)}
                    hit["codes"] |= codes
                    hit["why"] = hit["why"] or why
    findings: list[Finding] = []
    by_index = {_block_key(vb): vb for vb in registry.blocks}
    for (pht, label), hit in sorted(hits.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
        blocks = [by_index[i] for i in hit["blocks"]]
        anchor = min(blocks, key=lambda v: v.identity)
        if hit["codes"]:
            reach = (f"observed codes reach it: {hit['phv']} "
                     + ", ".join(f"'{c}'" for c in sorted(hit["codes"])))
        else:
            reach = f"whether observed codes reach it cannot be evaluated ({hit['why']})"
        for vb in blocks:
            if vb is not anchor:
                message = _known_issues.with_example(
                    f"Duplicate visit label '{label}' -- also in {_block_ref(anchor, vb)}, from "
                    f"the same table {pht}, through a (True, ...) fallback arm", reach)
                findings.append(Finding(file=vb.file, block=vb.block_index, check="5.1",
                                        severity="ERROR", message=message))
    return findings


def _may_emit(vb: VisitBlock, phv: str, code: str, key) -> bool:
    """Whether Visit block ``vb`` may emit the id ``key`` (an :func:`_untabled` id) on a row whose
    ``phv`` holds ``code``. An id that cannot be evaluated may."""
    try:
        values = _visit_ids.values_at(vb.id_expr, phv, code)
    except _visit_ids.Unparsed:
        return True
    return any(v is not None and _untabled(v) == key for v in values)


def reachable_fallback_labels(registry: VisitRegistry, counts_for) -> set[str]:
    """The labels of :func:`reachable_fallback_keys`."""
    return set(reachable_fallback_keys(registry, counts_for).values())


def reachable_fallback_keys(registry: VisitRegistry, counts_for) -> dict:
    """``{exact id key: label}`` of the fallback ids of Visit blocks that observed codes reach,
    past each block's own ``filter_rows``: those Visits are emitted, so 5.2 counts them as
    defined. A block whose reach cannot be evaluated adds nothing."""
    out: dict = {}
    if counts_for is None:
        return out
    for vb in registry.blocks:
        if not vb.id_expr or not any(iv.fallback for iv in vb.id_values or ()):
            continue
        try:
            _, per_code = _fallback_reach(vb, counts_for)
        except _visit_ids.Unparsed:
            continue
        for _, ids in per_code.values():
            out.update({iv.key: iv.label for iv in ids})
    return out


def check_5_2_referential_integrity(
    registry: VisitRegistry,
    all_refs: list[VisitReference],
    counts_for=None,
) -> list[Finding]:
    """5.2: Every associated_visit reference resolves to a Visit block of the cohort.

    A reference resolves only to the exact id a Visit block emits (:attr:`_visit_ids.IdValue.key`:
    the namespace and the seed text linkml-map hashes), through a non-fallback arm or through a
    fallback arm that observed codes reach (:func:`reachable_fallback_keys`, with ``counts_for``).
    The label is for the message only: a reference whose label a Visit block emits under another
    seed (``': X '`` against ``':X'``) points at no Visit. Every unresolved id an entity's
    non-fallback arm emits is a WARNING. Entity fallback labels are judged in
    :func:`check_5_12_id_coverage`.
    """
    findings: list[Finding] = []
    defined: dict = {}
    for vb in registry.blocks:
        defined.update(_block_keys(vb))
    defined.update(reachable_fallback_keys(registry, counts_for))
    seeds_of: dict[str, set[str]] = {}       # label -> the ids Visit blocks emit under it
    for vb in registry.blocks:
        if vb.id_values is not None:
            for iv in _visit_ids.keyed(vb.id_values).values():
                seeds_of.setdefault(iv.label, set()).add(_show_id(iv))
        elif vb.visit_id is not None:
            seeds_of.setdefault(vb.visit_id, set()).add(repr(vb.visit_id))
        else:
            for label in vb.visit_labels:
                seeds_of.setdefault(label, set())

    for ref in all_refs:
        if ref.visit_id and not ref.is_dynamic:
            iv = _visit_ids.IdValue(None, (ref.visit_id,))
            if iv.key not in defined and ("label", ref.visit_id) not in defined:
                findings.append(Finding(
                    file=ref.file,
                    block=ref.block_index,
                    check="5.2",
                    severity="ERROR",
                    message=(
                        f"{ref.class_name}.associated_visit = '{ref.visit_id}' "
                        f"does not match any Visit ID in {registry.file_path}"
                    ),
                ))
        elif ref.visit_keys:
            for key, iv in sorted(ref.visit_keys.items(),
                                  key=lambda kv: (kv[1].label, repr(kv[0]))):
                if key in defined or ("label", iv.label) in defined:
                    continue
                if iv.label not in seeds_of:
                    message = (f"{ref.class_name}.associated_visit label '{iv.label}' not found "
                               f"in {registry.file_path}")
                else:
                    message = (f"{ref.class_name}.associated_visit label '{iv.label}' emits "
                               f"{_show_id(iv)}, but the Visit blocks emit "
                               f"{', '.join(sorted(seeds_of[iv.label]))} -- linkml-map hashes "
                               f"the seed as written, so these rows link to a Visit that does "
                               f"not exist")
                findings.append(Finding(file=ref.file, block=ref.block_index, check="5.2",
                                        severity="WARNING", message=message))
        elif ref.visit_labels:
            labels_defined = set(defined.values())
            for label in sorted(ref.visit_labels):
                if label not in labels_defined:
                    findings.append(Finding(
                        file=ref.file,
                        block=ref.block_index,
                        check="5.2",
                        severity="WARNING",
                        message=(
                            f"{ref.class_name}.associated_visit label "
                            f"'{label}' not found in {registry.file_path}"
                        ),
                    ))

    return findings


def _show_id(iv) -> str:
    """An id as linkml-map computes it: ``uuid5('<namespace>', '{id}:X')``, or the plain string."""
    if iv.namespace is None:
        return repr(iv.seed_text)
    return f"uuid5({iv.namespace!r}, {iv.seed_text!r})"


_ID_SLOTS = ("id", "associated_visit", "associated_participant")


@dataclass
class IdSite:
    """One id-like slot (``id``, ``associated_visit``, ``associated_participant``) at any depth.

    ``tables`` and ``filters`` are the ``populated_from`` and ``filter_rows`` of the slot's class
    and of every class enclosing it, outermost first: a nested derivation reads the rows its
    enclosing classes admit.
    """
    class_name: str
    slot: str
    expr: str
    class_def: dict
    tables: tuple
    filters: tuple
    depth: int

    @property
    def table(self) -> str | None:
        return self.tables[-1] if self.tables else None

    def admits(self, row: dict) -> bool | None:
        """The block's filters on a row ``{phv: code}``: False when one certainly rejects it."""
        verdicts = [_expr.filter_admits(f, row) for f in self.filters]
        if False in verdicts:
            return False
        return True if all(v is True for v in verdicts) else None


def _id_sites(block: dict):
    """An :class:`IdSite` for every id-like slot at any depth of a block whose ``expr`` is the
    source linkml-map evaluates (a set ``value`` outranks it)."""
    def walk(cls_name, cls_def, tables, filters, depth):
        pf = cls_def.get("populated_from")
        if isinstance(pf, str) and pf:
            tables = tables + (pf,)
        flt = cls_def.get("filter_rows")
        if isinstance(flt, str) and flt.strip():
            filters = filters + (flt,)
        slots = cls_def.get("slot_derivations")
        if not isinstance(slots, dict):
            return
        for slot in _ID_SLOTS:
            sd = slots.get(slot)
            if _visit_ids.winning_source(sd) == "expr":
                yield IdSite(cls_name, slot, str(sd["expr"]), cls_def, tables, filters, depth)
        for sd in slots.values():
            if isinstance(sd, dict):
                for ncls, ndef in iter_nested_class_derivs(sd):
                    if isinstance(ndef, dict):
                        yield from walk(ncls, ndef, tables, filters, depth + 1)

    if isinstance(block, dict):
        for cls_name, cls_def in iter_class_derivations(block.get("class_derivations")):
            yield from walk(cls_name, cls_def, (), (), 0)


def _id_exprs(block: dict):
    """``(class name, slot, expr)`` for every id-like slot at any depth of a block."""
    for site in _id_sites(block):
        yield site.class_name, site.slot, site.expr


def _fmt_codes(phv: str, codes: dict[str, int]) -> str:
    return f"{phv} " + ", ".join(f"'{c}' ({n:,} rows)" for c, n in sorted(codes.items()))


def _same_tree(a: str, b: str, parse) -> bool:
    """Whether two expressions parse to the same tree: whitespace and quote style do not count."""
    ta, tb = parse(a), parse(b)
    return ta is not None and tb is not None and ast.dump(ta) == ast.dump(tb)


def _parse_id(expr: str):
    try:
        return _visit_ids._parsed(expr)[0]
    except _visit_ids.Unparsed:
        return None


def _untabled(iv):
    """``iv`` with each seed's table qualifier dropped: ``{pht.phv}`` and ``{phv}`` on the
    block's own table are one column."""
    return (iv.namespace, tuple(_visit_ids.Seed(p.phv) if isinstance(p, _visit_ids.Seed) else p
                                for p in iv.parts))


def _peer_visit_blocks(registry: VisitRegistry, site: IdSite) -> list[VisitBlock]:
    """The Visit blocks that read the entity block's table and every row it reads: the same
    ``populated_from``, and no ``filter_rows`` or one identical to a filter of the entity block."""
    if not site.table:
        return []
    out = []
    for vb in registry.blocks:
        if vb.pht != site.table or not vb.id_expr:
            continue
        if vb.filter_rows and not any(_same_tree(vb.filter_rows, f, _expr.parse)
                                      for f in site.filters):
            continue
        out.append(vb)
    return out


def _emits(vb: VisitBlock, phv: str, code: str, iv) -> bool:
    """Whether Visit block ``vb`` certainly emits ``iv`` on a row whose ``phv`` holds ``code``."""
    try:
        values = _visit_ids.values_at(vb.id_expr, phv, code)
    except _visit_ids.Unparsed:
        return False
    return len(values) == 1 and None not in values and _untabled(next(iter(values))) == \
        _untabled(iv)


def check_5_12_id_coverage(
    yaml_files: list[Path], hv_root: Path, registry: VisitRegistry, counts_for,
) -> list[Finding]:
    """5.12, and 5.2 for fallback labels: what the label rules could not, or did not, check.

    * 5.12 WARNING: an id-like expression the enumerator cannot parse yields no labels and no
      seeds, so 1.8, 5.1, 5.2 and 5.11 skip it; a skip is reported, not silent.
    * 5.2 WARNING: an ``associated_visit`` fallback arm (``(True, 'FHS UNKNOWN VISIT')``) whose
      id no Visit block of its own table defines, when the table's observed codes reach it --
      those rows link to a Visit that does not exist -- or when the reach cannot be evaluated.
      ``counts_for(phv)`` gives ``{code: rows}``.

    A fallback id is defined only by a Visit block on the SAME table that reads every row the
    entity block reads (no ``filter_rows``, or an identical one) and emits it: the same id
    expression, or certainly the same ``(namespace, parts)`` on every observed code that reaches
    the fallback (a peer arm that also tests another variable is not certain). Every fallback
    label is judged this way: a label of another table, filtered or not, never defines it
    (#894 D3), and neither does the cohort-wide label set. Codes the entity block's own
    ``filter_rows`` certainly rejects do not reach it; a code the filter may admit does.
    """
    findings: list[Finding] = []
    for yf in yaml_files:
        rel = yf.relative_to(hv_root).as_posix()
        for idx, block in enumerate(parse_yaml_safe(yf) or []):
            for site in _id_sites(block):
                cls_name, slot, expr = site.class_name, site.slot, site.expr
                try:
                    values = _visit_ids.enumerate_ids(expr)
                except _visit_ids.Unparsed as exc:
                    findings.append(Finding(
                        file=rel, block=idx, check="5.12", severity="WARNING",
                        message=(f"{cls_name}.{slot} expression cannot be parsed ({exc}), so "
                                 f"1.8, 5.1, 5.2 and 5.11 did not check it")))
                    continue
                if slot != "associated_visit" or cls_name == "Visit":
                    continue
                missing = {v.label for v in values if v.fallback and v.label}
                if not missing:
                    continue
                peers = _peer_visit_blocks(registry, site)
                if any(_same_tree(vb.id_expr, expr, _parse_id) for vb in peers):
                    continue
                try:
                    phv, per_code = _visit_ids.fallback_ids(expr, counts_for, site.admits)
                except _visit_ids.Unparsed as exc:
                    for label in sorted(missing):
                        findings.append(Finding(
                            file=rel, block=idx, check="5.2", severity="WARNING",
                            message=(f"{cls_name}.associated_visit fallback label '{label}' has "
                                     f"no Visit block, and whether observed codes reach it "
                                     f"cannot be evaluated ({exc})")))
                    continue
                undefined: dict[str, dict[str, int]] = {}
                for code, (n, ids) in per_code.items():
                    for iv in ids:
                        if iv.label in missing and not any(
                                _emits(vb, phv, code, iv) for vb in peers):
                            undefined.setdefault(iv.label, {})[code] = n
                for label in sorted(undefined):
                    findings.append(Finding(
                        file=rel, block=idx, check="5.2", severity="WARNING",
                        message=(f"{cls_name}.associated_visit fallback label '{label}' has no "
                                 f"Visit block, and observed codes reach it: "
                                 f"{_fmt_codes(phv, undefined[label])} -- those rows link to a "
                                 f"Visit that does not exist")))
    return findings


def check_5_3_visit_pht_consistency(
    registry: VisitRegistry,
    phv_index: dict[str, str],
) -> list[Finding]:
    """5.3: Visit block PHTs are real tables in the dbGaP release being linted.

    Reads the PHT set from the authoritative ``{phv: pht}`` index -- the same source check 3.2
    uses -- rather than from the regex-derived visit cache. Two of the three assertions never
    needed a cache at all, and the third needs only the set of PHTs in the release, which is a
    fact rather than an inference.
    """
    findings: list[Finding] = []
    known_phts: set[str] = set(phv_index.values())

    for vb in registry.blocks:
        if not vb.pht:
            findings.append(Finding(
                file=vb.file,
                block=vb.block_index,
                check="5.3",
                severity="ERROR",
                message="Visit block has no populated_from PHT",
            ))
            continue

        if not PHT_RE.match(str(vb.pht)):
            findings.append(Finding(
                file=vb.file,
                block=vb.block_index,
                check="5.3",
                severity="ERROR",
                message=f"Visit block populated_from '{vb.pht}' is not a valid PHT accession",
            ))
            continue

        if vb.pht not in known_phts:
            label = vb.visit_id or min(vb.visit_labels, default=f"block {vb.block_index}")
            findings.append(Finding(
                file=vb.file,
                block=vb.block_index,
                check="5.3",
                severity="ERROR",
                message=(
                    f"Visit '{label}' references PHT '{vb.pht}' "
                    f"which is not in the dbGaP PHV index for {registry.cohort} -- "
                    f"the table does not exist in the release being linted"
                ),
            ))

    return findings


def check_5_4_age_formula(
    registry: VisitRegistry,
    phv_index: dict[str, str] | None,
) -> list[Finding]:
    """5.4: Age expressions reference valid PHVs and follow consistent patterns."""
    findings: list[Finding] = []

    for vb in registry.blocks:
        label = vb.visit_id or min(vb.visit_labels, default=f"block {vb.block_index}")

        # Check that age slots exist
        if not vb.age_start_expr and not vb.age_end_expr:
            findings.append(Finding(
                file=vb.file,
                block=vb.block_index,
                check="5.4",
                severity="INFO",
                message=f"Visit '{label}' has no age_at_visit_start or age_at_visit_end "
                        f"(age is optional on Visit)",
            ))
            continue

        # Validate PHVs in age expressions against index
        if phv_index is not None:
            for phv in sorted(vb.age_phvs):
                if phv not in phv_index:
                    findings.append(Finding(
                        file=vb.file,
                        block=vb.block_index,
                        check="5.4",
                        severity="ERROR",
                        message=(
                            f"Visit '{label}' age expression references "
                            f"unknown PHV '{phv}'"
                        ),
                    ))

        # Check for * 365 pattern (age in years -> days conversion)
        for expr_label, expr_val in [
            ("age_at_visit_start", vb.age_start_expr),
            ("age_at_visit_end", vb.age_end_expr),
        ]:
            if expr_val and "* 365" not in expr_val and "*365" not in expr_val:
                findings.append(Finding(
                    file=vb.file,
                    block=vb.block_index,
                    check="5.4",
                    severity="INFO",
                    message=(
                        f"Visit '{label}' {expr_label} does not contain "
                        f"'* 365' conversion -- verify units are in days"
                    ),
                ))

    return findings


def check_5_6_orphan_visits(
    registry: VisitRegistry,
    all_refs: list[VisitReference],
) -> list[Finding]:
    """5.6: Visit IDs/labels defined but never referenced by any transform file."""
    findings: list[Finding] = []

    # Collect all referenced labels/IDs
    referenced: set[str] = set()
    for ref in all_refs:
        if ref.visit_id:
            referenced.add(ref.visit_id)
        referenced.update(ref.visit_labels)

    for vb in registry.blocks:
        if vb.visit_id:
            # Static ID -- check if referenced
            if vb.visit_id not in referenced:
                findings.append(Finding(
                    file=vb.file,
                    block=vb.block_index,
                    check="5.6",
                    severity="INFO",
                    message=(
                        f"Visit '{vb.visit_id}' defined but never referenced "
                        f"by any transform file"
                    ),
                ))
        elif vb.visit_labels:
            # Dynamic -- check if ANY label is referenced
            unreferenced = vb.visit_labels - referenced
            if unreferenced and len(unreferenced) == len(vb.visit_labels):
                label_preview = sorted(vb.visit_labels)[0]
                findings.append(Finding(
                    file=vb.file,
                    block=vb.block_index,
                    check="5.6",
                    severity="INFO",
                    message=(
                        f"Visit block (labels include '{label_preview}') -- "
                        f"no labels referenced by any transform file"
                    ),
                ))

    return findings


# -- Collection interval parsing ----------------------------------------------

# One parse of dbGaP's "Collected in: P1 P2" interval, shared with 1.8 (_visit_ids).
parse_coll_interval_phases = _visit_ids.parse_coll_interval_phases
expand_ci_phases = _visit_ids.expand_ci_phases

# Administrative slots whose PHVs are not "data" -- they are structural
_ADMIN_SLOTS = frozenset({
    "associated_visit", "associated_participant", "id", "associated_person", "associated_study",
})


def _extract_data_phvs_from_block(
    class_def: dict,
) -> tuple[set[str], set[str]]:
    """Extract data PHVs and visit-case PHVs from a class_derivation block.

    Returns (data_phvs, case_visit_phvs) where:
      - data_phvs: PHVs used for actual data (condition_status, value_decimal, etc.)
      - case_visit_phvs: PHVs used in the associated_visit case expression
    """
    slot_derivs = class_def.get("slot_derivations", {})
    data_phvs: set[str] = set()
    case_visit_phvs: set[str] = set()

    for slot_name, slot_def in slot_derivs.items():
        if not isinstance(slot_def, dict):
            continue

        phvs_in_slot: set[str] = set()
        for key in ("expr", "populated_from"):
            raw = slot_def.get(key)
            if isinstance(raw, str):
                phvs_in_slot.update(PHV_RE.findall(raw))

        if slot_name in _ADMIN_SLOTS:
            if slot_name == "associated_visit":
                case_visit_phvs.update(phvs_in_slot)
        else:
            data_phvs.update(phvs_in_slot)

    return data_phvs, case_visit_phvs


def _class_data_phvs(class_name: str, class_def: dict) -> set[str]:
    """The data PHVs a class's rows carry: its own non-administrative slots and those of its
    nested class derivations (a ``Quantity``'s ``value_decimal``), except a nested class with an
    ``associated_visit`` of its own, whose rows belong to that visit and are judged there."""
    sites = list(walk_slot_derivations({"class_derivations": {class_name: class_def}}))
    own_visit = [s.path[: -len("associated_visit")] for s in sites
                 if s.depth > 0 and s.slot_name == "associated_visit"]
    out: set[str] = set()
    for s in sites:
        if s.slot_name in _ADMIN_SLOTS or any(s.path.startswith(p) for p in own_visit):
            continue
        for key in ("expr", "populated_from"):
            raw = s.slot_def.get(key)
            if isinstance(raw, str):
                out.update(PHV_RE.findall(raw))
    return out


# Condition-class names whose status a null source value leaves empty, or fills
_CONDITION_CLASSES = {"Condition"}


def _null_at(ref: str, uncovered: set[str], detail_index: dict[str, dict], sub) -> bool:
    """True when ``ref`` is a bare PHV collected at none of the ``uncovered`` phases."""
    if not re.fullmatch(r"phv\d{8}", ref):
        return False
    phases = parse_coll_interval_phases((detail_index.get(ref) or {}).get("coll_interval", ""))
    return phases is not None and not (uncovered & expand_ci_phases(phases, sub))


def _expr_names(expr: str) -> set[str] | None:
    """Every variable ``expr`` reads, as linkml-map resolves it: each ``{ref}`` and each bare
    name that is not a called function or ``NULL``. A table-qualified ``{pht.phv}`` is read as
    its table name, which no rule binds. None when the expression does not parse."""
    try:
        tree = ast.parse(str(expr).strip(), mode="eval")
    except SyntaxError:
        return None
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    return {n.id for n in ast.walk(tree)
            if isinstance(n, ast.Name) and id(n) not in called and n.id != "NULL"}


def _expr_at_null(expr: str, nulls: set[str]):
    """What linkml-map computes for ``expr`` when every variable in ``nulls`` is null.

    Evaluated as dm-bip runs linkml-map: ``strict=True``, with ``NULL`` bound to None. Only the
    names in ``nulls`` are bound, so an expression that reads any other variable, braced or
    bare, raises an unbound-name error. Returns ``("null", None)``, ``("value", v)``, or None
    when the outcome cannot be told: an evaluation error, an unbound name, an empty-string
    result, or linkml-map not importable.
    """
    try:
        from linkml_map.utils.eval_utils import eval_expr_with_mapping
    except ImportError:
        return None
    try:
        v = eval_expr_with_mapping(expr, {**{r: None for r in nulls}, "NULL": None},
                                   strict=True)
    except Exception:  # noqa: BLE001 - an error or an unbound name is not a known outcome
        return None
    if v == "":
        return None
    return ("null", None) if v is None else ("value", v)


def _null_status_impact(class_def: dict, phv: str, uncovered: set[str],
                        detail_index: dict[str, dict], sub) -> tuple[str, str]:
    """(severity, impact) of a Condition row whose data PHV ``phv`` is null at ``uncovered``.

    In linkml-map a null ``populated_from`` value skips ``value_mappings``; the slot then
    takes ``value_if_missing`` when one is set, and is null otherwise. ``value_if_missing`` does
    not apply to an ``expr`` slot, which is evaluated with the null.

    CRITICAL when the status is written with a value the source did not give: a
    ``value_if_missing`` fill, or an ``expr`` that computes a value from the null. WARNING when
    the status comes out null (a null required slot is rule 2.12's), or when the status does not
    read ``phv``. An ``expr`` whose result cannot be told stays CRITICAL.
    """
    u = ", ".join(sorted(uncovered))
    status = (class_def.get("slot_derivations") or {}).get("condition_status")
    status = status if isinstance(status, dict) else {}
    fill = status.get("value_if_missing")
    source = status.get("populated_from")
    expr = status.get("expr")
    if expr not in (None, ""):
        expr = str(expr)
        if phv not in PHV_RE.findall(expr):
            return "WARNING", _status_not_from(phv, u)
        names = _expr_names(expr)
        outcome = None if names is None else _expr_at_null(
            expr, {r for r in names if r == phv or _null_at(r, uncovered, detail_index, sub)})
        if outcome is None:
            return "CRITICAL", (f"condition_status is computed from a null source at [{u}] -> "
                                f"rows whose status does not come from a collected answer")
        kind, value = outcome
        if kind == "null":
            return "WARNING", (f"condition_status is computed from a null source at [{u}] and "
                               f"comes out null -> Condition rows with no status")
        return "CRITICAL", (f"condition_status is computed from a null source at [{u}] and "
                            f"comes out '{value}' -> rows asserting '{value}' where the variable "
                            f"was not collected")
    if source and phv in PHV_RE.findall(str(source)):
        if fill not in (None, ""):
            return "CRITICAL", (f"a null source at [{u}] skips value_mappings and is filled "
                                f"with value_if_missing '{fill}' -> rows asserting '{fill}' "
                                f"where the variable was not collected")
        return "WARNING", (f"a null source at [{u}] skips value_mappings and no "
                           f"value_if_missing is set, so condition_status is emitted null -> "
                           f"Condition rows with no status")
    return "WARNING", _status_not_from(phv, u)


def _status_not_from(phv: str, u: str) -> str:
    return (f"condition_status does not read {phv}, so the slots it feeds are null at [{u}] "
            f"-> Condition rows with those slots empty")


def _table_rows(detail_index: dict[str, dict], nonnull: dict[str, int],
                ids: ParticipantIds | None) -> dict[str, int]:
    """``{pht: row count}``: the largest non-null n of the table's participant-ID variables.

    Every row carries the participant ID, so its n is the row count. A table whose participant
    ID has no n is absent: 5.8 then exempts nothing there. Not the largest n of any variable --
    on a table where every column has gaps, that variable would be exempted while it has nulls.
    """
    if ids is None:
        ids = participant_ids(detail_index)
    rows: dict[str, int] = {}
    for phv, rec in detail_index.items():
        if not isinstance(rec, dict):
            continue
        pht, name = rec.get("pht"), rec.get("name")
        n = nonnull.get(phv)
        if pht and name and n and ids.accepts(name, pht, rec.get("description") or ""):
            rows[pht] = max(rows.get(pht, 0), n)
    return rows


def check_5_8_collection_interval(
    yaml_files: list[Path],
    hv_root: Path,
    detail_index: dict[str, dict],
    nonnull: dict[str, int] | None = None,
    ids: ParticipantIds | None = None,
) -> list[Finding]:
    """5.8: PHV collection interval vs visit case label mismatch.

    For every ``associated_visit`` that is a case() expression, at any depth, extracts the visit
    phase tokens its arms can emit and compares them against each data PHV's ``coll_interval``
    in the detail index. An arm no row the class's ``filter_rows`` admits can take is skipped:
    a filter that certainly rejects every code the arm tests for means the phase emits no rows.
    A filter that cannot be evaluated keeps the arm.

    If a data PHV is NOT collected at a phase that the case expression routes to, the pipeline
    processes rows for that phase with null data values.

    A label names a phase only through the cohort's own interval vocabulary: the tokens of every
    "Collected in:" interval in ``detail_index`` plus its declared sub-phases
    (:func:`_visit_ids.label_phase`). A label with no word, or several words, from it is not
    judged; each cohort with such labels gets one INFO saying 5.8 does not apply to them.

    dbGaP's "Collected in" is sometimes narrower than the data. A variable whose var_report
    non-null n (``nonnull``) equals its table's row count -- the n of the table's participant-ID
    variable, which every row carries -- has a value on every row of its table. When the table
    also holds rows at the uncovered phases (another of its variables was collected there), the
    variable is not null at them, and the mismatch is reported at INFO, not at its severity
    below. Not on a single-phase table: there a complete variable under the wrong label is
    exactly the defect. Not for a PHV that feeds a Condition's status, where a fill is what the
    severities below judge. A table with no participant-ID n, or a run with no ``nonnull``,
    exempts nothing. n counts a fill as a value, so the INFO says to check the value is real.

    Severity:
        CRITICAL -- Condition class mismatch whose status is written with a value the source did
                    not give: a value_if_missing fill, or an expr computing a value from the null
                    (or an expr whose result cannot be told)
        ERROR    -- Measurement/Observation class mismatch (null -> NaN)
        WARNING  -- Condition class mismatch whose status is emitted null, or does not read the
                    PHV
    """
    findings: list[Finding] = []
    intervals = [(v or {}).get("coll_interval") for v in detail_index.values()]
    rows_of = _table_rows(detail_index, nonnull, ids) if nonnull else {}
    # pht -> the phases any of its variables was collected at: a table with rows at a phase
    collected_by_pht: dict[str, set[str]] = {}
    for rec in detail_index.values():
        ph = parse_coll_interval_phases((rec or {}).get("coll_interval")) if rec else None
        if ph and rec.get("pht"):
            collected_by_pht.setdefault(rec["pht"], set()).update(ph)
    vocabularies: dict[str, set[str]] = {}
    unjudged: dict[str, set[str]] = {}       # cohort -> labels that name no phase

    for yaml_file in yaml_files:
        blocks_data = parse_yaml_safe(yaml_file)
        if not blocks_data:
            continue

        rel_path = yaml_file.relative_to(hv_root).as_posix()
        cohort = detect_cohort(yaml_file)
        sub = _visit_ids.sub_phases(cohort)
        if cohort not in vocabularies:
            vocabularies[cohort] = _visit_ids.interval_vocabulary(intervals, sub)
        vocab = vocabularies[cohort]

        for idx, block in enumerate(blocks_data):
            if not isinstance(block, dict):
                continue
            for site in _id_sites(block):
                if site.slot != "associated_visit" or site.class_name == "Visit":
                    continue
                visit_expr = site.expr
                if not CASE_USAGE_RE.search(visit_expr):
                    continue
                try:
                    visit_labels = _visit_ids.reachable_labels(visit_expr, site.admits)
                except _visit_ids.Unparsed:
                    continue

                # The phase each label names, through the cohort's interval vocabulary
                phase_of = {label: _visit_ids.label_phase(label, vocab) for label in visit_labels}
                unjudged.setdefault(cohort, set()).update(
                    label for label, p in phase_of.items() if p is None)
                case_phases = {p for p in phase_of.values() if p}
                if not case_phases:
                    continue

                class_name, class_def = site.class_name, site.class_def
                data_phvs = _class_data_phvs(class_name, class_def)
                if not data_phvs:
                    continue

                is_condition = class_name in _CONDITION_CLASSES

                for phv in sorted(data_phvs):
                    detail = detail_index.get(phv)
                    if not detail:
                        continue

                    ci = detail.get("coll_interval", "")
                    ci_phases = parse_coll_interval_phases(ci)
                    if ci_phases is None:
                        # Unstructured or missing coll_interval -> skip
                        continue

                    uncovered = case_phases - expand_ci_phases(ci_phases, sub)
                    if not uncovered:
                        continue

                    var_name = detail.get("name", phv)
                    covered_str = ", ".join(sorted(ci_phases))
                    uncovered_str = ", ".join(sorted(uncovered))

                    rows = rows_of.get(detail.get("pht"))
                    table_phases = expand_ci_phases(
                        collected_by_pht.get(detail.get("pht"), set()), sub)
                    feeds_status = is_condition and phv in str(
                        (class_def.get("slot_derivations") or {}).get("condition_status", ""))
                    if (rows and nonnull and nonnull.get(phv) == rows
                            and uncovered <= table_phases and not feeds_status):
                        findings.append(Finding(
                            file=rel_path, block=idx, check="5.8", severity="INFO",
                            message=(
                                f"{class_name} visit case includes phases [{uncovered_str}] "
                                f"that dbGaP does not list for {phv} ({var_name}, collected "
                                f"at [{covered_str}]), but its var_report n ({rows}) equals "
                                f"the rows of {detail.get('pht')}: it has a value on every "
                                f"row. Check that the value at [{uncovered_str}] is real, not "
                                f"a fill")))
                        continue

                    if is_condition:
                        severity, impact = _null_status_impact(
                            class_def, phv, uncovered, detail_index, sub)
                    else:
                        severity = "ERROR"
                        impact = (
                            f"null data at [{uncovered_str}] "
                            f"-> NaN rows in output"
                        )

                    findings.append(Finding(
                        file=rel_path,
                        block=idx,
                        check="5.8",
                        severity=severity,
                        message=(
                            f"{class_name} visit case includes phases "
                            f"[{uncovered_str}] but {phv} ({var_name}) "
                            f"is only collected at [{covered_str}]. "
                            f"{impact}"
                        ),
                    ))

    for cohort, labels in sorted(unjudged.items()):
        if labels:
            findings.append(Finding(
                f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.8", "INFO",
                _labels_not_applicable_message(cohort, labels, vocabularies[cohort])))
    return findings


def _labels_not_applicable_message(cohort: str, labels: set[str], vocab: set[str]) -> str:
    """The INFO 5.8 emits for visit labels that name no phase of the cohort's intervals."""
    shown = ", ".join(f"'{x}'" for x in sorted(labels)[:5])
    return _known_issues.with_example(
        f"5.8 not applicable to {len(labels)} visit label(s) of cohort {cohort}: no single word "
        f"of the label is a phase of its collection intervals "
        f"({' '.join(sorted(vocab)) or 'none'}), so collection-interval mismatches are not "
        f"checked for them", shown)


# -- Check 5.9: Visit uuid5 Format Compliance ---------------------------------

_UUID5_RE = re.compile(r'\buuid5\s*\(')
_CANONICAL_NS = "https://w3id.org/bdchm/Visit"


def check_5_9_uuid5_format(
    registry: VisitRegistry,
    visit_refs: list[VisitReference],
) -> list[Finding]:
    """5.9: Visit IDs should use uuid5 expressions, not plain value: strings.

    Checks:
      a) Visit blocks: every Visit block id: should use expr: with uuid5
      b) Entity files: every associated_visit should use expr: with uuid5
    """
    findings: list[Finding] = []

    # 5.9a: Visit blocks
    for vb in registry.blocks:
        if not vb.id_is_dynamic and vb.visit_id is not None:
            findings.append(Finding(
                file=vb.file,
                block=vb.block_index,
                check="5.9",
                severity="ERROR",
                message=(
                    f"Visit.id uses plain value: '{vb.visit_id}' -- "
                    f"should use expr: with uuid5() for deterministic, "
                    f"participant-scoped identifiers"
                ),
            ))

    # 5.9b: Entity file associated_visit references
    for ref in visit_refs:
        if not ref.is_dynamic and ref.visit_id is not None:
            findings.append(Finding(
                file=ref.file,
                block=ref.block_index,
                check="5.9",
                severity="ERROR",
                message=(
                    f"{ref.class_name}.associated_visit uses plain "
                    f"value: '{ref.visit_id}' -- should use expr: with "
                    f"uuid5() to match visit.yaml identifiers"
                ),
            ))

    return findings


# -- Check 5.10: Visit uuid5 Namespace Consistency ----------------------------


def _non_canonical_ns(expr: str) -> bool:
    """Whether a uuid5 id expression can emit an id under a namespace other than the canonical
    one. The namespace of every value the shared enumerator reads must EQUAL ``_CANONICAL_NS``
    (``.../VisitX`` and ``.../Visit/`` are other namespaces). An expression the enumerator cannot
    read falls back to a substring test, so an unreadable form is never passed silently."""
    try:
        values = _visit_ids.enumerate_ids(expr)
    except _visit_ids.Unparsed:
        return _CANONICAL_NS not in expr
    return any(v.namespace is not None and v.namespace != _CANONICAL_NS for v in values)


def check_5_10_uuid5_namespace(
    registry: VisitRegistry,
    visit_refs: list[VisitReference],
    yaml_files: list[Path],
    hv_root: Path,
) -> list[Finding]:
    """5.10: uuid5 expressions must use the canonical bdchm namespace URL.

    The standard namespace is 'https://w3id.org/bdchm/Visit'.
    Any uuid5 call using a different namespace will produce incompatible
    UUIDs that break visit-entity joins. Every ``associated_visit`` is read, at any depth.
    """
    findings: list[Finding] = []

    # Visit blocks
    for vb in registry.blocks:
        if vb.id_expr and "uuid5" in vb.id_expr and _non_canonical_ns(vb.id_expr):
            findings.append(Finding(
                file=vb.file,
                block=vb.block_index,
                check="5.10",
                severity="CRITICAL",
                message=(
                    f"Visit.id uuid5 uses non-canonical namespace -- "
                    f"must use '{_CANONICAL_NS}'. Mismatched namespaces "
                    f"produce incompatible UUIDs"
                ),
            ))

    for yf in yaml_files:
        rel_path = yf.relative_to(hv_root).as_posix()
        for idx, block in enumerate(parse_yaml_safe(yf) or []):
            for site in _id_sites(block):
                if site.slot != "associated_visit" or site.class_name == "Visit":
                    continue
                if "uuid5" in site.expr and _non_canonical_ns(site.expr):
                    findings.append(Finding(
                        file=rel_path,
                        block=idx,
                        check="5.10",
                        severity="CRITICAL",
                        message=(
                            f"{site.class_name}.associated_visit uuid5 uses "
                            f"non-canonical namespace -- must use "
                            f"'{_CANONICAL_NS}'"
                        ),
                    ))

    return findings


#: Fallback names of a participant-ID variable, used ONLY when the cohort's detail index names
#: no study subject ID (:func:`participant_ids`), and reported as a 5.11 WARNING when used.
#: The metadata derivation finds every current cohort's ID itself (hv-lint/HV-Lint-Reference.md,
#: 5.11), so a name absent here is not a defect.
FALLBACK_PARTICIPANT_ID_NAMES = frozenset(n.casefold() for n in (
    "shareid", "SUBJECT_ID", "SUBJID", "Individual_ID", "sidno", "New_SUBJID", "GENEVA_ID",
))

#: The column dbGaP adds to every distributed data file. It is in no data dictionary, so no
#: detail index can name it; a bare ``{dbGaP_Subject_ID}`` seed is a participant ID everywhere.
_DBGAP_SUBJECT_COLUMN = "dbgap_subject_id"

#: Tokens that make a variable an identifier, and tokens that make it an identifier of something
#: other than a participant -- a sample, a family, a cohort or group code (FHS idtype reads
#: "cohort identifier") -- so a seed on those is still an ERROR.
_ID_TOKENS = frozenset({"id", "identifier", "identification", "subjid", "subjectid"})
_NOT_PARTICIPANT_TOKENS = frozenset({
    "sample", "samp", "sampid", "sampleid", "family", "famid", "vial", "analyte",
    "cohort", "type", "idtype", "group", "visit", "exam",
})
#: Tokens of a code that can never be a per-row visit key (5.11 b'). A visit or exam number can.
_CODE_TOKENS = _NOT_PARTICIPANT_TOKENS - {"visit", "exam"}


def _tokens(text: str) -> set[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text or "")
    return {t for t in re.split(r"[^0-9a-z]+", text.casefold()) if t}


@dataclass
class ParticipantIds:
    """Which dbGaP variables of one cohort are participant IDs, and where that answer came from.

    ``name`` is the study subject ID (casefolded) or ``None`` when the metadata names none, in
    which case ``fallback`` holds the reason and :data:`FALLBACK_PARTICIPANT_ID_NAMES` decides;
    :func:`check_5_11_participant_seed` reports every cohort whose seeds it decided.
    """
    name: str | None
    phts_with_name: frozenset[str] = frozenset()
    fallback: str | None = None

    def accepts(self, seed_name: str, pht: str | None, description: str = "") -> bool:
        folded = seed_name.casefold()
        if folded == _DBGAP_SUBJECT_COLUMN:
            return True
        if self.name is None:
            return folded in FALLBACK_PARTICIPANT_ID_NAMES
        if folded == self.name:
            return True
        # A table without the study subject ID (the dbGaP Subject and sample-mapping tables, a
        # GENEVA or ESP table) keys its rows by an identifier of its own: accepted only there,
        # and only when name or description reads as an identifier of a participant.
        if pht is None or pht in self.phts_with_name:
            return False
        toks = _tokens(seed_name) | _tokens(description)
        return bool(toks & _ID_TOKENS) and not toks & _NOT_PARTICIPANT_TOKENS


def participant_ids(detail_idx: dict[str, dict]) -> ParticipantIds:
    """The study subject ID of a cohort, from its detail index.

    dbGaP requires every subject-level dataset of a study to carry the submitted subject ID, so
    the name present in the most of the study's tables is that ID -- a structural signal, not a
    name list. Sample, family and cohort-code names are not candidates (FHS idtype, in 283 of
    586 tables, is a code; shareid is in 565). The winner must be in a strict majority of the
    tables and strictly ahead of the runner-up; otherwise the metadata does not answer, the
    fixed fallback list decides, and 5.11 says so. Per-cohort measurements:
    hv-lint/HV-Lint-Reference.md, 5.11.
    """
    names_by_pht: dict[str, set[str]] = {}
    for rec in detail_idx.values():
        if isinstance(rec, dict) and rec.get("pht") and rec.get("name"):
            names_by_pht.setdefault(rec["pht"], set()).add(rec["name"].casefold())
    n_tables = len(names_by_pht)
    if not n_tables:
        return ParticipantIds(None, fallback="the detail index lists no table")
    counts: dict[str, int] = {}
    for names in names_by_pht.values():
        for name in names:
            # A sample ID recurs as widely as the subject ID in a study with few tables (HCHS:
            # SAMPLE_ID and SUBJECT_ID are each in 3 of 5), and is never the participant.
            if not _tokens(name) & _NOT_PARTICIPANT_TOKENS:
                counts[name] = counts.get(name, 0) + 1
    if not counts:
        return ParticipantIds(None, fallback="every variable name is a sample, family or code")
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    top, n_top = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0
    if n_top * 2 <= n_tables or n_top == runner_up:
        return ParticipantIds(None, fallback=(
            f"no variable name recurs in a strict majority of its {n_tables} tables ahead of "
            f"every other ('{top}' is in {n_top}, the runner-up in {runner_up})"))
    return ParticipantIds(top, frozenset(p for p, names in names_by_pht.items() if top in names))


def _seeds(slot_def) -> list[_visit_ids.Seed]:
    out: list[_visit_ids.Seed] = []
    for v in _visit_ids.slot_ids(slot_def):
        if v.namespace is not None or not v.label:
            out.extend(v.seeds)
    return list(dict.fromkeys(out))


def check_5_11_participant_seed(
    yaml_files: list[Path], hv_root: Path, detail_idx: dict[str, dict],
    ids: ParticipantIds | None = None,
) -> list[Finding]:
    """5.11: the seed of every participant / visit id is the table's participant ID.

    For each Visit ``id``, ``associated_visit`` and ``associated_participant`` at any depth, the
    ``str({phv})`` seeds are read by the shared enumerator and checked BY NAME against the detail
    index:

      (a) a participant seed, or a visit seed when the level has no participant seed to compare
          with, that is not a participant ID (``idtype``, ``IDTYPE``, ...), as
          :func:`participant_ids` derives it from the same index;
      (b) a visit seed set that does not contain the participant seed set at the same level (the
          participant is inherited from the enclosing class when a nested one has none);
      (b') a visit seed beyond the participant seed -- a per-row key, for one Visit per contact on
          a table with several rows per participant -- that is itself a participant ID, is a
          variable of another table than the class's own, or reads as a code (sample, family,
          cohort, type, group: FHS idtype). An accepted per-row key is a WARNING once per table
          and key, so each new one is reviewed into the baseline;
      (c) an unqualified seed linkml-map cannot read bare (``bare_reference_problem``, the rule
          3.5 applies: only the class's own or inherited table), so participant and visit are
          emitted empty or the row raises.

    Name-based on purpose: shareid and idtype are adjacent accessions in FHS tables but the
    distance varies by table, so a distance rule would be wrong. One ERROR per reason, so a
    second defect in a block that is already a known issue is a finding of its own.
    """
    findings: list[Finding] = []
    if ids is None:
        ids = participant_ids(detail_idx)
    fallback_files: list[str] = []      # files whose seeds the fixed list decided
    # (table, per-row visit seed) -> (first file, first block, name, every (file, block))
    per_row: dict[tuple[str | None, str], tuple[str, int, str, set]] = {}

    def name_of(seed: _visit_ids.Seed) -> tuple[str | None, str | None, str]:
        if not seed.phv.startswith("phv"):
            return seed.phv, None, ""    # a bare column name such as {dbGaP_Subject_ID}
        rec = detail_idx.get(seed.phv)
        if not rec:
            return None, None, ""
        return rec.get("name"), rec.get("pht"), rec.get("description") or ""

    for yf in yaml_files:
        rel = yf.relative_to(hv_root).as_posix()
        blocks = parse_yaml_safe(yf) or []
        for idx, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            cds = list(iter_class_derivations(block.get("class_derivations")))
            if not cds:
                continue
            reasons: list[str] = []

            def level(cls_name, cls_def, tables, inherited):
                slots = cls_def.get("slot_derivations")
                if not isinstance(slots, dict):
                    return
                visit = _seeds(slots.get("id") if cls_name == "Visit"
                               else slots.get("associated_visit"))
                own_part = _seeds(slots.get("associated_participant"))
                part = own_part or inherited
                part_phvs = {s.phv for s in part}
                visit_phvs = {s.phv for s in visit}
                # Extras are judged only when the visit seed contains the participant seed;
                # otherwise (b) reports the mismatch and each visit seed is judged by (a).
                contained = bool(part_phvs) and part_phvs <= visit_phvs
                own_table = tables[-1] if tables else None
                tagged = [(s, True) for s in visit] + [(s, False) for s in own_part]
                for seed, in_visit in tagged:
                    name, pht, desc = name_of(seed)
                    label = f"{{{seed.phv}}}" + (f" ({name}, {pht})" if pht else "")
                    if name is None:
                        continue
                    if ids.name is None:
                        fallback_files.append(rel)
                    problem = (bare_reference_problem(tables, pht)
                               if pht and not seed.table else None)
                    if problem:
                        reasons.append(f"seed {label} is read bare but {problem}")
                    is_id = ids.accepts(name, pht, desc)
                    # A visit id is the participant seed plus, on a table with a row per contact,
                    # row-level keys (one Visit per contact; HV-Lint-Reference.md 5.11). An extra
                    # must come from the rows the class reads and must not be a second
                    # participant ID.
                    extra = in_visit and contained and seed.phv not in part_phvs
                    if not extra:
                        if not is_id:
                            reasons.append(f"seed {label} is not a participant ID")
                    elif is_id:
                        reasons.append(f"visit seed {label} is a second participant ID beside "
                                       f"the participant seed {sorted(part_phvs)}")
                    elif pht != own_table:
                        reasons.append(f"visit seed {label} keys rows of another table than "
                                       f"this class's {own_table}: a per-row key must come from "
                                       f"the rows the class reads")
                    elif (_tokens(name) | _tokens(desc)) & _CODE_TOKENS:
                        reasons.append(f"visit seed {label} is a code (sample, family, cohort, "
                                       f"type or group), not a per-row contact key")
                    else:
                        per_row.setdefault((pht, seed.phv), (rel, idx, name, set()))[3].add(
                            (rel, idx))
                if visit and part and not contained:
                    reasons.append(
                        f"visit seed {sorted(visit_phvs)} differs from participant "
                        f"seed {sorted(part_phvs)}: it must contain it")
                for slot_def in slots.values():
                    if isinstance(slot_def, dict):
                        for ncls, ndef in iter_nested_class_derivs(slot_def):
                            if isinstance(ndef, dict):
                                npht = ndef.get("populated_from")
                                level(ncls, ndef, tables + ((npht,) if npht else ()), part)

            for cls_name, cls_def in cds:
                top = cls_def.get("populated_from")
                level(cls_name, cls_def, (top,) if top else (), [])
            for reason in dict.fromkeys(reasons):
                findings.append(Finding(
                    file=rel, block=idx, check="5.11", severity="ERROR",
                    message=f"participant / visit id seed: {reason}",
                ))
    # Per-row keying is accepted, not silent: one WARNING per table and key, so every new key
    # needs a reviewed baseline row. Nothing here checks that the key varies per contact, so an
    # INFO would let a wrong key (a measurement value) pass unseen.
    for (pht, phv), (rel, idx, name, sites) in sorted(per_row.items(), key=lambda kv: kv[1][:2]):
        findings.append(Finding(
            file=rel, block=idx, check="5.11", severity="WARNING",
            message=(f"participant / visit id seed: visit ids on {pht} key each row on {{{phv}}} "
                     f"({name}) as well as the participant -- one Visit per row, not per "
                     f"participant ({len(sites)} block(s))")))
    # A seed judged by the fixed list is not judged by the metadata: say so, once per cohort,
    # so a quiet 5.11 is not read as metadata-verified.
    if fallback_files:
        findings.append(Finding(
            file=fallback_files[0], block=0, check="5.11", severity="WARNING",
            message=(f"participant / visit id seed: the detail index names no study subject ID "
                     f"({ids.fallback}), so seeds were checked against the fixed fallback list "
                     f"{sorted(FALLBACK_PARTICIPANT_ID_NAMES)} instead")))
    return findings


# -- Index loading ------------------------------------------------------------

def load_phv_index(cache_dir: Path, cache_key: str) -> dict[str, str] | None:
    """The basic PHV->PHT index for a cohort, or ``None`` when absent.

    Raises ``_cohorts.CacheIntegrityError`` when its content is not what the manifest records.
    """
    if not (cache_dir / f"{cache_key}.json.gz").exists():
        return None
    return _cohorts.load_cache_artifact(cache_dir, cache_key)  # type: ignore[return-value]


def load_detail_index(cache_dir: Path, cache_key: str) -> dict[str, dict] | None:
    """The extended PHV detail index (with coll_interval) for a cohort, or ``None`` when absent.

    Raises ``_cohorts.CacheIntegrityError`` when its content is not what the manifest records.
    """
    if not (cache_dir / f"{cache_key}_detail.json.gz").exists():
        return None
    return _cohorts.load_cache_artifact(cache_dir, cache_key, "_detail")  # type: ignore[return-value]


# -- Main ---------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="HV-Lint Phase 5: Visit Structure Validation"
    )
    p.add_argument(
        "--cohort", default="all",
        help="Cohort to validate (e.g., ARIC, CHS) or 'all' (default: all)",
    )
    p.add_argument(
        "--fail-on", default="error",
        choices=["critical", "error", "high", "warning", "info"],
        help="Minimum severity to cause non-zero exit (default: error)",
    )
    p.add_argument(
        "--cache-dir", default=None,
        help="Directory with the release-keyed PHV and detail indexes (checks 5.3, 5.4, 5.8)",
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    # Stripped as `_cohorts.canonical_cohort` strips, so ` all` is `all` to Phases 3 and 5 alike.
    args.cohort = args.cohort.strip()
    _cohorts.set_cache_dir(args.cache_dir)
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"

    base_dir = find_transform_dir()
    hv_root = base_dir.parent

    # Determine which cohorts to process
    if args.cohort.lower() == "all":
        cohort_dirs = _cohorts.ingest_cohorts(base_dir)
    else:
        # Canonicalised through the same `_cohorts` resolver the Phase 3 validators use, because
        # this validator is also run directly: `HCHS-SOL` must name `HCHS-ingest`, and
        # `copdgene` must name `COPDGene-ingest` on a case-sensitive filesystem.
        cohort_dirs = [_cohorts.canonical_cohort(args.cohort, base_dir)]
    named = args.cohort.lower() != "all"

    all_findings: list[Finding] = []
    # Any check that COULD NOT RUN fails the run on its own, independent of `--fail-on`.
    # Reporting it as an ERROR finding is not enough: findings are weighed against the
    # threshold, so `--fail-on critical` turned "this cohort was never checked" into a PASS --
    # the exact reading the comment below the cohort loop exists to forbid. 29a4c5dd made only
    # the release-mismatch path mandatory and left the three missing-input paths behind it.
    unrun_check = False
    cohorts_processed = 0
    cohorts_skipped: list[str] = []
    scanned_files: list[Path] = []

    def unrun(finding: Finding) -> None:
        """Record a check that did not run: it fails the run at any --fail-on, and no
        known-issue entry or baseline rewrite may treat it as a finding that ran."""
        nonlocal unrun_check
        all_findings.append(_known_issues.mark_unrun(finding))
        unrun_check = True

    for cohort in cohort_dirs:
        ingest_dir = base_dir / study_dir_name(cohort)

        # A cohort NAMED on the command line with no ingest directory was never checked, so it
        # fails the run like any other unrun check; a WARNING skip here exits PASSED having read
        # nothing. `all` is derived from the directories, so it cannot reach this branch.
        if named and not ingest_dir.is_dir():
            unrun(Finding(
                file=f"priority_variables_transform/{study_dir_name(cohort)}/",
                block=-1,
                check="5.0",
                severity="ERROR",
                message=(f"No ingest directory for cohort '{args.cohort}' (looked for "
                         f"priority_variables_transform/{study_dir_name(cohort)}/), so Phase 5 DID NOT "
                         f"RUN for it"),
            ))
            cohorts_skipped.append(cohort)
            continue

        yaml_files = find_yaml_files(base_dir, cohort)

        # A spec Phase 5 cannot parse reads as empty to every check below, so its findings
        # vanish and a prune would remove their entries: it is an unrun check, at any --fail-on.
        unparsed = 0
        for yf in yaml_files:
            error = yaml_parse_error(yf)
            if error:
                unparsed += 1
                unrun(Finding(
                    file=yf.relative_to(hv_root).as_posix(), block=-1, check="5.0",
                    severity="ERROR",
                    message=(f"Could not parse {yf.name} ({error}), so Phase 5 DID NOT RUN on "
                             f"it"),
                ))

        # Visits are defined by Visit blocks in any spec file of the cohort (linkml-map merges
        # them all), not by a file name. With none, 5.1-5.12 cannot run: an unrun check whether
        # the cohort was named or found under `all`, at any --fail-on.
        registry = build_visit_registry(visit_files(yaml_files), hv_root)
        if registry is None:
            why = (f"; {unparsed} spec file(s) could not be parsed (see above)" if unparsed
                   else "")
            unrun(Finding(
                file=f"priority_variables_transform/{study_dir_name(cohort)}/",
                block=-1,
                check="5.0",
                severity="ERROR",
                message=(f"No Visit block found in any spec file for cohort {cohort}{why}, so "
                         f"Phase 5 DID NOT RUN for it"),
            ))
            cohorts_skipped.append(cohort)
            continue

        scanned_files.extend(yaml_files)
        # Every spec is scanned for associated_visit references; Visit classes are skipped
        # inside, so a file holding Visit blocks and entity blocks is read for both.
        non_visit_files = yaml_files

        cohort_refs: list[VisitReference] = []
        cohort_blocks: list[TransformBlock] = []
        for yf in non_visit_files:
            refs, blocks = scan_transform_file(yf, hv_root)
            cohort_refs.extend(refs)
            cohort_blocks.extend(blocks)

        # Print cohort header
        print(f"\n{'=' * 70}")
        print(f"Phase 5: {cohort}")
        print(f"  Visit blocks: {len(registry.blocks)}")
        print(f"  Visit labels: {len(registry.all_labels)}")
        print(f"  Dynamic IDs:  {'yes' if registry.uses_dynamic_ids else 'no'}")
        print(f"  Transform files: {len(non_visit_files)}")
        print(f"  Visit references: {len(cohort_refs)}")
        print(f"{'=' * 70}")

        # -- Run checks --

        cache_key = _cohorts.cache_key_for(cohort, args.cache_dir or "")

        # The value-count index feeds the fallback halves of 5.1 and 5.2, and 5.12. A missing
        # index is an unrun check, not an empty one: with stats = {} those rules still run but
        # skip their observed-code halves, so a clean exit would read as a pass.
        try:
            stats = (_css.load_stats_index(Path(args.cache_dir), cache_key)
                     if args.cache_dir else None)
        except _cohorts.CacheIntegrityError as exc:
            stats = {}
            unrun(Finding(
                f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.12", "ERROR",
                f"{exc} -- so the fallback-reachability halves of checks 5.1 and 5.2 and the "
                f"observed-code half of check 5.12 DID NOT RUN"))
        if stats is None:
            stats = {}
            where = (f"looked for '{cache_key}_stats.json.gz' in {args.cache_dir}"
                     if args.cache_dir else "no --cache-dir supplied")
            unrun(Finding(
                f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.12", "ERROR",
                f"no value-count index for {cohort} ({where}), so the fallback-reachability "
                f"halves of checks 5.1 and 5.2 and the observed-code half of check 5.12 DID NOT "
                f"RUN -- rebuild with: {_cohorts.stats_rebuild_command(cache_key)}"))
        def counts_for(phv, stats=stats):
            return stats[phv].counts if phv in stats else None

        # 5.1: Visit ID uniqueness
        all_findings.extend(check_5_1_uniqueness(registry, counts_for))

        # 5.2: Referential integrity
        all_findings.extend(check_5_2_referential_integrity(registry, cohort_refs, counts_for))

        # 5.12 (and 5.2 for fallback labels): id expressions the label rules could not check.
        all_findings.extend(check_5_12_id_coverage(yaml_files, hv_root, registry, counts_for))

        phv_index = None
        mismatch = None
        release_ok = True

        # A check that CANNOT run is reported as an ERROR against the cohort, not as a skip:
        # an unrun check that exits clean is indistinguishable from a passing one. Both the
        # "no directory was supplied" and "the file is not there" cases count.
        if not args.cache_dir:
            unrun(Finding(
                f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.3/5.4", "ERROR",
                f"no --cache-dir supplied, so check 5.3 and the PHV-index half of 5.4 DID NOT "
                f"RUN for {cohort} (5.4's structural checks still ran)"))
        else:
            # The release is checked here for the reason Phase 3 checks it: `cache_key_for`
            # falls back to a legacy cohort-named key when the declared release file is absent,
            # and a cache built from a superseded release reports PHVs that exist only in the
            # newer one as absent -- indistinguishable from a real mapping error. Reported as a
            # Finding, not an exit code, because Phase 5 reports per cohort.
            declared = _cohorts.declared_study(cohort, cache_dir=args.cache_dir)
            if not declared:
                unrun(Finding(
                    f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.3/5.4/5.8",
                    "ERROR",
                    f"{cohort} declares no dbGaP release, so the cache cannot be checked -- add "
                    f"{_cohorts.declaration_file(cohort)}"))
            else:
                mismatch = _cohorts.study_mismatch(args.cache_dir, cache_key, declared)
                if mismatch:
                    unrun(Finding(
                        f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.3/5.4/5.8",
                        "ERROR", f"declared release {declared}: {mismatch}"))

            # The release check is MANDATORY, so its finding is an unrun one: findings are
            # weighed against `--fail-on`, and `--fail-on critical` would reduce a
            # cache/version mismatch to advisory. It also must not go on to CHECK against the
            # mismatched index -- that reports PHVs absent from the wrong release as mapping
            # errors, the exact confusion the check exists to remove. So the index is not
            # loaded, which leaves 5.3/5.4/5.8 unrun, and the run fails independently of the
            # severity threshold. Phase 3 does the same by returning 1.
            #
            # Deliberately NOT `continue`: 5.6, 5.9 and 5.10 read no cache, and a cohort with a
            # stale cache should still have its visit structure reported.
            release_ok = bool(declared) and not mismatch

        integrity_error = None
        if args.cache_dir and release_ok:
            try:
                phv_index = load_phv_index(Path(args.cache_dir), cache_key)
            except _cohorts.CacheIntegrityError as exc:
                phv_index, integrity_error = None, exc
                unrun(Finding(
                    f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.3/5.4", "ERROR",
                    f"{exc} -- so check 5.3 and the PHV-index half of 5.4 DID NOT RUN"))
            if not phv_index and integrity_error is None:
                unrun(Finding(
                    f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.3/5.4", "ERROR",
                    f"no PHV index for {cohort} (looked for '{cache_key}.json.gz' in "
                    f"{args.cache_dir}), so check 5.3 and the PHV-index half of 5.4 DID NOT "
                    f"RUN (5.4's structural checks still ran)"))

        # 5.3: Visit <-> PHT consistency, against the authoritative PHV index
        if phv_index:
            all_findings.extend(
                check_5_3_visit_pht_consistency(registry, phv_index)
            )

        # 5.4: Age formula structural check
        all_findings.extend(check_5_4_age_formula(registry, phv_index))

        # 5.5 REMOVED 2026-09-10 -- it rested on a regex-derived visit cache; see the module
        # docstring. The signal now lives as an instrument, not as a check.

        # 5.6: Orphan visit references
        all_findings.extend(check_5_6_orphan_visits(registry, cohort_refs))

        # 5.7 REMOVED 2026-09-10 -- same reason as 5.5.

        # 5.8: Collection interval vs visit case mismatch
        if not release_ok:
            pass  # the release check above already reported it and failed the run
        elif not args.cache_dir:
            unrun(Finding(
                f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.8", "ERROR",
                f"no --cache-dir supplied, so check 5.8 DID NOT RUN for {cohort}"))
        else:
            try:
                detail_idx = load_detail_index(Path(args.cache_dir), cache_key)
            except _cohorts.CacheIntegrityError as exc:
                detail_idx, integrity_error = None, exc
                unrun(Finding(
                    f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.8", "ERROR",
                    f"{exc} -- so check 5.8 DID NOT RUN"))
            # An ABSENT detail index is an ERROR, by the same rule stated above the PHV index
            # guard: a missing file made 5.8 exit clean, which reads as a pass. Only a detail
            # index that is PRESENT and holds no intervals is a legitimate skip -- that is a
            # fact about the cohort, not a missing input.
            if integrity_error is not None and detail_idx is None:
                pass  # reported above; the run already fails
            elif detail_idx is None:
                unrun(Finding(
                    f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.8/5.11", "ERROR",
                    f"no detail index for {cohort} (looked for '{cache_key}_detail.json.gz' "
                    f"in {args.cache_dir}), so checks 5.8 and 5.11 DID NOT RUN"))
            else:
                # 5.11: participant / visit seeds, against the study subject ID the detail
                # index names
                ids = participant_ids(detail_idx)
                all_findings.extend(
                    check_5_11_participant_seed(yaml_files, hv_root, detail_idx, ids)
                )
                # Every variable's non-null n, for 5.8's every-row test. Absent or unreadable,
                # 5.8 exempts nothing, which is the rule's stricter reading.
                try:
                    nonnull = _css.load_nonnull_counts(Path(args.cache_dir), cache_key)
                except _cohorts.CacheIntegrityError:
                    nonnull = None
                # 5.8 reads only the "Collected in: P1 P2" format; free-text intervals (FHS date
                # ranges) name no visit, so a cohort holding only those is as unjudged as one
                # holding none.
                if _visit_ids.has_collection_intervals(
                        v.get("coll_interval") for v in detail_idx.values()):
                    all_findings.extend(
                        check_5_8_collection_interval(
                            yaml_files, hv_root, detail_idx, nonnull, ids
                        )
                    )
                else:
                    # A skip that prints nothing reads as "no mismatch": say it in the findings,
                    # so a 5.8 pass is not taken for coverage this cohort does not have. INFO, not
                    # WARNING: a fact about the cohort's metadata is not a defect to ratchet.
                    all_findings.append(Finding(
                        f"priority_variables_transform/{study_dir_name(cohort)}", 0, "5.8", "INFO",
                        _visit_ids.not_applicable_message("5.8", cohort)))

        # 5.9: Visit uuid5 format compliance
        all_findings.extend(check_5_9_uuid5_format(registry, cohort_refs))

        # 5.10: Visit uuid5 namespace consistency
        all_findings.extend(
            check_5_10_uuid5_namespace(
                registry, cohort_refs, yaml_files, hv_root
            )
        )

        cohorts_processed += 1

    # Known issues, stale entries and the WARNING ratchet (hv-lint/_known_issues.py).
    all_findings.extend(_known_issues.finalize(
        all_findings,
        checks={"5.0", "5.1", "5.2", "5.3", "5.4", "5.6", "5.8", "5.9", "5.10", "5.11", "5.12"},
        scanned_files=scanned_files, make_finding=Finding))

    # -- Print findings grouped by file --
    findings_by_file: dict[str, list[Finding]] = {}
    for f in all_findings:
        findings_by_file.setdefault(f.file, []).append(f)

    for file_path in sorted(findings_by_file):
        print(f"\n{file_path}")
        for finding in sorted(
            findings_by_file[file_path],
            key=lambda f: (SEVERITY_RANK.get(f.severity, 0) * -1, f.block),
        ):
            print(finding.terminal_line())
            if in_ci:
                print(finding.gh_annotation())

    # -- Summary --
    by_severity: dict[str, int] = {}
    for f in all_findings:
        by_severity[f.severity] = by_severity.get(f.severity, 0) + 1

    print(f"\n{'=' * 70}")
    print(f"Phase 5 Summary: {cohorts_processed} cohort(s) processed, "
          f"{len(cohorts_skipped)} skipped")
    print(f"  Total findings: {len(all_findings)}")
    for sev in ["CRITICAL", "ERROR", "HIGH", "WARNING", "INFO"]:
        if sev in by_severity:
            print(f"    {sev}: {by_severity[sev]}")
    if cohorts_skipped:
        print(f"  Skipped: {', '.join(cohorts_skipped)}")

    # -- Exit code --
    fail_rank = SEVERITY_RANK[args.fail_on.upper()]
    blocking = [
        f for f in all_findings
        if SEVERITY_RANK.get(f.severity, 0) >= fail_rank
    ]
    if blocking:
        print(f"\nFAILED: {len(blocking)} findings at or above "
              f"'{args.fail_on}' severity")
    if unrun_check:
        # Independent of `--fail-on`: a threshold that can downgrade the mandatory release
        # check to advisory is not a mandatory check. Stated beside a blocking failure too, so
        # the run always says that a check did not run.
        print("\nFAILED: at least one check DID NOT RUN -- a named cohort has no ingest "
              "directory, a cohort has no Visit block in any spec file, a spec could not be "
              "parsed, the mandatory dbGaP release check did not pass, or a required cache "
              "input was missing (see the ERROR findings above). This is not weighed against "
              "--fail-on.")
    if blocking or unrun_check:
        return 1
    else:
        if all_findings:
            print(f"\nPASSED (with {len(all_findings)} advisory findings "
                  f"below fail threshold)")
        else:
            print("\nPASSED (no findings)")
        return 0


if __name__ == "__main__":
    sys.exit(main())
