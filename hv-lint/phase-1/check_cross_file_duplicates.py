#!/usr/bin/env python3
"""HV-Lint Phase 1: identical blocks in different files of one cohort (Rule 1.12).

Rule 1.2 finds duplicate blocks inside one file. The same block can also
sit in two files -- a medication question mapped in both med_use.yaml and
tak_diuret.yaml, a heart-failure flag in both chf.yaml and hist_hrtfail.yaml
-- and then every participant gets the record twice. This check compares
blocks across all files of a cohort.

Two blocks are identical when they agree on all of:

    class, populated_from table, source (the status / value slot's
    source as linkml-map evaluates it, ``winning_source``, so a dead
    populated_from under an expr is ignored), concept (drug_concept /
    condition_concept / procedure_concept / observation_type),
    associated_visit, the status / value slot's value_mappings, the concept
    slot's value_mappings, and the class's filter_rows in a normalized form
    (the constants of an ``in`` / ``not in`` collection sorted), so two filters
    that differ only in the order of a membership list still match. Casts are
    kept: ``str({p}) == '1'`` and ``{p} == '1'`` admit different rows.

A top-level ``class_derivations`` is read in the mapping form and in either
list form (``- Condition: {...}`` or ``- name: Condition``).

An observation's value slot is the nested Quantity's value_decimal /
value_integer / value_concept, else its own value_enum / value_boolean /
value_string.

Provenance, age and other context slots are not compared: two blocks that
differ only there still emit the same fact twice. The finding names those
slots in its ``[example: ...]`` suffix, outside the known-issue fingerprint,
so editing one of them does not re-key the finding. The core message says
"Identical to" when the class-level keys (filter_rows, ...) are equal and
"Same records as" when they differ. Classes without a status
or value slot (Visit, Person, Demography, ...), and blocks whose status /
value slot has no source, are compared on their whole body, so only true
copies match.

Checks:
    1.12  Cross-file identical blocks

Usage:
    python hv-lint/phase-1/check_cross_file_duplicates.py
    python hv-lint/phase-1/check_cross_file_duplicates.py --cohort FHS
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _paths import cohort_of_path, find_transform_dir, spec_files  # noqa: E402
import _expr  # noqa: E402
import _known_issues  # noqa: E402
# SOURCE_KEYS / key_is_set stay importable from this module for callers that read them here.
from _derivations import (  # noqa: E402,F401
    IMPLICIT_SOURCE, SOURCE_KEYS, iter_class_derivations, iter_nested_class_derivs, key_is_set,
    winning_source,
)

SEVERITY_RANK = {"CRITICAL": 5, "ERROR": 4, "HIGH": 3, "WARNING": 2, "INFO": 1}
PHV_RE = re.compile(r"phv\d{8}")

# class -> (concept slot, status/value slot). The value of a measurement
# sits in a nested Quantity and is handled separately.
CLASS_SLOTS: dict[str, tuple[str, str]] = {
    "Condition": ("condition_concept", "condition_status"),
    "DrugExposure": ("drug_concept", "exposure_status"),
    "Procedure": ("procedure_concept", "procedure_status"),
}
OBSERVATION_CLASSES = {"MeasurementObservation", "Observation", "SdohObservation"}



@dataclass
class Finding:
    file: str
    block: int
    check: str
    severity: str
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


@dataclass(frozen=True)
class BlockRef:
    file: str      # cohort-relative, e.g. "FHS-ingest/med_use.yaml"
    block: int


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def _d(val) -> dict:
    return val if isinstance(val, dict) else {}


def _src(slot: dict) -> str:
    """The source linkml-map evaluates for ``slot`` (:func:`winning_source`), as text.

    The identity keys on the EVALUATED source, so two blocks whose effective exprs differ never
    fingerprint identical through a shared dead ``populated_from`` (rule 1.13). A scalar source
    is its own text; a ``unit_conversion`` also names the ``populated_from`` column it reads;
    any other structured source is its canonical JSON. A slot with no source set (the implicit
    same-name column) or an empty ``value`` gives "".
    """
    winner = winning_source(slot)
    if winner == IMPLICIT_SOURCE:
        return ""
    val = slot[winner]
    if winner == "unit_conversion":
        return f"{slot.get('populated_from') or ''} {json.dumps(val, sort_keys=True, default=str)}"
    if isinstance(val, (dict, list)):
        return json.dumps(val, sort_keys=True, default=str)
    return str(val)


def _vm_sig(slot: dict) -> str:
    # value_mappings apply only on the populated_from path; under any other
    # source they are dead (rule 1.11) and say nothing about what is emitted.
    if winning_source(slot) != "populated_from":
        return ""
    vm = slot.get("value_mappings")
    if not isinstance(vm, dict):
        return ""
    return json.dumps({str(k): v for k, v in vm.items()}, sort_keys=True, default=str)


class _FilterNormalizer(ast.NodeTransformer):
    def visit_Compare(self, node: ast.Compare) -> ast.AST:
        self.generic_visit(node)
        for i, op in enumerate(node.ops):
            target = node.comparators[i]
            if (isinstance(op, (ast.In, ast.NotIn))
                    and isinstance(target, (ast.List, ast.Tuple, ast.Set))
                    and all(isinstance(e, ast.Constant) for e in target.elts)):
                elts = sorted(target.elts, key=lambda e: (type(e.value).__name__, repr(e.value)))
                node.comparators[i] = ast.Tuple(elts=elts, ctx=ast.Load())
        return node


def filter_sig(filter_rows) -> str:
    """A ``filter_rows`` expression in a form that ignores how equivalent filters are written.

    Constants of a membership collection are sorted (``in ['1', '0']`` == ``in ['0', '1']``):
    membership does not depend on order. Nothing else is rewritten; a cast such as ``str({p})``
    changes what linkml-map compares (a float-typed column reads ``1.0``), so a filter with a cast
    and one without are different filters. A filter that does not parse is returned verbatim; no
    filter is "".
    """
    if filter_rows is None or filter_rows == "":
        return ""
    tree = _expr.parse(str(filter_rows))
    if tree is None:
        return str(filter_rows)
    return ast.dump(_FilterNormalizer().visit(tree))


# An observation's value slots (BDCHM Observation / MeasurementObservation / SdohObservation),
# after the nested Quantity's.
OBSERVATION_VALUE_SLOTS = ("value_enum", "value_boolean", "value_string")
QUANTITY_VALUE_SLOTS = ("value_decimal", "value_integer", "value_concept")


def _observation_values(slots: dict) -> list[tuple[str, dict]]:
    """``[(slot name, derivation)]`` for every value slot an observation sets, the nested
    ``Quantity``'s first."""
    out: list[tuple[str, dict]] = []
    for qty_name, qty in iter_nested_class_derivs(slots.get("value_quantity")):
        if qty_name != "Quantity":
            continue
        qslots = _d(_d(qty).get("slot_derivations"))
        out.extend((name, _d(qslots[name])) for name in QUANTITY_VALUE_SLOTS if name in qslots)
    out.extend((name, _d(slots[name])) for name in OBSERVATION_VALUE_SLOTS if name in slots)
    return out


def block_identities(block: dict) -> list[tuple[str, tuple]]:
    """Return ``[(class_name, identity)]`` for each class in a block.

    The identity for a class with a status / value slot is
    ``(class, table, source, concept, visit, value_mappings, concept_mappings,
    filter)``. An observation's source and mappings are its first value slot's; a second value
    slot joins the mappings part, so two blocks that differ there are not merged. A class
    without a status / value slot, or whose slot has no source, is identified by its whole
    body, so only true copies match.
    """
    out: list[tuple[str, tuple]] = []
    if not isinstance(block, dict):
        return out
    for cls_name, cls_def in iter_class_derivations(block.get("class_derivations")):
        slots = _d(cls_def.get("slot_derivations"))
        table = str(cls_def.get("populated_from") or "")
        visit = _src(_d(slots.get("associated_visit")))
        if cls_name in CLASS_SLOTS:
            concept_slot, status_slot = CLASS_SLOTS[cls_name]
            status = _d(slots.get(status_slot))
            source = _src(status)
            concept_def = _d(slots.get(concept_slot))
            vm = _vm_sig(status)
        elif cls_name in OBSERVATION_CLASSES:
            values = _observation_values(slots)
            source = _src(values[0][1]) if values else ""
            concept_def = _d(slots.get("observation_type"))
            vm = _vm_sig(values[0][1]) if values else ""
            if len(values) > 1:
                vm += json.dumps([(name, _src(v), _vm_sig(v)) for name, v in values[1:]])
        else:
            source = ""
        if not source:
            body = json.dumps(cls_def, sort_keys=True, default=str)
            out.append((cls_name, (cls_name, "body", body)))
            continue
        concept = _src(concept_def)
        concept_vm = _vm_sig(concept_def)
        filt = filter_sig(cls_def.get("filter_rows"))
        out.append((cls_name, (cls_name, table, source, concept, visit, vm, concept_vm, filt)))
    return out


FILTER_REWRITTEN = "filter_rows wording"


def _classes(block) -> dict[tuple[str, int], dict]:
    """A block's classes keyed by ``(class name, occurrence)``: a list-form ``class_derivations``
    may name one class twice, and each occurrence is compared with its counterpart."""
    out: dict[tuple[str, int], dict] = {}
    for name, cd in iter_class_derivations(_d(block).get("class_derivations")):
        k = 0
        while (name, k) in out:
            k += 1
        out[(name, k)] = _d(cd)
    return out


def class_key_diff(a: dict, b: dict) -> set[str]:
    """Class-level keys other than ``slot_derivations`` whose value differs between two blocks.

    A ``filter_rows`` that differs only in writing (``filter_sig``) is named ``FILTER_REWRITTEN``.
    """
    ca, cb = _classes(a), _classes(b)
    diff: set[str] = set()
    for cls in set(ca) | set(cb):
        da, db = ca.get(cls, {}), cb.get(cls, {})
        for key in (set(da) | set(db)) - {"slot_derivations"}:
            va, vb = da.get(key), db.get(key)
            if va == vb:
                continue
            if key == "filter_rows" and filter_sig(va) == filter_sig(vb):
                diff.add(FILTER_REWRITTEN)
            else:
                diff.add(key)
    return diff


def _context_diff(a: dict, b: dict) -> list[str]:
    """What differs between two blocks of the same identity, sorted: the class-level keys of
    ``class_key_diff`` and the names of slots whose derivation differs."""
    ca, cb = _classes(a), _classes(b)
    diff = class_key_diff(a, b)
    for cls in set(ca) | set(cb):
        da, db = ca.get(cls, {}), cb.get(cls, {})
        x, y = _d(da.get("slot_derivations")), _d(db.get("slot_derivations"))
        for slot in set(x) | set(y):
            # `range: string` is a no-op annotation, not a difference.
            xs = {k: v for k, v in _d(x.get(slot)).items() if k != "range"}
            ys = {k: v for k, v in _d(y.get(slot)).items() if k != "range"}
            if xs != ys:
                diff.add(slot)
    return sorted(diff)


def context_detail(a: dict, b: dict) -> str:
    """What differs between two blocks of one identity, as text for ``with_example``. It is
    outside the fingerprint: editing a context slot of either copy must not re-key the finding."""
    differs = _context_diff(a, b)
    return (f"differs only in {', '.join(differs)}" if differs
            else "identical apart from `range:` annotations")


def find_cross_file_duplicates(
    cohort_blocks: dict[str, list[tuple[BlockRef, dict]]],
) -> list[Finding]:
    """Group identical blocks per cohort; flag groups that span two or more files.

    ``cohort_blocks`` maps cohort -> [(ref, block)], where ref.file is the
    cohort-relative path. One finding is emitted per extra file in a group,
    on that file, naming the first file as the other copy.
    """
    findings: list[Finding] = []
    for cohort in sorted(cohort_blocks):
        groups: dict[tuple, list[BlockRef]] = defaultdict(list)
        by_ref: dict[BlockRef, dict] = {}
        for ref, block in cohort_blocks[cohort]:
            by_ref[ref] = block
            for _cls, ident in block_identities(block):
                groups[ident].append(ref)
        for ident, refs in groups.items():
            files = sorted({r.file for r in refs})
            if len(files) < 2:
                continue
            first = min(refs, key=lambda r: (r.file, r.block))
            cls_name = ident[0]
            if ident[1] == "body":
                desc = f"{cls_name} (whole block identical)"
                source = ""
            else:
                table, source, concept = ident[1], ident[2], ident[3]
                desc = f"{cls_name} table={table} source={source[:60]} concept={concept[:60]}"
            for other in files:
                if other == first.file:
                    continue
                ref = min((r for r in refs if r.file == other), key=lambda r: r.block)
                # "Identical" is said only when the class-level keys (the filter) are equal too.
                lead = ("Same records as" if class_key_diff(by_ref[first], by_ref[ref])
                        else "Identical to")
                findings.append(Finding(
                    file=f"priority_variables_transform/{other}",
                    block=ref.block,
                    check="1.12",
                    severity="ERROR",
                    message=_known_issues.with_example(
                        f"{lead} {first.file} block {first.block}: {desc} -- "
                        f"same table, source, concept, visit and status mapping, "
                        f"so each record is emitted twice",
                        context_detail(by_ref[first], by_ref[ref]),
                    ),
                ))
    return findings


# ---------------------------------------------------------------------------
# File discovery / main
# ---------------------------------------------------------------------------


def find_yaml_files(base_dir: Path, cohort: str) -> list[Path]:
    """The spec files linkml-map reads for ``cohort`` (``_paths.spec_files``); settings-only
    files are left out."""
    return spec_files(base_dir, cohort, specs_only=True)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="HV-Lint Check 1.12: identical blocks across files of one cohort"
    )
    p.add_argument("--cohort", default="all",
                   help="Cohort to validate or 'all' (default: all)")
    p.add_argument(
        "--fail-on", default="error",
        choices=["critical", "error", "high", "warning", "info"],
        help="Minimum severity to cause non-zero exit (default: error)"
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"

    base_dir = find_transform_dir()
    yaml_files = find_yaml_files(base_dir, args.cohort)
    if not yaml_files:
        print(f"No YAML files found under {base_dir}")
        return 0

    cohort_blocks: dict[str, list[tuple[BlockRef, dict]]] = defaultdict(list)
    files_checked = 0
    blocks_checked = 0
    for file_path in yaml_files:
        rel = file_path.relative_to(base_dir).as_posix()
        cohort = cohort_of_path(file_path, base_dir)
        if cohort is None:
            continue
        try:
            with file_path.open(encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if data is None:
            continue
        blocks = data if isinstance(data, list) else [data]
        files_checked += 1
        for idx, block in enumerate(blocks):
            if isinstance(block, dict):
                blocks_checked += 1
                cohort_blocks[cohort].append((BlockRef(rel, idx), block))

    findings = find_cross_file_duplicates(cohort_blocks)

    # Known issues, stale entries and the WARNING ratchet (hv-lint/_known_issues.py).
    findings.extend(_known_issues.finalize(
        findings, checks={"1.12"}, scanned_files=yaml_files, make_finding=Finding))

    fail_rank = SEVERITY_RANK[args.fail_on.upper()]
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    by_file: dict[str, list[Finding]] = {}
    for f in findings:
        by_file.setdefault(f.file, []).append(f)

    print(f"{'='*70}")
    print("HV-Lint Check 1.12: Cross-File Identical Blocks")
    print(f"{'='*70}")
    print(f"Files checked:  {files_checked}")
    print(f"Blocks checked: {blocks_checked}")
    parts = [f"{counts[s]} {s}" for s in ("CRITICAL", "ERROR", "HIGH", "WARNING", "INFO")
             if counts.get(s, 0) > 0]
    print(f"Findings:       {', '.join(parts)}" if parts
          else "Findings:       None -- no block is repeated in another file")

    if by_file:
        print(f"\n{'-'*70}")
        for fpath in sorted(by_file):
            print(f"\n{fpath.replace('priority_variables_transform/', '')}:")
            for f in sorted(by_file[fpath], key=lambda x: (x.block, x.check)):
                print(f.terminal_line())
                if in_ci:
                    print(f.gh_annotation())

    blocking = [f for f in findings if SEVERITY_RANK.get(f.severity, 0) >= fail_rank]
    if blocking:
        print(f"\nFAILED: {len(blocking)} findings at or above '{args.fail_on}'")
        return 1
    if findings:
        print(f"\nPASSED (with {len(findings)} advisory findings below fail threshold)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
