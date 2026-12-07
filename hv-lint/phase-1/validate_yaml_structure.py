#!/usr/bin/env python3
"""HV-Lint Phase 1: YAML Structural & Formatting Checks.

Validates transformation YAML files for structural correctness.
No schema, no linkml imports, no dbGaP data required -- PyYAML only.

Checks:
    1.1  Expression syntax validation (balanced braces, non-empty)
    1.2  Duplicate block detection (rule 1.12 identity: class, table, source, concept, visit, mappings)
    1.3  Inline comment detection (trailing # on active code lines)
    1.4  Unquoted brace unit detection ({xxx}/yyy pattern not surrounded by quotes)
    1.5  Unquoted expr value starting with { (YAML will misparse as flow mapping)
    1.7  Semantic duplicate DrugExposure blocks (same source PHV, different vocab codes)
    1.9  Common typo detection (known misspellings in slot names and values)
    1.10 Space-in-key detection (illegal spaces in YAML key names)
    1.11 a mapping or populated_from modifier that linkml-map never applies (CRITICAL; e.g.
         value_mappings beside expr), or class_derivations and object_derivations on one slot
         (CRITICAL: the spec does not load, or the class_derivations never run)
    1.13 a source key that loses linkml-map's precedence (INFO for a dead populated_from, e.g.
         beside expr; WARNING for any other dead source)
    1.15 value_mappings key that does not parse as a string (ERROR: linkml-map never matches it)

Usage:
    python hv-lint/phase-1/validate_yaml_structure.py
    python hv-lint/phase-1/validate_yaml_structure.py --cohort ARIC
    python hv-lint/phase-1/validate_yaml_structure.py --fail-on critical
    python hv-lint/phase-1/validate_yaml_structure.py --file path/to/file.yaml
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _paths import find_transform_dir, is_spec_file, spec_files  # noqa: E402
import _known_issues  # noqa: E402
from _derivations import (  # noqa: E402
    IMPLICIT_SOURCE, SOURCE_KEYS, iter_class_derivations, key_is_set, walk_slot_derivations,
    winning_source,
)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_cross_file_duplicates as xfd  # noqa: E402  (rule 1.12 owns block identity)

TRANSFORM_DIR = find_transform_dir()




# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Precompiled regex
_EMPTY_VAR_REF_RE = re.compile(r"\{\{\s*\}\}")

# Inline comment detection: active YAML line with trailing # comment.
# Matches lines where a YAML key-value pair is followed by a # comment.
# Excludes:
#   - Standalone comment lines (entire line starts with #)
#   - Lines where # is inside a quoted string
#   - Lines that are blank
# This is a heuristic -- it catches the common patterns but may miss edge
# cases involving complex quoting. Known safe for HV YAML files.
_INLINE_COMMENT_RE = re.compile(
    r"""
    ^                          # start of line
    (\s*)                      # leading whitespace
    (?!\#)                     # NOT a standalone comment line
    (.+?)                      # active YAML content (non-greedy)
    \s+                        # whitespace before comment
    \#\s                       # hash + space = inline comment
    (.+)                       # comment text
    $                          # end of line
    """,
    re.VERBOSE,
)

# Check 1.4: Unquoted UCUM unit value containing {xxx}/yyy pattern.
# Matches: value: {#}/wk  or  value: {servings}/wk  (not wrapped in quotes).
# The leading { causes YAML to treat the value as a flow mapping, silently
# misparsing it -- so this must run before yaml.safe_load.
_UNQUOTED_BRACE_UNIT_RE = re.compile(r"^\s+\w[\w_-]*:\s+\{[^}\s]+\}/\S")

# Check 1.5: Unquoted expr value starting with {.
# Matches: expr: {phv00112960} + ...  (no quote wrapping the value).
# Quoted forms like expr: "{phv...}" or expr: '{phv...}' are safe.
_UNQUOTED_EXPR_RE = re.compile(r"^\s+expr:\s+\{")

# Check 1.9: Common typo dictionary.
# Maps known misspellings -> correct spelling. Checked against raw file text.
# Sourced from HV-Audit Dimension 4 checks (4b, 4f) -- migrated to Lint for
# deterministic CI detection.
KNOWN_TYPOS: dict[str, str] = {
    "expsoure_provenance": "exposure_provenance",
    "expsoure": "exposure",
    "vetricular": "ventricular",
    "diagnoisis": "diagnosis",
    "observaton": "observation",
    "measurment": "measurement",
    "particpant": "participant",
    "assocated": "associated",
}

# Check 1.10: Space-in-key detection.
# Matches YAML keys with internal spaces (e.g., "populated from:" instead of
# "populated_from:"). These silently create wrong keys that the pipeline ignores.
_SPACE_IN_KEY_RE = re.compile(r"^\s+(populated from|slot derivations|class derivations|value mappings|object derivations|unit conversion|source unit)\s*:", re.IGNORECASE)

# Severity ranking for --fail-on filtering
SEVERITY_RANK = {"CRITICAL": 5, "ERROR": 4, "HIGH": 3, "WARNING": 2, "INFO": 1}

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class Finding:
    file: str
    block: int          # -1 for line-level checks (1.3)
    check: str          # e.g., "1.1"
    severity: str       # CRITICAL, ERROR, HIGH, WARNING, INFO
    message: str
    line: int = 0       # source line number (0 = unknown)

    def terminal_line(self) -> str:
        sev = self.severity[:5].ljust(5)
        loc = f"line {self.line:>4}" if self.line else f"block {self.block:>3}"
        return f"  {sev}  {loc}  [{self.check}] {self.message}"

    def gh_annotation(self) -> str:
        level = {
            "CRITICAL": "error", "ERROR": "error", "HIGH": "warning",
            "WARNING": "warning", "INFO": "notice",
        }.get(self.severity, "notice")
        file_esc = (self.file.replace("%", "%25").replace("\r", "%0D")
                    .replace("\n", "%0A").replace(":", "%3A").replace(",", "%2C"))
        msg_esc = self.message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        loc = f"block {self.block}" if not self.line else f"line {self.line}"
        return f"::{level} file={file_esc}::HV-Lint [{self.check}] {msg_esc} ({loc})"


# ---------------------------------------------------------------------------
# File discovery
# ---------------------------------------------------------------------------

def find_yaml_files(base_dir: Path, cohort: str) -> list[Path]:
    """Every YAML file linkml-map reads for ``cohort`` (``_paths.spec_files``), settings files
    included: the raw-text checks and the parse check read them all, and ``main`` runs the
    block rules on spec files only."""
    return spec_files(base_dir, cohort, specs_only=False)


# ---------------------------------------------------------------------------
# Check 1.1: Expression syntax validation
# ---------------------------------------------------------------------------

def check_expression_syntax(
    expr: str, class_name: str, slot_name: str,
    block_idx: int, rel_path: str
) -> list[Finding]:
    """Check 1.1: Basic expression syntax validation.

    - Balanced Jinja block delimiters: {%  ==  %}
    - Balanced Jinja variable delimiters: {{  ==  }}
    - Non-empty expression
    - No empty variable references ({{ }})
    """
    findings = []

    if expr.count("{%") != expr.count("%}"):
        findings.append(Finding(
            rel_path, block_idx, "1.1", "ERROR",
            f"Unbalanced {{% %}} in expr on {class_name}.{slot_name}"
        ))
    if expr.count("{{") != expr.count("}}"):
        findings.append(Finding(
            rel_path, block_idx, "1.1", "ERROR",
            f"Unbalanced {{{{ }}}} in expr on {class_name}.{slot_name}"
        ))

    if not expr.strip():
        findings.append(Finding(
            rel_path, block_idx, "1.1", "ERROR",
            f"Empty expr on {class_name}.{slot_name}"
        ))

    if _EMPTY_VAR_REF_RE.search(expr):
        findings.append(Finding(
            rel_path, block_idx, "1.1", "WARNING",
            f"Empty variable reference '{{{{ }}}}' in expr on {class_name}.{slot_name}"
        ))

    return findings


def _dotted(site) -> str:
    """A slot site's path as these rules print it: every level joined by ``.``."""
    return site.path.replace(">", ".")


def walk_expressions(block: dict, block_idx: int, rel_path: str) -> list[Finding]:
    """Check 1.1 on every ``expr`` of every slot derivation, at every depth."""
    findings: list[Finding] = []
    for site in walk_slot_derivations(block):
        expr = site.slot_def.get("expr")
        if isinstance(expr, str):
            cls_path = _dotted(site).rsplit(".", 1)[0]
            findings.extend(check_expression_syntax(
                expr, cls_path, site.slot_name, block_idx, rel_path))
    return findings


# ---------------------------------------------------------------------------
# Checks 1.11 / 1.13: slot keys linkml-map never reads
# ---------------------------------------------------------------------------

# Modifiers that linkml-map 0.6.1 applies only on the populated_from branch of
# ``ObjectTransformer._derive_slot``. ``missing_values`` is also applied on the implicit
# same-name-column branch. Under any other winning source each one is dead.
_POPULATED_FROM_MODIFIERS = (
    "value_mappings", "expression_mappings", "missing_values",
    "value_if_missing", "value_if_unmapped", "offset",
)
_IMPLICIT_MODIFIERS = frozenset({"missing_values"})

# Source keys that stay live beside a winner that reads them: ``perform_unit_conversion``
# (functions/unit_conversion.py) reads the slot's ``populated_from`` as its input column.
_READ_BY_WINNER = {"unit_conversion": frozenset({"populated_from"})}

_VERB = {
    "value": "emits the value",
    "unit_conversion": "runs the unit_conversion",
    "pivot_operation": "runs the pivot_operation",
    "expr": "evaluates the expr",
    "populated_from": "reads populated_from",
    "sources": "reads sources",
    "class_derivations": "builds the class_derivations",
    "object_derivations": "builds the object_derivations",
}


def _dead_keys(slot_def: dict) -> tuple[str, list[str], list[str]]:
    """``(winner, dead source keys, dead modifiers)`` for one slot derivation."""
    winner = winning_source(slot_def)
    keep = set(_READ_BY_WINNER.get(winner, ()))
    for keys in SOURCE_KEYS:
        if winner in keys:
            keep.update(keys)  # class_derivations and object_derivations are merged, not ranked
    dead_sources = [k for keys in SOURCE_KEYS for k in keys
                    if k not in keep and key_is_set(slot_def, k)]

    if winner == "populated_from":
        live_mods = frozenset(_POPULATED_FROM_MODIFIERS)
    elif winner == IMPLICIT_SOURCE:
        live_mods = _IMPLICIT_MODIFIERS
    else:
        live_mods = frozenset()

    dead_mods = [k for k in _POPULATED_FROM_MODIFIERS
                 if k not in live_mods and key_is_set(slot_def, k)]
    return winner, dead_sources, dead_mods


def check_dead_slot_keys(block: dict, block_idx: int, rel_path: str) -> list[Finding]:
    """Checks 1.11 / 1.13: every key on a slot derivation that linkml-map never reads.

    linkml-map 0.6.1 evaluates exactly one source per slot, the first that is set in the order
    ``value`` (not None), ``unit_conversion``, ``pivot_operation``, ``expr``, ``populated_from``,
    ``sources``, ``class_derivations`` (each truthy), else the source column of the slot's own
    name (``_derivations.SOURCE_KEYS``). The modifiers ``value_mappings``,
    ``expression_mappings``, ``missing_values``, ``value_if_missing``, ``value_if_unmapped`` and
    ``offset`` apply only on the ``populated_from`` branch (``missing_values`` on the implicit
    branch too).

    - 1.11 CRITICAL: a modifier that is never applied, e.g. ``value_mappings`` beside ``expr``:
      the raw source value is emitted unmapped (#701).
    - 1.13 INFO: a dead ``populated_from`` (beside ``expr`` or ``value``); it reads as the source
      but nothing is read from it. A ``populated_from`` beside ``unit_conversion`` is live: the
      conversion reads it.
    - 1.13 WARNING: any other dead source (an ``expr`` under a ``value``, a ``class_derivations``
      under a ``populated_from``, ...): a computation the author wrote never runs.
    - 1.11 CRITICAL: ``class_derivations`` and ``object_derivations`` both set on one slot
      (both truthy). On a slot of a top-level class linkml-map's spec scan rejects the spec
      (``SpecificationError``), so nothing in the cohort is translated. On a slot of a nested
      class the scan does not look, and the flattened ``object_derivations`` replace the
      ``class_derivations``, which never run.
    """
    findings: list[Finding] = []
    for site in walk_slot_derivations(block):
        path = _dotted(site)
        if (key_is_set(site.slot_def, "class_derivations")
                and key_is_set(site.slot_def, "object_derivations")):
            if site.depth == 0:
                msg = (f"class_derivations and object_derivations both set on {path} -- "
                       f"linkml-map refuses to load the spec: SpecificationError")
            else:
                msg = (f"class_derivations and object_derivations both set on {path} -- "
                       f"linkml-map replaces the class_derivations with the object_derivations, "
                       f"so the class_derivations never run")
            findings.append(Finding(rel_path, block_idx, "1.11", "CRITICAL", msg))
        winner, dead_sources, dead_mods = _dead_keys(site.slot_def)
        verb = _VERB.get(winner, f"reads the {winner}")
        for key in dead_mods:
            if winner == "expr" and key == "value_mappings":
                msg = (f"expr and value_mappings both set on {path} -- "
                       f"linkml-map evaluates the expr and silently ignores the mappings")
            elif winner == IMPLICIT_SOURCE:
                msg = (f"{key} set on {path} with no populated_from -- linkml-map reads the "
                       f"same-name column and never applies {key}")
            else:
                msg = (f"{winner} and {key} both set on {path} -- "
                       f"linkml-map {verb} and silently ignores {key}")
            findings.append(Finding(rel_path, block_idx, "1.11", "CRITICAL", msg))
        for key in dead_sources:
            if key == "populated_from" and winner == "expr":
                msg = (f"populated_from and expr both set on {path} -- "
                       f"linkml-map evaluates the expr and ignores populated_from")
            else:
                msg = (f"{key} and {winner} both set on {path} -- "
                       f"linkml-map {verb} and ignores {key}")
            severity = "INFO" if key == "populated_from" else "WARNING"
            findings.append(Finding(rel_path, block_idx, "1.13", severity, msg))
    return findings


def check_expr_with_value_mappings(block: dict, block_idx: int, rel_path: str) -> list[Finding]:
    """Checks 1.11 / 1.13 under their original entry point (see ``check_dead_slot_keys``)."""
    return check_dead_slot_keys(block, block_idx, rel_path)


def check_value_mapping_key_types(block: dict, block_idx: int, rel_path: str) -> list[Finding]:
    """Check 1.15: a ``value_mappings`` key whose parsed YAML type is not ``str`` is an ERROR.

    linkml-map (0.6.1) looks a source value up as ``value_mappings.get(str(v))``, and its
    SlotDerivation model rejects a non-string key: a bare ``0:`` parses as int 0, ``Yes:`` as
    True, ``~:`` as None, so the mapping never matches (or the spec does not load). Rules that
    compare codes (3.9, 3.15) stringify keys first and cannot see this. Quote every key.
    """
    findings: list[Finding] = []
    for site in walk_slot_derivations(block):
        vm = site.slot_def.get("value_mappings")
        if isinstance(vm, dict):
            for key in vm:
                if not isinstance(key, str):
                    findings.append(Finding(
                        rel_path, block_idx, "1.15", "ERROR",
                        f"value_mappings key '{key}' on {_dotted(site)} "
                        f"parses as {type(key).__name__}, not a string -- linkml-map "
                        f"matches str(source value) and never finds it; quote the key"
                    ))
    return findings


# ---------------------------------------------------------------------------
# Check 1.2: Duplicate block detection
# ---------------------------------------------------------------------------

def check_duplicates(blocks: list[dict], rel_path: str) -> list[Finding]:
    """Check 1.2: two blocks in one file that emit the same records.

    Uses rule 1.12's identity (class, table, source variable, concept, visit, status / value
    mappings) -- the same check at file scope, so the two rules cannot disagree on what a
    duplicate is. Blocks that read different source variables are never duplicates, which is
    what every blood-pressure replicate and per-drug block on main does. Context slots
    (provenance, ages) are not part of the identity: a pair that differs only there still emits
    the same status for the same person twice, so it is reported and the differing slots named.

    Each group of duplicates is anchored on the member with the smallest known-issue block
    identity, and every other member is reported against it. File order must not pick the
    reported block: swapping two blocks that differ would re-key the finding and leave its
    known-issue entry stale.
    """
    findings: list[Finding] = []
    groups: dict[tuple, list[int]] = {}
    for idx, block in enumerate(blocks):
        for _cls, identity in xfd.block_identities(block):
            members = groups.setdefault(identity, [])
            if idx not in members:
                members.append(idx)
    ki_ids = _known_issues.file_identities(blocks)
    for identity, members in groups.items():
        if len(members) < 2:
            continue
        anchor = min(members, key=lambda i: ki_ids[i])
        for idx in members:
            if idx == anchor:
                continue
            src = identity[2] if len(identity) > 3 else "whole body"
            # As in 1.12: the core says whether the class-level keys (the filter) agree; the
            # differing context slots go in the example, outside the fingerprint.
            verb = ("emits the same records as" if xfd.class_key_diff(blocks[anchor], blocks[idx])
                    else "is identical to")
            findings.append(Finding(
                rel_path, idx, "1.2", "ERROR",
                _known_issues.with_example(
                    f"Duplicate block: {identity[0]} on {identity[1] or 'no table'} reading "
                    f"{str(src)[:80]} {verb} block {anchor}",
                    xfd.context_detail(blocks[anchor], blocks[idx])),
            ))
    findings.sort(key=lambda f: f.block)
    return findings


# ---------------------------------------------------------------------------
# Check 1.7: Semantic duplicate DrugExposure blocks
# ---------------------------------------------------------------------------

def check_drug_exposure_duplicates(blocks: list[dict], rel_path: str) -> list[Finding]:
    """Check 1.7: Detect DrugExposure blocks with the same source PHV but different vocab codes.

    A common error pattern is mapping the same source variable (e.g., a
    yes/no medication question) to two DrugExposure blocks -- one with an
    ATC code and one with a VANDF code -- when only one vocabulary mapping
    is needed. This produces duplicate drug entries per participant.
    """
    findings: list[Finding] = []

    # Collect (block_idx, source_phv, concept_value) for all DrugExposure blocks
    drug_blocks: list[tuple[int, str, str]] = []

    for idx, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        for cls_name, cls_def in iter_class_derivations(block.get("class_derivations")):
            if cls_name != "DrugExposure":
                continue
            if not isinstance(cls_def, dict):
                continue
            slots = cls_def.get("slot_derivations")
            if not isinstance(slots, dict):
                continue

            # Extract source PHV from drug_concept
            dc = slots.get("drug_concept", {})
            if not isinstance(dc, dict):
                dc = {}
            dc_expr = dc.get("expr", "") or ""
            dc_value = dc.get("value", "") or ""
            dc_pf = dc.get("populated_from", "") or ""
            concept = dc_value or dc_expr

            # Extract the source PHV(s) from case() or value_mappings
            source_phv = dc_pf
            if not source_phv and dc_expr:
                # Extract PHV references from case() expressions
                phvs = sorted(set(re.findall(r'phv\d+', dc_expr)))
                source_phv = "|".join(phvs) if phvs else ""

            # Also check value_mappings source
            vm = dc.get("value_mappings")
            if isinstance(vm, dict) and not source_phv:
                # value_mappings keys are source values, not PHVs
                # The populated_from or expr is the source
                pass

            if source_phv:
                drug_blocks.append((idx, source_phv, concept))

    # Group by source_phv and flag groups with >1 distinct concept
    from collections import defaultdict
    by_source: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for idx, src, concept in drug_blocks:
        by_source[src].append((idx, concept))

    # Reported on the member with the smallest known-issue identity, as 1.2 anchors its groups:
    # the first in file order would move the WARNING, and re-key its row, when blocks swap.
    ki_ids = _known_issues.file_identities(blocks)
    for src, entries in by_source.items():
        if len(entries) < 2:
            continue
        concepts = set(c for _, c in entries)
        if len(concepts) < 2:
            continue
        # Multiple blocks, same source, different concepts -- likely duplicates
        block_ids = ", ".join(str(i) for i, _ in entries)
        concept_strs = ", ".join(sorted(concepts))
        anchor = min((i for i, _ in entries), key=lambda i: ki_ids[i])
        findings.append(Finding(
            rel_path, anchor, "1.7", "WARNING",
            f"DrugExposure blocks {block_ids} share source "
            f"'{src}' but map to different concepts: {concept_strs} -- "
            f"possible semantic duplicate (same medication, multiple vocabs)"
        ))

    return findings


# ---------------------------------------------------------------------------
# Check 1.3: Inline comment detection
# ---------------------------------------------------------------------------

def check_inline_comments(file_path: Path, rel_path: str) -> list[Finding]:
    """Check 1.3: Detect trailing inline comments on active YAML lines.

    Inline comments (e.g., `value: PRESENT # REVIEW`) are distinct from
    standalone comment lines (entire line starting with #).
    """
    findings: list[Finding] = []
    try:
        lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return findings

    for i, line in enumerate(lines, start=1):
        stripped = line.strip()
        # Skip blank lines and standalone comment lines
        if not stripped or stripped.startswith("#"):
            continue
        # Skip lines that are list items starting with "- #" (commented list items)
        if stripped.startswith("- #"):
            continue

        m = _INLINE_COMMENT_RE.match(line)
        if m:
            content = m.group(2).rstrip()
            comment = m.group(3).strip()
            # Avoid false positives: # inside quoted strings
            # Simple heuristic: if the content before # has unbalanced quotes,
            # the # is likely inside a string, not a comment.
            single_q = content.count("'")
            double_q = content.count('"')
            if single_q % 2 != 0 or double_q % 2 != 0:
                continue
            findings.append(Finding(
                rel_path, -1, "1.3", "ERROR",
                f"Inline comment: '{comment[:60]}' on active line",
                line=i,
            ))

    return findings


# ---------------------------------------------------------------------------
# Check 1.4 & 1.5: Raw-text pre-parse checks
# ---------------------------------------------------------------------------

def check_unquoted_brace_units(file_path: Path, rel_path: str) -> list[Finding]:
    """Check 1.4 & 1.5: Detect unquoted values that YAML misparsing as flow mappings.

    Check 1.4 -- unit values like `{#}/wk` or `{servings}/wk` not wrapped in quotes.
    Check 1.5 -- expr values that start with `{` not wrapped in quotes, e.g.:
                 `expr: {phv00112960} + {phv00112961} + {phv00112962}`

    Both cases: the leading `{` causes YAML to attempt flow-mapping parsing.
    This either produces a silent wrong value or a hard YAMLError. Must run
    before yaml.safe_load -- the parsed tree is already corrupt by then.

    Source: commits 4361f51 and 20888f4 (Check 1.4), commit 4361f51 (Check 1.5)
    on RTIInternational/NHLBI-BDC-DMC-HV feature/414-measobs-curation-fixes.
    """
    findings: list[Finding] = []
    try:
        lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return findings

    for i, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        # Check 1.4: any key whose value is {xxx}/yyy (unquoted)
        if _UNQUOTED_BRACE_UNIT_RE.match(line):
            findings.append(Finding(
                rel_path, -1, "1.4", "ERROR",
                f"Unquoted brace unit value -- YAML will misparse as flow mapping: "
                f"{stripped[:80]}",
                line=i,
            ))

        # Check 1.5: expr value starts with { (unquoted)
        if _UNQUOTED_EXPR_RE.match(line):
            findings.append(Finding(
                rel_path, -1, "1.5", "CRITICAL",
                f"Unquoted expr value starting with '{{' -- YAML will misparse as "
                f"flow mapping: {stripped[:80]}",
                line=i,
            ))

    return findings


# ---------------------------------------------------------------------------
# Check 1.9: Common typo detection
# ---------------------------------------------------------------------------

def check_common_typos(file_path: Path, rel_path: str) -> list[Finding]:
    """Check 1.9: Detect known misspellings in YAML file text.

    Scans the raw file text for entries in KNOWN_TYPOS dictionary.
    Reports each unique typo once per file with line numbers.
    """
    findings: list[Finding] = []
    try:
        text = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return findings

    text_lower = text.lower()
    for typo, correct in KNOWN_TYPOS.items():
        if typo.lower() in text_lower:
            # Find the first line containing the typo for reporting
            for i, line in enumerate(text.splitlines(), start=1):
                if typo.lower() in line.lower():
                    findings.append(Finding(
                        rel_path, -1, "1.9", "ERROR",
                        f"Typo '{typo}' detected (should be '{correct}')",
                        line=i,
                    ))
                    break  # One finding per typo per file
    return findings


# ---------------------------------------------------------------------------
# Check 1.10: Space-in-key detection
# ---------------------------------------------------------------------------

def check_space_in_key(file_path: Path, rel_path: str) -> list[Finding]:
    """Check 1.10: Detect YAML keys with illegal internal spaces.

    Keys like 'populated from:' (instead of 'populated_from:') are silently
    accepted by YAML parsers but create wrong keys that the pipeline ignores,
    causing silent data loss.
    """
    findings: list[Finding] = []
    try:
        lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return findings

    for i, line in enumerate(lines, start=1):
        m = _SPACE_IN_KEY_RE.match(line)
        if m:
            bad_key = m.group(1)
            correct_key = bad_key.replace(" ", "_")
            findings.append(Finding(
                rel_path, -1, "1.10", "CRITICAL",
                f"Space in key '{bad_key}:' (should be '{correct_key}:')",
                line=i,
            ))
    return findings


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="HV-Lint Phase 1: YAML structural & formatting checks"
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
        "--summary-file", default=None,
        help="Write a Markdown summary table to this file"
    )
    p.add_argument(
        "--summary-limit", type=int, default=50,
        help="Max findings to include in the Markdown summary (default: 50)"
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"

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

    for file_path in yaml_files:
        rel_path = file_path.as_posix()

        # -- Check 1.3: Inline comments (line-level, before YAML parse) --
        all_findings.extend(check_inline_comments(file_path, rel_path))

        # -- Check 1.4: Unquoted brace units (raw text, before YAML parse) --
        all_findings.extend(check_unquoted_brace_units(file_path, rel_path))

        # -- Check 1.9: Common typos (raw text, before YAML parse) --
        all_findings.extend(check_common_typos(file_path, rel_path))

        # -- Check 1.10: Space-in-key (raw text, before YAML parse) --
        all_findings.extend(check_space_in_key(file_path, rel_path))

        # Load YAML
        try:
            with file_path.open(encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
            all_findings.append(_known_issues.mark_unrun(Finding(
                rel_path, 0, "1.0", "ERROR", f"Failed to parse YAML: {e}"
            )))
            continue

        if data is None:
            all_findings.append(Finding(
                rel_path, 0, "1.0", "WARNING", "Empty file"
            ))
            continue

        # A settings file (_ids.yaml) has no class_derivations blocks: it is linted as text and
        # YAML above, and the block rules below do not read it.
        if not is_spec_file(file_path):
            continue

        blocks = data if isinstance(data, list) else [data]
        files_checked += 1


        # Per-block checks
        for idx, block in enumerate(blocks):
            blocks_checked += 1
            if not isinstance(block, dict):
                all_findings.append(Finding(
                    rel_path, idx, "1.0", "ERROR", "Block is not a YAML mapping"
                ))
                continue

            # 1.1: Expression syntax
            all_findings.extend(walk_expressions(block, idx, rel_path))

            # 1.11 / 1.13: slot keys linkml-map never reads
            all_findings.extend(check_dead_slot_keys(block, idx, rel_path))

            # 1.15: a value_mappings key that does not parse as a string
            all_findings.extend(check_value_mapping_key_types(block, idx, rel_path))

        # 1.2: Duplicate blocks within file
        all_findings.extend(check_duplicates(blocks, rel_path))

        # 1.7: Semantic duplicate DrugExposure blocks
        all_findings.extend(check_drug_exposure_duplicates(blocks, rel_path))

    # -----------------------------------------------------------------------
    # Report
    # -----------------------------------------------------------------------
    # Known issues, stale entries and the WARNING ratchet (hv-lint/_known_issues.py).
    all_findings.extend(_known_issues.finalize(
        all_findings, checks={"1.0", "1.1", "1.2", "1.3", "1.4", "1.5", "1.7", "1.9", "1.10", "1.11", "1.13", "1.15"}, scanned_files=yaml_files, make_finding=Finding,
        partial=bool(args.file)))

    fail_rank = SEVERITY_RANK[args.fail_on.upper()]

    counts: dict[str, int] = {}
    for f in all_findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1

    findings_by_file: dict[str, list[Finding]] = {}
    for f in all_findings:
        findings_by_file.setdefault(f.file, []).append(f)

    print(f"\n{'='*70}")
    print("HV-Lint Phase 1: YAML Structural & Formatting Results")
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
            # Shorten Windows absolute paths too
            if "priority_variables_transform" in short:
                short = short[short.index("priority_variables_transform") + len("priority_variables_transform/"):]
            print(f"\n{short}:")
            for f in sorted(findings_by_file[fpath],
                            key=lambda x: (x.line or x.block * 1000, x.check)):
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
    lines.append("## HV-Lint Phase 1: YAML Structural & Formatting Results\n")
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
                           f.file, f.line or f.block * 1000, f.check)
        )
        shown = sorted_findings[:limit]
        lines.append(f"### Findings (showing {len(shown)} of {len(findings)})\n")
        lines.append("| Severity | File | Location | Check | Message |")
        lines.append("|----------|------|----------|-------|---------|")
        for f in shown:
            short = f.file.replace("priority_variables_transform/", "")
            loc = f"line {f.line}" if f.line else f"block {f.block}"
            msg = (f.message.replace("\r", " ").replace("\n", " ")
                   .replace("|", "\\|"))
            lines.append(f"| {f.severity} | {short} | {loc} | {f.check} | {msg} |")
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
