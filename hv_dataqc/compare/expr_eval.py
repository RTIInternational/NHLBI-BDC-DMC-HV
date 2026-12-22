"""Evaluate HV transform expressions against aggregate source summaries.

Used where the compare must reason about what an expression does without row
data: which codes a ``case()`` condition or ``filter_rows`` clause keeps
(``codes_passing``), whether a value expression scales one column by a
constant (``scalar_factor``), and whether it combines several columns
(``combines_columns``). Expected-count filtering itself lives in
``expected_summary._apply_filter_rows``.

The evaluator walks the expression AST and accepts only the small, side-effect
free subset the HV specs use (boolean logic, comparisons, membership, ``str``,
``int``, ``float``, ``is_numeric`` and string ``strip``/``lower``/``upper``).
It never calls ``eval``.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import Any

from hv_dataqc.compare.helpers import _canonical_phv_id

_PHV_REF_RE = re.compile(r"\{(?:(pht\d+)\.)?(phv\d+)\}")
# Key the source extractor uses for the folded tail of a truncated distribution.
OTHER_BUCKET = "__other__"


class UnsupportedFilter(Exception):
    """The filter uses syntax the aggregate evaluator does not model."""


@dataclass
class ParsedFilter:
    """A parsed ``filter_rows`` expression (or the AND of several)."""

    text: str
    tree: ast.expr | None
    phvs: set[str] = field(default_factory=set)
    cross_table: bool = False
    error: str | None = None

    @property
    def single_phv(self) -> str | None:
        if self.tree is None or self.cross_table or len(self.phvs) != 1:
            return None
        return next(iter(self.phvs))


def _to_python(expr: str) -> tuple[str, set[str], bool]:
    phvs: set[str] = set()
    cross_table = False

    def _sub(m: re.Match) -> str:
        nonlocal cross_table
        if m.group(1):
            cross_table = True
        phv = _canonical_phv_id(m.group(2))
        phvs.add(phv)
        return f"__{phv}__"

    return _PHV_REF_RE.sub(_sub, expr), phvs, cross_table


def parse_filters(filters: list[str] | str | None) -> ParsedFilter | None:
    """Parse one or more ``filter_rows`` strings (ANDed) into a ParsedFilter."""
    if not filters:
        return None
    if isinstance(filters, str):
        filters = [filters]
    texts = [str(f).strip() for f in filters if str(f or "").strip()]
    if not texts:
        return None
    combined = " and ".join(f"({t})" for t in texts)
    py, phvs, cross_table = _to_python(combined)
    try:
        tree = ast.parse(py, mode="eval").body
    except SyntaxError as exc:
        return ParsedFilter(combined, None, phvs, cross_table, f"unparseable filter_rows: {exc.msg}")
    return ParsedFilter(combined, tree, phvs, cross_table)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _is_numeric(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    try:
        float(str(value).strip())
    except (TypeError, ValueError):
        return False
    return str(value).strip() != ""


_FUNCS = {
    "str": lambda v: None if v is None else str(v),
    "int": lambda v: int(float(v)),
    "float": float,
    "is_numeric": _is_numeric,
}
_STR_METHODS = {"strip", "lower", "upper"}


def _eval(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            return all(_eval(v, env) for v in node.values)
        return any(_eval(v, env) for v in node.values)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not _eval(node.operand, env)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_eval(node.operand, env)
    if isinstance(node, ast.Compare):
        left = _eval(node.left, env)
        for op, comp in zip(node.ops, node.comparators):
            right = _eval(comp, env)
            if not _compare(op, left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [_eval(e, env) for e in node.elts]
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        if node.id in ("True", "False", "None"):
            return {"True": True, "False": False, "None": None}[node.id]
        raise UnsupportedFilter(f"unknown name {node.id}")
    if isinstance(node, ast.BinOp):
        a, b = _eval(node.left, env), _eval(node.right, env)
        if a is None or b is None:
            return None
        if isinstance(node.op, ast.Add):
            return a + b
        if isinstance(node.op, ast.Sub):
            return a - b
        if isinstance(node.op, ast.Mult):
            return a * b
        if isinstance(node.op, ast.Div):
            return a / b
        raise UnsupportedFilter("unsupported arithmetic")
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in _FUNCS and len(node.args) == 1:
            return _FUNCS[node.func.id](_eval(node.args[0], env))
        if isinstance(node.func, ast.Name) and node.func.id == "round" and len(node.args) in (1, 2):
            value = _eval(node.args[0], env)
            if value is None:
                return None
            if len(node.args) == 1:
                return round(value)
            return round(value, _eval(node.args[1], env))
        if (isinstance(node.func, ast.Attribute) and node.func.attr in _STR_METHODS):
            target = _eval(node.func.value, env)
            if not isinstance(target, str):
                raise UnsupportedFilter("string method on non-string")
            args = [_eval(a, env) for a in node.args]
            return getattr(target, node.func.attr)(*args)
        raise UnsupportedFilter("unsupported call")
    raise UnsupportedFilter(f"unsupported syntax {type(node).__name__}")


# ---------------------------------------------------------------------------
# Scalar factor of a value expression
# ---------------------------------------------------------------------------

_FACTOR_PROBES = (2.0, 50.0, 500.0)


def case_arm_count(expr: str) -> int | None:
    """Number of arms in a top-level ``case()`` expression, or None if it is not one."""
    py, _, _ = _to_python(expr)
    try:
        node = ast.parse(py, mode="eval").body
    except SyntaxError:
        return None
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "case"):
        return None
    return len(node.args)


def _value_arms(node: ast.expr) -> list[ast.expr]:
    """Return the value sub-expressions a ``case()`` / ternary can yield."""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "case"):
        arms: list[ast.expr] = []
        for arm in node.args:
            if not isinstance(arm, ast.Tuple) or len(arm.elts) != 2:
                raise UnsupportedFilter("malformed case() arm")
            arms.extend(_value_arms(arm.elts[1]))
        return arms
    if isinstance(node, ast.IfExp):
        return _value_arms(node.body) + _value_arms(node.orelse)
    return [node]


def scalar_factor(expr: str, phv: str) -> float | None:
    """Return k when every non-null branch of *expr* evaluates to ``k * {phv}``.

    Branches that yield None (null guards) or a constant without *phv*
    (top-code / below-limit substitutes such as ``(x >= 300, 136.0776)``)
    are ignored; their conditions may reference other columns. Any other
    branch that is not a pure multiple of *phv* (another column, an offset, or
    a different factor, including a bare copy beside a scaled branch) makes
    the factor undefined and returns None. A factor of exactly 1 also returns
    None: the expression is a copy, not a conversion.
    """
    py, _, _ = _to_python(expr)
    try:
        tree = ast.parse(py, mode="eval").body
        arms = [a for a in _value_arms(tree)
                if not (isinstance(a, ast.Constant) and a.value is None)]
    except (SyntaxError, UnsupportedFilter):
        return None
    if not arms:
        return None
    name = f"__{_canonical_phv_id(phv)}__"
    # Only a branch that reads no column at all is a constant substitute; a
    # branch reading another column makes the value depend on it.
    if any(
        isinstance(n, ast.Name) and n.id.startswith("__phv") and n.id != name
        for a in arms for n in ast.walk(a)
    ):
        return None
    arms = [a for a in arms
            if any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(a))]
    factor: float | None = None
    for arm in arms:
        for probe in _FACTOR_PROBES:
            try:
                value = _eval(arm, {name: probe})
            except (UnsupportedFilter, TypeError, ValueError, ZeroDivisionError):
                return None
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            ratio = value / probe
            if factor is None:
                factor = ratio
            elif abs(ratio - factor) > 1e-9 * max(1.0, abs(factor)):
                return None
    if factor is None or factor == 0 or abs(factor - 1.0) < 1e-12:
        return None
    return round(factor, 12)


def combines_columns(expr: str) -> bool:
    """Whether any value branch of *expr* computes from two or more columns.

    ``0.0 + {a} + {b}`` or ``{a} / {b} * 1000`` cannot be compared with any
    single source column's summary. Conditions are not value branches.
    """
    py, _, _ = _to_python(expr)
    try:
        arms = _value_arms(ast.parse(py, mode="eval").body)
    except (SyntaxError, UnsupportedFilter):
        return len(set(_PHV_REF_RE.findall(expr))) > 1
    for arm in arms:
        names = {n.id for n in ast.walk(arm) if isinstance(n, ast.Name) and n.id.startswith("__phv")}
        if len(names) > 1:
            return True
    return False


def nulls_rows_by_other_column(expr: str, phv: str) -> bool:
    """Whether a ``case()`` sends rows to None on a condition about another column.

    ``case(({flag} == 1, None), (True, {x} / 1000))`` drops rows of ``x``
    selected by ``flag``; which ``x`` values those are is not in any
    aggregate, so the expected mean and SD of ``x`` cannot be derived.
    """
    py, _, _ = _to_python(expr)
    own = f"__{_canonical_phv_id(phv)}__"
    try:
        node = ast.parse(py, mode="eval").body
    except SyntaxError:
        return False
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "case"):
        return False
    for arm in node.args:
        if not isinstance(arm, ast.Tuple) or len(arm.elts) != 2:
            return False
        cond, value = arm.elts
        if isinstance(value, ast.Constant) and value.value is None:
            names = {n.id for n in ast.walk(cond) if isinstance(n, ast.Name) and n.id.startswith("__phv")}
            if names - {own}:
                return True
    return False


def _coerce_numeric(left: Any, right: Any) -> tuple[Any, Any]:
    """linkml-map's comparison coercion: a numeric string takes the other operand's number type.

    ``1 == '1'`` is True there and ``'1.0' == 1`` is False (``int('1.0')``
    fails), as in linkml_map.utils.eval_utils._maybe_coerce_numeric.
    """
    if type(left) is type(right):
        return left, right
    for num, text, num_first in ((left, right, True), (right, left, False)):
        if isinstance(num, (int, float)) and not isinstance(num, bool) and isinstance(text, str):
            try:
                coerced = type(num)(text)
            except (TypeError, ValueError):
                return left, right
            return (num, coerced) if num_first else (coerced, num)
    return left, right


def _compare(op: ast.cmpop, left: Any, right: Any) -> bool:
    if isinstance(op, (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)):
        left, right = _coerce_numeric(left, right)
    if isinstance(op, ast.Eq):
        return left == right
    if isinstance(op, ast.NotEq):
        return left != right
    if isinstance(op, ast.Is):
        return left is right
    if isinstance(op, ast.IsNot):
        return left is not right
    # linkml-map propagates None through in / not in, and None is falsy.
    if isinstance(op, ast.In):
        return left is not None and left in right
    if isinstance(op, ast.NotIn):
        return left is not None and left not in right
    if left is None or right is None:
        return False
    try:
        if isinstance(op, ast.Lt):
            return left < right
        if isinstance(op, ast.LtE):
            return left <= right
        if isinstance(op, ast.Gt):
            return left > right
        if isinstance(op, ast.GtE):
            return left >= right
    except TypeError:
        return False
    raise UnsupportedFilter("unsupported comparison")


def _typed(code: str) -> Any:
    """Type a distribution code the way a numeric source column would arrive."""
    text = str(code).strip()
    try:
        number = float(text)
    except ValueError:
        return text
    if number.is_integer() and re.fullmatch(r"-?\d+(\.0+)?", text):
        return int(number)
    return number


def _blank_or_typed(code: str) -> Any:
    """A blank cell reaches a linkml-map expression as None; any other code typed."""
    return None if str(code) in _BLANK_CODES else _typed(code)


def codes_passing(parsed: ParsedFilter, phv: str, codes: list[str]) -> set[str] | None:
    """Return the subset of *codes* of *phv* that pass the filter.

    Returns None when the filter cannot be evaluated per code (not a
    single-column filter on *phv*, or unsupported syntax).
    """
    if parsed is None or parsed.single_phv != _canonical_phv_id(phv):
        return None
    name = f"__{_canonical_phv_id(phv)}__"
    passing: set[str] = set()
    try:
        for code in codes:
            if _eval(parsed.tree, {name: _blank_or_typed(code)}):
                passing.add(code)
    except (UnsupportedFilter, TypeError, ValueError, ZeroDivisionError):
        return None
    return passing


def rows_passing(parsed: ParsedFilter | None, counts_by_cell: dict[tuple[str, ...], int], phvs: list[str]) -> int | None:
    """Count the rows a filter keeps, given row counts per combination of codes.

    *counts_by_cell* maps a tuple of codes (one per PHV in *phvs*, in order)
    to its row count: a single column's distribution or a two-column
    crosstab. Returns None when the filter references a PHV not in *phvs*,
    another table, or syntax the evaluator does not model.
    """
    if parsed is None or parsed.tree is None or parsed.cross_table:
        return None
    canon = [_canonical_phv_id(p) for p in phvs]
    if not parsed.phvs or not parsed.phvs <= set(canon):
        return None
    total = 0
    try:
        for cell, n in counts_by_cell.items():
            env = {f"__{phv}__": _blank_or_typed(code) for phv, code in zip(canon, cell)}
            if _eval(parsed.tree, env):
                total += int(n)
    except (UnsupportedFilter, TypeError, ValueError, ZeroDivisionError):
        return None
    return total


_BLANK_CODES = {"nan", "", "None", "NaN"}


def _constant_case_arms(node: ast.expr) -> list[tuple[ast.expr, Any]] | None:
    """Arms of a ``case()`` whose values are constants, None, or a nested such case()."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "case"):
        return None
    arms: list[tuple[ast.expr, Any]] = []
    for arm in node.args:
        if not isinstance(arm, ast.Tuple) or len(arm.elts) != 2:
            return None
        cond, value = arm.elts
        if isinstance(value, ast.Constant):
            arms.append((cond, value.value))
        elif isinstance(value, ast.Name) and value.id == "None":
            arms.append((cond, None))
        else:
            nested = _constant_case_arms(value)
            if nested is None:
                return None
            arms.append((cond, nested))
    return arms


def _first_match(arms: list[tuple[ast.expr, Any]], env: dict[str, Any]) -> str | None:
    for cond, value in arms:
        if _eval(cond, env):
            if isinstance(value, list):
                return _first_match(value, env)
            return None if value is None else str(value)
    return None


FILTERED_OUT = "__filtered_out__"


def case_outputs_by_cell(
    expr: str,
    phvs: list[str],
    counts_by_cell: dict[tuple[str, ...], int],
    filter_rows: str | None = None,
    *,
    separate_filtered: bool = False,
) -> dict[str | None, int] | None:
    """Evaluate a ``case()`` first-match over every cell of a distribution or crosstab.

    *counts_by_cell* maps a tuple of codes (one per PHV in *phvs*; a blank
    cell is ``"nan"``) to its row count. Returns {output: rows}, with rows no
    arm matches under ``None``. Rows *filter_rows* drops are under ``None``
    too, or under ``FILTERED_OUT`` with *separate_filtered*: a dropped row
    emits no record, so a caller sizing the emitted rows needs them apart.
    Returns None when
    the expression references another PHV or table, an arm's value is not a
    constant, or the syntax is outside the evaluator.
    """
    py, refs, cross_table = _to_python(expr)
    canon = [_canonical_phv_id(p) for p in phvs]
    if cross_table or not refs or not refs <= set(canon):
        return None
    parsed_filter = parse_filters(filter_rows) if filter_rows else None
    if parsed_filter is not None and (
        parsed_filter.tree is None or parsed_filter.cross_table or not parsed_filter.phvs <= set(canon)
    ):
        return None
    try:
        node = ast.parse(py, mode="eval").body
    except SyntaxError:
        return None
    arms = _constant_case_arms(node)
    if arms is None:
        return None
    out: dict[str | None, int] = {}
    try:
        for cell, n in counts_by_cell.items():
            env = {
                f"__{phv}__": (None if str(code) in _BLANK_CODES else _typed(code))
                for phv, code in zip(canon, cell)
            }
            if parsed_filter is not None and not _eval(parsed_filter.tree, env):
                key = FILTERED_OUT if separate_filtered else None
                out[key] = out.get(key, 0) + int(n)
                continue
            result = _first_match(arms, env)
            out[result] = out.get(result, 0) + int(n)
    except (UnsupportedFilter, TypeError, ValueError, ZeroDivisionError):
        return None
    return out


def source_value_after_spec(
    expr: str | None, filter_rows: str | None, phv: str, missing_values: Any = None,
):
    """Return f(raw) -> raw-unit value the spec emits for one column, None if it emits none.

    *missing_values* is the slot's ``missing_values``. linkml-map nulls a raw
    value whose string form is listed, on a ``populated_from`` slot only (its
    ``expr`` branch never consults the list). Dictionary-declared codes the
    slot does not list are emitted like any other value.

    Applies the block's ``filter_rows`` and its value ``case()``: an arm that
    yields None drops the value, an arm that yields a constant substitutes it
    (converted back to source units when the other arms scale the column), and
    an arm that computes from the column keeps the raw value, because unit
    conversion is compared separately (C5). Returns None when the expression
    references another column or uses syntax outside the evaluator.
    """
    canon = _canonical_phv_id(phv)
    name = f"__{canon}__"
    parsed_filter = parse_filters(filter_rows) if filter_rows else None
    if parsed_filter is not None and (parsed_filter.tree is None or parsed_filter.phvs != {canon}):
        return None
    arms: list[tuple[ast.expr | None, ast.expr]] = []
    factor = 1.0
    if expr and expr.strip():
        py, refs, cross = _to_python(expr)
        if cross or refs != {canon}:
            return None
        try:
            node = ast.parse(py, mode="eval").body
        except SyntaxError:
            return None
        factor = scalar_factor(expr, canon) or 1.0
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "case":
            for arm in node.args:
                if not isinstance(arm, ast.Tuple) or len(arm.elts) != 2:
                    return None
                arms.append((arm.elts[0], arm.elts[1]))
        else:
            # ``a if c1 else b if c2 else d`` is a first-match chain like case().
            # Taken whole, the ternary reads as "computes from the column" and
            # keeps every raw value, hiding its null guards.
            while isinstance(node, ast.IfExp):
                arms.append((node.test, node.body))
                node = node.orelse
            arms.append((None, node))

    if missing_values is None:
        missing_values = []
    elif not isinstance(missing_values, (list, tuple, set)):
        missing_values = [missing_values]
    missing = {str(v) for v in missing_values}

    def _apply(raw: Any) -> Any:
        env = {name: raw}
        if parsed_filter is not None and not _eval(parsed_filter.tree, env):
            return None
        if not arms:
            return None if str(raw) in missing else raw
        for cond, value in arms:
            if cond is not None and not _eval(cond, env):
                continue
            if isinstance(value, ast.Constant) and value.value is None:
                return None
            if not any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(value)):
                constant = _eval(value, env)
                return constant / factor if isinstance(constant, (int, float)) and factor else constant
            return raw
        return None

    def _keeps_row(raw: Any) -> bool:
        return bool(_eval(parsed_filter.tree, {name: raw}))

    # Rows the filter drops emit no record at all, unlike rows whose value
    # _apply turns into None, so the extractor counts them apart.
    _apply.keeps_row = _keeps_row if parsed_filter is not None else None  # type: ignore[attr-defined]
    return _apply
