"""One known-issue mechanism and one WARNING ratchet for every HV-Lint rule (#885 part 4).

Every phase fails CI on ERROR. What keeps main green is not a lower severity but a written
exception: an entry in ``hv-lint/baselines/known_issues.yaml`` naming the finding, the issue
that tracks it, and its status --

* ``defect``          real; the fix is tracked in the named issue;
* ``dbgap-error``     the mapping is right and the dbGaP label (or dictionary) is wrong;
* ``false-positive``  the rule is wrong here; ``note`` says why;
* ``pending``         a curator decision is open in the named issue; nothing is decided yet.

**A finding is identified by its fingerprint, never by a count or a block's position:**
``rule | file | block | message`` where

* ``file`` is relative to the transform directory, starting at the study folder
  (``FHS-ingest/afib.yaml``, ``phs001119.v1/afib.yaml``), or the study folder alone
  (``FHS-ingest/``) for a finding about a whole cohort (a missing visit.yaml, a check that did
  not run);
* ``block`` is the block's CONTENT identity (:func:`block_identity`): its classes, table and the
  phvs its value slots read, so inserting or deleting another block in the file leaves it
  unchanged. Two blocks of one file with the same identity get ``#2``, ``#3`` in file order.
  ``file`` / ``cohort`` stand for a finding about a whole file / cohort;
* ``message`` is :func:`message_key`: the message with unquoted numbers (row counts, block
  numbers, shares) replaced by ``#``. Quoted text -- codes, labels -- is kept, so two reasons
  are two fingerprints. Two findings with one fingerprint get `` (#2)`` in finding order.

Fingerprints are unique per run, so an entry matches at most one finding, and a duplicate entry
is rejected when the file is read. What keeps the list honest, each an ERROR:

* **stale entry** (check ``KI``): an entry for a rule this component ran, on a file it scanned
  (or a cohort it ran in full), that matched nothing -- the defect was fixed, so the entry goes;
  or that matched only INFO findings, which need no entry (the rule now reads the case itself);
* **removed entry/row** (``KI`` / ``RATCHET``): one that matches nothing because its file or its
  block no longer exists. That is lost data, not a fix: :data:`PRUNE_CMD` refuses it, and only
  :data:`PRUNE_REMOVED_CMD` removes it, naming each one in the run log and appending it to
  ``hv-lint/baselines/removed.yaml``, so the PR diff shows the removal;
* **new WARNING** (``RATCHET``): a WARNING fingerprint that
  ``hv-lint/baselines/warning_baseline.json`` does not list. Fixing one WARNING and adding
  another fails: the ratchet compares fingerprints, not counts;
* **fixed WARNING** (``RATCHET``): a baseline fingerprint, in scope, that no finding has;
* **a check that did not run** (:func:`mark_unrun`: a parse failure, a missing index): never
  matched to an entry or downgraded, an entry naming one is a ``KI`` ERROR, and the run gets one
  ``KI`` CRITICAL listing them, so it fails at every ``--fail-on`` level;
* **a WARNING/HIGH of a rule outside the component's ``checks``** (``KI``): the ratchet cannot
  hold it.

Neither rewriting mode writes anything from a run with a check that did not run, or with an
ERROR/CRITICAL that has no fingerprint (its file is not a cohort file).

The two commands (both refuse anything but a ``run_all.py`` run without ``--file``, so a partial
or single-component run can never rewrite rows it did not see):

* :data:`PRUNE_CMD` removes ONLY entries and baseline rows that match nothing. It never adds.
  Every stale-entry and fixed-WARNING message prints it.
* :data:`UPDATE_CMD` rewrites the WARNING baseline rows in scope from this run (adds and removes),
  so the baseline can rise as well as fall: accepting a new WARNING is a reviewed diff of
  ``warning_baseline.json``, line by line. It never adds a row for a rule in
  :data:`NO_BASELINE_RULES` (lost or unlinked records): such a finding is accepted only as a
  ``known_issues.yaml`` entry naming its issue.

Entry fields: ``rule``, ``file``, ``block``, ``message`` (the fingerprint), ``issue`` (int),
``status``, ``severity``, ``note`` (optional). An unlisted ERROR prints the entry line to add.

**An entry accepts a severity, not a finding at any severity.** ``severity`` is the highest
severity the entry accepts (CRITICAL > ERROR > HIGH > WARNING > INFO; an entry without one
accepts ERROR). A matching finding at or below it reads INFO. A matching finding above it keeps
its severity and adds a ``KI`` ERROR, "known issue #N got worse": the message key masks the
counts and shares that a WARNING-to-ERROR escalation changes, so without the severity an entry
written for a WARNING would silence the ERROR. Such an entry is matched, not stale.

Each entry is one line, a flow mapping (``- {rule: ..., ...}``): the prune deletes lines, so a
block-style entry is rejected when the file is read.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Callable, Iterable

import yaml

import _paths
from _derivations import classify_derivation_item

_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

HVLINT_DIR = Path(__file__).resolve().parent
BASELINES_DIR = HVLINT_DIR / "baselines"
KNOWN_ISSUES_FILE = BASELINES_DIR / "known_issues.yaml"
BASELINE_FILE = BASELINES_DIR / "warning_baseline.json"
STATUSES = ("defect", "dbgap-error", "false-positive", "pending")
# Severity order, lowest first. An entry's ``severity`` accepts a finding at or below it.
SEVERITY_ORDER = ("INFO", "WARNING", "HIGH", "ERROR", "CRITICAL")
DEFAULT_ENTRY_SEVERITY = "ERROR"


def severity_rank(severity: str) -> int:
    """Position of ``severity`` in :data:`SEVERITY_ORDER`; an unknown severity ranks highest, so
    no entry accepts it."""
    s = str(severity).upper()
    return SEVERITY_ORDER.index(s) if s in SEVERITY_ORDER else len(SEVERITY_ORDER)

# run_all.py sets RUN_ALL_ENV for the phases it starts; the two rewriting modes need it.
RUN_ALL_ENV = "HVLINT_RUN_ALL"
PRUNE_ENV = "HVLINT_PRUNE"
UPDATE_ENV = "HVLINT_UPDATE_BASELINE"
# run_all.py points STAGE_ENV at a file: in prune mode each component appends what it would
# remove (or why it refuses) there, and run_all.py writes nothing unless every phase was clean.
STAGE_ENV = "HVLINT_PRUNE_STAGE"
# A prune removes an entry or row whose FILE or BLOCK no longer exists only with this set too:
# deleting a spec is not fixing it, and the prune would otherwise turn lost data green.
PRUNE_REMOVED_ENV = "HVLINT_PRUNE_REMOVED"
PRUNE_CMD = "HVLINT_PRUNE=1 python hv-lint/run_all.py --cohort all"
UPDATE_CMD = "HVLINT_UPDATE_BASELINE=1 python hv-lint/run_all.py --cohort all"
PRUNE_REMOVED_CMD = ("HVLINT_PRUNE=1 HVLINT_PRUNE_REMOVED=1 python hv-lint/run_all.py "
                     "--cohort all")

# The severities the ratchet holds to the baseline. HIGH (2.6 CURIE format) neither fails at
# --fail-on error nor is an ERROR, so without the ratchet a new one would pass silently.
RATCHETED = ("WARNING", "HIGH")
# Rules whose finding means a record is lost, unlinked or invalid: a file with no blocks (1.0,
# 2.0), a block that derives no slots and so emits an empty or invalid record (2.4, `<Class> has
# no slot_derivations`), a visit label another block of the table contradicts (1.8), observed
# codes value_mappings drops or a declared code it never maps (3.9, 3.15), a visit label
# visit.yaml does not define (5.2), and an id expression the visit checks cannot read (5.12).
# The baseline update never ADDS a row for one: accepting such a finding is a known_issues.yaml
# entry that names its issue. Existing rows stay (#885 gate v2).
NO_BASELINE_RULES = frozenset({"1.0", "1.8", "2.0", "2.4", "3.9", "3.15", "5.2", "5.12"})


def _row_key(rule: str, text: str) -> Key:
    file, block, message = (text.split(" | ", 2) + ["", ""])[:3]
    return Key(rule, file, block, message)


BOTH_MODES_MESSAGE = (
    f"refusing to run with both {PRUNE_ENV}=1 and {UPDATE_ENV}=1: the update would write the "
    f"baseline while the prune reports on the same run. Unset one; run {UPDATE_CMD} or "
    f"{PRUNE_CMD} on its own")


def both_modes_set() -> bool:
    """Prune and baseline update both requested: neither may write."""
    return os.environ.get(PRUNE_ENV) == "1" and os.environ.get(UPDATE_ENV) == "1"


def known_issues_path() -> Path:
    return Path(os.environ.get("HVLINT_KNOWN_ISSUES") or KNOWN_ISSUES_FILE)


#: Overrides the baseline path. run_all.py points it at a staged copy during an update.
BASELINE_ENV = "HVLINT_WARNING_BASELINE"


def baseline_path() -> Path:
    return Path(os.environ.get(BASELINE_ENV) or BASELINE_FILE)


def removed_path() -> Path:
    """``removed.yaml`` beside ``known_issues.yaml`` (so a test's tmp list gets a tmp log)."""
    return known_issues_path().with_name("removed.yaml")


REMOVED_HEADER = (
    "# Known-issue entries and WARNING baseline rows pruned with HVLINT_PRUNE_REMOVED=1: their\n"
    "# file or block was REMOVED, not fixed. Appended by the prune, one line each, never edited;\n"
    "# CI lists the lines a PR adds in its job summary. `issue` is the entry's issue (null for a\n"
    "# baseline row); `why` is what the lint saw.\n")


def append_removed(records: list[dict], path: Path | str | None = None) -> None:
    """Append one ``removed.yaml`` line per acknowledged removal. Nothing else reads the file:
    it is the PR's record that a deletion was a deletion."""
    if not records:
        return
    p = Path(path) if path else removed_path()
    text = p.read_text(encoding="utf-8") if p.is_file() else REMOVED_HEADER
    if text and not text.endswith("\n"):
        text += "\n"
    for r in records:
        text += ("- {" + ", ".join(f"{k}: {json.dumps(r.get(k))}" for k in
                                   ("rule", "file", "block", "message", "issue", "date", "why"))
                 + "}\n")
    p.write_text(text, encoding="utf-8")


def cohort_relative(path) -> str | None:
    """``.../FHS-ingest/afib.yaml`` -> ``FHS-ingest/afib.yaml``;
    ``.../MESA-ingest`` -> ``MESA-ingest/``; ``.../phs001119.v1/x.yaml`` -> ``phs001119.v1/x.yaml``.

    The cohort is the study folder ``_paths.cohort_of_path`` names -- the outermost one below
    ``priority_variables_transform/`` -- so a checkout that lives under a directory named like one
    keeps the same fingerprints. ``path`` may be the study folder itself.
    """
    text = str(path).replace("\\", "/").rstrip("/")
    if not text:
        return None
    cohort = _paths.cohort_of_path(Path(text) / "_")
    if cohort is None:
        return None
    parts = text.split("/")
    name = _paths.study_dir_name(cohort)
    if _paths.TRANSFORM_DIR_NAME in parts:
        start = len(parts) - parts[::-1].index(_paths.TRANSFORM_DIR_NAME)
        i = min(j for j in range(start, len(parts)) if parts[j] == name)
    else:
        i = max(j for j, part in enumerate(parts) if part == name)
    return f"{parts[i]}/{'/'.join(parts[i + 1:])}"


def cohort_of(rel: str | None) -> str | None:
    if not rel:
        return None
    return _paths.study_token(rel.split("/", 1)[0])


# -- fingerprints --------------------------------------------------------------------------

# A single quote opens a quoted run only after a non-word character and closes one only before
# a non-word character, so an apostrophe ("block's", 'Don't know') cannot pair with a real quote
# and leave the labels after it unquoted, which would mask their numbers.
_QUOTED_RE = re.compile(r"((?<!\w)'(?:[^']|(?<=\w)'(?=\w))*'(?!\w)|\"[^\"]*\")")
# A number glued to a word, a dot or a colon is part of a name (phv00012345, OMOP:4041720).
_NUMBER_RE = re.compile(r"(?<![\w.:])\d[\d,]*(?:\.\d+)?%?")
_PHV_RE = re.compile(r"phv\d{8}")
# Keys that say WHOSE row it is, WHEN, and HOW rows are linked, not WHAT the block measures: a fix
# to a participant seed (#882), an age formula or a join (WHI #500 adds `joins: pht000998`) must
# not change the identity of the block's other findings, and a join key is not a value for 3.19.
_IDENTITY_SKIP = {"id", "associated_participant", "associated_visit", "joins"}


_EXAMPLE_OPEN = " [example: "
_EXAMPLE_RE = re.compile(r"\s*\[example: .*\]\s*$", re.DOTALL)


def with_example(message: str, example: str) -> str:
    """``message`` with an illustrative example appended where :func:`message_key` drops it.

    An example (an invented row, the first matching value) is chosen by search order, so a
    harmless edit to the block can change it. Inside the fingerprint it would re-key the finding
    and make its known-issue entry stale on every such edit.
    """
    return f"{message}{_EXAMPLE_OPEN}{example}]" if example else message


def mark_unrun(finding):
    """Mark ``finding`` as a check that did not run (a parse failure, a missing index, a missing
    dependency). :func:`finalize` never lets a known-issue entry silence one."""
    finding.unrun = True
    return finding


def message_key(message: str) -> str:
    """The message with unquoted numbers replaced by ``#``, any :func:`with_example` suffix
    dropped, and whitespace collapsed."""
    parts = _QUOTED_RE.split(_EXAMPLE_RE.sub("", str(message)))
    out = [p if i % 2 else _NUMBER_RE.sub("#", p) for i, p in enumerate(parts)]
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _value_phvs(node, out: set[str]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(k, str) and (k in _IDENTITY_SKIP or k.startswith("age_")):
                continue
            _value_phvs(v, out)
    elif isinstance(node, list):
        for v in node:
            _value_phvs(v, out)
    elif isinstance(node, str):
        out.update(_PHV_RE.findall(node))


def value_phvs(node) -> set[str]:
    """The phvs ``node`` (a block's class_derivations, or one nested class) reads, minus the
    ``id`` / ``associated_*`` / ``age_*`` slots and ``joins`` keys: what the record measures,
    not whose, when or how it is linked."""
    out: set[str] = set()
    _value_phvs(node, out)
    return out


def _split_phvs(node, derived: set[str], filtered: set[str], in_filter: bool = False) -> None:
    """:func:`_value_phvs`, with the phvs under a ``filter_rows`` key sent to ``filtered``."""
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(k, str) and (k in _IDENTITY_SKIP or k.startswith("age_")):
                continue
            _split_phvs(v, derived, filtered, in_filter or k == "filter_rows")
    elif isinstance(node, list):
        for v in node:
            _split_phvs(v, derived, filtered, in_filter)
    elif isinstance(node, str):
        (filtered if in_filter else derived).update(_PHV_RE.findall(node))


def _identity_phvs(cds) -> tuple[set[str], set[str]]:
    """``(identity phvs, filter-only phvs)`` of a block's class_derivations.

    A phv that only ``filter_rows`` reads selects rows; it is not what the record measures, so
    adding or tightening a filter leaves the identity unchanged. It breaks a tie between two
    blocks of one file that read the same values (``file_identities``)."""
    derived: set[str] = set()
    filtered: set[str] = set()
    _split_phvs(cds, derived, filtered)
    return derived, filtered - derived


def filter_only_phvs(node) -> set[str]:
    """The phvs ``node`` reads only in ``filter_rows``: they select rows, they are not what the
    record measures (:func:`value_phvs` minus these)."""
    return _identity_phvs(node)[1]


def _short(items: list[str]) -> str:
    if len(items) <= 3:
        return ",".join(items)
    digest = hashlib.sha1("|".join(items).encode("utf-8")).hexdigest()[:6]
    return f"{items[0]},{items[1]},+{len(items) - 2}~{digest}"


def block_identity(block) -> str:
    """A block's identity from its content: ``Class@pht:phvs``.

    The phvs are those its slots read, minus ``id`` / ``associated_*`` / ``age_*`` and minus a
    phv only its ``filter_rows`` reads. A Visit block is identified by the labels its ``id``
    emits instead. A block with neither (ResearchStudy) is identified by its class, table and
    literal ``name`` (``ResearchStudy@pht003099:name~FHS``), or by its class and table alone
    (``:-``) when it has no name; ``file_identities`` separates blocks that still collide. Not by
    its body: adding a slot (a principal_investigator) or a filter must not re-key the block's
    other findings.
    """
    items = _class_items(block)
    if not items:
        body = json.dumps(block, sort_keys=True, default=str)
        return "block:" + hashlib.sha1(body.encode("utf-8")).hexdigest()[:8]
    classes = "+".join(str(c) for c, _ in items)
    specs = [d for _, d in items]
    pht = next((str(d["populated_from"]) for d in specs
                if isinstance(d, dict) and d.get("populated_from")), "")
    keys: list[str] = []
    visits = [d for c, d in items if c == "Visit" and isinstance(d, dict)]
    if visits:
        import _visit_ids  # noqa: PLC0415 - only Visit blocks need the enumerator
        labels: set[str] = set()
        for d in visits:
            slots = d.get("slot_derivations") or {}
            labels |= set(_visit_ids.labels(_visit_ids.slot_ids(slots.get("id")),
                                            include_fallback=True))
        keys = sorted(labels)
    if not keys:
        keys = sorted(_identity_phvs(specs)[0])
    if not keys:
        keys = [_literal_name(specs)]
    return f"{classes}@{pht}:{_short(keys)}"


def _class_items(block) -> list[tuple]:
    """``(class name, spec)`` for each top-level class derivation of ``block``, in file order.

    Both forms linkml-map loads are read: a mapping ``{Class: spec}`` and a list of items in the
    forms :func:`classify_derivation_item` reads. A class the list names twice stays two entries,
    so ``Condition+Condition`` never collapses to ``Condition``. A mapping's spec is passed
    through as written, which keeps every mapping-form identity unchanged; an unrecognized list
    item is dropped."""
    cds = block.get("class_derivations") if isinstance(block, dict) else None
    if isinstance(cds, dict):
        return list(cds.items())
    if isinstance(cds, list):
        out = []
        for cd in cds:
            name, spec = classify_derivation_item(cd)
            if name is not None:
                out.append((name, spec))
        return out
    return []


def _filter_only(block) -> list[str]:
    items = _class_items(block)
    return sorted(_identity_phvs([d for _, d in items])[1]) if items else []


def _literal_name(specs: list) -> str:
    """``name~<value>`` of the first class's literal ``name`` slot, or ``-``."""
    for d in specs:
        slots = d.get("slot_derivations") if isinstance(d, dict) else None
        name = slots.get("name") if isinstance(slots, dict) else None
        if isinstance(name, dict) and isinstance(name.get("value"), str):
            return "name~" + " ".join(name["value"].split())
    return "-"


_TIE_OPEN = "~filter:"
_ORDINAL_RE = re.compile(r"#\d+$")


def _has_specs(cohort_dir: Path) -> bool:
    """A cohort directory with a spec file in it. An empty directory (git tracks none, so it
    exists only locally) holds nothing a run scans, the same as a deleted one."""
    return cohort_dir.is_dir() and any(not f.name.startswith("_")
                                       for f in cohort_dir.glob("*.yaml"))


def _untied(identity: str) -> str:
    """A block identity without its ``#k`` ordinal and its ``~filter:`` tie-break."""
    return _ORDINAL_RE.sub("", identity).split(_TIE_OPEN, 1)[0]


_SHORT_TAIL_RE = re.compile(r"^\+\d+~[0-9a-f]{6}$")


def _visit_labels(identity: str) -> set[str]:
    """The labels a ``Visit@pht:<labels>`` identity spells out. ``_short`` hashes all but two of
    a longer list; the hashed tail is dropped, so the set may be a subset of the real labels.

    ``_short`` joins with a bare ``,``; a label's own comma is followed by a space ("FHS PSIP
    INITIAL, ORIGINAL/OFFSPRING"), so only a comma with no space after it separates labels.
    Splitting inside a label would leave fragments a sibling shares, and a deletion would read
    as a fix."""
    items = _untied(identity).partition(":")[2]
    return {x for x in _LABEL_SEP_RE.split(items) if x and not _SHORT_TAIL_RE.match(x)}


_LABEL_SEP_RE = re.compile(r",(?! )")


def file_identities(blocks: list) -> list[str]:
    """``block_identity`` for each block of one file, made unique.

    Blocks that collide are told apart first by the phvs only their ``filter_rows`` reads
    (``...~filter:phv1,phv2``, or ``~filter:-`` for one with none), when any block of the
    colliding group has such a phv; every member of that group carries the suffix, so deleting
    one block never gives its identity to another. ``#2``, ``#3`` in file order number blocks
    that still collide.
    """
    bases = [block_identity(b) for b in blocks]
    filters = [_filter_only(b) for b in blocks]
    tied: dict[str, bool] = {}
    for base, flt in zip(bases, filters):
        tied[base] = tied.get(base, False) or bool(flt)
    count = {b: bases.count(b) for b in set(bases)}
    seen: dict[str, int] = {}
    out: list[str] = []
    for base, flt in zip(bases, filters):
        ident = base
        if count[base] > 1 and tied[base]:
            ident = f"{base}{_TIE_OPEN}{_short(flt) or '-'}"
        seen[ident] = seen.get(ident, 0) + 1
        out.append(ident if seen[ident] == 1 else f"{ident}#{seen[ident]}")
    return out


@dataclass(frozen=True)
class Key:
    rule: str
    file: str
    block: str
    message: str

    def text(self) -> str:
        return f"{self.file} | {self.block} | {self.message}"


class _Identities:
    """Block identities per cohort-relative file, parsed once per run."""

    def __init__(self, scanned_abs: dict[str, Path]):
        self._abs = scanned_abs
        self._cache: dict[str, list[str] | None] = {}
        self._phvs: dict[str, set[str] | None] = {}

    def get(self, rel: str, index) -> str:
        if rel.endswith("/"):
            return "cohort"
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            return "file"
        ids = self.all(rel)
        if ids is None or index >= len(ids):
            return f"index:{index}"
        return ids[index]

    def _load(self, rel: str) -> None:
        if rel in self._cache:
            return
        self._cache[rel] = None
        self._phvs[rel] = None
        p = self._abs.get(rel)
        if p is None:
            return
        try:
            data = yaml.load(Path(p).read_text(encoding="utf-8"), Loader=_Loader)
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            data = None
        if data is not None:
            blocks = data if isinstance(data, list) else [data]
            self._cache[rel] = file_identities(blocks)
            self._phvs[rel] = value_phvs([b.get("class_derivations") for b in blocks
                                          if isinstance(b, dict)])

    def all(self, rel: str) -> list[str] | None:
        """Every block identity of a scanned file, or None when it was not scanned or parsed."""
        self._load(rel)
        return self._cache[rel]

    def phvs(self, rel: str) -> set[str] | None:
        """The value phvs every block of a scanned file reads, or None (not scanned/parsed)."""
        self._load(rel)
        return self._phvs[rel]


def block_removed_why(rel: str, block: str, ids: list[str],
                      file_phvs: set[str] | None) -> str | None:
    """Why ``block``, which no identity in ``ids`` (the file's blocks) equals, was REMOVED rather
    than fixed; None when it reads as a fix.

    Removed when no block of the file keeps its ``Class@table`` head, or when none of the phvs
    its identity names is read by any block of the file. A real fix keeps the phv: a 3.5 fix
    qualifies it (``{pht.phv}``) or joins on it, a repoint keeps the source it repoints from. A
    deletion drops it. Deleting one block whose phvs another block of the file also reads still
    reads as fixed; only a base-vs-head inventory (#885 gate v2) can see that.

    An entry ``X#k`` (the k-th block of the file with identity ``X``) whose file now has fewer
    than k blocks with identity ``X`` reads as removed: one of the identical blocks was deleted.

    A block that names no phv (``Class@pht:name~X`` or ``Class@pht:-``) and whose file now has
    ``Class@:name~X`` (same items, no table) dropped its ``populated_from``: that is a fix (a
    literal-only ResearchStudy block reads no table), not a removal. Any other change of table
    reads as removed.
    """
    if block.startswith("block:"):
        return f"block removed: {rel} has no block {block} any more"
    head, _, items = block.partition(":")
    cls, _, table = head.partition("@")
    bare = _ORDINAL_RE.sub("", items)
    if (table and (bare == "-" or bare.startswith("name~")) and not _PHV_RE.search(bare)
            and f"{cls}@:{bare}" in {_ORDINAL_RE.sub("", i) for i in ids}):
        return None
    ordinal = _ORDINAL_RE.search(block)
    if ordinal:
        # identities compare without their ~filter: tie-break, which adding or editing a filter
        # on one of the identical blocks changes (a fix, not a deletion)
        base, k = _untied(block[:ordinal.start()]), int(ordinal.group()[1:])
        n = sum(1 for i in ids if _untied(i) == base)
        if n < k:
            return (f"block removed: {rel} has {n} block(s) with identity {base}, fewer than the "
                    f"{k} this entry counts (one was deleted)")
    if not any(i.split(":", 1)[0] == head for i in ids):
        return (f"block removed: {rel} has no {head} block any more (deleted, moved to "
                f"another file, or its class or table changed)")
    named = set(_PHV_RE.findall(items))
    if cls == "Visit" and not named:
        # A Visit identity names labels, not phvs: a sibling on the same table keeps the head,
        # so the block is gone unless some Visit block of the file still emits one of them.
        want = _visit_labels(block)
        have: set[str] = set()
        for i in ids:
            if i.split(":", 1)[0] == head:
                have |= _visit_labels(i)
        if want and not want & have:
            return (f"block removed: no {head} block of {rel} emits "
                    f"{', '.join(sorted(want))} any more (deleted; a fix keeps the visit id)")
    if named and file_phvs is not None and not named & file_phvs:
        return (f"block removed: no block of {rel} reads {', '.join(sorted(named))} any more "
                f"(deleted; a fix keeps the variable it fixes)")
    filtered = set(_PHV_RE.findall(items.partition(_TIE_OPEN)[2]))
    if filtered and file_phvs is not None and not filtered & file_phvs:
        return (f"block removed: no block of {rel} filters on {', '.join(sorted(filtered))} any "
                f"more (the block told apart by that filter is gone)")
    return None


def fingerprints(findings: list, identities: _Identities) -> dict[int, Key]:
    """``id(finding) -> Key`` for every finding under a cohort directory, unique per run."""
    raw: list[tuple[Key, object]] = []
    for f in findings:
        rel = cohort_relative(f.file)
        if rel is None:
            continue
        raw.append((Key(str(f.check), rel, identities.get(rel, f.block), message_key(f.message)),
                    f))
    raw.sort(key=lambda kf: (kf[0].rule, kf[0].file, kf[0].block, kf[0].message,
                             kf[1].block if isinstance(kf[1].block, int) else -1,
                             str(kf[1].message)))
    out: dict[int, Key] = {}
    seen: dict[Key, int] = {}
    for key, f in raw:
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            key = Key(key.rule, key.file, key.block, f"{key.message} (#{seen[key]})")
        out[id(f)] = key
    return out


# -- known issues ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Entry:
    rule: str
    file: str
    block: str
    message: str
    issue: int
    status: str
    note: str = ""
    severity: str = DEFAULT_ENTRY_SEVERITY

    @property
    def key(self) -> Key:
        return Key(self.rule, self.file, self.block, self.message)

    def describe(self) -> str:
        return f"[{self.rule}] {self.file} | {self.block} | {self.message}"


def entry_line(key: Key, issue="<issue>", status="<status>", note: str = "",
               severity: str = DEFAULT_ENTRY_SEVERITY) -> str:
    """One ``known_issues.yaml`` line, always with the ``severity`` it accepts. JSON strings are
    valid YAML double-quoted scalars."""
    s = (f"- {{rule: {json.dumps(key.rule)}, file: {key.file}, block: {json.dumps(key.block)}, "
         f"message: {json.dumps(key.message)}, issue: {issue}, status: {status}, "
         f"severity: {severity}")
    if note:
        s += f", note: {json.dumps(note)}"
    return s + "}"


def _one_line_items(text: str, name: str) -> None:
    """Raise ValueError unless ``text`` is a block-style list whose every item is a one-line flow
    mapping on a line of its own that starts ``- `` at column 0: :func:`prune_entries` deletes
    exactly such lines, so it could not remove an entry written any other way (block style, an
    indented list, or a one-line ``[...]`` list)."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if root is None:
        return
    if not isinstance(root, yaml.SequenceNode) or root.flow_style:
        raise ValueError(f"{name}: write the entries as a block list, one '- {{...}}' line "
                         f"each; the prune deletes entries line by line")
    lines = text.splitlines()
    for i, node in enumerate(root.value):
        line = node.start_mark.line
        if not (isinstance(node, yaml.MappingNode) and node.flow_style
                and line == node.end_mark.line and node.start_mark.column == 2
                and lines[line].startswith("- ")):
            raise ValueError(
                f"{name} entry {i} (line {line + 1}): write each entry on one line as a flow "
                f"mapping starting at column 0, - {{rule: ..., file: ..., ...}}; the prune "
                f"deletes entries line by line")


def load_entries(path: Path | str | None = None) -> list[Entry]:
    """Read and validate ``known_issues.yaml``. A malformed, block-style or duplicate entry
    raises ValueError. An empty file has no entries."""
    p = Path(path) if path else known_issues_path()
    if not p.is_file():
        return []
    text = p.read_text(encoding="utf-8")
    raw = yaml.load(text, Loader=_Loader) or []
    if not isinstance(raw, list):
        raise ValueError(f"{p.name}: not a list of entries")
    _one_line_items(text, p.name)
    entries: list[Entry] = []
    seen: dict[Key, int] = {}
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"{p.name} entry {i}: not a mapping")
        missing = [k for k in ("rule", "file", "block", "message", "issue", "status")
                   if item.get(k) in (None, "")]
        if missing:
            raise ValueError(f"{p.name} entry {i}: missing {', '.join(missing)}")
        if item["status"] not in STATUSES:
            raise ValueError(f"{p.name} entry {i}: status '{item['status']}' not in {STATUSES}")
        if not isinstance(item["issue"], int) or isinstance(item["issue"], bool) \
                or item["issue"] <= 0:
            raise ValueError(f"{p.name} entry {i}: issue must be a GitHub issue number")
        severity = item.get("severity")
        severity = DEFAULT_ENTRY_SEVERITY if severity in (None, "") else str(severity)
        if severity not in SEVERITY_ORDER:
            raise ValueError(f"{p.name} entry {i}: severity '{severity}' not in "
                             f"{SEVERITY_ORDER}")
        e = Entry(rule=str(item["rule"]), file=str(item["file"]), block=str(item["block"]),
                  message=str(item["message"]), issue=item["issue"], status=item["status"],
                  note=str(item.get("note") or ""), severity=severity)
        if e.key in seen:
            raise ValueError(f"{p.name} entries {seen[e.key]} and {i} name the same finding: "
                             f"{e.describe()}")
        seen[e.key] = i
        entries.append(e)
    return entries


def _is_file_header(line: str) -> bool:
    """A ``# <file>.yaml`` or ``# <study folder>/`` header line of ``known_issues.yaml``."""
    text = line[2:].strip()
    return text.endswith(".yaml") or (
        text.endswith("/") and _paths.study_token(text[:-1]) is not None)


def prune_entries(stale: list[Entry], path: Path | str | None = None, *,
                  require_all: bool = False) -> int:
    """Delete exactly the lines of ``stale`` from ``known_issues.yaml``; touch nothing else.
    Returns the number of entries deleted.

    A ``# <file>.yaml`` header left with no entry under it goes too. With ``require_all``, a
    shortfall (an entry of ``stale`` with no line of its own) raises ValueError and nothing is
    written.
    """
    p = Path(path) if path else known_issues_path()
    drop = {e.key for e in stale}
    kept: list[str] = []
    deleted: set[Key] = set()
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.startswith("- "):
            item = yaml.load(line, Loader=_Loader)
            if isinstance(item, list) and item and isinstance(item[0], dict):
                d = item[0]
                k = Key(str(d.get("rule")), str(d.get("file")), str(d.get("block")),
                        str(d.get("message")))
                if k in drop:
                    deleted.add(k)
                    continue
        kept.append(line)
    if require_all and deleted != drop:
        missing = sorted(k.text() for k in drop - deleted)
        raise ValueError(f"{p.name}: {len(missing)} of {len(drop)} entries to prune have no line "
                         f"of their own, nothing written: {missing[:3]}")
    out: list[str] = []
    for i, line in enumerate(kept):
        nxt = kept[i + 1] if i + 1 < len(kept) else None
        if (line.startswith("# ") and _is_file_header(line)
                and (nxt is None or not nxt.startswith("- "))):
            continue
        out.append(line)
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    return len(deleted)


# -- WARNING baseline ------------------------------------------------------------------------

def load_baseline(path: Path | str | None = None) -> dict[str, dict[str, list[str]]]:
    """``{rule: {cohort: [fingerprint text, ...]}}``. A missing, empty or ``null`` file has no
    rows."""
    p = Path(path) if path else baseline_path()
    if not p.is_file():
        return {}
    text = p.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    return (json.loads(text) or {}).get("warnings") or {}


def _rule_order(rule: str):
    return tuple(int(x) if x.isdigit() else -1 for x in re.findall(r"\d+|[a-z]", rule))


def write_baseline(rows: dict[str, dict[str, list[str]]], path: Path | str | None = None) -> None:
    p = Path(path) if path else baseline_path()
    clean: dict[str, dict[str, list[str]]] = {}
    for r in sorted(rows, key=_rule_order):
        by_c = {c: sorted(set(v)) for c, v in sorted(rows[r].items()) if v}
        if by_c:
            clean[r] = by_c
    out = {
        "about": "Every WARNING and HIGH finding, by rule and cohort, as 'file | block | message' "
                 "(hv-lint/_known_issues.py). CI fails on a fingerprint not listed here and on "
                 f"a listed one that no finding has. Drop fixed rows: {PRUNE_CMD}. "
                 f"Accept new ones (a reviewed change): {UPDATE_CMD}",
        "warnings": clean,
    }
    p.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")


# -- prune: staged by each component, written by run_all.py ------------------------------

def _stage(record: dict) -> bool:
    """Append ``record`` to run_all.py's prune stage; False when no stage is set."""
    stage = os.environ.get(STAGE_ENV)
    if not stage:
        return False
    with open(stage, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    return True


def _prune_or_stage(stale: list[Entry], gone: list[tuple[str, str, str]],
                    base: dict[str, dict[str, list[str]]], removed: Iterable[str] = (),
                    removed_records: Iterable[dict] = ()) -> bool:
    """Stage the removals for run_all.py (True), or, with no stage, write them now (False).

    ``removed`` describes the entries and rows whose file or block no longer exists; run_all.py
    prints each in its summary, and ``removed_records`` go to ``removed.yaml``, so the PR diff
    names every one."""
    record = {"entries": [list(astuple(e.key)) for e in stale],
              "rows": [list(g) for g in gone], "removed": list(removed),
              "removed_records": list(removed_records)}
    if _stage(record):
        return True
    if stale:
        prune_entries(stale, require_all=True)
    append_removed(record["removed_records"])
    if gone:
        drop = set(gone)
        write_baseline({r: {c: [t for t in v if (r, c, t) not in drop] for c, v in by_c.items()}
                        for r, by_c in base.items()})
    return False


def staged_removed(stage: Path | str) -> list[str]:
    """The removed-file/block entries and rows a stage file would prune, described."""
    p = Path(stage)
    if not p.is_file():
        return []
    return [d for x in p.read_text(encoding="utf-8").splitlines() if x.strip()
            for d in json.loads(x).get("removed", [])]


def apply_staged_prune(stage: Path | str) -> tuple[int, int, list[str]]:
    """Apply a stage file: ``(entries removed, rows removed, refusals)``.

    Any refusal in the stage means nothing is written; the caller also refuses when a phase
    failed, so a prune lands only from a run where every component ran clean. The entry count is
    what :func:`prune_entries` deleted; a staged entry it cannot delete raises ValueError before
    anything is written.
    """
    p = Path(stage)
    records = ([json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
               if p.is_file() else [])
    refusals = [r["blocked"] for r in records if "blocked" in r]
    if refusals:
        return 0, 0, refusals
    keys = {Key(*k) for r in records for k in r.get("entries", [])}
    rows = {tuple(g) for r in records for g in r.get("rows", [])}
    stale = [e for e in load_entries() if e.key in keys]
    n_entries = prune_entries(stale, require_all=True) if stale else 0
    append_removed([x for r in records for x in r.get("removed_records", [])])
    if rows:
        base = load_baseline()
        write_baseline({r: {c: [t for t in v if (r, c, t) not in rows] for c, v in by_c.items()}
                        for r, by_c in base.items()})
    return n_entries, len(rows), []


# -- the one entry point ---------------------------------------------------------------------

def finalize(
    findings: list,
    *,
    checks: Iterable[str],
    scanned_files: Iterable,
    make_finding: Callable[[str, int, str, str, str], object],
    partial: bool = False,
    entries: list[Entry] | None = None,
    baseline: dict[str, dict[str, list[str]]] | None = None,
    mode: str | None = None,
) -> list:
    """Apply known issues to ``findings`` in place and return the KI / RATCHET findings to add.

    ``checks`` are the rule ids this component ran and ``scanned_files`` the YAML files it read:
    an entry or baseline row is in scope when its rule is in ``checks`` and its file was scanned
    -- or, for a cohort-level one, when the run covered its cohort and was not ``partial``
    (``--file``). ``make_finding(file, block, check, severity, message)`` builds the caller's own
    Finding type. ``mode`` is ``"check"``, ``"prune"`` or ``"update"``; by default it comes from
    :data:`PRUNE_ENV` / :data:`UPDATE_ENV`.
    """
    checks = {str(c) for c in checks}
    extra: list = []
    meta = "hv-lint/baselines/known_issues.yaml"
    if mode is None:
        if both_modes_set():
            extra.append(make_finding(meta, -1, "KI", "ERROR", BOTH_MODES_MESSAGE))
            mode = "check"
        else:
            mode = ("update" if os.environ.get(UPDATE_ENV) == "1"
                    else "prune" if os.environ.get(PRUNE_ENV) == "1" else "check")
    if mode != "check" and (partial or os.environ.get(RUN_ALL_ENV) != "1"):
        why = "a --file run" if partial else "a run not started by run_all.py"
        extra.append(make_finding(
            meta, -1, "KI", "ERROR",
            f"refusing to {mode} on {why}: it would rewrite rows for files it did not scan. "
            f"Run: {PRUNE_CMD if mode == 'prune' else UPDATE_CMD}"))
        mode = "check"

    scanned_abs: dict[str, Path] = {}
    for f in scanned_files:
        rel = cohort_relative(f)
        if rel:
            scanned_abs[rel] = Path(f)
    scanned = set(scanned_abs)
    idents = _Identities(scanned_abs)
    keys = fingerprints(findings, idents)
    cohorts = {cohort_of(r) for r in scanned}
    cohorts |= {cohort_of(k.file) for k in keys.values() if k.file.endswith("/")}
    # The transform directory the scanned files sit in: a file of a covered cohort that is no
    # longer there (deleted or renamed) is never scanned again, so its entries and rows are in
    # scope -- as REMOVED (removed_why), never as fixed.
    roots = {Path(str(p)[: -len(rel)]) for rel, p in scanned_abs.items()
             if str(p).replace("\\", "/").endswith(rel)}

    # Only a transform root inside the repo that holds known_issues.yaml holds every file the
    # entries name. A staged tree (the AI repo's lint stage copies some files of one cohort)
    # lacks the rest by design: reading an absent file or cohort there as deleted would fail
    # every run and let a prune remove their entries. Under any other root an absent file is
    # unknown, not removed, and its entries stay out of scope.
    repo = known_issues_path().resolve().parent.parent.parent
    whole_roots = [root for root in roots if root.resolve().parent == repo]

    def cohort_gone(rel: str) -> bool:
        """The cohort directory of ``rel`` is absent from the repo's own transform root: no run
        scans it again, so its entries and rows are in scope -- as REMOVED, never as fixed."""
        return bool(whole_roots) and not any(_has_specs(root / rel.split("/", 1)[0])
                                             for root in whole_roots)

    def in_scope(rule: str, rel: str) -> bool:
        if rule not in checks:
            return False
        if rel.endswith("/"):
            return not partial and (cohort_of(rel) in cohorts or cohort_gone(rel))
        if rel in scanned:
            return True
        return (not partial and bool(whole_roots)
                and (cohort_of(rel) in cohorts or cohort_gone(rel))
                and not any((root / rel).exists() for root in whole_roots))

    def removed_why(rel: str, block: str) -> str | None:
        """Why an in-scope entry or row that matches nothing is not a fix: its file or its block
        is gone. Deleting data must not read as fixing it, so these prune only when
        acknowledged (PRUNE_REMOVED_ENV)."""
        if rel.endswith("/"):
            return f"cohort removed: {rel} no longer exists" if cohort_gone(rel) else None
        if rel not in scanned:
            return f"file removed: {rel} no longer exists"
        if block in ("file", "cohort") or block.startswith("index:"):
            return None
        ids = idents.all(rel)
        if ids is None or block in ids:
            return None
        return block_removed_why(rel, block, ids, idents.phvs(rel))

    # Known issues: exact fingerprint match. A check that did not run is never silenced: an
    # entry naming one is itself an ERROR, and the finding keeps its severity.
    entries = load_entries() if entries is None else entries
    by_key = {e.key: e for e in entries}
    matched: set[Key] = set()
    # Entries whose finding is above the severity they accept: key -> the finding's severity.
    worse: dict[Key, str] = {}
    unrun = [f for f in findings if getattr(f, "unrun", False)]
    # A rule outside the checks set has no entry or baseline row in scope: its entries never go
    # stale and its WARNINGs are never ratcheted, so an entry could silence an ERROR for good.
    # Counted before any entry downgrades a finding.
    unchecked: dict[str, int] = {}
    for f in findings:
        k = keys.get(id(f))
        if k is not None and k.rule not in checks and f.severity in (
                *RATCHETED, "ERROR", "CRITICAL"):
            unchecked[k.rule] = unchecked.get(k.rule, 0) + 1
    # An entry whose only matches are INFO findings accepts nothing: INFO never fails a run or
    # enters the ratchet. It is stale -- typically a rule that learned the case (a cohort missing
    # code, a relaxed rule) -- so it is pruned rather than kept as a dead annotation.
    info_only: set[Key] = set()
    for f in findings:
        k = keys.get(id(f))
        e = by_key.get(k) if k else None
        if e is None:
            continue
        if f.severity == "INFO" and not getattr(f, "unrun", False):
            info_only.add(k)
            continue
        matched.add(k)
        if getattr(f, "unrun", False):
            extra.append(make_finding(
                meta, -1, "KI", "ERROR",
                f"known-issue entry {e.describe()} (#{e.issue}) names a check that did not run: "
                f"a did-not-run finding cannot be listed as a known issue. Remove the entry and "
                f"make the check run"))
            continue
        if severity_rank(f.severity) > severity_rank(e.severity):
            worse[k] = f.severity
            extra.append(make_finding(
                meta, -1, "KI", "ERROR",
                f"known issue #{e.issue} got worse: accepted {e.severity}, now {f.severity}: "
                f"{e.describe()}. Fix it; or, if the new severity is accepted, set it on the "
                f"entry in this PR: {entry_line(k, e.issue, e.status, e.note, f.severity)}"))
            continue
        f.severity = "INFO"
        f.message = (f"{f.message} [known issue #{e.issue}, {e.status}"
                     + (f": {e.note}" if e.note else "") + "]")
    stale = [e for e in entries if e.key not in matched and in_scope(e.rule, e.file)]
    stale_removed = {e.key: why for e in stale if (why := removed_why(e.file, e.block))}

    # WARNING ratchet: exact fingerprint sets per rule and cohort.
    current: dict[str, dict[str, set[str]]] = {}
    severity_of: dict[tuple[str, str, str], str] = {}
    for f in findings:
        k = keys.get(id(f))
        # A finding above its entry's severity is reported once, by the "got worse" KI ERROR.
        if k is None or f.severity not in RATCHETED or k.rule not in checks or k in worse:
            continue
        current.setdefault(k.rule, {}).setdefault(str(cohort_of(k.file)), set()).add(k.text())
        severity_of[(k.rule, str(cohort_of(k.file)), k.text())] = f.severity
    base = load_baseline() if baseline is None else baseline

    def row_in_scope(rule: str, text: str) -> bool:
        return in_scope(rule, text.split(" | ", 1)[0])

    gone = sorted((r, c, t) for r, by_c in base.items() for c, rows in by_c.items()
                  for t in rows
                  if row_in_scope(r, t) and t not in current.get(r, {}).get(c, set()))
    gone_removed = {g: why for g in gone
                    if (why := removed_why(*g[2].split(" | ", 2)[:2]))}
    new = sorted((r, c, t) for r, by_c in current.items() for c, rows in by_c.items()
                 for t in rows if t not in set(base.get(r, {}).get(c, [])))
    unlisted = sorted((keys[id(f)] for f in findings
                       if f.severity in ("ERROR", "CRITICAL") and id(f) in keys
                       and keys[id(f)] not in worse),
                      key=lambda k: (k.file, k.block, k.rule, k.message))
    unlisted_severity = {keys[id(f)]: f.severity for f in findings if id(f) in keys}
    for r in sorted(unchecked, key=_rule_order):
        extra.append(make_finding(
            meta, -1, "KI", "ERROR",
            f"rule {r} reported a finding but is not in this component's checks set "
            f"({unchecked[r]} finding(s) no entry or baseline row can hold): add {r} to the "
            f"checks this component passes to finalize"))

    # A did-not-run finding fails the run at every --fail-on level: one CRITICAL per run.
    if unrun:
        named = sorted({f"[{f.check}] {cohort_relative(f.file) or f.file}" for f in unrun})
        extra.append(make_finding(
            "hv-lint", -1, "KI", "CRITICAL",
            f"{len(unrun)} check(s) did not run: {'; '.join(named[:20])}"
            + (f"; and {len(named) - 20} more" if len(named) > 20 else "")))

    # A rewrite needs a run in which every check ran and every failing finding has a
    # fingerprint: otherwise an entry or row that matches nothing may belong to a check that
    # never looked, and a finding with no fingerprint (its file is not a cohort file) can be
    # neither listed nor proven fixed.
    unkeyed = [f for f in findings
               if f.severity in ("ERROR", "CRITICAL") and id(f) not in keys]
    if mode in ("prune", "update") and (unrun or unkeyed):
        why = "; ".join(x for x in (
            f"{len(unrun)} check(s) that did not run" if unrun else "",
            f"{len(unkeyed)} ERROR/CRITICAL finding(s) with no fingerprint (not about a cohort "
            f"file)" if unkeyed else "") if x)
        msg = (f"refusing to {mode}: this run has {why}. Make every check run and fix those "
               f"first; nothing was {'removed' if mode == 'prune' else 'written'}")
        extra.append(make_finding(meta, -1, "KI", "ERROR", msg))
        if mode == "prune":
            _stage({"blocked": msg})
        mode = "check"

    # A prune removes only what a CLEAN run proves fixed. With an unlisted ERROR (a check that
    # did not run is one) or a new WARNING in the run, an entry that matches nothing may be a
    # defect still present under a new message, or a row whose check never ran: removing it
    # first leaves the run red on a line nobody re-adds.
    # A removed file or block is lost data, not a fix: prune it only when the run says so.
    ack_removed = os.environ.get(PRUNE_REMOVED_ENV) == "1"
    n_removed = len(stale_removed) + len(gone_removed)
    if mode == "prune" and (unlisted or worse or new or (n_removed and not ack_removed)):
        why = "; ".join(x for x in (
            f"{len(unlisted)} ERROR finding(s) not in {meta}" if unlisted else "",
            f"{len(worse)} known issue(s) above their accepted severity" if worse else "",
            f"{len(new)} new WARNING(s)" if new else "",
            f"{n_removed} entry/row(s) whose file or block was REMOVED, not fixed (each is "
            f"listed; if the removal is intended, prune with {PRUNE_REMOVED_CMD})"
            if n_removed and not ack_removed else "") if x)
        msg = (f"refusing to prune: this run has {why}. Fix or list those first (each prints the "
               f"line to add), then prune; nothing was removed")
        extra.append(make_finding(meta, -1, "KI", "ERROR", msg))
        _stage({"blocked": msg})
        mode = "check"

    if mode == "prune" and (stale or gone):
        removed = ([f"known-issue entry {e.describe()} (#{e.issue}) -- {stale_removed[e.key]}"
                    for e in stale if e.key in stale_removed]
                   + [f"baseline row [{g[0]}] {g[2]} -- {gone_removed[g]}"
                      for g in gone if g in gone_removed])
        today = datetime.date.today().isoformat()
        records = ([{"rule": e.rule, "file": e.file, "block": e.block, "message": e.message,
                     "issue": e.issue, "date": today, "why": stale_removed[e.key]}
                    for e in stale if e.key in stale_removed]
                   + [{"rule": g[0], **dict(zip(("file", "block", "message"),
                                                (g[2].split(" | ", 2) + ["", ""])[:3])),
                       "issue": None, "date": today, "why": gone_removed[g]}
                      for g in gone if g in gone_removed])
        staged = _prune_or_stage(stale, gone, base, removed, records)
        verb = "staged for prune" if staged else "pruned"
        for e in stale:
            if e.key in stale_removed:
                text = (f"{verb} ({PRUNE_REMOVED_ENV}=1): REMOVED known-issue entry "
                        f"{e.describe()} (#{e.issue}) -- {stale_removed[e.key]}")
            else:
                text = f"{verb}: stale known-issue entry {e.describe()} (#{e.issue})"
            extra.append(make_finding(meta, -1, "KI", "INFO", text))
        for g in gone:
            r, c, t = g
            text = (f"{verb} ({PRUNE_REMOVED_ENV}=1): REMOVED baseline row [{r}] {t} -- "
                    f"{gone_removed[g]}" if g in gone_removed
                    else f"{verb}: fixed WARNING [{r}] {t}")
            extra.append(make_finding("hv-lint/baselines/warning_baseline.json", -1, "RATCHET",
                                      "INFO", text))
    elif mode != "prune":
        for e in stale:
            if e.key in stale_removed:
                text = (f"known-issue entry {e.describe()} (#{e.issue}) matches no finding "
                        f"because its {stale_removed[e.key]}. That is lost data, not a fix: "
                        f"restore it; or, if the removal is intended and reviewed, prune it "
                        f"with {PRUNE_REMOVED_CMD}")
            elif e.key in info_only:
                text = (f"stale known-issue entry {e.describe()} (#{e.issue}): its finding is "
                        f"INFO now, which needs no entry (an entry accepts WARNING or above). "
                        f"Remove it (and every other stale entry or WARNING row) with: "
                        f"{PRUNE_CMD}")
            else:
                text = (f"stale known-issue entry {e.describe()} (#{e.issue}): it matches no "
                        f"finding any more, so the issue is fixed here. Remove it (and every "
                        f"other fixed entry or WARNING row) with: {PRUNE_CMD}")
            # An update never touches known_issues.yaml, and a phase it fails refuses the
            # staged update. A stale entry failing it would deadlock a PR that fixes an entry
            # and adds a WARNING: the prune refuses the new WARNING, the update the stale entry.
            # The update reports it; the next check run fails on it until the prune removes it.
            extra.append(make_finding(meta, -1, "KI", "INFO" if mode == "update" else "ERROR",
                                      text))

    # A new row of a lost-or-unlinked rule is never baselined, in any mode.
    unbaselinable = {g for g in new if g[0] in NO_BASELINE_RULES}

    def known_issue_instead(r: str, c: str, t: str) -> str:
        return (f"[{r}] is a lost or unlinked record, so it cannot be accepted into the baseline. "
                f"Fix it; or, if it is accepted, list it in {meta} with the issue that tracks it: "
                f"{entry_line(_row_key(r, t), severity=severity_of[(r, c, t)])}")

    if mode == "update":
        # An update rewrites in-scope rows from this run, but a row whose file or block was
        # removed always stays: only the prune drops removed data, and it logs each one to
        # removed.yaml (PRUNE_REMOVED_CMD), so a removal never reads as a fix in the diff.
        rows = {r: {c: [t for t in v if not row_in_scope(r, t) or (r, c, t) in gone_removed]
                    for c, v in by_c.items()}
                for r, by_c in base.items()}
        for r, by_c in current.items():
            for c, ts in by_c.items():
                rows.setdefault(r, {}).setdefault(c, []).extend(
                    t for t in ts if (r, c, t) not in unbaselinable)
        write_baseline(rows)
        for (r, c, t), why in sorted(gone_removed.items()):
            extra.append(make_finding(
                "hv-lint/baselines/warning_baseline.json", -1, "RATCHET", "INFO",
                f"kept WARNING [{r}] in {c} ({why}): an update never drops removed data; "
                f"restore it, or prune it with {PRUNE_REMOVED_CMD}: {t}"))
        for r, c, t in sorted(unbaselinable):
            extra.append(make_finding(
                "hv-lint/baselines/warning_baseline.json", -1, "RATCHET", "ERROR",
                f"refusing to add a baseline row for new {severity_of[(r, c, t)]} [{r}] in "
                f"{c}: {t}. "
                + known_issue_instead(r, c, t)))
    else:
        for r, c, t in new:
            extra.append(make_finding(
                "hv-lint/baselines/warning_baseline.json", -1, "RATCHET", "ERROR",
                f"new {severity_of[(r, c, t)]} [{r}] in {c}: {t}. " + (
                    known_issue_instead(r, c, t) if (r, c, t) in unbaselinable else
                    f"Fix it; or, if it is accepted, add it to the baseline in this PR "
                    f"({UPDATE_CMD}) and say why")))
        if mode != "prune":
            for g in gone:
                r, c, t = g
                if g in gone_removed:
                    text = (f"WARNING [{r}] in {c} matches no finding because its "
                            f"{gone_removed[g]}: {t}. That is lost data, not a fix: restore it; "
                            f"or, if the removal is intended and reviewed, prune it with "
                            f"{PRUNE_REMOVED_CMD}")
                else:
                    text = (f"WARNING [{r}] in {c} is fixed: {t}. Remove it from the baseline "
                            f"(and every other fixed row or entry) with: {PRUNE_CMD}")
                extra.append(make_finding("hv-lint/baselines/warning_baseline.json", -1, "RATCHET",
                                          "ERROR", text))

    if unlisted:
        print(f"\n{len(unlisted)} ERROR finding(s) not in {meta}. Fix them; or, when one is "
              f"tracked in an issue, add its line (set issue and status):")
        for k in unlisted[:50]:
            print("  " + entry_line(k, severity=unlisted_severity[k]))
    if unbaselinable:
        print(f"\n{len(unbaselinable)} new WARNING(s) of a lost-or-unlinked rule, which the "
              f"baseline cannot accept. Fix them; or, when one is tracked in an issue, add its "
              f"line to {meta} (set issue and status):")
        for r, c, t in sorted(unbaselinable)[:50]:
            print("  " + entry_line(_row_key(r, t), severity=severity_of[(r, c, t)]))

    dump = os.environ.get("HVLINT_DUMP_FINDINGS")
    if dump:
        with open(dump, "a", encoding="utf-8") as fh:
            for f in list(findings) + extra:
                k = keys.get(id(f))
                fh.write(json.dumps({"file": cohort_relative(f.file) or str(f.file),
                                     "block": f.block, "check": str(f.check),
                                     "severity": f.severity, "message": f.message,
                                     "key": k.text() if k else None}) + "\n")
    return extra
