#!/usr/bin/env python3
"""HV-Lint Phase 1: Cross-file PHT visit label consistency (Rules 1.8, 1.14).

Every data block names the visit(s) its rows belong to. Blocks that read the same dbGaP table
should agree on them. The unit of comparison is a block's label SET: a block whose
``associated_visit`` is a ``case()`` over a cohort or phase code legitimately emits several labels,
and two blocks of one multi-exam table legitimately emit different ones, so counting labels across
blocks (and calling the rarer one a copy-paste error) reports differences that are design.

Labels come from the shared enumerator (``_visit_ids``): comparison operands are never labels,
and a ``(True, ...)`` fallback arm (``FHS UNKNOWN VISIT``) is dropped.

Checks:
    1.8  Cross-file PHT visit label consistency
         - ERROR: a block with exactly one label disagrees with the exam its table encodes in
           its dbGaP short name (``ex<cohort>_<exam>s``, ``..._ex<NN>_<cohort>[b]_...``), for a
           cohort in TABLE_NAME_COHORTS only.
           This is the check that found #782's 11 real wrong labels.
         - ERROR: on any table, a block with exactly one label disagrees with a label carried by
           at least MAJORITY_MIN_BLOCKS of the table's other single-label blocks, making up at
           least MAJORITY_MIN_SHARE of them (a copy-paste label on a single-exam table).
         - WARNING: two blocks of one table carry label sets that overlap while neither contains
           the other, unless both are justified by dbGaP: every value variable of the block (one
           read only in filter_rows is not one) has a "Collected in:" interval c, and the block's
           label phases ph satisfy
           c <= ph <= c plus the cohort's sub-phases of c (_visit_ids.SUB_PHASES_BY_COHORT).
           Two blocks that each label exactly the phases their variables were collected at
           overlap by design.
    1.14 Visit label vs dbGaP exam (ERROR): a block with exactly one label names a different exam
         than its own dbGaP metadata does (VISIT_EVIDENCE): an ARIC value variable whose
         description's bracketed source says "Visit N" under a label other than ARIC EXAM N; a
         MESA table whose name says "ExamN" under a "MESA ... EXAM M" label. Catches the
         single-block table that 1.8's majority arm cannot (ARIC ATRFIB41 labelled EXAM 3).
         A cohort with no VISIT_EVIDENCE pattern gets one INFO "not applicable" finding, so a
         1.14 pass is never read as coverage the cohort does not have.

A missing input is a failure, never a skip: a cohort in TABLE_NAME_COHORTS (1.8's name arm) or
VISIT_EVIDENCE (1.14) whose index is absent exits 1 naming the check that did not run.
Every cohort's cache must hold the release the cohort declares (``_cohorts.release_check_error``,
the same check Phase 3 and Phase 5 run); a mismatch or an undeclared release exits 1.

Usage:
    python hv-lint/phase-1/check_cross_file_pht_consistency.py
    python hv-lint/phase-1/check_cross_file_pht_consistency.py --cohort MESA
    python hv-lint/phase-1/check_cross_file_pht_consistency.py --cache-dir <dir>
"""

from __future__ import annotations

import argparse
import functools
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "phase-3"))
from _paths import cohort_of_path, find_transform_dir, spec_files, study_dir_name  # noqa: E402
from _derivations import iter_class_derivations  # noqa: E402
import _known_issues  # noqa: E402
import _cohorts  # noqa: E402
import _visit_ids  # noqa: E402
import check_value_semantic as _cvs  # noqa: E402  (the shared detail-index loader)

TRANSFORM_DIR = find_transform_dir()

PHT_RE = re.compile(r"pht\d{6}")

SEVERITY_RANK = {"CRITICAL": 5, "ERROR": 4, "HIGH": 3, "WARNING": 2, "INFO": 1}

# FHS cohort codes as they appear in table short names and IDTYPE values.
FHS_COHORT_CODE = {
    "0": "ORIGINAL", "1": "OFFSPRING", "2": "NEW OFFSPRING SPOUSE", "3": "GENERATION 3",
    "7": "OMNI 1", "72": "OMNI 2",
}
# Cohorts whose dbGaP table short names encode the exam (expected_fhs_labels), so 1.8's
# table-name ERROR arm needs their ``_tables`` index; without it that arm has nothing to compare.
TABLE_NAME_COHORTS = frozenset({"FHS"})
_FHS_EXAM_SHORT_RE = re.compile(r"^ex(\d+)_(\d+)s$")
_FHS_EXAM_LONG_RE = re.compile(r"(?:^|_)ex(\d+)_(\d+)(b?)(?:_|$)")


_EXAM_RANGE_RE = re.compile(r"Exams?\s+(\d+)\s*-\s*(?:Exam\s+)?(\d+)", re.IGNORECASE)


def expected_fhs_labels(short_name: str, description: str = "") -> set[str] | None:
    """The visit labels an FHS table's dbGaP short name allows, or None when it encodes none.

    ``ex0_7s`` names Original Exam 7 but holds Exams 1-7, which its description says ("Original
    Cohort Exams 1 - 7"), so a description range widens the set. ``l_cortisol_ex06_1b_0495s``
    is Offspring Exam 6; its ``b`` marks a table shared with Omni 1, whose exam number is five
    lower (the Offspring / Omni 1 exam alignment). ``..._ex01_3b_...`` is Gen 3 Exam 1 shared
    with New Offspring Spouse and Omni 2. Derived ``vr_`` tables carry one column per exam, so
    their name encodes no single exam.
    """
    if short_name.startswith("vr_"):
        return None
    m = _FHS_EXAM_SHORT_RE.match(short_name)
    if m:
        cohort = FHS_COHORT_CODE.get(m.group(1))
        if not cohort:
            return None
        exam = int(m.group(2))
        r = _EXAM_RANGE_RE.search(description or "")
        exams = range(int(r.group(1)), int(r.group(2)) + 1) if r else [exam]
        return {f"FHS {cohort} EXAM {n}" for n in exams}
    m = _FHS_EXAM_LONG_RE.search(short_name)
    if not m:
        return None
    exam, code, shared = int(m.group(1)), m.group(2), m.group(3)
    if code == "1" and shared:
        return {f"FHS OFFSPRING EXAM {exam}", f"FHS OMNI 1 EXAM {exam - 5}"}
    if code == "3" and shared:
        return {f"FHS GENERATION 3 EXAM {exam}", f"FHS NEW OFFSPRING SPOUSE EXAM {exam}",
                f"FHS OMNI 2 EXAM {exam}"}
    cohort = FHS_COHORT_CODE.get(code)
    return {f"FHS {cohort} EXAM {exam}"} if cohort else None


def _extract_labels_from_expr(expr: str) -> set[str]:
    """The visit labels an ``associated_visit`` expression can emit, fallback arms excluded.

    Delegates to the shared enumerator, so 1.8 and Phase 5 read one parse of each expression.
    An expression the enumerator cannot model yields no labels.
    """
    try:
        return _visit_ids.labels(_visit_ids.enumerate_ids(str(expr)))
    except _visit_ids.Unparsed:
        return set()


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


@dataclass
class PhtVisitRef:
    """One data block's visit labels for the PHT it reads."""
    pht: str
    labels: frozenset[str]
    file: str
    block_index: int
    bdchm_class: str
    value_phvs: frozenset[str] = frozenset()
    identity: str = ""            # known-issue block identity (_known_issues.file_identities)
    filter_only_phvs: frozenset[str] = frozenset()   # value_phvs read only in filter_rows


# Rule 1.14: where a cohort's dbGaP metadata names a block's exam, and how its labels spell it.
# "description": the bracketed source of a value variable's description ("[Atrial Fibrillation.
# ATRFIB41. Visit 4]", "[TIA/Stroke Form, Cohort Visit 4]"); a number elsewhere in the text
# ("since visit 1") is not the variable's own visit. "table": the table's dbGaP short name
# ("MESA_Exam4Main", "MESA_AncilMesaLungExam3CT").
VISIT_EVIDENCE: dict[str, tuple[str, re.Pattern, re.Pattern]] = {
    "ARIC": ("description", re.compile(r"\[[^\]]*?\bvisit\s*(\d+)\b[^\]]*\]", re.I),
             re.compile(r"^ARIC EXAM (\d+)$")),
    "MESA": ("table", re.compile(r"exam(\d+)", re.I), re.compile(r"^MESA (?:.+ )?EXAM (\d+)$")),
}


@functools.lru_cache(maxsize=None)
def _cohort_of(rel_path: str) -> str:
    """The study token of a spec path (``_paths.cohort_of_path``), or "" outside any study
    folder."""
    return cohort_of_path(rel_path) or ""


def visit_evidence(cohort: str) -> tuple[str, re.Pattern, re.Pattern] | None:
    """The 1.14 rule of the cohort a study token names (``_cohorts.for_cohort``), or None."""
    return _cohorts.for_cohort(VISIT_EVIDENCE, cohort)


def is_table_name_cohort(cohort: str) -> bool:
    """Whether 1.8's table-name arm applies to the cohort a study token names."""
    return bool(_cohorts.for_cohort(dict.fromkeys(TABLE_NAME_COHORTS, True), cohort, False))


def not_applicable_114(cohort: str) -> Finding:
    """The INFO that says 1.14 judged nothing for ``cohort``: a skip is not a pass."""
    return Finding(
        f"priority_variables_transform/{study_dir_name(cohort)}", 0, "1.14", "INFO",
        f"1.14 not applicable: no visit-evidence pattern for cohort {cohort} (only "
        f"{', '.join(sorted(VISIT_EVIDENCE))} have one), so visit labels are not checked "
        f"against its dbGaP metadata")


def check_visit_vs_dbgap(
    all_refs: list[PhtVisitRef],
    table_names: dict[str, dict[str, str]],
    details: dict,
) -> list[Finding]:
    """Check 1.14: a single-label block whose own dbGaP metadata names a different exam.

    Every exam number the evidence names must differ from the label's for a finding, so a
    derived variable citing two visits under either one is not reported. A block whose label
    has no exam number (MESA LUNG CT, ARIC CHEM 2), or whose metadata names none, is not judged.
    """
    findings: list[Finding] = []
    rules: dict[str, tuple | None] = {}
    for ref in all_refs:
        cohort = _cohort_of(ref.file)
        if cohort not in rules:
            rules[cohort] = visit_evidence(cohort)
        rule = rules[cohort]
        if rule is None or len(ref.labels) != 1:
            continue
        kind, evidence_re, label_re = rule
        (label,) = ref.labels
        m = label_re.match(label)
        if not m:
            continue
        if kind == "table":
            name = (table_names.get(ref.pht) or {}).get("name", "")
            named = set(evidence_re.findall(name))
            source = f"its table {ref.pht} ({name})"
        else:
            named = set()
            cited = []
            for phv in sorted(ref.value_phvs):
                rec = details.get(phv)
                found = set(evidence_re.findall(rec.description or "")) if rec else set()
                if found:
                    named |= found
                    cited.append(f"{phv} ({rec.name})")
            source = "the dbGaP description of " + ", ".join(cited)
        named = {str(int(x)) for x in named}
        if named and m.group(1) not in named:
            word = "Exam" if kind == "table" else "Visit"
            findings.append(Finding(
                ref.file, ref.block_index, "1.14", "ERROR",
                f"{ref.pht}: this {ref.bdchm_class} block labels its rows '{label}', but "
                f"{source} names {word} {', '.join(sorted(named, key=int))} -- wrong visit label",
            ))
    return findings


def find_yaml_files(base_dir: Path, cohort: str) -> list[Path]:
    """The spec files linkml-map reads for ``cohort`` (``_paths.spec_files``); settings-only
    files are left out."""
    return spec_files(base_dir, cohort, specs_only=True)


def _extract_visit_refs(
    block: dict, block_idx: int, rel_path: str, identity: str = "",
) -> list[PhtVisitRef]:
    """One ref per top-level data class that reads a PHT and names a visit.

    Visit blocks (visit.yaml) define visits rather than reference them and are skipped.
    """
    refs: list[PhtVisitRef] = []
    for cls_name, cls_def in iter_class_derivations(block.get("class_derivations")):
        if cls_name == "Visit":
            continue
        pht = cls_def.get("populated_from")
        if not isinstance(pht, str) or not PHT_RE.fullmatch(pht):
            continue
        slot_derivs = cls_def.get("slot_derivations")
        if not isinstance(slot_derivs, dict):
            continue
        visit = slot_derivs.get("associated_visit")
        labels = frozenset(_visit_ids.labels(_visit_ids.slot_ids(visit)))
        if labels:
            refs.append(PhtVisitRef(pht, labels, rel_path, block_idx, cls_name,
                                    frozenset(_known_issues.value_phvs(cls_def)), identity,
                                    frozenset(_known_issues.filter_only_phvs(cls_def))))
    return refs


def _fmt(labels) -> str:
    return "{" + ", ".join(f"'{x}'" for x in sorted(labels)) + "}"


# A single-label block disagreeing with a strong majority of its table's single-label blocks is
# an ERROR. Warrant (all cohorts, 2026-10-08): of 5,573 single-label blocks on 566 tables, the
# largest share of "other" blocks agreeing on a different label that any block faces is 28%
# (ARIC pht012853, a wide multi-exam table). The 80% share carries the margin: at 80% the rule
# gives 0 findings at every block minimum from 1 to 5, so the minimum only decides how small a
# single-exam table it guards -- 2 arms 277 tables (4,858 blocks), 5 armed only 163 (4,409) and
# left MESA pht001205's 4 blocks unguarded. Keep 2 (a 1-1 split is no majority); lower the share
# only with a new census of that maximum.
MAJORITY_MIN_BLOCKS = 2
MAJORITY_MIN_SHARE = 0.8


def _majority_label(pht: str, candidates: list[PhtVisitRef],
                    refs: list[PhtVisitRef]) -> list[Finding]:
    """1.8 outside the FHS name rule: the #782 copy-paste label on a single-exam table."""
    singles = [r for r in refs if len(r.labels) == 1]
    counts = Counter(next(iter(r.labels)) for r in singles)
    out: list[Finding] = []
    for ref in candidates:
        if len(ref.labels) != 1:
            continue
        (label,) = ref.labels
        others = counts.copy()
        others[label] -= 1
        total = sum(others.values())
        if not total:
            continue
        top, n = max(others.items(), key=lambda kv: (kv[1], kv[0]))
        if top != label and n >= MAJORITY_MIN_BLOCKS and n / total >= MAJORITY_MIN_SHARE:
            out.append(Finding(
                ref.file, ref.block_index, "1.8", "ERROR",
                f"{pht}: this {ref.bdchm_class} block labels its rows '{label}', but {n} of the "
                f"{total} other single-label blocks of this table label theirs '{top}' -- likely "
                f"a copy-paste visit label",
            ))
    return out


def _justified(ref: PhtVisitRef, coll_intervals: dict[str, str]) -> bool:
    """Whether dbGaP's collection intervals account for every visit label of ``ref``.

    Each value variable needs a parseable "Collected in:" interval ``c``, and the block's label
    phases ``ph`` must satisfy ``c <= ph <= expand(c)``: every collected phase is labelled, and
    every labelled phase is collected (directly or as a declared sub-phase). A missing or
    unparseable interval, a label with no phase token, or no value variable is not justified.

    A variable read only in ``filter_rows`` is not a value variable here: it selects which rows
    the block takes, so its own interval says nothing about the labels (a COPDGene P1/P2 block
    filtering on ``phase_study``, collected P1-P3, is justified by its value variables alone).
    """
    measured = ref.value_phvs - ref.filter_only_phvs
    if not measured:
        return False
    ph = {_visit_ids.visit_phase_token(label) for label in ref.labels}
    if None in ph:
        return False
    sub = _visit_ids.sub_phases(_cohort_of(ref.file))
    for phv in measured:
        c = _visit_ids.parse_coll_interval_phases(coll_intervals.get(phv))
        if c is None or not c <= ph <= _visit_ids.expand_ci_phases(c, sub):
            return False
    return True


def _overlaps(a_set: frozenset, b_set: frozenset) -> bool:
    return bool(a_set & b_set) and not (a_set <= b_set or b_set <= a_set)


def overlap_cohorts(all_refs: list[PhtVisitRef]) -> set[str]:
    """The cohorts with a table whose blocks carry partially overlapping label sets: the only
    ones whose collection intervals 1.8's overlap arm reads."""
    by_pht: dict[str, set[frozenset]] = defaultdict(set)
    for ref in all_refs:
        by_pht[ref.pht].add(ref.labels)
    out: set[str] = set()
    hot = {pht for pht, sets in by_pht.items()
           if any(_overlaps(a, b) for a in sets for b in sets)}
    for ref in all_refs:
        if ref.pht in hot:
            out.add(_cohort_of(ref.file))
    return out


def check_cross_file_pht_consistency(
    all_refs: list[PhtVisitRef],
    table_names: dict[str, dict[str, str]] | None = None,
    coll_intervals: dict[str, str] | None = None,
) -> list[Finding]:
    """Check 1.8 over every data block of one run.

    ``table_names`` maps a PHT to its dbGaP short name (FHS's ``_tables`` index); without it the
    ERROR sub-check has nothing to compare against and only the overlap WARNING runs, which is
    why ``main()`` refuses to run a TABLE_NAME_COHORTS cohort whose index is absent. The
    table-name arm judges only blocks of a TABLE_NAME_COHORTS cohort: another study's table
    named ``exN_M`` encodes nothing about its visits. ``coll_intervals`` maps a PHV to its dbGaP
    ``coll_interval``; an overlap is suppressed only when both blocks are :func:`_justified`.
    """
    findings: list[Finding] = []
    table_names = table_names or {}
    coll_intervals = coll_intervals or {}

    by_pht: dict[str, list[PhtVisitRef]] = defaultdict(list)
    for ref in all_refs:
        by_pht[ref.pht].append(ref)

    for pht, refs in sorted(by_pht.items()):
        table = table_names.get(pht) or {}
        short = table.get("name", "")
        expected = expected_fhs_labels(short, table.get("description", "")) if short else None
        flagged: set[int] = set()
        if expected:
            for ref in refs:
                if (len(ref.labels) == 1 and is_table_name_cohort(_cohort_of(ref.file))
                        and not ref.labels <= expected):
                    flagged.add(id(ref))
                    findings.append(Finding(
                        ref.file, ref.block_index, "1.8", "ERROR",
                        f"{pht} ({short}) is {_fmt(expected)} by its dbGaP table name, but this "
                        f"{ref.bdchm_class} block labels its rows {_fmt(ref.labels)} -- wrong visit "
                        f"label",
                    ))

        findings.extend(_majority_label(pht, [r for r in refs if id(r) not in flagged], refs))

        sets = sorted({ref.labels for ref in refs}, key=lambda x: (len(x), sorted(x)))
        # Each label set's anchor is its block with the smallest known-issue identity, not the
        # first one scanned (as 1.2 and 5.1 anchor theirs): the WARNING names the anchor's file,
        # so a file added before it, or the file list reordered, must not re-key every row.
        first_block: dict[frozenset[str], PhtVisitRef] = {}
        for ref in refs:
            cur = first_block.get(ref.labels)
            if cur is None or ((ref.identity, ref.file, ref.block_index)
                               < (cur.identity, cur.file, cur.block_index)):
                first_block[ref.labels] = ref
        for i, a_set in enumerate(sets):
            for b_set in sets[i + 1:]:
                if _overlaps(a_set, b_set):
                    other = first_block[a_set]
                    a_ok = all(_justified(r, coll_intervals) for r in refs if r.labels == a_set)
                    for ref in refs:
                        if ref.labels == b_set:
                            if a_ok and _justified(ref, coll_intervals):
                                continue
                            findings.append(Finding(
                                ref.file, ref.block_index, "1.8", "WARNING",
                                f"{pht}: this block has visit labels {_fmt(b_set)}, which overlap "
                                f"{_fmt(a_set)} in {other.file.rsplit('/', 1)[-1]} block "
                                f"{other.block_index}, and neither contains the other -- check "
                                f"which visits the table holds",
                            ))
    return findings


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="HV-Lint Check 1.8: Cross-file PHT visit label consistency"
    )
    p.add_argument(
        "--cohort", default="all",
        help="Cohort to validate or 'all' (default: all)"
    )
    p.add_argument(
        "--fail-on", default="error",
        choices=["critical", "error", "high", "warning", "info"],
        help="Minimum severity to cause non-zero exit (default: error)"
    )
    p.add_argument(
        "--cache-dir", default=str(Path(__file__).resolve().parent.parent / "dbgap-cache"),
        help="Directory holding the table-name and detail indexes 1.8 / 1.14 read "
             "(default: hv-lint/dbgap-cache)"
    )
    return p.parse_args()


def main() -> int:
    args = parse_args()
    _cohorts.set_cache_dir(args.cache_dir)
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"

    base_dir = TRANSFORM_DIR
    hv_root = base_dir.parent
    yaml_files = find_yaml_files(base_dir, args.cohort)
    if not yaml_files:
        print(f"No YAML files found under {base_dir}")
        return 0

    all_refs: list[PhtVisitRef] = []
    files_checked = 0

    for file_path in yaml_files:
        rel_path = file_path.relative_to(hv_root).as_posix()

        try:
            with file_path.open(encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue

        if data is None:
            continue

        blocks = data if isinstance(data, list) else [data]
        files_checked += 1
        ids = _known_issues.file_identities(blocks)

        for idx, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            all_refs.extend(
                _extract_visit_refs(block, idx, rel_path, ids[idx])
            )

    cache_dir = Path(args.cache_dir)
    table_names: dict[str, dict[str, str]] = {}
    details: dict = {}
    findings_na: list[Finding] = []
    for name, key in _cohorts.cohorts_to_load(args.cohort, cache_dir, base_dir):
        # The release this component reads is checked before any of its metadata is used, so a
        # stale but valid cache cannot pass (or fail) 1.8 / 1.14 against the wrong release.
        release_error = _cohorts.release_check_error(name, cache_dir, key)
        if release_error:
            print(release_error, file=sys.stderr)
            return 1
        # The 1.14 detail read sits inside this try so an integrity failure of either artifact
        # is reported, never raised.
        try:
            tables = _cohorts.load_table_names(cache_dir, key)
            table_names.update(tables)
            evidence = visit_evidence(name)
            if evidence and evidence[0] == "description":
                details.update(_cvs.load_detail_index(cache_dir, key).records)
        except FileNotFoundError:
            print(f"ERROR: no {key}_detail.json.gz for {name}: 1.14 DID NOT RUN for it.",
                  file=sys.stderr)
            return 1
        except _cohorts.CacheIntegrityError as exc:
            print(f"ERROR: cache integrity check for '{name}': {exc} -- 1.8 and 1.14 DID NOT "
                  f"RUN for it.", file=sys.stderr)
            return 1
        if is_table_name_cohort(name) and not tables:
            # The table-name arm is the one that found #782's wrong labels; with no names it
            # judges nothing and the run would pass.
            print(f"ERROR: no {key}_tables.json.gz for {name}: 1.8's table-name check DID NOT "
                  f"RUN for it. Build it with {_cohorts.stats_rebuild_command(key, tables=True)}",
                  file=sys.stderr)
            return 1
        if evidence:
            # 1.14 reads the pinned release's metadata; a missing index is a skipped check.
            kind = evidence[0]
            if kind != "description" and not tables:
                print(f"ERROR: no {key}_tables.json.gz for {name}: 1.14 DID NOT RUN for it. "
                      f"Build it with {_cohorts.stats_rebuild_command(key, tables=True)}",
                      file=sys.stderr)
                return 1
        else:
            findings_na.append(not_applicable_114(name))
    # 1.8's overlap arm reads collection intervals only for a cohort with an overlap to judge.
    # A cohort whose detail index is absent keeps every overlap WARNING (nothing is justified).
    coll_intervals: dict[str, str] = {}
    wanted = overlap_cohorts(all_refs)
    for name, key in _cohorts.cohorts_to_load(args.cohort, cache_dir, base_dir):
        if name not in wanted:
            continue
        try:
            raw = _cohorts.load_cache_artifact(cache_dir, key, "_detail")
        except FileNotFoundError:
            continue
        except _cohorts.CacheIntegrityError as exc:
            print(f"ERROR: cache integrity check for '{name}': {exc} -- 1.8 DID NOT RUN for "
                  f"it.", file=sys.stderr)
            return 1
        coll_intervals.update({phv: rec["coll_interval"] for phv, rec in raw.items()
                               if isinstance(rec, dict) and rec.get("coll_interval")})
    findings = check_cross_file_pht_consistency(all_refs, table_names, coll_intervals)
    findings.extend(check_visit_vs_dbgap(all_refs, table_names, details))
    findings.extend(findings_na)

    # -- Report --------------------------------------------------------
    # Known issues, stale entries and the WARNING ratchet (hv-lint/_known_issues.py).
    findings.extend(_known_issues.finalize(
        findings, checks={"1.8", "1.14"}, scanned_files=yaml_files, make_finding=Finding))

    fail_rank = SEVERITY_RANK[args.fail_on.upper()]

    # Count distinct PHTs checked
    unique_phts = len(set(r.pht for r in all_refs))

    counts: dict[str, int] = {}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1

    findings_by_file: dict[str, list[Finding]] = {}
    for f in findings:
        findings_by_file.setdefault(f.file, []).append(f)

    print(f"{'='*70}")
    print("HV-Lint Check 1.8: Cross-File PHT Visit Label Consistency")
    print(f"{'='*70}")
    print(f"Files checked:  {files_checked}")
    print(f"PHT references: {len(all_refs)} (across {unique_phts} unique PHTs)")

    parts = []
    for sev in ("CRITICAL", "ERROR", "HIGH", "WARNING", "INFO"):
        if counts.get(sev, 0) > 0:
            parts.append(f"{counts[sev]} {sev}")
    if parts:
        print(f"Findings:       {', '.join(parts)}")
    else:
        print(
            "Findings:       None -- all PHTs have consistent visit "
            "labels across files"
        )

    if findings_by_file:
        print(f"\n{'-'*70}")
        for fpath in sorted(findings_by_file):
            short = fpath.replace("priority_variables_transform/", "")
            print(f"\n{short}:")
            for f in sorted(
                findings_by_file[fpath], key=lambda x: (x.block, x.check)
            ):
                print(f.terminal_line())
                if in_ci:
                    print(f.gh_annotation())

    blocking = [
        f for f in findings
        if SEVERITY_RANK.get(f.severity, 0) >= fail_rank
    ]
    if blocking:
        print(f"\nFAILED: {len(blocking)} findings at or above '{args.fail_on}'")
        return 1
    if findings:
        print(
            f"\nPASSED (with {len(findings)} advisory findings "
            f"below fail threshold)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
