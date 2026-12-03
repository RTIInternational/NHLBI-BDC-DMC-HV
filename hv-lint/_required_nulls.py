"""Check 2.12: can a required slot come out null on a row the block emits?

A block emits one record per source row that passes its ``filter_rows``. If a
required slot is derived by ``value_mappings`` or by an expression that can give
nothing, a row with a missing or unexpected answer becomes a record that fails
BDC-HM validation. The fix is a ``filter_rows`` that keeps only rows that give
a value, or a ``value_if_missing`` / ``value_if_unmapped`` fallback.

The check does not prove anything symbolically. It collects the literals each
source variable is compared with, adds a blank and a stray value, and evaluates
the filter and the slot over those combinations with a small evaluator for the
expression subset the specs use. Anything it cannot evaluate is skipped, so it
reports only cases it has an example for.
"""

from __future__ import annotations

import ast
import itertools
import random
import re

TOKEN = re.compile(r"\{([A-Za-z0-9_.]+)\}")
MAX_COMBOS = 4000
_STR_METHODS = {"strip", "lower", "upper", "lstrip", "rstrip"}


class Unsupported(Exception):
    """The expression uses something this evaluator does not model."""


class RowError(Exception):
    """The expression raises on this row (linkml-map would report a row error)."""


def _to_py(expr: str) -> tuple[str, dict[str, str]]:
    names: dict[str, str] = {}

    def sub(m: re.Match) -> str:
        name = "V_" + m.group(1).replace(".", "__")
        names[name] = m.group(1)
        return name

    return TOKEN.sub(sub, " ".join(str(expr).split())), names


def _parse(expr: str) -> tuple[ast.AST, dict[str, str]]:
    py, names = _to_py(expr)
    try:
        return ast.parse(py, mode="eval").body, names
    except SyntaxError as exc:
        raise Unsupported(str(exc)) from exc


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _ev(n: ast.AST, b: dict):
    """Evaluate node n with bindings b, following linkml-map's null handling."""
    if isinstance(n, ast.Constant):
        return n.value
    if isinstance(n, ast.Name):
        if n.id in b:
            return b[n.id]
        if n.id in ("None", "True", "False"):
            return {"None": None, "True": True, "False": False}[n.id]
        raise Unsupported(n.id)
    if isinstance(n, (ast.List, ast.Tuple)):
        return [_ev(e, b) for e in n.elts]
    if isinstance(n, ast.BoolOp):
        is_and = isinstance(n.op, ast.And)
        v = None
        for x in n.values:
            v = _ev(x, b)
            if bool(v) != is_and:
                return v
        return v
    if isinstance(n, ast.UnaryOp):
        v = _ev(n.operand, b)
        if isinstance(n.op, ast.Not):
            return not v
        if isinstance(n.op, ast.USub):
            v = _num(v)
            return None if v is None else -v
        raise Unsupported(type(n.op).__name__)
    if isinstance(n, ast.IfExp):
        return _ev(n.body, b) if _ev(n.test, b) else _ev(n.orelse, b)
    if isinstance(n, ast.BinOp):
        left, right = _num(_ev(n.left, b)), _num(_ev(n.right, b))
        if left is None or right is None:
            return None
        if isinstance(n.op, ast.Add):
            return left + right
        if isinstance(n.op, ast.Sub):
            return left - right
        if isinstance(n.op, ast.Mult):
            return left * right
        if isinstance(n.op, ast.Div):
            return None if right == 0 else left / right
        raise Unsupported(type(n.op).__name__)
    if isinstance(n, ast.Compare):
        left = _ev(n.left, b)
        for op, comp in zip(n.ops, n.comparators):
            right = _ev(comp, b)
            if isinstance(op, (ast.Eq, ast.Is)):
                ok = left == right
            elif isinstance(op, (ast.NotEq, ast.IsNot)):
                ok = left != right
            elif isinstance(op, ast.In):
                ok = left in right
            elif isinstance(op, ast.NotIn):
                ok = left not in right
            else:
                try:
                    if isinstance(op, ast.Lt):
                        ok = left < right
                    elif isinstance(op, ast.LtE):
                        ok = left <= right
                    elif isinstance(op, ast.Gt):
                        ok = left > right
                    elif isinstance(op, ast.GtE):
                        ok = left >= right
                    else:
                        raise Unsupported(type(op).__name__)
                except TypeError as exc:
                    raise RowError(str(exc)) from exc
            if not ok:
                return False
            left = right
        return True
    if isinstance(n, ast.Call):
        if isinstance(n.func, ast.Name):
            fn = n.func.id
            if fn == "case":
                for arm in n.args:
                    if not isinstance(arm, ast.Tuple) or len(arm.elts) != 2:
                        raise Unsupported("case arm")
                    if _ev(arm.elts[0], b):
                        return _ev(arm.elts[1], b)
                return None
            if fn in ("str", "int", "float") and len(n.args) == 1:
                v = _ev(n.args[0], b)
                if v is None:
                    return None
                try:
                    return {"str": str, "int": lambda x: int(float(x)), "float": float}[fn](v)
                except (TypeError, ValueError) as exc:
                    raise RowError(str(exc)) from exc
            raise Unsupported(fn)
        if isinstance(n.func, ast.Attribute) and n.func.attr in _STR_METHODS:
            target = _ev(n.func.value, b)
            if not isinstance(target, str):
                raise RowError(f".{n.func.attr}() on {type(target).__name__}")
            return getattr(target, n.func.attr)(*[_ev(a, b) for a in n.args])
        raise Unsupported("call")
    raise Unsupported(type(n).__name__)


def _literals(node: ast.AST, names: dict[str, str], out: dict[str, set]) -> None:
    for name in names:
        out.setdefault(name, set())
    for n in ast.walk(node):
        if not isinstance(n, ast.Compare):
            continue
        parts = [n.left, *n.comparators]
        toks = [x.id for p in parts for x in ast.walk(p) if isinstance(x, ast.Name) and x.id in names]
        vals = []
        for p in parts:
            items = p.elts if isinstance(p, (ast.List, ast.Tuple)) else [p]
            vals += [i.value for i in items if isinstance(i, ast.Constant) and i.value is not None
                     and not isinstance(i.value, bool)]
        for t in toks:
            out[t].update(vals)


def _candidates(vals: set) -> list:
    """Source values to try: every literal as written and as text or number, a blank, and strays."""
    out = {None, "Z", 99, "99"}
    for v in vals:
        out.add(v)
        out.add(str(v))
        if isinstance(v, str):
            try:
                out.add(int(v))
            except ValueError:
                pass
    return sorted(out, key=lambda v: (type(v).__name__, str(v)))


def find_null_required(class_def: dict, required: list[str]) -> list[tuple[str, dict]]:
    """Return (slot, example row) for each required slot that can come out null.

    Only slots derived by ``expr`` or by ``populated_from`` with ``value_mappings``
    are judged. The example maps source variable -> value.
    """
    slot_derivs = class_def.get("slot_derivations")
    if not isinstance(slot_derivs, dict):
        return []
    lits: dict[str, set] = {}
    names: dict[str, str] = {}

    def parse(expr):
        node, nm = _parse(expr)
        names.update(nm)
        _literals(node, nm, lits)
        return node

    try:
        flt = parse(class_def["filter_rows"]) if class_def.get("filter_rows") else None
    except Unsupported:
        return []

    slots = []  # (slot, kind, payload)
    for slot in required:
        sd = slot_derivs.get(slot)
        if not isinstance(sd, dict) or "value" in sd:
            continue
        if "expr" in sd:
            try:
                slots.append((slot, "expr", parse(sd["expr"])))
            except Unsupported:
                continue
        elif isinstance(sd.get("value_mappings"), dict) and isinstance(sd.get("populated_from"), str):
            var = "V_" + sd["populated_from"].replace(".", "__")
            names[var] = sd["populated_from"]
            keys = {str(k) for k in sd["value_mappings"]}
            lits.setdefault(var, set()).update(keys)
            missing = set(str(m) for m in (sd.get("missing_values") or []))
            slots.append((slot, "map", (var, keys, missing, sd.get("value_if_missing"), sd.get("value_if_unmapped"))))
    if not slots:
        return []

    order = sorted(lits)
    cands = [_candidates(lits[v]) for v in order]
    total = 1
    for c in cands:
        total *= len(c)
    if total > MAX_COMBOS:
        # too many to try all: a fixed pseudo-random sample, so the result is repeatable
        rng = random.Random(0)
        combos = [tuple(rng.choice(c) for c in cands) for _ in range(MAX_COMBOS)]
    else:
        combos = itertools.product(*cands)

    found: dict[str, dict] = {}
    for combo in combos:
        b = dict(zip(order, combo))
        try:
            if flt is not None and not _ev(flt, b):
                continue
        except (Unsupported, RowError):
            continue
        for slot, kind, payload in slots:
            if slot in found:
                continue
            try:
                if kind == "expr":
                    value = _ev(payload, b)
                else:
                    var, keys, missing, if_missing, if_unmapped = payload
                    v = b.get(var)
                    if v is None or str(v) in missing:
                        value = if_missing
                    else:
                        value = True if str(v) in keys else if_unmapped
            except (Unsupported, RowError):
                continue
            if value is None:
                found[slot] = {names[k]: v for k, v in b.items()}
        if len(found) == len(slots):
            break
    return sorted(found.items())
