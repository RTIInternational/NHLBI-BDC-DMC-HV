#!/usr/bin/env python3
"""HV-Lint Phase 6: the study-profile files of a study folder (rule 6.8).

A study folder named by its dbGaP release (``phs######.v#``, A11) may carry, at its top level,
``study-profile-tables.tsv`` and ``study-profile-visits.tsv``: the study runner's record of the
study's tables and visits, with the same columns as the study guides' ``Cohort Tables.tsv`` and
``Cohort Visits.tsv`` plus the columns below. For that release the pipeline reads these files
INSTEAD of the guide rows, so a defect here is read as the study's profile; this check refuses
what the pipeline could not read safely. Either file may be absent.

Columns added to the guide file's columns:

* both files: ``confirmed`` (space-separated names of the row's columns the study runner
  confirmed), ``confirmed_by`` and ``confirmed_date`` (ISO date), both required when
  ``confirmed`` is non-blank;
* visits: ``source_key`` (the study's code for the visit, exactly as published; ``1.5``, not a
  number) and ``source_decode`` (dbGaP's decode of it).

The guide columns are read from ``<guides>/_schema/columns.tsv``, the one column dictionary the
guide checker enforces; a guide whose dictionary defines no ``Cohort Tables.tsv`` or
``Cohort Visits.tsv`` columns cannot say what a profile file must hold, so a profile file there
is a check that did not run.

Checks (every one an ERROR, rule 6.8):
    a required column missing from the header (every guide column of the file and the added
    columns), or a header column named twice; a row with more cells than the header;
    a row whose ``cohort`` or ``dbgap_version`` does not match the folder; a blank ``table`` /
    ``visit_label``; a ``visit_label`` used twice, or a non-blank ``source_key`` used twice
    under one ``home_table`` (compared in canonical form); an ``ordinal`` that
    is not whole-or-decimal text; a ``confirmed`` name that is not a header column or names a
    blank cell; ``confirmed`` without ``confirmed_by`` / ``confirmed_date``; a ``confirmed_date``
    that is not an ISO date; a ``home_table`` not in the folder's tables file; a profile file
    anywhere but the top of a ``phs######.v#`` folder, where nothing reads it.

Usage:
    python hv-lint/phase-6/validate_study_profile.py
    python hv-lint/phase-6/validate_study_profile.py --cohort phs000284.v2
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _cohorts  # noqa: E402
import _known_issues  # noqa: E402
from _paths import find_transform_dir, is_accession_token, study_dir_name, study_dirs  # noqa: E402

CHECKS = {"6.8"}
SEVERITY_RANK = {"CRITICAL": 5, "ERROR": 4, "HIGH": 3, "WARNING": 2, "INFO": 1}

TABLES_FILE = "study-profile-tables.tsv"
VISITS_FILE = "study-profile-visits.tsv"
#: Each profile file -> the study-guide file whose columns it carries.
GUIDE_FILE = {TABLES_FILE: "Cohort Tables.tsv", VISITS_FILE: "Cohort Visits.tsv"}
CONFIRM_COLUMNS = ("confirmed", "confirmed_by", "confirmed_date")
#: Each profile file -> the columns it adds to its guide file's.
ADDED_COLUMNS = {TABLES_FILE: CONFIRM_COLUMNS,
                 VISITS_FILE: ("source_key", "source_decode", *CONFIRM_COLUMNS)}
#: The column that names a row, quoted in every message about it so the fingerprint (A7) is the
#: row's content, not its line number.
KEY_COLUMN = {TABLES_FILE: "table", VISITS_FILE: "visit_label"}

_ORDINAL_RE = re.compile(r"\d+(?:\.\d+)?")
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_PHT_RE = re.compile(r"(pht\d{6})(?:\.v\d+)?")


@dataclass
class Finding:
    file: str
    block: int          # always -1: a TSV has no blocks; the message names the row
    check: str
    severity: str
    message: str

    def terminal_line(self) -> str:
        return f"  {self.severity[:5].ljust(5)}  [{self.check}] {self.message}"

    def gh_annotation(self) -> str:
        level = {
            "CRITICAL": "error", "ERROR": "error", "HIGH": "warning",
            "WARNING": "warning", "INFO": "notice",
        }.get(self.severity, "notice")
        file_esc = (self.file.replace("%", "%25").replace("\r", "%0D")
                    .replace("\n", "%0A").replace(":", "%3A").replace(",", "%2C"))
        msg_esc = self.message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        return f"::{level} file={file_esc}::HV-Lint [{self.check}] {msg_esc}"


class ProfileUnreadable(Exception):
    """A profile file or the guide's column dictionary cannot be read: 6.8 did not run on it."""


@dataclass
class Table:
    """A profile TSV: its header and its non-blank rows as ``(line number, cells)``."""
    header: list[str]
    rows: list[tuple[int, list[str]]]

    def records(self) -> list[tuple[int, dict[str, str]]]:
        return [(n, dict(zip(self.header, cells + [""] * (len(self.header) - len(cells)))))
                for n, cells in self.rows]


def read_tsv(path: Path) -> Table:
    """Split on tabs with no quoting and strip each cell, as ``tools/check_guides.py`` reads a
    guide file. Line numbers count the header as line 1."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileUnreadable(f"{type(exc).__name__}: {exc}") from exc
    lines = text.replace("\r\n", "\n").split("\n")
    header = [h.strip() for h in lines[0].split("\t")] if lines and lines[0].strip() else []
    rows = [(n, [c.strip() for c in line.split("\t")])
            for n, line in enumerate(lines[1:], start=2) if line.strip()]
    return Table(header, rows)


def load_guide_columns(guides_dir: Path) -> dict[str, list[str]]:
    """``{guide file: [column, ...]}`` for ``Cohort Tables.tsv`` and ``Cohort Visits.tsv``, from
    ``<guides>/_schema/columns.tsv``; a file the dictionary does not define is left out."""
    path = guides_dir / "_schema" / "columns.tsv"
    if not path.is_file():
        return {}
    out: dict[str, list[str]] = {}
    for _, row in read_tsv(path).records():
        if row.get("file") in GUIDE_FILE.values() and row.get("column"):
            out.setdefault(row["file"], []).append(row["column"])
    return out


def canonical_source_key(value: str) -> str:
    """The form two source keys are compared in, the AI pipeline's
    ``contracts.study_profile.canonical_source_key``: each ``name=value`` component stripped and
    rejoined with ``"; "``, so ``A=1;B=2`` and ``A=1; B=2`` agree. A single code is only stripped;
    values stay text (``1.5`` is not ``1.50``)."""
    text = (value or "").strip()
    if "=" not in text:
        return text
    parts = []
    for part in text.split(";"):
        if part.strip():
            name, _, val = part.partition("=")
            parts.append(f"{name.strip()}={val.strip()}")
    return "; ".join(parts)


def _bare_table(value: str) -> str:
    """``pht001902`` for ``pht001902.v1`` or ``pht001902``: a table stated without its version is
    the same home as that pht with one. Text that is not a pht accession is only stripped."""
    text = (value or "").strip()
    m = _PHT_RE.fullmatch(text)
    return m.group(1) if m else text


def _same_table(a: str, b: str) -> bool:
    """One table: equal, or the same pht where one of the two states no version."""
    if a == b:
        return True
    ma, mb = _PHT_RE.fullmatch(a), _PHT_RE.fullmatch(b)
    return bool(ma and mb and ma.group(1) == mb.group(1)
                and ("." not in a or "." not in b))


def _is_iso_date(value: str) -> bool:
    if not _ISO_DATE_RE.fullmatch(value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _where(name: str, line: int, row: dict[str, str]) -> str:
    """``row 4 (visit_label 'CFS Pilot Study')``: the line number, which the fingerprint masks,
    and the row's key, which it keeps."""
    key = row.get(KEY_COLUMN[name], "")
    return f"row {line} ({KEY_COLUMN[name]} '{key}')" if key else f"row {line}"


def check_file(name: str, table: Table, token: str, guide_columns: list[str],
               add) -> None:
    """Every rule of one profile file that needs no other file. ``add(message)`` records one."""
    header = table.header
    for col, n in sorted(Counter(header).items()):
        if col and n > 1:
            add(f"header names column '{col}' {n} times")
    required = [*guide_columns, *ADDED_COLUMNS[name]]
    missing = [c for c in required if c not in header]
    if missing:
        add(f"header lacks required column(s) {', '.join(repr(c) for c in missing)} "
            f"({GUIDE_FILE[name]}'s columns and {', '.join(ADDED_COLUMNS[name])})")
    key_col = KEY_COLUMN[name]
    present = set(header)

    for (line, cells), (_, row) in zip(table.rows, table.records()):
        key = row.get(key_col, "")
        where = _where(name, line, row)
        if len(cells) > len(header):
            add(f"{where} has {len(cells)} cells, more than the {len(header)} header columns")
        if "dbgap_version" in present and row["dbgap_version"] != token:
            add(f"{where}: dbgap_version '{row['dbgap_version']}' is not the folder's release "
                f"'{token}'")
        if "cohort" in present and not row["cohort"]:
            add(f"{where}: cohort is blank")
        if key_col in present and not key:
            add(f"{where}: {key_col} is blank")
        if "confirmed" in present and row["confirmed"]:
            for col in dict.fromkeys(row["confirmed"].split()):
                if col not in present:
                    add(f"{where}: confirmed names '{col}', which is not a column of the file")
                elif not row[col]:
                    add(f"{where}: confirmed names '{col}', whose cell is blank")
            for col in ("confirmed_by", "confirmed_date"):
                if col in present and not row[col]:
                    add(f"{where}: confirmed is set but {col} is blank")
        if row.get("confirmed_date") and not _is_iso_date(row["confirmed_date"]):
            add(f"{where}: confirmed_date '{row['confirmed_date']}' is not an ISO date "
                f"(YYYY-MM-DD)")
        if name == VISITS_FILE and row.get("ordinal") and not _ORDINAL_RE.fullmatch(
                row["ordinal"]):
            add(f"{where}: ordinal '{row['ordinal']}' is not a whole number or decimal")

    if name == VISITS_FILE:
        if "visit_label" in present:
            labels: dict[str, list[int]] = {}
            for line, row in table.records():
                if row["visit_label"]:
                    labels.setdefault(row["visit_label"], []).append(line)
            for value, at in sorted(labels.items()):
                if len(at) > 1:
                    add(f"visit_label '{value}' appears on {len(at)} rows "
                        f"({', '.join(f'row {n}' for n in at)}); it must be unique in the "
                        f"release")
        # A bare code is a code of its home table's key column, so the same code under two home
        # tables is two visits; the AI pipeline's loader scopes it the same way.
        if "source_key" in present:
            keys: dict[tuple[str, str], list[int]] = {}
            for line, row in table.records():
                key = canonical_source_key(row["source_key"])
                if key:
                    keys.setdefault((_bare_table(row.get("home_table", "")), key),
                                    []).append(line)
            for (home, value), at in sorted(keys.items()):
                if len(at) > 1:
                    scope = f"home_table '{home}'" if home else "rows with no home_table"
                    add(f"source_key '{value}' appears on {len(at)} rows of {scope} "
                        f"({', '.join(f'row {n}' for n in at)}); it must be unique per "
                        f"home table")


def check_folder(folder: Path, token: str, guide_columns: dict[str, list[str]],
                 rel_of) -> tuple[list[Finding], list[Path]]:
    """Rule 6.8 on the profile files at the top of one ``phs######.v#`` folder. Returns the
    findings and the profile files read."""
    findings: list[Finding] = []
    read: list[Path] = []
    tables: dict[str, Table] = {}
    for name in (TABLES_FILE, VISITS_FILE):
        path = folder / name
        if not path.is_file():
            continue
        read.append(path)
        rel = rel_of(path)
        if GUIDE_FILE[name] not in guide_columns:
            findings.append(_known_issues.mark_unrun(Finding(
                rel, -1, "6.8", "ERROR",
                f"the study guide's _schema/columns.tsv defines no '{GUIDE_FILE[name]}' "
                f"columns, so 6.8 DID NOT RUN on {name}")))
            continue
        try:
            table = read_tsv(path)
        except ProfileUnreadable as exc:
            findings.append(_known_issues.mark_unrun(Finding(
                rel, -1, "6.8", "ERROR", f"Could not read {name}, so 6.8 did not check it: "
                f"{exc}")))
            continue
        tables[name] = table
        check_file(name, table, token, guide_columns[GUIDE_FILE[name]],
                   lambda msg, rel=rel: findings.append(Finding(rel, -1, "6.8", "ERROR", msg)))

    # The cohort every row names: the cohort the folder's release resolves to, when one does
    # (`_cohorts.cohort_name`); otherwise the rows of both files must agree on one.
    resolved = _cohorts.cohort_name(token)
    expected = resolved if resolved != token else None
    for name, table in tables.items():
        if "cohort" not in table.header:
            continue
        rel = rel_of(folder / name)
        for line, row in table.records():
            cohort = row["cohort"]
            if not cohort:
                continue
            if expected is None:
                expected = cohort
                continue
            if not _cohorts.same_cohort(cohort, expected):
                where = _where(name, line, row)
                why = (f"the folder's release '{token}' is cohort '{resolved}'"
                       if resolved != token else f"another row of '{token}' names '{expected}'")
                findings.append(Finding(rel, -1, "6.8", "ERROR",
                                        f"{where}: cohort '{cohort}' does not match the folder: "
                                        f"{why}"))

    # A tables file that is present but was not read already fails as a check that did not run;
    # judging every home_table against it would bury that one finding under a false one per row.
    visits = tables.get(VISITS_FILE)
    tables_file = tables.get(TABLES_FILE)
    tables_unread = (folder / TABLES_FILE).is_file() and tables_file is None
    if visits is not None and "home_table" in visits.header and not tables_unread:
        rel = rel_of(folder / VISITS_FILE)
        known = ([r["table"] for _, r in tables_file.records() if r.get("table")]
                 if tables_file is not None and "table" in tables_file.header else [])
        absent = "" if tables_file is not None else f" (the folder has no {TABLES_FILE})"
        for line, row in visits.records():
            home = row["home_table"]
            if home and not any(_same_table(home, t) for t in known):
                where = _where(VISITS_FILE, line, row)
                findings.append(Finding(rel, -1, "6.8", "ERROR",
                                        f"{where}: home_table '{home}' is not a table of "
                                        f"{TABLES_FILE} in this folder{absent}"))
    return findings, read


def misplaced(folder: Path, rel_of) -> tuple[list[Finding], list[Path]]:
    """Profile files under a study folder where the pipeline does not read them: anywhere in a
    cohort-named folder, or below the top of a ``phs######.v#`` folder."""
    findings: list[Finding] = []
    found: list[Path] = []
    accession = is_accession_token(folder.name)
    for name in (TABLES_FILE, VISITS_FILE):
        for path in sorted(folder.rglob(name)):
            if not path.is_file() or (accession and path.parent == folder):
                continue
            found.append(path)
            where = ("below the top of its study folder" if accession
                     else f"in '{folder.name}/', a folder named by cohort")
            findings.append(Finding(rel_of(path), -1, "6.8", "ERROR",
                                    f"{name} is {where}, where nothing reads it: a study profile "
                                    f"is read only at the top of a phs######.v# folder"))
    return findings, found


# -- entry point -------------------------------------------------------------------------------

def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="HV-Lint Phase 6: study-profile files (6.8)")
    p.add_argument("--cohort", default="all",
                   help="Cohort to validate or 'all' (default: all)")
    p.add_argument("--fail-on", default="error",
                   choices=["critical", "error", "high", "warning", "info"],
                   help="Minimum severity to cause non-zero exit (default: error)")
    p.add_argument("--guides-dir", default=None,
                   help="Study-guide directory (default: <HV root>/study_guide_VT)")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    base_dir = find_transform_dir()
    hv_root = base_dir.parent
    guides_dir = Path(args.guides_dir) if args.guides_dir else hv_root / "study_guide_VT"
    cohort = _cohorts.cohort_arg(args.cohort, base_dir)

    def rel_of(path: Path) -> str:
        return path.relative_to(hv_root).as_posix()

    findings: list[Finding] = []
    folders = study_dirs(base_dir)
    if cohort != "all":
        if cohort not in folders:
            findings.append(_known_issues.mark_unrun(Finding(
                f"priority_variables_transform/{study_dir_name(cohort)}/", -1, "6.8", "ERROR",
                f"No study folder for cohort '{args.cohort}', so 6.8 DID NOT RUN for it")))
        folders = {k: v for k, v in folders.items() if k == cohort}

    guide_columns = load_guide_columns(guides_dir)
    scanned: list[Path] = []
    with_profile = 0
    for token, folder in sorted(folders.items()):
        found, paths = misplaced(folder, rel_of)
        findings.extend(found)
        scanned.extend(paths)
        if is_accession_token(token):
            found, paths = check_folder(folder, token, guide_columns, rel_of)
            findings.extend(found)
            scanned.extend(paths)
            with_profile += bool(paths)

    findings.extend(_known_issues.finalize(findings, checks=CHECKS, scanned_files=scanned,
                                           make_finding=Finding))

    fail_rank = SEVERITY_RANK[args.fail_on.upper()]
    counts: Counter = Counter(f.severity for f in findings)
    print("=" * 70)
    print("HV-Lint Phase 6: Study-Profile Files (6.8)")
    print("=" * 70)
    print(f"Guide:                {guides_dir}")
    print(f"Study folders:        {len(folders)}")
    print(f"Folders with profile: {with_profile}")
    print(f"Profile files read:   {len(scanned)}")
    parts = [f"{counts[s]} {s}" for s in ("CRITICAL", "ERROR", "HIGH", "WARNING", "INFO")
             if counts.get(s)]
    print(f"Findings:             {', '.join(parts) if parts else 'None'}")

    by_file: dict[str, list[Finding]] = {}
    for f in findings:
        by_file.setdefault(f.file, []).append(f)
    if by_file:
        print(f"\n{'-' * 70}")
        for fpath in sorted(by_file):
            print(f"\n{fpath.replace('priority_variables_transform/', '')}:")
            for f in sorted(by_file[fpath], key=lambda x: (x.check, x.message)):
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
