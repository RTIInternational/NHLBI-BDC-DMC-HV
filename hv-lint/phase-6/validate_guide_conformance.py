#!/usr/bin/env python3
"""HV-Lint Phase 6: study-guide conformance (rules 6.0-6.6).

Compares every spec block with the v2 study guides in ``study_guide_VT/`` (#1025): the concept
codes a block can write, the output file it is in, the units it writes, HISTORICAL on a
permanent condition, and MeasurementObservationSet membership. Reads only the guide's TSV files
and the specs; no network.

Checks:
    6.0  Guide or spec not readable -- the check did not run (ERROR, unrun)
    6.1  Concept code not in the guide (ERROR)
    6.2  Code belongs to a concept of another output file (ERROR)
    6.3  Unit is not the concept's target_unit (ERROR)
    6.4  HISTORICAL status on a permanent concept (ERROR)
    6.5  Observation-set membership (ERROR)
    6.6  Guide and HV-Lint read different BDC-HM (ERROR)

A value no rule can read statically (an ``expr`` with no quoted code, a ``populated_from`` with
no ``value_mappings``, a code that resolves to more than one concept) is never guessed: it is
skipped and counted in the summary.

Usage:
    python hv-lint/phase-6/validate_guide_conformance.py
    python hv-lint/phase-6/validate_guide_conformance.py --cohort FHS
    python hv-lint/phase-6/validate_guide_conformance.py --inventory findings.tsv
"""

from __future__ import annotations

import argparse
import ast
import csv
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _cohorts  # noqa: E402
import _expr  # noqa: E402
import _known_issues  # noqa: E402
from _derivations import iter_class_derivations, iter_nested_class_derivs, winning_source  # noqa: E402
from _paths import find_transform_dir, spec_files, study_dir_name  # noqa: E402

CHECKS = {"6.0", "6.1", "6.2", "6.3", "6.4", "6.5", "6.6"}
CONCEPT_SLOTS = ("observation_type", "condition_concept", "procedure_concept", "drug_concept",
                 "observation_concept")
UNIT_CLASSES = ("MeasurementObservation", "SdohObservation")
PHASE2_FILE = Path(__file__).resolve().parent.parent / "phase-2" / "validate_model_conformance.py"
SEVERITY_RANK = {"CRITICAL": 5, "ERROR": 4, "HIGH": 3, "WARNING": 2, "INFO": 1}

# A quoted CURIE inside an expr. The local part excludes '/', so a quoted URL (a uuid5
# namespace) is never read as a code.
_QUOTED_CURIE_RE = re.compile(r"""["']([A-Za-z][A-Za-z0-9_.]*:[A-Za-z0-9_.\-]+)["']""")
_QUOTED_HISTORICAL_RE = re.compile(r"""["']HISTORICAL["']""")
_BDCHM_REF_RE = re.compile(r'^BDCHM_REF = "([^"]+)"$', re.M)


@dataclass
class Finding:
    file: str
    block: int
    check: str
    severity: str
    message: str
    slot: str = ""
    code: str = ""
    concept_ids: str = ""
    output_files: str = ""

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


# -- the guide ---------------------------------------------------------------------------------

class GuideError(Exception):
    """The guide directory cannot be read: Phase 6 does not run."""


@dataclass
class Guide:
    """The guide facts Phase 6 reads, keyed by ``concept_id`` and by code."""
    concepts: dict[str, dict[str, str]] = field(default_factory=dict)
    owners: dict[str, list[str]] = field(default_factory=dict)
    manifest: dict[str, str] = field(default_factory=dict)

    def active_owners(self, code: str) -> list[str]:
        return [c for c in self.owners.get(code, ()) if self.concepts[c]["lifecycle"] == "active"]

    @property
    def observation_sets(self) -> set[str]:
        return {c["observation_set"] for c in self.concepts.values() if c.get("observation_set")}


def _read_tsv(path: Path) -> list[dict[str, str]]:
    """Rows of a guide TSV, split on tabs with no quoting, as ``tools/check_guides.py`` reads
    them."""
    lines = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").split("\n")
    header = [h.strip() for h in lines[0].split("\t")] if lines else []
    rows = []
    for line in lines[1:]:
        if not line.strip():
            continue
        cells = [c.strip() for c in line.split("\t")]
        rows.append(dict(zip(header, cells + [""] * (len(header) - len(cells)))))
    return rows


def load_guide(guides_dir: Path) -> Guide:
    """Concepts (every ``* Concepts.tsv``), ``Codes.tsv`` and ``manifest.tsv``. A code is owned
    by the concept whose ``curie`` it is, and by every concept with a ``Codes.tsv`` row for it."""
    if not guides_dir.is_dir():
        raise GuideError(f"study-guide directory {guides_dir} does not exist")
    concept_files = sorted(guides_dir.glob("* Concepts.tsv"))
    for need in ("Codes.tsv", "manifest.tsv"):
        if not (guides_dir / need).is_file():
            raise GuideError(f"{guides_dir / need} does not exist")
    if not concept_files:
        raise GuideError(f"no '* Concepts.tsv' file in {guides_dir}")
    g = Guide()
    try:
        for path in concept_files:
            cls = path.name[: -len(" Concepts.tsv")]
            for row in _read_tsv(path):
                cid = row.get("concept_id", "")
                if not cid:
                    continue
                g.concepts[cid] = {**row, "class": cls}
                if row.get("curie"):
                    g.owners.setdefault(row["curie"], []).append(cid)
        for row in _read_tsv(guides_dir / "Codes.tsv"):
            cid, curie = row.get("concept_id", ""), row.get("curie", "")
            if cid in g.concepts and curie and cid not in g.owners.get(curie, ()):
                g.owners.setdefault(curie, []).append(cid)
        g.manifest = {r.get("key", ""): r.get("value", "") for r in
                      _read_tsv(guides_dir / "manifest.tsv")}
    except (OSError, UnicodeDecodeError) as exc:
        raise GuideError(f"cannot read the study guide in {guides_dir}: {exc}") from exc
    return g


# -- what a slot can write ---------------------------------------------------------------------

def _expr_results(node, out: set[str]) -> bool:
    """Collect the string results of an expr into ``out``: a string constant, both branches of a
    conditional, element ``[1]`` of each ``case()`` arm. False when any result is something else
    (a column, a call, a concatenation). ``None`` writes nothing."""
    if isinstance(node, ast.Constant):
        if node.value is None:
            return True
        if isinstance(node.value, str):
            out.add(node.value)
            return True
        return False
    if isinstance(node, ast.IfExp):
        body_ok = _expr_results(node.body, out)
        return _expr_results(node.orelse, out) and body_ok
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "case":
        ok = True
        for arm in node.args:
            if isinstance(arm, ast.Tuple) and len(arm.elts) == 2:
                ok = _expr_results(arm.elts[1], out) and ok
            else:
                ok = False
        return ok
    return False


def slot_values(slot, kind: str) -> tuple[set[str], bool]:
    """The values ``slot`` can write, and whether they are all known statically.

    Read from the source linkml-map evaluates (``winning_source``): a ``value``; a
    ``populated_from``'s ``value_mappings`` targets (none: unknown); an ``expr`` -- for
    ``kind="code"`` its quoted CURIEs, for ``kind="status"`` a quoted ``HISTORICAL``, for
    ``kind="unit"`` its string results (unknown when any result is not a constant). The
    ``value_if_missing`` / ``value_if_unmapped`` fallbacks count too.
    """
    if not isinstance(slot, dict):
        return set(), False
    out: set[str] = set()
    for k in ("value_if_missing", "value_if_unmapped"):
        v = slot.get(k)
        if isinstance(v, (str, int, float)) and not isinstance(v, bool):
            out.add(str(v))
    src = winning_source(slot)
    if src == "value":
        v = slot["value"]
        if isinstance(v, (str, int, float)) and not isinstance(v, bool):
            out.add(str(v))
            return out, True
        return out, False
    if src == "populated_from":
        vm = slot.get("value_mappings")
        if isinstance(vm, dict) and vm:
            out |= {str(t) for t in vm.values() if t is not None and not isinstance(t, bool)}
            return out, True
        return out, False
    if src == "expr":
        text = str(slot["expr"])
        if kind == "code":
            found = set(_QUOTED_CURIE_RE.findall(text))
            return out | found, bool(found)
        if kind == "status":
            if _QUOTED_HISTORICAL_RE.search(text):
                out.add("HISTORICAL")
            return out, True
        tree = _expr.parse(text)
        res: set[str] = set()
        ok = tree is not None and _expr_results(tree, res)
        return out | res, ok
    return out, False


@dataclass
class ClassSite:
    name: str
    spec: dict
    depth: int
    parent: str | None       # the enclosing class, None at the top level

    @property
    def slots(self) -> dict:
        sd = self.spec.get("slot_derivations")
        return sd if isinstance(sd, dict) else {}


def iter_classes(block):
    """Every class derivation of ``block`` at every depth, outermost first."""
    def walk(name, spec, depth, parent):
        site = ClassSite(name, spec, depth, parent)
        yield site
        for slot_def in site.slots.values():
            for ncls, nspec in iter_nested_class_derivs(slot_def):
                if isinstance(nspec, dict):
                    yield from walk(ncls, nspec, depth + 1, name)
    if isinstance(block, dict):
        for name, spec in iter_class_derivations(block.get("class_derivations")):
            if isinstance(spec, dict):
                yield from walk(name, spec, 0, None)


# -- the rules ---------------------------------------------------------------------------------

def _q(items) -> str:
    return ", ".join(f"'{i}'" for i in items)


def _output_files(guide: Guide, cids) -> list[str]:
    return sorted({guide.concepts[c]["output_file"] for c in cids})


def check_block(block, idx: int, rel: str, stem: str, guide: Guide,
                skipped: Counter) -> list[Finding]:
    """Rules 6.1-6.5 on one top-level block. One finding per rule, slot and offending code or
    value, however many nested classes write it."""
    out: dict[tuple, Finding] = {}

    def add(check, slot, code, msg, cids=(), ofs=()):
        key = (check, slot, code)
        if key not in out:
            out[key] = Finding(rel, idx, check, "ERROR", msg, slot=slot, code=code,
                               concept_ids=";".join(cids), output_files=";".join(ofs))

    for site in iter_classes(block):
        slots = site.slots
        # 6.1 / 6.2: every concept code the class can write.
        for slot_name in CONCEPT_SLOTS:
            if slot_name not in slots:
                continue
            codes, known = slot_values(slots[slot_name], "code")
            if not known:
                skipped[f"{slot_name} not statically known (6.1/6.2)"] += 1
            for code in sorted(codes):
                every = guide.owners.get(code, [])
                active = guide.active_owners(code)
                if not active:
                    why = (f"; only retired guide concept(s) {_q(every)} have it" if every else "")
                    add("6.1", slot_name, code,
                        f"{site.name}.{slot_name} writes '{code}', which is not the curie or a "
                        f"Codes.tsv code of any active study-guide concept{why}", every)
                    continue
                ofs = _output_files(guide, active)
                if stem not in ofs:
                    add("6.2", slot_name, code,
                        f"{site.name}.{slot_name} writes '{code}', a code of guide concept(s) "
                        f"{_q(active)} whose output_file is {_q(ofs)}, not '{stem}'",
                        active, ofs)

        # 6.3: the unit of a MeasurementObservation / SdohObservation with one guide concept.
        if site.name in UNIT_CLASSES and "value_quantity" in slots:
            units = [slot_values(nspec["slot_derivations"]["unit"], "unit")
                     for ncls, nspec in iter_nested_class_derivs(slots["value_quantity"])
                     if ncls == "Quantity" and isinstance(nspec.get("slot_derivations"), dict)
                     and "unit" in nspec["slot_derivations"]]
            if units:
                codes, known = slot_values(slots.get("observation_type"), "code")
                cids = sorted({c for code in codes for c in guide.active_owners(code)})
                if not known:
                    skipped["unit: observation_type not statically known (6.3)"] += 1
                elif not cids:
                    skipped["unit: observation_type has no guide concept, see 6.1 (6.3)"] += 1
                elif len(cids) != 1:
                    skipped["unit: observation_type resolves to several concepts (6.3)"] += 1
                elif not guide.concepts[cids[0]].get("target_unit"):
                    skipped["unit: concept has no target_unit (6.3)"] += 1
                else:
                    target = guide.concepts[cids[0]]["target_unit"]
                    for values, ok in units:
                        if not ok:
                            skipped["unit not statically known (6.3)"] += 1
                        for unit in sorted(values):
                            if unit != target:
                                add("6.3", "unit", unit,
                                    f"{site.name} unit '{unit}' is not the target_unit "
                                    f"'{target}' of guide concept '{cids[0]}'",
                                    cids, _output_files(guide, cids))

        # 6.4: HISTORICAL on a Condition whose concept is permanent.
        if site.name == "Condition" and "condition_status" in slots:
            status, _ = slot_values(slots["condition_status"], "status")
            if "HISTORICAL" in status:
                codes, known = slot_values(slots.get("condition_concept"), "code")
                owners = [guide.active_owners(c) for c in sorted(codes)]
                classes = {guide.concepts[c].get("status_class") for o in owners for c in o}
                if not known or not codes:
                    skipped["status: condition_concept not statically known (6.4)"] += 1
                elif not all(owners):
                    skipped["status: condition_concept has no guide concept, see 6.1 (6.4)"] += 1
                elif len(classes) != 1:
                    skipped["status: condition_concept spans several status_class (6.4)"] += 1
                elif classes == {"permanent"}:
                    for code, cids in zip(sorted(codes), owners):
                        add("6.4", "condition_status", code,
                            f"Condition.condition_status can write 'HISTORICAL', but "
                            f"condition_concept '{code}' is guide concept(s) {_q(cids)}, whose "
                            f"status_class is 'permanent'", cids, _output_files(guide, cids))

        # 6.5: a set's members are concepts of that set; a set concept is never written alone.
        if site.name == "MeasurementObservationSet":
            set_name = stem if stem in guide.observation_sets else None
            for ncls, nspec in iter_nested_class_derivs(slots.get("observations")):
                if ncls != "MeasurementObservation":
                    continue
                member = nspec.get("slot_derivations") or {}
                codes, _ = slot_values(member.get("observation_type"), "code")
                for code in sorted(codes):
                    cids = guide.active_owners(code)
                    if not cids:
                        continue
                    sets = sorted({guide.concepts[c].get("observation_set", "") for c in cids})
                    if set_name is None and sets != [""]:
                        skipped["set member: set not identified by its file name (6.5)"] += 1
                        continue
                    if set_name is not None and set_name in sets:
                        continue
                    has = (f"observation_set {_q(s for s in sets if s)}" if any(sets)
                           else "no observation_set")
                    where = f"set '{set_name}'" if set_name else "a MeasurementObservationSet"
                    add("6.5", "observation_type", code,
                        f"{where} has member observation_type '{code}', guide concept(s) "
                        f"{_q(cids)} with {has}", cids, _output_files(guide, cids))
        if site.name == "MeasurementObservation" and site.parent is None:
            codes, _ = slot_values(slots.get("observation_type"), "code")
            for code in sorted(codes):
                cids = guide.active_owners(code)
                sets = {guide.concepts[c].get("observation_set", "") for c in cids}
                if cids and "" not in sets:
                    add("6.5", "observation_type", code,
                        f"MeasurementObservation writes '{code}' outside a "
                        f"MeasurementObservationSet, but guide concept(s) {_q(cids)} belong to "
                        f"observation_set {_q(sorted(sets))}", cids, _output_files(guide, cids))
    return list(out.values())


def check_bdchm_ref(guide: Guide, guides_dir: Path, hv_root: Path,
                    phase2_file: Path = PHASE2_FILE) -> list[Finding]:
    """6.6: the guide's manifest pins the BDC-HM commit rule 2.7 reads (``BDCHM_REF``)."""
    try:
        rel = guides_dir.resolve().relative_to(hv_root.resolve()).as_posix() + "/manifest.tsv"
    except ValueError:
        rel = str(guides_dir / "manifest.tsv")
    m = _BDCHM_REF_RE.search(phase2_file.read_text(encoding="utf-8"))
    pin = m.group(1) if m else ""
    ref = guide.manifest.get("bdchm_ref", "")
    if ref and ref == pin:
        return []
    return [Finding(rel, -1, "6.6", "ERROR",
                    f"the study guide's bdchm_ref '{ref}' is not BDCHM_REF '{pin}' in "
                    f"hv-lint/phase-2/validate_model_conformance.py: rule 2.7 and the guide's "
                    f"_generated/bdchm_slots.tsv read different BDC-HM. Move both pins together "
                    f"and rebuild _generated/", code=ref)]


# -- entry point -------------------------------------------------------------------------------

INVENTORY_COLUMNS = ("rule", "cohort", "file", "block", "slot", "code_or_value",
                     "guide_concept_ids", "guide_output_files", "message")


def write_inventory(path: Path, findings: list[Finding], identities: dict) -> None:
    """Every 6.1-6.6 finding, one row each, its block named by its fingerprint identity."""
    rows = sorted((f for f in findings if f.check in CHECKS - {"6.0"}),
                  key=lambda f: (f.check, f.file, f.block, f.slot, f.code))
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(INVENTORY_COLUMNS)
        for f in rows:
            rel = _known_issues.cohort_relative(f.file)
            w.writerow([f.check, _known_issues.cohort_of(rel) or "", rel or f.file,
                        identities.get((rel, f.block), f.block), f.slot, f.code,
                        f.concept_ids, f.output_files, f.message])


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="HV-Lint Phase 6: study-guide conformance (6.0-6.6)")
    p.add_argument("--cohort", default="all",
                   help="Cohort to validate or 'all' (default: all)")
    p.add_argument("--fail-on", default="error",
                   choices=["critical", "error", "high", "warning", "info"],
                   help="Minimum severity to cause non-zero exit (default: error)")
    p.add_argument("--guides-dir", default=None,
                   help="Study-guide directory (default: <HV root>/study_guide_VT)")
    p.add_argument("--inventory", default=None,
                   help="Also write every 6.1-6.6 finding to this TSV file")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    base_dir = find_transform_dir()
    hv_root = base_dir.parent
    guides_dir = Path(args.guides_dir) if args.guides_dir else hv_root / "study_guide_VT"
    cohort = _cohorts.cohort_arg(args.cohort, base_dir)
    named = cohort != "all"

    findings: list[Finding] = []
    skipped: Counter = Counter()
    files = spec_files(base_dir, cohort, specs_only=True)
    if named:
        cohorts = [cohort]
    else:
        cohorts = sorted({c for f in files
                          if (c := _known_issues.cohort_of(_known_issues.cohort_relative(f)))})
    if named and not (base_dir / study_dir_name(cohort)).is_dir():
        findings.append(_known_issues.mark_unrun(Finding(
            f"priority_variables_transform/{study_dir_name(cohort)}/", -1, "6.0", "ERROR",
            f"No ingest directory for cohort '{args.cohort}', so Phase 6 DID NOT RUN for it")))
    elif named and not files:
        # A study folder that selects no spec file was not checked: reporting it clean is a skip
        # that reads as a pass.
        findings.append(_known_issues.mark_unrun(Finding(
            f"priority_variables_transform/{study_dir_name(cohort)}/", -1, "6.0", "ERROR",
            f"No spec file selected for cohort '{args.cohort}' in "
            f"priority_variables_transform/{study_dir_name(cohort)}/, so Phase 6 DID NOT RUN "
            f"for it")))

    guide: Guide | None = None
    try:
        guide = load_guide(guides_dir)
    except GuideError as exc:
        for c in cohorts:
            findings.append(_known_issues.mark_unrun(Finding(
                f"priority_variables_transform/{study_dir_name(c)}/", -1, "6.0", "ERROR",
                f"study guide not read, so Phase 6 DID NOT RUN: {exc}")))

    blocks_checked = 0
    identities: dict = {}
    if guide is not None:
        findings.extend(check_bdchm_ref(guide, guides_dir, hv_root))
        for path in files:
            rel = path.relative_to(hv_root).as_posix()
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
                findings.append(_known_issues.mark_unrun(Finding(
                    rel, -1, "6.0", "ERROR",
                    f"Could not parse {path.name}, so Phase 6 did not check it: "
                    f"{type(exc).__name__}")))
                continue
            if data is None:
                continue
            blocks = data if isinstance(data, list) else [data]
            if args.inventory:
                cr = _known_issues.cohort_relative(path)
                for i, ident in enumerate(_known_issues.file_identities(blocks)):
                    identities[(cr, i)] = ident
            for idx, block in enumerate(blocks):
                blocks_checked += 1
                findings.extend(check_block(block, idx, rel, path.stem, guide, skipped))

    if args.inventory:
        write_inventory(Path(args.inventory), findings, identities)

    findings.extend(_known_issues.finalize(findings, checks=CHECKS, scanned_files=files,
                                           make_finding=Finding))

    fail_rank = SEVERITY_RANK[args.fail_on.upper()]
    counts: Counter = Counter(f.severity for f in findings)
    by_rule: Counter = Counter(f.check for f in findings)
    print("=" * 70)
    print("HV-Lint Phase 6: Study-Guide Conformance (6.0-6.6)")
    print("=" * 70)
    print(f"Guide:          {guides_dir}")
    print(f"Files checked:  {len(files)}")
    print(f"Blocks checked: {blocks_checked}")
    parts = [f"{counts[s]} {s}" for s in ("CRITICAL", "ERROR", "HIGH", "WARNING", "INFO")
             if counts.get(s)]
    print(f"Findings:       {', '.join(parts) if parts else 'None'}")
    if by_rule:
        print("By rule:        " + ", ".join(f"{r}: {n}" for r, n in sorted(by_rule.items())))
    if skipped:
        print("Skipped, not statically resolvable (no finding):")
        for why, n in sorted(skipped.items()):
            print(f"  {n:>6}  {why}")

    by_file: dict[str, list[Finding]] = {}
    for f in findings:
        by_file.setdefault(f.file, []).append(f)
    if by_file:
        print(f"\n{'-' * 70}")
        for fpath in sorted(by_file):
            print(f"\n{fpath.replace('priority_variables_transform/', '')}:")
            for f in sorted(by_file[fpath], key=lambda x: (x.block, x.check, x.message)):
                print(f.terminal_line())
                if in_ci and f.severity != "INFO":
                    print(f.gh_annotation())

    unrun = [f for f in findings if getattr(f, "unrun", False)]
    blocking = [f for f in findings if SEVERITY_RANK.get(f.severity, 0) >= fail_rank]
    if blocking or unrun:
        print(f"\nFAILED: {len(blocking)} findings at or above '{args.fail_on}'"
              + (f"; {len(unrun)} check(s) did not run" if unrun else ""))
        return 1
    print("\nPASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
