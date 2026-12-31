#!/usr/bin/env python3
"""Validate the study guides (study_guide_VT/) against _schema/ and the pinned BDC-HM.

    python study_guide_VT/tools/check_guides.py [--bdchm-ref REF | --bdchm-path FILE] [--baseline-ids FILE]
    python study_guide_VT/tools/check_guides.py --emit-ids [--guides DIR]   # print concept_ids (CI baseline)

Exit 1 when any ERROR is found; WARNs are reported and never fail the run. Every check has a code
(ERROR_CHECKS / WARN_CHECKS below) and a fixture under tools/fixtures/ proving it fires.
The column dictionary (_schema/columns.tsv) drives the per-cell checks; its `allowed` cell is
blank (any text), `a|b|c` (one of), `re:<regex>` (full match), or a named check: @curie,
@curie_or_key, @ucum, @blank. `required` is yes, no, or `if <column>=<v1|v2>`; a conditional
column must be blank when its condition is false. Stdlib + PyYAML only.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_generated as bg

ERROR_CHECKS = {
    "E-FILES": "a file named in _schema/columns.tsv is missing or not UTF-8 text, or an unexpected .tsv is in the "
               "guide directory or an unexpected file in _generated/",
    "E-SCHEMA": "a _schema/columns.tsv row has an unknown required or allowed form, or a regex that does not compile",
    "E-HEADER": "header differs from _schema/columns.tsv (names or order), or a row has more cells than the header",
    "E-REQUIRED": "a required cell is blank",
    "E-ALLOWED": "a cell is not an allowed value / does not match its regex, or is set where it must be blank "
                 "(including an Answer Words answer outside match=wording, and a table_description or "
                 "table_name row whose slot, applies_to, value or words do not fit a table match)",
    "E-CURIE": "bad CURIE syntax, unapproved prefix, or a local id that fails the prefix's id_regex",
    "E-UCUM": "a target_unit is not UCUM-plausible",
    "E-ID": "a concept_id appears more than once across the Concepts files, a Slot Examples class/slot/value "
            "appears twice, a Cohort Tables cohort/dbgap_version/table appears twice, or a Cohort Visits "
            "cohort/dbgap_version/visit_label appears twice",
    "E-BASELINE": "a concept_id on the base branch no longer exists (retire it instead)",
    "E-REF": "a cross-file key does not resolve (including an Answer Words rule_id or applies_to, an Answer Words "
             "row outside its rule's class, slot or concept list or naming another value than its rule, an Answer "
             "Words file without a global label row for missing and for unknown, a Cohort "
             "Tables visit_label that is not a Cohort Visits visit_label of the same cohort and dbGaP release, a "
             "Cohort Visits home_table that is not a Cohort Tables table of the same cohort and release, and a Cohort "
             "Tables or Visits from_production name that is not a column of its file or names a blank cell)",
    "E-ANSWER": "Answer Words.tsv would read a control label otherwise than its rule says (ANSWER_CONTROLS: No is "
                "ABSENT, Yes PRESENT, a hedge never PRESENT, a missing word writes no row, an unknown word is "
                "unknown), or a missing, unknown or status row lists a bare yes/no word (ASSERTION_WORDS)",
    "E-RELEASE": "two Cohort Tables or two Cohort Visits rows of one cohort apply to one effective key for a dbGaP "
                 "release: a blank-dbgap_version row and a version-specific row with the same visit_label, or one "
                 "table spelled two ways (pht000002 and pht000002.v1)",
    "E-DEFAULT": "a concept has more than one observation_type code with is_default=yes",
    "E-DUPCODE": "a code appears in more than one place (Concepts curie or Codes), or a Codes row is repeated",
    "E-OUTPUT": "one output_file holds concepts of more than one class",
    "E-HM": "a class / slot path / enum key does not resolve in the pinned BDC-HM (including an Answer Words "
            "class/slot/value, a Cohort Tables body_position and a Cohort Visits visit_category), a Codes role names a slot "
            "the class does not have, a category key is not in its enum, or a role=answer code or answer_value is a "
            "value a BDC-HM enum already defines (read it from _generated/bdchm_slots.tsv)",
    "E-CONV": "a Conversions row does not parse (zero factor, duplicate row)",
    "E-COHORT": "cohort-free text names a cohort",
    "E-RULE": "a rule_id is duplicated, is not of a known rule family, or disagrees with its kind",
    "E-MANIFEST": "manifest.tsv lacks a required key or value, repeats a key, or bdchm_ref is not a full commit SHA",
    "E-BDCHM": "the pinned BDC-HM schema could not be loaded",
    "E-GENERATED": "_generated/ differs from a fresh tools/build_generated.py build",
}
WARN_CHECKS = {
    "W-LEGACY": "codes (Codes.tsv rows and Concepts curies) still verified=legacy",
    "W-NODEFAULT": "a concept has observation_type codes but none is_default=yes",
    "W-HMGAP": "codes that are not a permissible value of their slot's range (listed by --gaps-out)",
    "W-PREFIX": "codes using an advisory prefix BDC-HM does not declare",
    "W-DRIFT": "a sentence of 12+ words appears in two files",
    "W-EXAMPLES": "legacy example cells still populated",
    "W-LONG": "a rule longer than 500 characters",
    "W-REF": "the BDC-HM ref checked differs from manifest.tsv bdchm_ref (_generated/ freshness is then not checked)",
    "W-STALEREF": "prose cites a v1 location (a Metadata or Variables file, the readMe, a numbered rule) "
                  "instead of a rule_id or a v2 file",
}
# Rule families. A rule_id is P-<TOPIC> (principle) or <FAMILY>-<slot>[-<n|VALUE>]; the same grammar finds
# rule_ids cited inside prose, so a new family must be added here (and in _schema/columns.tsv) or its
# citations go unchecked. A principle topic has 2+ characters, so ECG wording such as "P-R interval" is not
# read as a citation.
RULE_FAMILIES = ("CND", "DRG", "PRC", "MO", "DEM", "PER", "SDOH")
RULE_ID_RE = re.compile(r"P-[A-Z0-9_]{2,}(?:-[A-Z0-9_]+)*|(?:" + "|".join(RULE_FAMILIES)
                        + r")-[A-Za-z0-9_.]+(?:-[A-Za-z0-9_:]+)*")
RULE_CITE_RE = re.compile(r"(?<![A-Za-z0-9_-])(" + RULE_ID_RE.pattern + r")")
STALE_REF_RE = re.compile(r"\b(Metadata|Variables)\b|readMe,|rule \d")
# Cohort abbreviations and full study names, matched as whole words in any case.
COHORT_RE = re.compile(
    r"(?<![A-Za-z])(ARIC|CARDIA|CHS|COPDGene|FHS|HCHS(?:[_/ -]?SOL)?|JHS|LTRC|MESA|SPIROMICS|WHI|Framingham|Jackson Heart"
    r"|Multi-?\s?Ethnic Study|Women.?s Health Initiative|Hispanic Community Health|Study of Latinos"
    r"|Atherosclerosis Risk|Cardiovascular Health Study|Coronary Artery Risk Development|Lung Tissue Research)(?![A-Za-z])",
    re.IGNORECASE)
COHORT_FREE = {"Concepts": ["description", "vt_notes"], "Codes.tsv": ["label", "synonyms", "use_when", "notes"],
               "Conversions.tsv": ["from_unit", "applies_when", "source"], "Rules.tsv": ["rule"],
               "Answer Words.tsv": ["words"]}
PROSE = {"Concepts": ["description", "vt_notes"], "Codes.tsv": ["use_when", "notes"], "Rules.tsv": ["rule"],
         "Cohort Rules.tsv": ["rule"], "Conversions.tsv": ["applies_when"]}
# Slot each code role is written to, per class; roles absent here (identifies) are never emitted.
CONCEPT_SLOT = {"Condition": "condition_concept", "DrugExposure": "drug_concept", "Procedure": "procedure_concept"}
CODE_SLOT = {"observation_type": "observation_type", "category": "category"}
IDENTITY_ROLES = {"observation_type", "identifies", "alternate_concept"}
CURIE_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_]*):(\S+)$")
NUMBER_RE = re.compile(r"^-?[0-9]+(\.[0-9]+)?([eE]-?[0-9]+)?$")
ENUM_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
MANIFEST_REQUIRED = ["guide_version", "bdchm_ref", "schema_version"]
SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+")


class Report:
    def __init__(self):
        self.findings: list[tuple[str, str, str, str]] = []

    def error(self, code: str, where: str, msg: str) -> None:
        self.findings.append(("ERROR", code, where, msg))

    def warn(self, code: str, where: str, msg: str) -> None:
        self.findings.append(("WARN", code, where, msg))

    def errors(self) -> list:
        return [f for f in self.findings if f[0] == "ERROR"]


def read_tsv(path: Path) -> tuple[list[str], list[tuple[int, list[str]]]]:
    lines = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").split("\n")
    header = lines[0].split("\t") if lines else []
    rows = [(i, line.split("\t")) for i, line in enumerate(lines[1:], start=2) if line.strip()]
    return header, rows


def load_schema(schema_dir: Path) -> tuple[dict[str, list[dict]], dict[str, dict]]:
    columns: dict[str, list[dict]] = defaultdict(list)
    header, rows = read_tsv(schema_dir / "columns.tsv")
    for _, cells in rows:
        columns[cells[0]].append(dict(zip(header, cells)))
    header, rows = read_tsv(schema_dir / "prefixes.tsv")
    prefixes = {c[0]: dict(zip(header, c)) for _, c in rows}
    return dict(columns), prefixes


ALLOWED_CHECKS = {"@blank", "@curie", "@curie_or_key", "@ucum"}


def check_schema(rep: Report, columns: dict[str, list[dict]]) -> None:
    """A malformed _schema/columns.tsv row would silently weaken every check that reads it."""
    for fname, cols in columns.items():
        names = {c["column"] for c in cols}
        for c in cols:
            where = f"_schema/columns.tsv {fname}.{c['column']}"
            req, allowed = c.get("required", ""), c.get("allowed", "")
            if req.startswith("if "):
                col, eq, vals = req[3:].partition("=")
                if not eq or col.strip() not in names or not vals:
                    rep.error("E-SCHEMA", where, f"required {req!r} is not 'if <column in this file>=v1|v2'")
            elif req not in ("yes", "no"):
                rep.error("E-SCHEMA", where, f"required {req!r} is not yes, no or 'if <column>=...'")
            if allowed.startswith("re:"):
                try:
                    re.compile(allowed[3:])
                except re.error as exc:
                    rep.error("E-SCHEMA", where, f"allowed regex does not compile: {exc}")
            elif allowed.startswith("@") and allowed not in ALLOWED_CHECKS:
                rep.error("E-SCHEMA", where, f"allowed {allowed!r} is not one of {', '.join(sorted(ALLOWED_CHECKS))}")


def condition_holds(required: str, row: dict) -> bool | None:
    """yes -> True, no -> False, `if col=v1|v2` -> whether the row meets it."""
    if required.startswith("if "):
        col, _, vals = required[3:].partition("=")
        return row.get(col.strip(), "") in vals.split("|")
    return {"yes": True, "no": False}.get(required)


def curie_problem(value: str, prefixes: dict[str, dict]) -> str | None:
    m = CURIE_RE.match(value)
    if not m:
        return f"{value!r} is not PREFIX:id"
    prefix, local = m.groups()
    if prefix not in prefixes:
        return f"prefix {prefix!r} is not in _schema/prefixes.tsv"
    if not re.fullmatch(prefixes[prefix]["id_regex"].strip("^$"), local):
        return f"{value!r} does not match {prefix} id_regex {prefixes[prefix]['id_regex']}"
    return None


def ucum_plausible(unit: str) -> bool:
    """Syntax only: no whitespace, {annotations} closed, [] and () balanced, UCUM characters."""
    bare = re.sub(r"\{[^{}\s]*\}", "", unit)
    if not unit or re.search(r"\s", unit) or "{" in bare or "}" in bare:
        return False
    if not re.fullmatch(r"[A-Za-z0-9%\[\]().\/*^'_+-]*", bare):
        return False
    depth = {"[": 0, "(": 0}
    for ch in bare:
        if ch in "[(":
            depth[ch] += 1
        elif ch in "])":
            depth["[" if ch == "]" else "("] -= 1
            if min(depth.values()) < 0:
                return False
    return not any(depth.values())


def check_cell(rep: Report, where: str, col: dict, row: dict, prefixes: dict) -> None:
    name, value, allowed = col["column"], row.get(col["column"], ""), col["allowed"]
    req = condition_holds(col["required"], row)
    if value and not value.strip():
        rep.error("E-ALLOWED", where, f"{name} holds only spaces; leave it empty")
        return
    if value.startswith('"') or '""' in value:
        rep.error("E-ALLOWED", where, f"{name} carries spreadsheet quoting ({value[:40]!r}); save without quotes")
    if not value.strip():
        if req:
            rep.error("E-REQUIRED", where, f"{name} is required")
        return
    if col["required"].startswith("if ") and not req:
        rep.error("E-ALLOWED", where, f"{name} must be blank unless {col['required'][3:]}")
        return
    if value != value.strip():
        rep.error("E-ALLOWED", where, f"{name} {value!r} has leading or trailing spaces")
    if allowed == "@blank":
        rep.error("E-ALLOWED", where, f"{name} must be blank in this file")
    elif allowed in ("@curie", "@curie_or_key"):
        if allowed == "@curie_or_key" and row.get("role") in ("answer", "category") and ENUM_KEY_RE.match(value):
            return
        problem = curie_problem(value, prefixes)
        if problem:
            rep.error("E-CURIE", where, f"{name}: {problem}")
    elif allowed == "@ucum":
        if not ucum_plausible(value):
            rep.error("E-UCUM", where, f"{name} {value!r} is not a plausible UCUM unit")
    elif allowed.startswith("re:"):
        if not re.fullmatch(allowed[3:].strip("^$"), value):
            rep.error("E-ALLOWED", where, f"{name} {value!r} is not valid here. {name}: {col['description']}")
    elif allowed and value not in allowed.split("|"):
        rep.error("E-ALLOWED", where, f"{name} {value!r} is not one of {allowed.replace('|', ', ')}. "
                  f"{name}: {col['description']}")


def load_tables(rep: Report, guides: Path, columns: dict, prefixes: dict) -> dict[str, list[tuple[str, dict]]]:
    """Header, shape and per-cell checks. Returns {file: [(where, row)]} for well-shaped rows."""
    tables: dict[str, list[tuple[str, dict]]] = {}
    present = {p.name for p in guides.glob("*.tsv")}
    for extra in sorted(present - set(columns)):
        rep.error("E-FILES", extra, "unexpected file (not in _schema/columns.tsv)")
    for fname, cols in columns.items():
        if fname not in present:
            rep.error("E-FILES", fname, "missing")
            tables[fname] = []
            continue
        try:
            header, rows = read_tsv(guides / fname)
        except UnicodeDecodeError as exc:
            rep.error("E-FILES", fname, f"not UTF-8 text (byte {exc.start}); save it as UTF-8 tab-separated text")
            tables[fname] = []
            continue
        expected = [c["column"] for c in cols]
        if header != expected:
            rep.error("E-HEADER", f"{fname}:1", f"header {header} != {expected}")
            tables[fname] = []
            continue
        tables[fname] = []
        for line, cells in rows:
            where = f"{fname}:{line}"
            if len(cells) > len(expected):
                rep.error("E-HEADER", where, f"{len(cells)} cells, header has {len(expected)}")
                continue
            cells += [""] * (len(expected) - len(cells))  # an editor may drop trailing empty cells
            row = dict(zip(expected, cells))
            for col in cols:
                check_cell(rep, where, col, row, prefixes)
            tables[fname].append((where, row))
    return tables


def column_test_problem(col: dict | None, value: str) -> str | None:
    """Why a Rules applies_to test `column=value` can select no concept, or None. context_activity values are
    ActivityTypeEnum keys, checked against BDC-HM in check_hm."""
    if col is None:
        return "no Concepts file has that column"
    allowed = col["allowed"]
    if allowed.startswith("re:"):
        if col["column"] != "context_activity" and not re.fullmatch(allowed[3:].strip("^$"), value):
            return f"{value!r} is not a valid {col['column']} value"
    elif allowed and not allowed.startswith("@") and value not in allowed.split("|"):
        return f"{value!r} is not one of {allowed.replace('|', ', ')}"
    return None


def concept_files(tables: dict) -> dict[str, str]:
    return {f: f[: -len(" Concepts.tsv")] for f in tables if f.endswith(" Concepts.tsv")}


def text_fields(fname: str, spec: dict) -> list[str]:
    return spec.get("Concepts", []) if fname.endswith(" Concepts.tsv") else spec.get(fname, [])


def check_manifest(rep: Report, tables: dict) -> dict[str, str]:
    rows = tables.get("manifest.tsv", [])
    keys = Counter(r["key"] for _, r in rows)
    values = {r["key"]: r["value"] for _, r in rows}
    for k, n in keys.items():
        if n > 1:
            rep.error("E-MANIFEST", "manifest.tsv", f"key {k!r} appears {n} times")
    for k in MANIFEST_REQUIRED:
        if not values.get(k, "").strip():
            rep.error("E-MANIFEST", "manifest.tsv", f"key {k!r} is missing or blank")
    ref = values.get("bdchm_ref", "")
    if ref and not re.fullmatch(r"[0-9a-f]{40}", ref):
        rep.error("E-MANIFEST", "manifest.tsv", f"bdchm_ref {ref!r} is not a full 40-character commit SHA")
    return values


def canonical_curie(curie: str, prefixes: dict[str, dict]) -> str:
    prefix, sep, local = curie.partition(":")
    spelling = prefixes.get(prefix, {}).get("bdchm_spelling", "") if sep else ""
    return f"{spelling}:{local}" if spelling else curie


def table_base(accession: str) -> str:
    """A table's effective key: its pht accession without the .vN suffix (pht000002.v1 -> pht000002)."""
    return accession.split(".", 1)[0]


def same_table(a: str, b: str) -> bool:
    """One table: the same pht, and the same version when both spellings state one."""
    return table_base(a) == table_base(b) and ("." not in a or "." not in b or a == b)


COHORT_KEYS = {"Cohort Visits.tsv": lambda row: row["visit_label"], "Cohort Tables.tsv": lambda row: table_base(row["table"])}


def applying(rows: list[tuple[str, dict]], release: str) -> list[tuple[str, dict]]:
    """The rows a reader of `release` loads: those scoped to it and those with a blank dbgap_version."""
    return [(w, r) for w, r in rows if r["dbgap_version"] in ("", release)]


def check_releases(rep: Report, tables: dict) -> None:
    """Cohort Tables / Cohort Visits keys and references, per effective dbGaP release.

    A row with a blank dbgap_version applies to every release of its cohort; a row with one applies to that
    release only. A reader loads the rows applying to one release, so two of them with one effective key
    (visit_label; table without its .vN suffix) make the guide say two things about one visit or table, and a
    reference must resolve among the rows of the same release. The releases checked are the dbgap_version values
    the cohort's rows name. Exact-key repeats are E-ID, not repeated here.
    """
    by_cohort: dict[str, dict[str, list[tuple[str, dict]]]] = defaultdict(lambda: defaultdict(list))
    for fname in COHORT_KEYS:
        for where, row in tables.get(fname, []):
            by_cohort[row["cohort"]][fname].append((where, row))
    reported: set[tuple[str, str]] = set()
    for cohort, files in sorted(by_cohort.items()):
        visits, tabs = files["Cohort Visits.tsv"], files["Cohort Tables.tsv"]
        releases = sorted({r["dbgap_version"] for _, r in visits + tabs if r["dbgap_version"]})
        for release in releases:
            for fname, key in COHORT_KEYS.items():
                first: dict[str, tuple[str, dict]] = {}
                for where, row in applying(files[fname], release):
                    k = key(row)
                    if k not in first:
                        first[k] = (where, row)
                        continue
                    at, other = first[k]
                    exact = (other["dbgap_version"], other.get("table")) == (row["dbgap_version"], row.get("table"))
                    if exact or (at, where) in reported:
                        continue
                    reported.add((at, where))
                    what = f"visit_label {k!r}" if fname == "Cohort Visits.tsv" else \
                        f"table {row['table']!r} and {other['table']!r}"
                    rep.error("E-RELEASE", where, f"{what}: two {cohort} rows apply for {release} (this row, "
                              f"dbgap_version {row['dbgap_version'] or 'blank'}, and {at}, dbgap_version "
                              f"{other['dbgap_version'] or 'blank'}); keep one row per release")
        # A blank-dbgap_version row is checked against every release its cohort names (dbgap_version is required
        # in Cohort Tables, so there only a malformed row is blank).
        for where, row in tabs:
            label = row["visit_label"]
            for release in [row["dbgap_version"]] if row["dbgap_version"] else releases:
                if label and label not in {r["visit_label"] for _, r in applying(visits, release)}:
                    elsewhere = sorted({r["dbgap_version"] for _, r in visits if r["visit_label"] == label})
                    hint = f" (it is one only for {', '.join(elsewhere)})" if elsewhere else ""
                    rep.error("E-REF", where, f"visit_label {label!r} is not a Cohort Visits.tsv visit_label of "
                              f"{cohort} for {release}{hint}")
        for where, row in visits:
            home = row["home_table"]
            for release in [row["dbgap_version"]] if row["dbgap_version"] else releases:
                if home and not any(same_table(home, r["table"]) for _, r in applying(tabs, release)):
                    rep.error("E-REF", where, f"home_table {home!r} is not a Cohort Tables.tsv table of {cohort} for "
                              f"{release}")



# Answer Words rows that read a source table's text, not a variable's. Each marks a table fact its rule names
# (ANCILLARY_STUDY for P-VISITS-ANCILLARY), so it gives no slot a value and is scoped to no concept.
TABLE_MATCHES = ("table_description", "table_name")
TABLE_FACT_RE = re.compile(r"[A-Z][A-Z0-9_]*")
TABLE_NAME_WORD_RE = re.compile(r"[a-z0-9]+")
# The reading the AI pipeline must reproduce: an upper-case run not followed by a lower-case letter (MESA, the
# NR of AirNRExam), an optional capital and its lower-case run (Ancil, Mesa), or a digit run.
TABLE_NAME_SEGMENT_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")


def table_name_segments(name: str) -> list[str]:
    """A dbGaP table name's segments, lower case: split at punctuation, at digits and at each lower-to-upper
    case change (MESA_AncilMesaStressWave1 -> mesa, ancil, mesa, stress, wave, 1). An all-lower-case run stays
    one segment (ancilmesalungvariant)."""
    return [s.lower() for s in TABLE_NAME_SEGMENT_RE.findall(name)]


def table_name_matches(word: str, name: str) -> bool:
    """Whether a match=table_name ``word`` marks the table ``name``: some segment of the name starts with it."""
    return any(seg.startswith(word.lower()) for seg in table_name_segments(name))


def table_match_problems(row: dict) -> list[str]:
    """Why an Answer Words row sets answer outside match=wording, or breaks the table-match shape: slot and
    applies_to *, an upper-snake-case table fact as value, and for table_name single segment-start words."""
    out = []
    if row.get("answer") and row["match"] != "wording":
        out.append(f"answer is for match=wording only, not match={row['match']}")
    if row["match"] not in TABLE_MATCHES:
        return out
    if row["slot"] != "*" or row["applies_to"] != "*":
        out.append(f"match={row['match']} reads a table, not a variable: slot and applies_to must be *")
    if not TABLE_FACT_RE.fullmatch(row["value"]):
        out.append(f"value {row['value']!r}: a match={row['match']} row names a table fact in upper snake case, "
                   "never missing or unknown")
    if row["match"] == "table_name":
        bad = [w for w in row["words"].split("|") if not TABLE_NAME_WORD_RE.fullmatch(w)]
        if bad:
            out.append(f"table_name words are segment starts, lower-case letters and digits only: {bad}")
    return out


def answer_word_outside_rule(row: dict, rule: dict, concepts: dict) -> str | None:
    """Why an Answer Words row says more than its cited rule allows, or None: a class the rule does not
    name, another slot than the rule's, or a wider scope than the rule's concept list. A rule scoped by a
    selector ("status_class=episodic") is no concept list and is not compared. The value is compared in
    ``check_hm``, where the enum's value names resolve to keys."""
    classes = {c for c in rule["class"].split(";") if c != "*"}
    if classes and row["class"] not in classes:
        return f"class {row['class']!r} is outside rule {rule['rule_id']}'s class {rule['class']!r}"
    if rule["slot"] not in ("", "*") and row["slot"] != rule["slot"]:
        return f"slot {row['slot']!r} is not rule {rule['rule_id']}'s slot {rule['slot']!r}"
    allowed = {c for c in rule["applies_to"].split(";") if c != "*"}
    if allowed and all(c in concepts for c in allowed):
        scope = {c for c in row["applies_to"].split(";") if c != "*"}
        if not scope or not scope <= allowed:
            return f"applies_to {row['applies_to']!r} is wider than rule {rule['rule_id']}'s {rule['applies_to']!r}"
    return None


# The answer-word controls: labels whose reading the guides' own rules fix, as (label, class, slot,
# concept_id, acceptable readings); None is no value (the code goes to review), and on a status slot
# "missing" is no row while UNKNOWN is a row. A control whose concept the guides do not carry is skipped.
# The AI pipeline's loader refuses a revision on the same list (bdc_ai.answer_words.CONTROLS); change both
# together.
ANSWER_CONTROLS = (
    ("Missing", "MeasurementObservation", "value_quantity", None, ("missing",)),      # P-MISSING-LABEL
    ("-9=Missing", "MeasurementObservation", "value_quantity", None, ("missing",)),
    ("Not applicable", "Condition", "condition_status", None, ("missing",)),          # CND-condition_status-5
    ("Not applicable", "MeasurementObservation", "value_quantity", None, ("missing",)),
    ("Refused", "MeasurementObservation", "value_quantity", None, ("unknown",)),       # P-MISSING-UNKNOWN
    ("Don't know", "Condition", "condition_status", None, ("UNKNOWN",)),
    ("Don't know", "MeasurementObservation", "value_quantity", None, ("unknown",)),
    ("Unknown", "MeasurementObservation", "value_quantity", None, ("unknown",)),
    ("No", "Condition", "condition_status", None, ("ABSENT",)),                       # P-YESNO
    ("Yes", "Condition", "condition_status", None, ("PRESENT",)),
    ("No", "Procedure", "procedure_status", None, ("ABSENT",)),                       # PRC-procedure_status-ABSENT
    ("Yes", "Procedure", "procedure_status", None, ("PRESENT",)),
    ("No", "MeasurementObservation", "value_quantity", None, (None,)),
    ("Yes", "MeasurementObservation", "value_quantity", None, (None,)),
    ("Possible stroke", "Condition", "condition_status", None, ("UNKNOWN", None)),   # CND-condition_status-15
    ("Definite stroke", "Condition", "condition_status", None, ("PRESENT", None)),
    ("Current smoker", "MeasurementObservation", "value_enum", "cigarette_smoking_status", ("CURRENT_SMOKER",)),
    ("Former smoker", "MeasurementObservation", "value_enum", "cigarette_smoking_status", ("FORMER_SMOKER",)),
    ("Never smoker", "MeasurementObservation", "value_enum", "cigarette_smoking_status", ("NEVER_SMOKED",)),
)
# Words P-YESNO reads as a bare Yes or No (the AI pipeline's value_norm.ASSERTION_WORDS). A missing, unknown
# or status row listing one would turn every Yes or No of its slot into no row or UNKNOWN.
AFFIRMATIVE = frozenset({"yes", "y", "present", "positive", "pos", "true", "t"})
NEGATIVE = frozenset({"no", "n", "none", "absent", "negative", "neg", "never", "false", "f"})
ASSERTION_WORDS = AFFIRMATIVE | NEGATIVE
STATUS_SLOTS = {"Condition": "condition_status", "DrugExposure": "exposure_status", "Procedure": "procedure_status"}
# The reading rules of the AI pipeline's answer-word interpreter (bdc_ai.answer_words.read), enough to read
# the controls: whole words and phrases within a clause, the longest phrase winning, a directly negated word
# not counting, a missing word deciding before an unknown word, and otherwise exactly one meaning or none.
WORD_NEGATORS = frozenset({"not", "no", "non", "never", "nor"})
WORD_FILLER = frozenset({"a", "an", "the", "of", "any"})
CLAUSE_MARK = re.compile(r"[/,;:()=\[\]]|\s-+\s")
CONTRACTIONS = ((re.compile(r"\bcan['\u2019]t\b|\bcannot\b"), "can not"),
                (re.compile(r"\bwon['\u2019]t\b"), "will not"), (re.compile(r"n['\u2019]t\b"), " not"))
ADVERBS = ((re.compile(r"(?<=[a-z])ble$"), "bly"), (re.compile(r"(?<=[a-z]{2})ite$"), "itely"))


def answer_tokens(text: str) -> list[str]:
    """``text`` as lower-case words, with ``|`` wherever a clause ends."""
    text = (text or "").lower()
    for pattern, repl in CONTRACTIONS:
        text = pattern.sub(repl, text)
    out: list[str] = []
    for w in re.sub(r"[^a-z0-9|]+", " ", CLAUSE_MARK.sub(" | ", text)).split():
        if not (w == "|" and (not out or out[-1] == "|")):
            out.append(w)
    while out and out[-1] == "|":
        out.pop()
    return out


def read_answer(text: str, rows: list[dict], cls: str, slot: str, concept: str | None) -> str | None:
    """The one value the label rows of ``rows`` give ``text`` for ``cls.slot``, ``missing``, ``unknown``,
    or None (no value, or two with no rule between them)."""
    toks = answer_tokens(text)
    def same(a: str, b: str) -> bool:
        return a == b or {a, b} == {"not", "non"}

    hits = []
    for row in rows:
        scope = [c for c in row["applies_to"].split(";") if c != "*"]
        if row["match"] != "label" or row["class"] not in ("*", cls) or row["slot"] not in ("*", slot) \
                or (scope and concept not in scope):
            continue
        for word in row["words"].split("|"):
            p = answer_tokens(word)
            phrases = [p] + ([[pat.sub(end, p[0])] for pat, end in ADVERBS if pat.search(p[0])] if len(p) == 1 else [])
            for q in (q for q in phrases if q):
                hits += [(i, i + len(q), row["value"]) for i in range(len(toks) - len(q) + 1)
                         if all(same(toks[i + k], q[k]) for k in range(len(q)))]
    live = sorted((h for h in hits if not any(o[0] <= h[0] and h[1] <= o[1] and o[1] - o[0] > h[1] - h[0]
                                             for o in hits)), key=lambda h: (h[0], -h[1]))
    negated: set[tuple] = set()
    for h in live:
        i = h[0] - 1
        while i >= 0 and toks[i] in WORD_FILLER:
            i -= 1
        if i < 0 or toks[i] == "|":
            continue
        direct = toks[i] in WORD_NEGATORS and not any(o[0] <= i < o[1] for o in live)
        carried = toks[i] in ("or", "nor") and any(o[1] == i and (o in negated or toks[o[0]] in WORD_NEGATORS)
                                                   for o in live)
        if direct or carried:
            negated.add(h)
    meanings = {h[2] for h in live if h not in negated}
    for word in ("missing", "unknown"):
        if word in meanings:
            return word
    return meanings.pop() if len(meanings) == 1 else None


def read_status(text: str, rows: list[dict], cls: str, slot: str) -> str | None:
    """A status slot's reading: a missing word is ``missing`` (no status row), an unknown word UNKNOWN, a
    guide value wins, and only then the bare Yes or No (P-YESNO). Missing and unknown stay apart so a control
    can tell writing no row from writing UNKNOWN."""
    value = read_answer(text, rows, cls, slot, None)
    if value == "unknown":
        return "UNKNOWN"
    if value is not None:
        return value
    toks = answer_tokens(text)
    if len(toks) == 1 and toks[0] in AFFIRMATIVE:
        return "PRESENT"
    if len(toks) == 1 and toks[0] in NEGATIVE:
        return "ABSENT"
    return None


def answer_word_problems(rows: list[dict], concepts: dict | set) -> list[tuple[str, str]]:
    """(where, why) for each bare yes/no word in a missing, unknown or status row and each ANSWER_CONTROLS
    label that ``rows`` would read otherwise than its rule says. ``rows`` are Answer Words.tsv row dicts,
    each with a ``where``."""
    out = []
    for row in rows:
        if row["match"] == "label" and (row["value"] in ("missing", "unknown", "UNKNOWN")
                                        or row["slot"] in STATUS_SLOTS.values()):
            for word in row["words"].split("|"):
                toks = answer_tokens(word)
                if len(toks) == 1 and toks[0] in ASSERTION_WORDS:
                    why = (f"bare answer word {word!r} in a {row['value']!r} row: P-YESNO reads the bare Yes or No, "
                           "no Answer Words row may")
                    out.append((row["where"], why))
    for label, cls, slot, concept, expected in ANSWER_CONTROLS:
        if concept is not None and concept not in concepts:
            continue
        got = read_status(label, rows, cls, slot) if STATUS_SLOTS.get(cls) == slot else \
            read_answer(label, rows, cls, slot, concept)
        if got not in expected:
            scope = f" ({concept})" if concept else ""
            want = " or ".join(repr(e) for e in expected)
            out.append(("Answer Words.tsv", f"{label!r} reads {got!r} for {cls}.{slot}{scope}, not {want}"))
    return out


def check_cross_file(rep: Report, tables: dict, columns: dict, baseline: set[str],
                     prefixes: dict[str, dict]) -> dict[str, tuple]:
    concepts: dict[str, tuple] = {}  # concept_id -> (class, where, row)
    outputs: dict[str, set] = defaultdict(set)
    for fname, cls in concept_files(tables).items():
        for where, row in tables[fname]:
            cid = row["concept_id"]
            if cid in concepts:
                rep.error("E-ID", where, f"concept_id {cid!r} already used at {concepts[cid][1]}")
                continue
            concepts[cid] = (cls, where, row)
            outputs[row["output_file"]].add(cls)
    for out, classes in sorted(outputs.items()):
        if len(classes) > 1:
            rep.error("E-OUTPUT", out, f"output_file {out!r} holds classes {sorted(classes)}")
    seen_examples: dict[tuple, str] = {}
    for where, row in tables.get("Slot Examples.tsv", []):
        key = (row["class"], row["slot"], row["value"])
        if key in seen_examples:
            rep.error("E-ID", where, f"class/slot/value {'/'.join(key)} already used at {seen_examples[key]}")
        seen_examples.setdefault(key, where)
    seen_tables: dict[tuple, str] = {}
    for where, row in tables.get("Cohort Tables.tsv", []):
        key = (row["cohort"], row["dbgap_version"], row["table"])
        if key in seen_tables:
            rep.error("E-ID", where, f"cohort/dbgap_version/table {'/'.join(key)} already used at {seen_tables[key]}")
        seen_tables.setdefault(key, where)
    seen_visits: dict[tuple, str] = {}
    for where, row in tables.get("Cohort Visits.tsv", []):
        key = (row["cohort"], row["dbgap_version"], row["visit_label"])
        if key in seen_visits:
            rep.error("E-ID", where, f"cohort/dbgap_version/visit_label {'/'.join(key)} already used at {seen_visits[key]}")
        seen_visits.setdefault(key, where)
    check_releases(rep, tables)
    # from_production names cells of its own row; a blind run withholds exactly those, so a misspelt name would
    # leave a production value loaded as if dbGaP said it.
    for fname in ("Cohort Tables.tsv", "Cohort Visits.tsv"):
        for where, row in tables.get(fname, []):
            for name in row.get("from_production", "").split():
                if name not in row or name in ("from_production", "source"):
                    rep.error("E-REF", where, f"from_production names {name!r}, which is not a column of {fname}")
                elif not row[name]:
                    rep.error("E-REF", where, f"from_production names {name!r}, whose cell is blank")
    for cid in sorted(baseline - set(concepts)):
        rep.error("E-BASELINE", cid, f"concept_id {cid!r} exists on the base branch; retire it, do not delete it")

    def resolve(where: str, what: str, cid: str, cls: str | None = None) -> None:
        if cid not in concepts:
            rep.error("E-REF", where, f"{what} {cid!r} is not a concept_id")
        elif cls and concepts[cid][0] != cls:
            rep.error("E-REF", where, f"{what} {cid!r} is a {concepts[cid][0]} concept, not {cls}")

    for cid, (_, where, row) in concepts.items():
        if row["replaced_by"]:
            if row["lifecycle"] != "retired" or row["replaced_by"] == cid:
                rep.error("E-REF", where, "replaced_by is only for a retired concept, naming another concept")
            resolve(where, "replaced_by", row["replaced_by"])
    for fname in ("Codes.tsv", "Conversions.tsv"):
        for where, row in tables.get(fname, []):
            resolve(where, "concept_id", row["concept_id"])
    all_columns = {c["column"] for cols in columns.values() for c in cols}
    concept_columns = {c["column"]: c for f, cols in columns.items() if f.endswith(" Concepts.tsv") for c in cols}
    rule_ids = Counter(r["rule_id"] for _, r in tables.get("Rules.tsv", []))
    for where, row in tables.get("Rules.tsv", []):
        target = row["applies_to"]
        if "=" in target:
            for test in target.split(";"):
                col, _, value = test.partition("=")
                problem = column_test_problem(concept_columns.get(col), value)
                if problem:
                    rep.error("E-REF", where, f"applies_to {test!r}: {problem}")
                elif not any(r.get(col) == value for _, _, r in concepts.values()):
                    rep.error("E-REF", where, f"applies_to {test!r} selects no concept")
        elif target != "*":
            for cid in target.split(";"):
                resolve(where, "applies_to", cid)
        if row["enforced_by"].startswith("column:") and row["enforced_by"][7:] not in all_columns:
            rep.error("E-REF", where, f"enforced_by names unknown column {row['enforced_by'][7:]!r}")
        if rule_ids[row["rule_id"]] > 1:
            rep.error("E-RULE", where, f"rule_id {row['rule_id']!r} is not unique")
        if not RULE_ID_RE.fullmatch(row["rule_id"]):
            rep.error("E-RULE", where, f"rule_id {row['rule_id']!r} is not P-<TOPIC> or one of the families "
                      f"{', '.join(RULE_FAMILIES)}")
        if (row["kind"] == "principle") != row["rule_id"].startswith("P-"):
            rep.error("E-RULE", where, f"rule_id {row['rule_id']!r} does not fit kind {row['kind']!r}")
        if len(row["rule"]) > 500:
            rep.warn("W-LONG", where, f"rule is {len(row['rule'])} characters")
    for fname, rows in tables.items():
        for col in text_fields(fname, PROSE):
            for where, row in rows:
                for ref in RULE_CITE_RE.findall(row.get(col, "")):
                    ref = ref.rstrip(".-:")
                    if ref not in rule_ids:
                        rep.error("E-REF", where, f"{col} cites rule {ref!r}, which is not in Rules.tsv")
    rules = {r["rule_id"]: r for _, r in tables.get("Rules.tsv", [])}
    for where, row in tables.get("Answer Words.tsv", []):
        if row["rule_id"] not in rule_ids:
            rep.error("E-REF", where, f"rule_id {row['rule_id']!r} is not in Rules.tsv")
        if row["applies_to"] != "*":
            for cid in row["applies_to"].split(";"):
                resolve(where, "applies_to", cid)
        if row["rule_id"] in rules:
            problem = answer_word_outside_rule(row, rules[row["rule_id"]], concepts)
            if problem:
                rep.error("E-REF", where, problem)
        for why in table_match_problems(row):
            rep.error("E-ALLOWED", where, why)
    globals_present = True
    for word in ("missing", "unknown"):
        if not any(r["class"] == "*" and r["slot"] == "*" and r["applies_to"] == "*" and r["match"] == "label"
                   and r["value"] == word and r["words"] for _, r in tables.get("Answer Words.tsv", [])):
            globals_present = False
            rep.error("E-REF", "Answer Words.tsv", f"no global label row for {word!r} (class *, slot *, "
                      "applies_to *, match label): every reader takes the missing and unknown words from it")
    # The controls read the global rows; a file without them is already refused above.
    if globals_present:
        for where, why in answer_word_problems([{**r, "where": w} for w, r in tables.get("Answer Words.tsv", [])],
                                               concepts):
            rep.error("E-ANSWER", where, why)
    for where, row in tables.get("Cohort Rules.tsv", []):
        if not row["rule_id"]:
            if row["applies_to"] == "*" or "." in row["applies_to"]:
                rep.error("E-REF", where, "a blank rule_id is allowed only for a concept-level note (applies_to = concept_id)")
        elif row["rule_id"] not in rule_ids:
            rep.error("E-REF", where, f"rule_id {row['rule_id']!r} is not in Rules.tsv")
        if row["applies_to"] != "*" and "." not in row["applies_to"]:
            for cid in row["applies_to"].split(";"):
                resolve(where, "applies_to", cid)
    # Codes: defaults and code uniqueness
    defaults: dict[str, list[str]] = defaultdict(list)
    has_type: set[str] = set()
    places: dict[str, list[str]] = defaultdict(list)
    seen_rows: dict[tuple, str] = {}
    for _, where, row in concepts.values():
        if row["curie"] and row["lifecycle"] == "active":
            places[canonical_curie(row["curie"], prefixes)].append(where)
    for where, row in tables.get("Codes.tsv", []):
        cid = row["concept_id"]
        if row["role"] == "observation_type":
            has_type.add(cid)
            if row["is_default"] == "yes":
                defaults[cid].append(where)
        retired = cid in concepts and concepts[cid][2]["lifecycle"] == "retired"
        if row["role"] in IDENTITY_ROLES and not retired:
            places[canonical_curie(row["curie"], prefixes)].append(where)
        key = (cid, row["role"], row["curie"], row["qualifier"])
        if key in seen_rows:
            rep.error("E-DUPCODE", where, f"repeats {seen_rows[key]}")
        seen_rows[key] = where
    for cid in sorted(has_type):
        if len(defaults[cid]) > 1:
            rep.error("E-DEFAULT", cid, f"{len(defaults[cid])} observation_type codes have is_default=yes: "
                      + ", ".join(defaults[cid]))
        elif not defaults[cid]:
            rep.warn("W-NODEFAULT", cid, "observation_type codes but no is_default=yes")
    for curie, where in sorted(places.items()):
        if len(where) > 1:
            rep.error("E-DUPCODE", where[0], f"{curie} appears in {len(where)} places: {', '.join(where)}")
    # Conversions
    seen_conv: dict[tuple, str] = {}
    for where, row in tables.get("Conversions.tsv", []):
        if row["operation"] in ("multiply", "divide", "affine") and NUMBER_RE.match(row["factor"]) \
                and float(row["factor"]) == 0:
            rep.error("E-CONV", where, "factor is zero")
        key = (row["concept_id"], row["from_unit"], row["applies_when"])
        if key in seen_conv:
            rep.error("E-CONV", where, f"same concept, from_unit and applies_when as {seen_conv[key]}")
        seen_conv[key] = where
    return concepts


def enum_value_ok(model: bg.Model, rng: str, value: str) -> bool:
    if rng not in model.enums:
        return False
    pvs = model.enum(rng)["pvs"]
    return model.enum_accepts(rng, value) or any(pv.get("title") == value for pv in pvs.values())


def enum_key(model: bg.Model, rng: str, value: str) -> str:
    """``value`` as its enum key: a value name (title) resolves to the key it names; anything else is
    returned unchanged."""
    if rng not in model.enums or model.enum_accepts(rng, value):
        return value
    return next((k for k, pv in model.enum(rng)["pvs"].items() if pv.get("title") == value), value)


def check_hm(rep: Report, model: bg.Model, tables: dict, concepts: dict,
             prefixes: dict | None = None) -> list[list[str]]:
    """BDC-HM resolution (E-HM) and conformance gaps (returned as hm_gaps.tsv rows)."""
    gaps: list[list[str]] = []
    scope = model.nested_classes(bg.GUIDE_CLASSES + bg.EXTRA_CLASSES)
    prefixes = prefixes or {}

    def gap_note(rng: str, curie: str) -> str:
        """A code BDC-HM would accept under its own spelling of the prefix is a spelling gap."""
        prefix, _, local = curie.partition(":")
        spelled = (prefixes.get(prefix) or {}).get("bdchm_spelling", "")
        if spelled and model.enum_accepts(rng, f"{spelled}:{local}"):
            return f"prefix {prefix}; BDC-HM spells it {spelled}"
        return "not a permissible value"

    activity = model.resolve_path("MeasurementObservation", "context.activity.activity_type")
    for where, row in tables.get("Slot Examples.tsv", []):
        spec = model.resolve_path(row["class"], row["slot"])
        if not spec:
            rep.error("E-HM", where, f"slot {row['slot']!r} does not resolve on {row['class']}")
        elif row["value"] and not enum_value_ok(model, spec["range"], row["value"]):
            rep.error("E-HM", where, f"value {row['value']!r} is not a key or value name of {spec['range']}")
    for where, row in tables.get("Rules.tsv", []):
        classes, slot = ([] if row["class"] == "*" else row["class"].split(";")), row["slot"]
        unknown = [c for c in classes if c not in model.classes]
        if unknown:
            rep.error("E-HM", where, f"class {unknown[0]!r} is not a BDC-HM class")
            continue
        for test in row["applies_to"].split(";"):
            col, _, act = test.partition("=")
            if col == "context_activity" and not (activity and enum_value_ok(model, activity["range"], act)):
                rep.error("E-REF", where, f"applies_to {test!r}: {act!r} is not an ActivityTypeEnum key")
        if slot == "*" or not re.fullmatch(r"[a-z_]+(\.[a-z_]+)*", slot):
            continue  # a malformed slot is already an E-ALLOWED finding
        specs = [s for s in (model.resolve_path(c, slot) for c in (classes or scope)) if s]
        if not specs:
            rep.error("E-HM", where, f"slot {slot!r} does not resolve on {row['class']}")
        elif row["value"] and not any(enum_value_ok(model, s["range"], row["value"]) for s in specs):
            rep.error("E-HM", where, f"value {row['value']!r} is not a key or value name of {specs[0]['range']} "
                      "(value: the enum key or value name the rule is about; must belong to the slot's range enum)")
    rules = {r["rule_id"]: r for _, r in tables.get("Rules.tsv", [])}
    for where, row in tables.get("Answer Words.tsv", []):
        cls, slot, value = row["class"], row["slot"], row["value"]
        if cls != "*" and cls not in model.classes:
            rep.error("E-HM", where, f"class {cls!r} is not a BDC-HM class")
            continue
        if slot == "*" or not re.fullmatch(r"[a-z_]+(\.[a-z_]+)*", slot):
            continue  # a malformed slot is already an E-ALLOWED finding
        specs = [s for s in (model.resolve_path(c, slot) for c in ([cls] if cls != "*" else scope)) if s]
        if not specs:
            rep.error("E-HM", where, f"slot {slot!r} does not resolve on {cls}")
        elif ENUM_KEY_RE.match(value) and not any(enum_value_ok(model, s["range"], value) for s in specs):
            rep.error("E-HM", where, f"value {value!r} is not a key or value name of {specs[0]['range']}")
        else:
            rule = rules.get(row["rule_id"])
            if rule and rule["value"] not in ("", "*") and \
                    enum_key(model, specs[0]["range"], value) != enum_key(model, specs[0]["range"], rule["value"]):
                rep.error("E-REF", where, f"value {value!r} is not rule {rule['rule_id']}'s value {rule['value']!r}: "
                          "a row may give only the value its rule is about")
    for fname, col, cls, slot in (("Cohort Tables.tsv", "body_position", "MeasurementObservation", "body_position"),
                                  ("Cohort Visits.tsv", "visit_category", "Visit", "visit_category")):
        for where, row in tables.get(fname, []):
            if not row[col]:
                continue
            spec = model.resolve_path(cls, slot) if cls in model.classes else None
            if not spec:
                rep.error("E-HM", where, f"{cls}.{slot} does not resolve in BDC-HM")
            elif not enum_value_ok(model, spec["range"], row[col]):
                rep.error("E-HM", where, f"{col} {row[col]!r} is not a key or value name of {spec['range']}")
    for where, row in tables.get("Cohort Rules.tsv", []):
        target = row["applies_to"]
        if "." in target and target != "*":
            for part in target.split(";"):
                cls, _, path = part.partition(".")
                if cls not in model.classes or not model.resolve_path(cls, path):
                    rep.error("E-HM", where, f"applies_to {part!r} does not resolve in BDC-HM")
    for cid, (cls, where, row) in concepts.items():
        act = row.get("context_activity")
        if act and not (activity and enum_value_ok(model, activity["range"], act)):
            rep.error("E-HM", where, f"context_activity {act!r} is not an ActivityTypeEnum key")
        slot = CONCEPT_SLOT.get(cls)
        if slot and row["curie"] and row["lifecycle"] == "active":
            spec = model.slots(cls).get(slot)
            if spec is None:
                rep.error("E-HM", where, f"{cls}.{slot} is not in this BDC-HM (the concept code has no slot)")
                continue
            rng = spec["range"]
            if not model.enum_accepts(rng, row["curie"]):
                gaps.append([where, cid, row["curie"], "concept", cls, slot, rng, gap_note(rng, row["curie"])])
    for where, row in tables.get("Codes.tsv", []):
        cid, curie, role = row["concept_id"], row["curie"], row["role"]
        if cid not in concepts:
            continue
        cls = concepts[cid][0]
        for pair in filter(None, row["implies_slots"].split(";")):
            path, _, key = pair.partition("=")
            spec = model.resolve_path(cls, path)
            if not spec:
                rep.error("E-HM", where, f"implies_slots path {path!r} does not resolve on {cls}")
            elif not enum_value_ok(model, spec["range"], key):
                rep.error("E-HM", where, f"implies_slots {key!r} is not a key of {spec['range']}")
        if role == "answer":
            # role=answer is only for an answer no BDC-HM enum of the class defines; a defined answer is
            # read from _generated/bdchm_slots.tsv, so a Codes row for it is a second home.
            enums = {s["range"] for c in model.nested_classes([cls]) for s in model.slots(c).values()
                     if s["range"] in model.enums}
            defined = [(e, k) for e in sorted(enums) for k, pv in model.enum(e)["pvs"].items()
                       if curie in (k, pv.get("meaning"))]
            named = [(e, k) for e in sorted(enums) for k, pv in model.enum(e)["pvs"].items()
                     if row["answer_value"] in (k, pv.get("title"))]
            if defined:
                rep.error("E-HM", where, f"answer {curie} is a {defined[0][0]} value; read it from "
                          "_generated/bdchm_slots.tsv and remove the Codes row")
            elif named:
                rep.error("E-HM", where, f"answer_value {row['answer_value']!r} is a {named[0][0]} value keyed "
                          f"{named[0][1]}; use the BDC-HM value, not a guide code")
            continue
        if role not in CODE_SLOT and role != "alternate_concept":
            continue  # identifies: never emitted
        slot = CONCEPT_SLOT.get(cls) if role == "alternate_concept" else CODE_SLOT[role]
        spec = model.slots(cls).get(slot) if slot else None
        if spec is None:
            rep.error("E-HM", where, f"role {role} is written to {slot or 'a concept slot'}, which {cls} does not have")
        elif spec["range"] in model.enums and not model.enum_accepts(spec["range"], curie):
            if ENUM_KEY_RE.match(curie):  # a name-keyed enum: an unknown key is not a gap, it is wrong
                rep.error("E-HM", where, f"{role} {curie!r} is not a key of {spec['range']}")
            else:
                gaps.append([where, cid, curie, role, cls, slot, spec["range"], gap_note(spec["range"], curie)])
    return gaps


def check_text(rep: Report, tables: dict, prefixes: dict) -> None:
    sentences: dict[str, list[tuple[str, str, str]]] = defaultdict(list)  # words -> [(file, where, text)]
    legacy: Counter = Counter()
    examples = 0
    advisory: Counter = Counter()
    for fname, rows in tables.items():
        cohort_cols, prose_cols = text_fields(fname, COHORT_FREE), text_fields(fname, PROSE)
        for where, row in rows:
            for col in cohort_cols:
                m = COHORT_RE.search(row.get(col, ""))
                if m:
                    rep.error("E-COHORT", where, f"{col} names cohort {m.group(1)} (move it to Cohort Rules.tsv)")
            for col in prose_cols:
                m = STALE_REF_RE.search(row.get(col, ""))
                if m:
                    rep.warn("W-STALEREF", where, f"{col} cites {m.group(0)!r}, a v1 location; cite the rule_id "
                             "or the v2 file instead")
                for s in SENTENCE_SPLIT.split(row.get(col, "")):
                    words = re.findall(r"[a-z0-9]+", s.lower())
                    if len(words) >= 12:
                        sentences[" ".join(words)].append((fname, where, s.strip()))
            examples += sum(1 for c in ("example_labels", "example_descriptions") if row.get(c))
            if row.get("verified") == "legacy":
                legacy["Codes.tsv" if fname == "Codes.tsv" else "Concepts"] += 1
            m = CURIE_RE.match(row.get("curie", ""))
            if m and prefixes.get(m.group(1), {}).get("status") == "advisory":
                advisory[m.group(1)] += 1
    for _, hits in sorted(sentences.items()):
        if len({f for f, _, _ in hits}) > 1:
            rep.warn("W-DRIFT", "; ".join(w for _, w, _ in hits), f"sentence repeated: {hits[0][2]}")
    if legacy:
        rep.warn("W-LEGACY", "Codes.tsv + Concepts", f"{sum(legacy.values())} codes are verified=legacy "
                 f"(Codes.tsv {legacy['Codes.tsv']}, Concepts curies {legacy['Concepts']}; re-verify and date them)")
    if examples:
        rep.warn("W-EXAMPLES", "Concepts + Slot Examples", f"{examples} legacy example cells are populated (frozen)")
    for p, n in sorted(advisory.items()):
        rep.warn("W-PREFIX", p, f"{n} codes use advisory prefix {p} (not declared in BDC-HM)")


def check_generated(rep: Report, guides: Path, model: bg.Model, ref_label: str) -> None:
    built = bg.build(model, ref_label)
    gen = guides / "_generated"
    for extra in sorted(p.name for p in gen.iterdir() if p.is_file() and p.name not in built) if gen.is_dir() else []:
        rep.error("E-FILES", f"_generated/{extra}", "unexpected file; _generated/ holds only build_generated.py output")
    for name, text in built.items():
        path = guides / "_generated" / name
        if not path.exists():
            rep.error("E-GENERATED", f"_generated/{name}", "missing; run tools/build_generated.py")
        elif path.read_text(encoding="utf-8").replace("\r\n", "\n") != text:
            rep.error("E-GENERATED", f"_generated/{name}", "stale or hand-edited; run tools/build_generated.py")


def emit_ids(guides: Path) -> list[str]:
    ids = []
    for p in sorted(guides.glob("* Concepts.tsv")):
        header, rows = read_tsv(p)
        if "concept_id" in header:
            i = header.index("concept_id")
            ids += [c[i] for _, c in rows if len(c) > i and c[i]]
    return sorted(set(ids))


def run(args: argparse.Namespace) -> Report:
    rep = Report()
    guides = args.guides
    columns, prefixes = load_schema(args.schema_dir or guides / "_schema")
    check_schema(rep, columns)
    tables = load_tables(rep, guides, columns, prefixes)
    manifest = check_manifest(rep, tables)
    baseline: set[str] = set()
    if args.baseline_ids:
        baseline = {ln.strip() for ln in args.baseline_ids.read_text(encoding="utf-8").splitlines()
                    if ln.strip() and not ln.startswith("#")}
    concepts = check_cross_file(rep, tables, columns, baseline, prefixes)
    check_text(rep, tables, prefixes)
    ref = args.bdchm_ref or manifest.get("bdchm_ref", "")
    # _generated/ is built from the pinned ref, so it is compared only when that ref is the one checked
    # (--bdchm-path is taken to be a local copy of the pinned ref).
    pinned = not (args.bdchm_ref and manifest.get("bdchm_ref") and args.bdchm_ref != manifest["bdchm_ref"])
    if not pinned:
        rep.warn("W-REF", "manifest.tsv", f"checking BDC-HM {args.bdchm_ref}, manifest pins {manifest['bdchm_ref']}; "
                 "_generated/ freshness not checked (it is built from the pinned ref)")
    try:
        model = bg.load_model(ref, args.bdchm_path)
    except Exception as exc:  # noqa: BLE001 -- any load failure is fail-closed
        rep.error("E-BDCHM", args.bdchm_path or ref or "manifest.tsv", f"cannot load BDC-HM: {exc}")
        return rep
    gaps = check_hm(rep, model, tables, concepts, prefixes)
    if gaps:
        rep.warn("W-HMGAP", str(args.gaps_out or "--gaps-out"),
                 f"{len(gaps)} codes are not permissible values at {args.bdchm_path or ref}")
    if args.gaps_out:
        args.gaps_out.parent.mkdir(parents=True, exist_ok=True)
        head = ["where", "concept_id", "curie", "role", "class", "slot", "range", "note"]
        args.gaps_out.write_text(
            "\n".join("\t".join(r) for r in [head] + gaps) + "\n", encoding="utf-8", newline="\n")
    if pinned:
        check_generated(rep, guides, model, manifest.get("bdchm_ref", ""))
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate study_guide_VT/.")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--bdchm-ref", help="BDC-HM git ref (default: manifest.tsv bdchm_ref)")
    src.add_argument("--bdchm-path", help="local bdchm.yaml instead of fetching the ref")
    ap.add_argument("--baseline-ids", type=Path, help="file of concept_ids on the base branch, one per line")
    ap.add_argument("--guides", type=Path, default=bg.GUIDES_DIR, help="study guide directory")
    ap.add_argument("--schema-dir", type=Path, help="column dictionary directory (default: <guides>/_schema)")
    ap.add_argument("--gaps-out", type=Path, help="write the codes that are not permissible values to this TSV")
    ap.add_argument("--emit-ids", action="store_true", help="print the concept_ids and exit")
    args = ap.parse_args(argv)
    if args.emit_ids:
        if not args.guides.is_dir():
            print(f"--emit-ids: {args.guides} does not exist; no concept_ids", file=sys.stderr)
            return 0
        print("\n".join(emit_ids(args.guides)))
        return 0
    rep = run(args)
    for sev, code, where, msg in rep.findings:
        print(f"{sev} {code} {where}: {msg}")
    errors = rep.errors()
    print(f"\n{len(errors)} errors, {len(rep.findings) - len(errors)} warnings "
          f"({', '.join(f'{c} {n}' for c, n in sorted(Counter(f[1] for f in rep.findings).items())) or 'clean'})")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
