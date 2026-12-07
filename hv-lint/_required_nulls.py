"""Check 2.12: can a required slot come out null on a row the block emits?

A block emits one record per source row that passes its ``filter_rows``. If a
required slot is derived by ``value_mappings`` or by an expression that can give
nothing, a row with a missing or unexpected answer becomes a record that fails
BDC-HM validation. The same holds for a nested object (a CauseOfDeath, a
Quantity): linkml-map drops a nested object whose slots are all null, but one
with some slot set and a required slot null is emitted and is invalid.

The check does not prove anything symbolically. It collects the literals each
source variable is compared with, adds a blank and stray values, and evaluates
the filter and the derivations over those combinations with linkml-map's own
expression evaluator, so the result follows linkml-map's null handling inside
expressions. An expression that raises on an emitted row is reported too,
because linkml-map reports a row error there.

It stops at the derived value. linkml-map goes on to coerce that value to the
target slot's datatype and to apply ``unit_conversion``, and either can raise on
a stray value (text in a decimal slot); those row errors are not modelled here.
"""

from __future__ import annotations

import ast
import itertools
import logging
import random
import re
from dataclasses import dataclass

from _derivations import IMPLICIT_SOURCE, iter_nested_class_derivs, winning_source
from linkml_map.utils.dynamic_object import DynObj
from linkml_map.utils.eval_utils import eval_expr_with_mapping

TOKEN = re.compile(r"\{([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)?)\}")
MAX_COMBOS = 600
PASSED_BASES = 4  # rows that passed filter_rows in a sample, each varied alone (2.12)
KEY = "K1"  # the value given to a variable that is only ever used to mint an id
STRAYS = ("Z", 99)  # values no spec mentions: an unexpected code, text in a numeric column
UNKNOWN = object()  # a derivation this module does not model; never reported
SKIPPED = object()  # the row does not pass filter_rows

logging.getLogger("linkml_map").setLevel(logging.ERROR)


@dataclass(frozen=True)
class Issue:
    kind: str  # "null" | "raises" | "not_evaluated"
    path: str  # "" for the block's own class, else "slot -> NestedClass." chain
    class_name: str
    slot: str  # slot name, or "filter_rows"
    example: tuple  # ((source variable, value), ...)
    detail: str = ""
    stray_only: bool = False  # seen only on a value the spec never mentions ("Z", 99)
    expr: str = ""  # the expression that raised (kind "raises")


def _py(expr: str) -> tuple[ast.AST | None, dict[str, str]]:
    """Parse expr as Python (only to find literals and uuid5 arguments)."""
    names: dict[str, str] = {}

    def sub(m: re.Match) -> str:
        name = "V_" + m.group(1).replace(".", "__")
        names[name] = m.group(1)
        return name

    try:
        return ast.parse(TOKEN.sub(sub, " ".join(str(expr).split())), mode="eval"), names
    except SyntaxError:
        return None, {t: t for t in TOKEN.findall(str(expr))}


class _Vars:
    """Source variables of a block, the literals each meets, and where it is used."""

    def __init__(self) -> None:
        self.literals: dict[str, set] = {}
        self.outside_uuid: set[str] = set()

    def add_expr(self, expr: str) -> None:
        tree, names = _py(expr)
        for tok in names.values():
            self.literals.setdefault(tok, set())
        if tree is None:
            self.outside_uuid.update(names.values())
            return
        in_uuid: set[int] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "uuid5":
                in_uuid.update(id(x) for a in n.args for x in ast.walk(a))
        for n in ast.walk(tree):
            if isinstance(n, ast.Name) and n.id in names and id(n) not in in_uuid:
                self.outside_uuid.add(names[n.id])
            if not isinstance(n, ast.Compare):
                continue
            parts = [n.left, *n.comparators]
            toks = [names[x.id] for p in parts for x in ast.walk(p) if isinstance(x, ast.Name) and x.id in names]
            for p in parts:
                for i in p.elts if isinstance(p, (ast.List, ast.Tuple)) else [p]:
                    if isinstance(i, ast.Constant) and i.value is not None and not isinstance(i.value, bool):
                        for t in toks:
                            self.literals[t].add(i.value)

    def add_source(self, name: str, values=()) -> None:
        self.literals.setdefault(name, set()).update(values)
        self.outside_uuid.add(name)

    def candidates(self, tok: str) -> list:
        if tok not in self.outside_uuid:
            return [KEY]
        out = {None, *STRAYS}
        for v in self.literals[tok]:
            out.add(v)
            out.add(str(v))
            if isinstance(v, str):
                try:
                    out.add(int(v))
                except ValueError:
                    pass
            elif isinstance(v, (int, float)):
                # either side of a number, so a threshold filter ("{x} > 100") has a row that passes
                out.update((v - 1, v + 1))
        return sorted(out, key=lambda v: (type(v).__name__, str(v)))


def _nested_items(sd: dict) -> list[tuple[str, dict]]:
    """(class name, class derivation) for each nested derivation on a slot: the list-form
    ``class_derivations`` and the ``object_derivations`` form, read by the shared
    ``_derivations.iter_nested_class_derivs``. A malformed container is rule 2.5's and is
    left out here."""
    cds, ods = sd.get("class_derivations"), sd.get("object_derivations")
    well_formed = {
        "class_derivations": [cd for cd in cds if isinstance(cd, dict)] if isinstance(cds, list) else [],
        "object_derivations": [od for od in ods if isinstance(od, dict)
                               and isinstance(od.get("class_derivations"), dict)]
        if isinstance(ods, list) else [],
    }
    return [(name, spec) for name, spec in iter_nested_class_derivs(well_formed)
            if isinstance(name, str) and isinstance(spec, dict)]


def _collect(class_def: dict, slots: list[str] | None, v: _Vars) -> None:
    """Register the variables of the filter and of the slots that will be evaluated."""
    if class_def.get("filter_rows"):
        v.add_expr(class_def["filter_rows"])
    sds = class_def.get("slot_derivations")
    for slot, sd in (sds if isinstance(sds, dict) else {}).items():
        if not isinstance(sd, dict):
            continue
        src = winning_source(sd)
        if src in ("class_derivations", "object_derivations"):
            for _, spec in _nested_items(sd):
                _collect(spec, None, v)
        elif slots is None or slot in slots:
            if src == "expr":
                v.add_expr(sd["expr"])
            elif src == "populated_from" and isinstance(sd.get("populated_from"), str):
                keys = [str(k) for k in (sd.get("value_mappings") or {})] if isinstance(sd.get("value_mappings"), dict) else []
                v.add_source(sd["populated_from"], keys + [str(m) for m in (sd.get("missing_values") or [])])


def _bindings(order: list[str], combo: tuple, unmatched: frozenset) -> dict:
    b: dict = {}
    tables: dict[str, dict] = {}
    for tok, val in zip(order, combo):
        if "." in tok:
            t, col = tok.split(".", 1)
            tables.setdefault(t, {})[col] = val
        else:
            b[tok] = val
    for t, cols in tables.items():
        b[t] = None if t in unmatched else DynObj(**cols)
    return b


def _null(v) -> bool:
    return v is None or v == ""


class _Run:
    def __init__(self, required: dict[str, list[str]]) -> None:
        self.required = required
        self.found: dict[tuple, Issue] = {}
        self.example: tuple = ()
        self.stray: bool = False

    def report(self, kind: str, path: str, cls: str, slot: str, detail: str = "",
               expr: str = "") -> None:
        key = (kind, path, cls, slot)
        if key not in self.found or (self.found[key].stray_only and not self.stray):
            self.found[key] = Issue(kind, path, cls, slot, self.example, detail, self.stray, expr)

    def ev(self, expr: str, b: dict, path: str, cls: str, slot: str):
        try:
            return eval_expr_with_mapping(str(expr), b)
        except Exception as exc:  # noqa: BLE001 - whatever linkml-map raises is a row error
            self.report("raises", path, cls, slot, f"{type(exc).__name__}: {exc}"[:160], str(expr))
            return UNKNOWN

    def slot_value(self, cls: str, slot: str, sd, b: dict, path: str):
        if not isinstance(sd, dict):
            return UNKNOWN
        # the source linkml-map reads is the first one set (_derivations.SOURCE_KEYS)
        key = winning_source(sd)
        if key in ("class_derivations", "object_derivations"):
            nested = _nested_items(sd)
            if not nested:
                return UNKNOWN
            objs = [self.emit(n, spec, b, f"{path}{cls}.{slot} -> ", None) for n, spec in nested]
            if any(o is UNKNOWN for o in objs):
                return UNKNOWN
            return True if any(o is not None and o is not SKIPPED for o in objs) else None
        if key == "value":
            return None if _null(sd["value"]) else sd["value"]
        if key == "expr":
            return self.ev(sd["expr"], b, path, cls, slot)
        if key == IMPLICIT_SOURCE and "value" in sd:
            # `value: null` with no other source: reported as null, never assumed to fill
            return None
        src = sd.get("populated_from") if key == "populated_from" else None
        if isinstance(src, str):
            if "." in src:  # a joined table's column
                t, col = src.split(".", 1)
                v = getattr(b.get(t), col, None)
            else:
                v = b.get(src)
            if _null(v) or str(v) in {str(m) for m in (sd.get("missing_values") or [])}:
                return sd.get("value_if_missing")
            vm = sd.get("value_mappings")
            if isinstance(vm, dict):
                mapped = {str(k): val for k, val in vm.items()}
                if str(v) in mapped:
                    return None if _null(mapped[str(v)]) else mapped[str(v)]
                return sd.get("value_if_unmapped")
            return v
        return UNKNOWN

    def emit(self, cls: str, class_def: dict, b: dict, path: str, slots: list[str] | None):
        """Evaluate one class derivation on one row.

        Returns SKIPPED, None (a nested object with every slot null is dropped),
        UNKNOWN, or True. ``slots`` names the slots to evaluate for the block's
        own class; None marks a nested class, where all are evaluated and an
        object with every slot null is dropped.
        """
        flt = class_def.get("filter_rows")
        if flt:
            keep = self.ev(flt, b, path, cls, "filter_rows")
            if keep is UNKNOWN or not keep:
                return SKIPPED
        sds = class_def.get("slot_derivations")
        if not isinstance(sds, dict):
            return UNKNOWN
        nested = slots is None
        values = {}
        for slot, sd in sds.items():
            if nested or slot in slots or (isinstance(sd, dict) and _nested_items(sd)):
                values[slot] = self.slot_value(cls, slot, sd, b, path)
        if nested:
            if any(v is UNKNOWN for v in values.values()):
                return UNKNOWN
            if all(_null(v) for v in values.values()):
                return None
        for slot in sorted(self.required.get(cls, [])):
            if slot != "id" and slot in values and values[slot] is not UNKNOWN and _null(values[slot]):
                self.report("null", path, cls, slot)
        return True


def find_issues(class_name: str, class_def: dict, required: dict[str, list[str]]) -> list[Issue]:
    """Issues for one top-level class derivation; ``required`` maps class -> required slots."""
    if not isinstance(class_def.get("slot_derivations"), dict):
        return []
    # every slot of the block's own class is evaluated, so a raise in an optional slot is
    # seen too; emit() reports a null only for the required ones
    top = sorted(class_def["slot_derivations"])
    v = _Vars()
    _collect(class_def, top, v)
    order = sorted(v.literals)
    cands = [v.candidates(t) for t in order]
    # a joined table that supplies an id is taken to match; the others may have no row
    keyed = {t.split(".", 1)[0] for t in order if "." in t and t not in v.outside_uuid}
    tables = sorted({t.split(".", 1)[0] for t in order if "." in t} - keyed)
    literal = {t: {x for lit in v.literals[t] for x in (lit, str(lit))} for t in order}
    total = 1
    for c in cands:
        total *= len(c)
    sampled = total > MAX_COMBOS
    if not sampled:
        combos = list(itertools.product(*cands))
    else:
        # too many to try all: each variable varied alone around two base rows, then a
        # fixed pseudo-random sample, so the result is repeatable
        rng = random.Random(0)
        bases = [tuple(c[-1] for c in cands), tuple(c[0] for c in cands)]
        combos = list(bases)
        for base in bases:
            for i, c in enumerate(cands):
                combos += [base[:i] + (val,) + base[i + 1:] for val in c]
        combos += [tuple(rng.choice(c) for c in cands) for _ in range(MAX_COMBOS)]

    run = _Run(required)
    emitted = False
    passed: list[tuple] = []

    def evaluate(combo: tuple) -> None:
        nonlocal emitted
        for unmatched in [frozenset()] + [frozenset([t]) for t in tables]:
            run.example = tuple(zip(order, combo)) + tuple((f"{t} row", "none") for t in sorted(unmatched))
            run.stray = any(val in STRAYS and val not in literal[t] for t, val in zip(order, combo))
            if run.emit(class_name, class_def, _bindings(order, combo, unmatched), "", top) is not SKIPPED:
                emitted = True
                if sampled and len(passed) < PASSED_BASES and combo not in passed:
                    passed.append(combo)

    for combo in combos:
        evaluate(combo)
    # a sampled filter that admits few rows is passed by the sample only by chance; each row
    # that did pass is a base, with every variable varied alone around it
    for base in list(passed):
        for i, c in enumerate(cands):
            for val in c:
                evaluate(base[:i] + (val,) + base[i + 1:])
    issues = sorted(run.found.values(), key=lambda i: (i.kind, i.path, i.class_name, i.slot))
    if not emitted and not any(i.slot == "filter_rows" for i in issues):
        issues.append(Issue("not_evaluated", "", class_name, "filter_rows", ()))
    return issues


def find_null_required(class_def: dict, required: list[str], class_name: str = "_") -> list[tuple[str, dict]]:
    """(slot, example row) for each required slot of the block's own class that can come out null."""
    return [(i.slot, dict(i.example)) for i in find_issues(class_name, class_def, {class_name: required})
            if i.kind == "null" and not i.path]
