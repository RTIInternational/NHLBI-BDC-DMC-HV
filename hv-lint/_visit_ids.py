"""Symbolic enumeration of the ids an ``id`` / ``associated_visit`` / ``associated_participant``
expression can emit -- one parser for rules 1.8, 5.1, 5.2 and 5.11. It also holds the one parse of
dbGaP's "Collected in: P1 P2" collection interval, for rules 1.8 and 5.8.

An expression is parsed with :mod:`ast` (each ``{phv}`` / ``{pht.phv}`` becomes a name) and every
value it can produce is enumerated: ``case()`` yields each arm's value, ``+`` concatenates,
``uuid5(ns, seed)`` records the namespace and the seed. A seed is a sequence of literal text and
``str({phv})`` placeholders, so::

    uuid5(".../Visit", str({phv00177926}) + ":" + case((x == 0, 'FHS ORIGINAL'), ...) + ' EXAM 2')

enumerates to one :class:`IdValue` per arm, each with ``seed_phvs == ("phv00177926",)`` and a
label such as ``FHS ORIGINAL EXAM 2``. Comparison operands (``'P2'`` in ``phase_study == 'P2'``,
CARDIA's ``'HBP'``) are conditions, never values, so they can never be read as labels -- the
defect a regex over quoted strings cannot avoid.

A ``(True, ...)`` arm of a case() that has other non-None arms is a FALLBACK (``FHS UNKNOWN
VISIT``): it fires only on a code no arm covers, so the label sets that 1.8 and 5.1 compare
leave it out. It is a fallback only for codes that no enclosing or earlier condition names: a
code the expression names and routes to the arm on a certain path (FHS
``case((x == '1' or x == '7', ... case((x == '1', 'FHS OFFSPRING'), (True, 'FHS OMNI 1')) ...``)
is the arm's intended input, so its value is also a label, as if the arm tested ``x == '7'``.
:func:`fallback_ids` evaluates the expression per observed code, so 5.1 can compare the fallback
ids of two Visit blocks of one table, 5.2 can count a Visit block's reached fallback as defined,
and 5.2 can report an entity fallback that real rows reach when no Visit block of its table
defines it. Conditions are evaluated by :func:`_expr.holds`, the same linkml-map comparison
semantics every rule uses.
"""

from __future__ import annotations

import ast
import itertools
import re
from dataclasses import dataclass

import _expr
# The one source-precedence table (linkml-map ``_derive_slot``); re-exported for the visit rules.
from _derivations import IMPLICIT_SOURCE, winning_source

# {phv}, {pht.phv}, or a bare column name such as {dbGaP_Subject_ID}
_REF_RE = re.compile(r"\{(?:(pht\d{6})\.)?(phv\d{8}|[A-Za-z_][A-Za-z0-9_]*)\}")


class Unparsed(Exception):
    """The expression uses a construct the enumerator does not model."""


@dataclass(frozen=True)
class Seed:
    """A ``str({phv})`` placeholder inside a uuid5 seed; ``table`` is set for ``{pht.phv}``.

    ``phv`` holds the column name as written, which is not always an accession
    (``{dbGaP_Subject_ID}``)."""
    phv: str
    table: str | None = None


@dataclass(frozen=True)
class IdValue:
    """One value an id expression can emit."""
    namespace: str | None        # uuid5 namespace URL; None for a plain string value
    parts: tuple                 # literal strings and Seed placeholders, adjacent strings merged
    fallback: bool = False       # produced only by a (True, ...) fallback arm

    @property
    def seeds(self) -> tuple[Seed, ...]:
        return tuple(p for p in self.parts if isinstance(p, Seed))

    @property
    def label(self) -> str:
        """The literal text of the seed with its leading ``:`` separator removed. For display and
        for rules about the visit's name; two ids with one label can still differ (:attr:`key`)."""
        return "".join(p for p in self.parts if isinstance(p, str)).lstrip(":").strip()

    @property
    def key(self) -> tuple:
        """The identity of the id linkml-map emits: the namespace and the exact seed, every
        ``str({phv})`` placeholder one :data:`ANY_SEED` whatever column it names (each table
        seeds a Visit id with its own participant column; 5.11 judges that column). linkml-map
        hashes the seed text unnormalised, so ``':X'``, ``': X '`` and ``'X'`` are three ids."""
        return (self.namespace,
                tuple(ANY_SEED if isinstance(p, Seed) else p for p in self.parts))

    @property
    def seed_text(self) -> str:
        """The seed as written, each placeholder shown as ``{id}``: ``{id}:ZZZ EXAM 1``."""
        return "".join("{id}" if isinstance(p, Seed) else p for p in self.parts)


#: The placeholder :attr:`IdValue.key` puts in place of every seed column.
ANY_SEED = Seed("")


def _encode(expr: str) -> tuple[str, dict[str, Seed]]:
    names: dict[str, Seed] = {}

    def sub(m: re.Match) -> str:
        name = f"__ref_{m.group(1) or 'x'}_{m.group(2)}"
        names[name] = Seed(m.group(2), m.group(1))
        return name

    return _expr.sub_refs(_REF_RE, sub, str(expr)), names


def _merge(parts) -> tuple:
    out: list = []
    for p in parts:
        if isinstance(p, str):
            if not p:
                continue
            if out and isinstance(out[-1], str):
                out[-1] += p
                continue
        out.append(p)
    return tuple(out)


# A value during evaluation: None, ("STR", parts), ("UUID", ns, parts). Each is paired with a
# fallback flag.
def _ev(node, names):
    if isinstance(node, ast.Constant):
        if node.value is None:
            return [(None, False)]
        return [(("STR", (str(node.value),)), False)]
    if isinstance(node, ast.Name):
        if node.id in names:
            return [(("STR", (names[node.id],)), False)]
        if node.id == "None":
            return [(None, False)]
        raise Unparsed(f"name {node.id}")
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        out = []
        for (lv, lf), (rv, rf) in itertools.product(_ev(node.left, names), _ev(node.right, names)):
            if lv is None or rv is None:
                out.append((None, lf or rf))
            elif lv[0] != "STR" or rv[0] != "STR":
                raise Unparsed("concatenation with a uuid5 value")
            else:
                out.append((("STR", _merge(lv[1] + rv[1])), lf or rf))
        return out
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fn = node.func.id
        if fn == "str" and len(node.args) == 1:
            return _ev(node.args[0], names)
        if fn == "uuid5" and len(node.args) == 2:
            try:
                ns = ast.literal_eval(node.args[0])
            except ValueError as exc:
                raise Unparsed("uuid5 namespace") from exc
            out = []
            for v, f in _ev(node.args[1], names):
                out.append((None if v is None else ("UUID", ns, v[1] if v[0] == "STR" else ()), f))
            return out
        if fn == "case":
            arms = []
            for t in node.args:
                if not isinstance(t, ast.Tuple) or len(t.elts) != 2:
                    raise Unparsed("case() arm")
                cond, val = t.elts
                is_true = isinstance(cond, ast.Constant) and cond.value is True
                arms.append((is_true, _ev(val, names)))
            has_other = any(not is_true and any(v is not None for v, _ in vals)
                            for is_true, vals in arms)
            out = []
            for is_true, vals in arms:
                for v, f in vals:
                    out.append((v, f or (is_true and has_other)))
            if not any(is_true for is_true, _ in arms):
                out.append((None, False))
            return out
    raise Unparsed(ast.dump(node)[:80])


def enumerate_ids(expr: str) -> list[IdValue]:
    """Every non-None value ``expr`` can emit. Raises :class:`Unparsed` on an unmodelled form.

    A ``(True, ...)`` arm's value is a fallback; it is ALSO emitted as a non-fallback value when
    a code some enclosing or earlier condition names certainly reaches it
    (:func:`_named_arm_values`), so ``case((x == '1' or x == '7', case((x == '1', 'A'),
    (True, 'B')))...)`` yields ``B`` as ``(x == '7', 'B')`` would.
    """
    src, names = _encode(expr)
    try:
        tree = ast.parse(src.strip(), mode="eval")
    except SyntaxError as exc:
        raise Unparsed(f"syntax: {exc.msg}") from exc
    out: list[IdValue] = []
    seen: set = set()
    found = [(v, fb) for v, fb in _ev(tree.body, names) if v is not None]
    if any(fb for _, fb in found):
        found += [(v, False) for v in _named_arm_values(tree, names)]
    for v, fb in found:
        iv = IdValue(v[1], v[2], fb) if v[0] == "UUID" else IdValue(None, v[1], fb)
        if iv not in seen:
            seen.add(iv)
            out.append(iv)
    return out


def _case_literals(tree, names) -> dict[str, set[str]]:
    """``{phv: {literal}}`` for every literal a case() condition of ``tree`` compares a
    ``{phv}`` with; a bare and a table-qualified reference to one column are one entry."""
    by_phv: dict[str, set[str]] = {}
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and getattr(call.func, "id", None) == "case":
            for arm in call.args:
                if isinstance(arm, ast.Tuple) and len(arm.elts) == 2:
                    for var, lits in _literal_codes(arm.elts[0]).items():
                        if var in names:
                            by_phv.setdefault(names[var].phv, set()).update(lits)
    return by_phv


def _named_arm_values(tree, names) -> list:
    """The values ``(True, ...)`` arms emit on a code an enclosing or earlier condition names,
    each variable bound to each of its literals in turn (:func:`_outcomes`). Past
    :data:`_MAX_BINDINGS` literals none is returned and every such arm stays a fallback."""
    by_phv = _case_literals(tree, names)
    if sum(len(v) for v in by_phv.values()) > _MAX_BINDINGS:
        return []
    out = []
    for phv, lits in sorted(by_phv.items()):
        for lit in sorted(lits):
            out += [v for v, fb in _outcomes(tree.body, names, _bind(names, phv, lit))
                    if v is not None and not fb]
    return out


def slot_ids(slot_def) -> list[IdValue]:
    """The values a slot derivation emits, read from the source linkml-map evaluates
    (:func:`winning_source`): a static ``value`` as one label, ``expr`` enumerated, a bare
    ``populated_from`` as one seed with no label. Any other source, an empty value and an
    unparsed expression yield ``[]``."""
    src = winning_source(slot_def)
    if src == IMPLICIT_SOURCE:
        return []
    if src == "value":
        text = str(slot_def["value"]).strip()
        return [IdValue(None, (text,))] if text else []
    if src == "expr":
        try:
            return enumerate_ids(str(slot_def["expr"]))
        except Unparsed:
            return []
    if src == "populated_from":
        pf = slot_def["populated_from"]
        if isinstance(pf, str) and re.fullmatch(r"phv\d{8}", pf):
            return [IdValue(None, (Seed(pf),))]
    return []


def labels(values, include_fallback: bool = False) -> set[str]:
    """The visit labels of ``values``; fallback arms are dropped unless asked for."""
    return {v.label for v in values if v.label and (include_fallback or not v.fallback)}


def keyed(values, include_fallback: bool = False) -> dict[tuple, IdValue]:
    """``{key: value}`` for the values :func:`labels` keeps: the exact ids (:attr:`IdValue.key`)
    referential rules compare, each with a value to display."""
    out: dict[tuple, IdValue] = {}
    for v in values:
        if v.label and (include_fallback or not v.fallback):
            out.setdefault(v.key, v)
    return out


# -- Evaluating an expression on known codes ---------------------------------------------------
#
# Conditions are evaluated by the shared three-valued evaluator (:func:`_expr.holds`), the one
# comparison semantics HV-Lint holds for linkml-map: ``==`` coerces a numeric string, ``in``
# does not. A condition it cannot decide is None; the arm is then both taken and passed, so the
# outcomes over-approximate what a row can emit and never hide one.

def _switch_names(tree, names) -> set[str]:
    """The ``{phv}`` names compared inside case() conditions."""
    out: set[str] = set()
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and getattr(call.func, "id", None) == "case":
            for arm in call.args:
                if isinstance(arm, ast.Tuple) and len(arm.elts) == 2:
                    for n in ast.walk(arm.elts[0]):
                        if isinstance(n, ast.Name) and n.id in names:
                            out.add(n.id)
    return out


def _is_true(node) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _code_named(code: str, literals: set[str]) -> bool:
    """Whether ``code`` is one of ``literals``, a numeric string matching a number written either
    way (``'7'`` names ``7``)."""
    if code in literals:
        return True
    try:
        n = float(code)
    except (TypeError, ValueError):
        return False
    for lit in literals:
        try:
            if float(lit) == n:
                return True
        except ValueError:
            continue
    return False


def _union(a: dict, b: dict) -> dict:
    out = {k: set(v) for k, v in a.items()}
    for k, v in b.items():
        out.setdefault(k, set()).update(v)
    return out


def _outcomes(node, names, bindings: dict, named: dict | None = None,
              certain: bool = True) -> list:
    """Every ``(value, fallback)`` ``node`` can emit when the encoded names in ``bindings`` hold
    those codes; other names are unknown.

    A ``(True, ...)`` arm is a fallback only for a code no enclosing or earlier condition names
    (``named``, :func:`_literal_codes`): a code the expression names and routes to that arm on a
    CERTAIN path (``certain``: every enclosing and earlier condition decided) is the arm's
    intended input, exactly as if the arm tested it. A path through an undecidable condition
    keeps the arm a fallback.
    """
    named = named or {}
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "case":
        arms = [(t.elts[0], t.elts[1]) for t in node.args
                if isinstance(t, ast.Tuple) and len(t.elts) == 2]
        if len(arms) != len(node.args):
            raise Unparsed("case() arm")
        has_other = any(not _is_true(c) and any(v is not None for v, _ in _ev(val, names))
                        for c, val in arms)
        seen, sure = named, certain
        out: list = []
        for c, val in arms:
            truth = _expr.holds(c, bindings)
            inner = _union(seen, _literal_codes(c))
            if truth is False:
                seen = inner
                continue
            fb = _is_true(c) and has_other and not (sure and any(
                enc in seen and _code_named(str(code), seen[enc])
                for enc, code in bindings.items()))
            out.extend((v, f or fb) for v, f in
                       _outcomes(val, names, bindings, inner, sure and truth is True))
            if truth is True:
                return out
            seen, sure = inner, False
        out.append((None, False))
        return out
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        out = []
        for (lv, lf), (rv, rf) in itertools.product(
                _outcomes(node.left, names, bindings, named, certain),
                _outcomes(node.right, names, bindings, named, certain)):
            if lv is None or rv is None:
                out.append((None, lf or rf))
            elif lv[0] != "STR" or rv[0] != "STR":
                raise Unparsed("concatenation with a uuid5 value")
            else:
                out.append((("STR", _merge(lv[1] + rv[1])), lf or rf))
        return out
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id == "str" and len(node.args) == 1:
            return _outcomes(node.args[0], names, bindings, named, certain)
        if node.func.id == "uuid5" and len(node.args) == 2:
            try:
                ns = ast.literal_eval(node.args[0])
            except ValueError as exc:
                raise Unparsed("uuid5 namespace") from exc
            return [(None if v is None else ("UUID", ns, v[1] if v[0] == "STR" else ()), f)
                    for v, f in _outcomes(node.args[1], names, bindings, named, certain)]
    return _ev(node, names)  # a leaf: a constant, a {phv}, None


def _id_of(v) -> IdValue:
    return IdValue(v[1], v[2]) if v[0] == "UUID" else IdValue(None, v[1])


def _parsed(expr: str):
    src, names = _encode(expr)
    try:
        return ast.parse(src.strip(), mode="eval"), names
    except SyntaxError as exc:
        raise Unparsed(f"syntax: {exc.msg}") from exc


def _bind(names, phv: str, code: str) -> dict:
    """``{encoded name: code}`` for every reference to ``phv`` (bare or table-qualified)."""
    return {enc: code for enc, seed in names.items() if seed.phv == phv}


def values_at(expr: str, phv: str, code: str) -> set:
    """Every id ``expr`` can emit on a row whose ``phv`` holds ``code``, other variables unknown.

    ``None`` is in the set when the row may emit no id. A one-element set is the only answer that
    is certain. Raises :class:`Unparsed` on an unmodelled form.
    """
    tree, names = _parsed(expr)
    return {None if v is None else _id_of(v)
            for v, _ in _outcomes(tree.body, names, _bind(names, phv, code))}


def fallback_ids(expr: str, counts_for, admits=None):
    """The observed codes that may reach a fallback arm of ``expr``, with the id each emits there.

    ``counts_for(phv)`` returns ``{code: rows}`` from the var_report value counts, or None.
    ``admits({phv: code})`` is the referencing block's ``filter_rows`` verdict on a row: a code it
    certainly rejects (False) is dropped; True or None (cannot tell) keeps it. Returns
    ``(switch phv, {code: (rows, {IdValue, ...})})``; an expression with no fallback arm gives
    ``(None, {})``. Raises :class:`Unparsed` when the reach cannot be evaluated: the conditions
    test more than one variable, or the switch variable has no counts.
    """
    if not any(v.fallback for v in enumerate_ids(expr)):
        return None, {}
    tree, names = _parsed(expr)
    switch = _switch_names(tree, names)
    if len(switch) != 1:
        raise Unparsed(f"conditions test {len(switch)} variables")
    (var,) = switch
    phv = names[var].phv
    counts = counts_for(phv)
    if not counts:
        raise Unparsed(f"no value counts for {phv}")
    out: dict = {}
    for code, n in sorted(counts.items()):
        code = str(code)
        if not int(n) or (admits is not None and admits({phv: code}) is False):
            continue
        ids = {_id_of(v) for v, fb in _outcomes(tree.body, names, _bind(names, phv, code))
               if v is not None and fb}
        ids = {iv for iv in ids if iv.label}
        if ids:
            out[code] = (int(n), ids)
    return phv, out


def fallback_reach(
        expr: str, counts_for, admits=None,
) -> tuple[str | None, dict[str, dict[str, int]]]:
    """The observed codes that reach each fallback label of ``expr``.

    Returns ``(switch phv, {fallback label: {code: rows}})``; see :func:`fallback_ids` for
    ``counts_for``, ``admits`` and when :class:`Unparsed` is raised. Codes are evaluated as
    linkml-map compares them (:func:`_expr.holds`); a code whose arm cannot be decided counts as
    reaching every arm it may take.
    """
    phv, per_code = fallback_ids(expr, counts_for, admits)
    out: dict[str, dict[str, int]] = {}
    for code, (n, ids) in per_code.items():
        for iv in ids:
            out.setdefault(iv.label, {})[code] = n
    return phv, out


# A cap on the bindings :func:`reachable_labels` tries; past it every label counts as reachable.
_MAX_BINDINGS = 512
# A code no condition names, so an arm such as ``!=`` / ``not in`` / ``(True, ...)`` is tried too.
_OTHER = "\x00other"


def _literal_codes(cond) -> dict[str, set[str]]:
    """``{encoded name: {literal as text}}`` for each comparison in ``cond``."""
    out: dict[str, set[str]] = {}
    for n in ast.walk(cond):
        if not isinstance(n, ast.Compare) or len(n.ops) != 1:
            continue
        left = n.left
        if isinstance(left, ast.Call) and len(left.args) == 1:
            left = left.args[0]
        right = n.comparators[0]
        elts = right.elts if isinstance(right, (ast.Tuple, ast.List, ast.Set)) else [right]
        if isinstance(left, ast.Name):
            out.setdefault(left.id, set()).update(
                str(e.value) for e in elts if isinstance(e, ast.Constant) and e.value is not None)
    return out


def reachable_labels(expr: str, admits) -> set[str]:
    """The non-fallback labels of ``expr`` that some row the block's ``filter_rows`` admits can
    emit.

    Every case() condition variable is tried on each literal it is compared with, plus a code no
    condition names; a label is unreachable only when ``admits({phv: code, ...})`` is False on
    every binding that can emit it. ``admits`` None (cannot tell) keeps the label, and so does an
    expression with more bindings than :data:`_MAX_BINDINGS`. Raises :class:`Unparsed`.
    """
    every = labels(enumerate_ids(expr))
    tree, names = _parsed(expr)
    by_phv = _case_literals(tree.body, names)
    if not by_phv:
        return every
    phvs = sorted(by_phv)
    choices = [sorted(by_phv[p]) + [_OTHER] for p in phvs]
    total = 1
    for c in choices:
        total *= len(c)
    if total > _MAX_BINDINGS:
        return every
    out: set[str] = set()
    for combo in itertools.product(*choices):
        row = dict(zip(phvs, combo))
        if admits(row) is False:
            continue
        bindings = {enc: row[seed.phv] for enc, seed in names.items() if seed.phv in row}
        out |= labels(_id_of(v) for v, fb in _outcomes(tree.body, names, bindings)
                      if v is not None and not fb)
    return out & every


# -- collection intervals (rules 1.8 and 5.8) ---------------------------------------------------

# dbGaP's structured collection interval, "Collected in: P1 P2 P3" (COPDGene). Other cohorts carry
# none, or free text (FHS date ranges) that names no visit.
_COLLECTED_IN_RE = re.compile(r"^Collected\s+in:\s*(.+)$", re.IGNORECASE)

#: Per-cohort data, not logic: ``{cohort: {sub-phase: parent phase}}`` for a sub-visit whose
#: variables dbGaP records under the parent phase's collection interval. COPDGene P3B is the
#: Phase 3 short-term 1-year follow-up, which dbGaP rolls into "Collected in: P3". A cohort whose
#: collection intervals roll a sub-visit into its parent declares it here, keyed by cohort name;
#: every consumer reads it through :func:`sub_phases`.
SUB_PHASES_BY_COHORT: dict[str, dict[str, str]] = {"COPDGene": {"P3B": "P3"}}


def sub_phases(cohort: str | None) -> dict[str, str]:
    """The sub-phase map of the cohort a study token names (``_cohorts.for_cohort``, so
    ``phs000179.v7`` reads COPDGene's); an undeclared cohort, and None, have none."""
    import _cohorts

    return dict(_cohorts.for_cohort(SUB_PHASES_BY_COHORT, cohort or "", {}))


def parse_coll_interval_phases(coll_interval: str | None) -> set[str] | None:
    """The phase tokens of a "Collected in: X Y Z" interval, or None for any other text."""
    if not coll_interval:
        return None
    m = _COLLECTED_IN_RE.match(coll_interval.strip())
    if not m:
        return None
    tokens = m.group(1).split()
    return set(tokens) if tokens else None


def expand_ci_phases(ci_phases: set[str], sub: dict[str, str] | None) -> set[str]:
    """``ci_phases`` plus each sub-phase whose parent phase it contains (P3 covers P3B).

    ``sub`` is the cohort's own sub-phase map (:func:`sub_phases`) and is required: one cohort's
    sub-phase never covers another's. None means the cohort has no sub-phases.
    """
    sub = sub or {}
    return set(ci_phases) | {c for c, parent in sub.items() if parent in ci_phases}


def interval_vocabulary(intervals, sub: dict[str, str] | None) -> set[str]:
    """Every phase token of a cohort: the union of its parseable "Collected in:" intervals, plus
    the sub-phases its map declares for one of them. Rule 5.8 reads a visit label as a phase only
    through this vocabulary."""
    out: set[str] = set()
    for ci in intervals:
        out |= parse_coll_interval_phases(ci) or set()
    return expand_ci_phases(out, sub)


def label_phase(visit_label: str, vocabulary: set[str]) -> str | None:
    """The phase a visit label names: its one word that is in the cohort's ``vocabulary``
    (:func:`interval_vocabulary`). None when no word is, or more than one is: the label then
    names no phase 5.8 can judge."""
    hits = {w for w in visit_label.split() if w in vocabulary}
    return next(iter(hits)) if len(hits) == 1 else None


def visit_phase_token(visit_label: str) -> str | None:
    """The phase token of a visit label, its last whitespace-separated token ('COPDGene P2' ->
    'P2'), or None for a one-word label."""
    parts = visit_label.strip().split()
    if len(parts) >= 2:
        return parts[-1]
    return None


def has_collection_intervals(intervals) -> bool:
    """Whether any of ``intervals`` (coll_interval strings) is in the parseable format.

    False means 5.8 can judge nothing for the cohort, which it must report rather than pass
    silently.
    """
    return any(parse_coll_interval_phases(ci) is not None for ci in intervals)


def not_applicable_message(rule: str, cohort: str) -> str:
    """The INFO text 5.8 emits for a cohort with no parseable collection interval."""
    return (f"{rule} not applicable for cohort {cohort}: no collection-interval metadata (no "
            f"variable in its detail index has a 'Collected in: P1 P2' coll_interval), so "
            f"collection-interval mismatches are not checked here")
