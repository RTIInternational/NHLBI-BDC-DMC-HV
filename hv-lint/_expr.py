"""Read linkml-map ``expr`` strings with :mod:`ast` instead of regexes.

A regex over ``, 'X')`` cannot tell a ``case()`` result from a membership tuple
(``{phv} in ('1', '2')``) or a comparison operand; the parse tree can.
"""

from __future__ import annotations

import ast
import re

_REF_RE = re.compile(r"\{(?:pht\d{6}\.)?([A-Za-z_][A-Za-z0-9_]*)\}")
_STRING_RE = re.compile(r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*\"""")


def sub_refs(pattern: re.Pattern, repl, expr: str) -> str:
    """``pattern.sub(repl, expr)`` applied outside string literals only.

    linkml-map reads ``{ref}`` as a column only in code: ``'{USD}'`` is the literal
    ``{USD}``, so a ref inside quotes must stay as written.
    """
    out: list[str] = []
    pos = 0
    for m in _STRING_RE.finditer(expr):
        out.append(pattern.sub(repl, expr[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(pattern.sub(repl, expr[pos:]))
    return "".join(out)


def parse(expr: str) -> ast.expr | None:
    """The expression's AST with each ``{ref}`` replaced by a name, or None if it does not parse."""
    try:
        return ast.parse(sub_refs(_REF_RE, r"\1", str(expr)).strip(), mode="eval").body
    except SyntaxError:
        return None


def _case_calls(node: ast.AST):
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "case":
            yield n


def case_result_literals(expr: str) -> list[str] | None:
    """The string literals a ``case()`` arm returns directly (element ``[1]`` of each arm).

    None when the expression does not parse. Results that are not plain string constants
    (``None``, a nested call, a concatenation) are not literals and are not returned.
    """
    tree = parse(expr)
    if tree is None:
        return None
    out: list[str] = []
    for call in _case_calls(tree):
        for arm in call.args:
            if isinstance(arm, ast.Tuple) and len(arm.elts) == 2:
                val = arm.elts[1]
                if isinstance(val, ast.Constant) and isinstance(val.value, str):
                    out.append(val.value)
    return out


def _literals(node, member: bool) -> list | None:
    """The constants on the right of a comparison, or None when linkml-map would not compare
    them element by element.

    ``in`` / ``not in`` take a tuple or list of constants: on a string constant linkml-map tests
    substrings, and a set literal raises. Every other operator takes one constant: ``== (1,)``
    compares with the tuple itself, not with its element.
    """
    if member:
        if isinstance(node, (ast.Tuple, ast.List)) and all(
                isinstance(e, ast.Constant) for e in node.elts):
            return [e.value for e in node.elts]
        return None
    return [node.value] if isinstance(node, ast.Constant) else None


def _coerce(left, right):
    """linkml-map ``eval_utils._maybe_coerce_numeric``: a numeric string meeting a number
    takes that number's type; anything else compares as it is."""
    if type(left) is type(right):
        return left, right
    for a, b, swap in ((left, right, False), (right, left, True)):
        if isinstance(a, (int, float)) and not isinstance(a, bool) and isinstance(b, str):
            try:
                b = type(a)(b)
            except (ValueError, TypeError):
                pass
            return (b, a) if swap else (a, b)
    return left, right


def _column_readings(code: str) -> list:
    """The values a source cell holding ``code`` can arrive as: the text, and, when the text is
    a number, that number (a column the loader types as int or float)."""
    out: list = [code]
    try:
        out.append(int(code))
    except ValueError:
        try:
            out.append(float(code))
        except ValueError:
            pass
    return out


_OPS = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b,
        ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b,
        ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b}
_CASTS = {"str": str, "int": int, "float": float}


def _compare(node: ast.Compare, bindings: dict, typing: str | None = None) -> bool | None:
    """One ``<var> <op> <literal(s)>`` comparison, evaluated the way linkml-map does.

    The comparison operators coerce a numeric string to the other side's number type
    (``_coercing``), so ``'1' == 1`` holds and ``'1.0' == 1`` does not; ``in`` is not coerced.
    Whether the loader types a column as text or as a number is not known here, so the answer is
    computed for every reading of the cell and is None when the readings disagree. A ``str()`` /
    ``int()`` / ``float()`` wrapper is applied first; one that would raise is None (a row error,
    not a filter answer). ``typing`` ("text" or "number") fixes the loader's reading of the cell
    instead.
    """
    if len(node.ops) != 1:
        return None
    left, op = node.left, node.ops[0]
    cast = None
    if (isinstance(left, ast.Call) and isinstance(left.func, ast.Name)
            and left.func.id in _CASTS and len(left.args) == 1):
        cast, left = left.func.id, left.args[0]
    if not isinstance(left, ast.Name) or left.id not in bindings:
        return None
    member = isinstance(op, (ast.In, ast.NotIn))
    lits = _literals(node.comparators[0], member)
    if lits is None:
        return None
    code = bindings[left.id]
    if isinstance(op, (ast.Is, ast.IsNot)):
        if cast or lits != [None]:
            return None
        is_none = code is None or code == ""
        return is_none if isinstance(op, ast.Is) else not is_none
    if code is None or code == "":
        return None   # a blank: str(None) is None in linkml-map; no comparison on it is reliable
    if not member and type(op) not in _OPS:
        return None
    answers = set()
    readings = _column_readings(str(code))
    if typing == "text":
        readings = readings[:1]
    elif typing == "number":
        readings = readings[-1:]
    for value in readings:
        if cast:
            try:
                value = _CASTS[cast](value)
            except (ValueError, TypeError):
                return None
        if member:
            hit = value in lits
            answers.add(hit if isinstance(op, ast.In) else not hit)
        else:
            a, b = _coerce(value, lits[0])
            try:
                answers.add(bool(_OPS[type(op)](a, b)))
            except TypeError:
                return None   # '<' between text and a number raises in linkml-map too
    return answers.pop() if len(answers) == 1 else None


def holds(node, bindings: dict, typing: str | None = None) -> bool | None:
    """Three-valued truth of a condition, given some variables' values.

    ``bindings`` maps a variable name (the phv, without braces) to its source value as text; a
    blank is ``None`` or ``""``. A variable not in ``bindings`` is unknown. ``and`` is False as
    soon as one operand is False and ``or`` is True as soon as one is True, so the filter
    ``{x} == 'Y' and {visit} == '2'`` is known to reject ``x='N'`` without knowing the visit.
    None means "cannot tell": callers must treat it as "may hold", never as False. ``typing``
    ("text" or "number") evaluates under one loader typing of the columns instead of requiring
    every typing to agree; a non-numeric value is text under either.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BoolOp):
        vals = [holds(v, bindings, typing) for v in node.values]
        if isinstance(node.op, ast.And):
            if False in vals:
                return False
            return True if all(v is True for v in vals) else None
        if True in vals:
            return True
        return False if all(v is False for v in vals) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        v = holds(node.operand, bindings, typing)
        return None if v is None else not v
    if isinstance(node, ast.Compare):
        return _compare(node, bindings, typing)
    return None


def filter_admits(filter_rows, bindings: dict) -> bool | None:
    """Whether a block's ``filter_rows`` lets a row with ``bindings`` through: True, False, or
    None when that cannot be decided (an unreadable filter, or one that depends on variables
    not in ``bindings``). No filter admits every row."""
    if filter_rows is None or (isinstance(filter_rows, str) and not filter_rows.strip()):
        return True
    tree = parse(filter_rows)
    return None if tree is None else holds(tree, bindings)


def guarded_by(expr: str, phv: str, absent_codes=(), present_codes=()) -> bool:
    """True when ``expr`` is ``None if <test reading phv> else ...`` and the guard points the
    right way.

    The test must read ``phv`` itself, so an age gated on the block's own status variable counts
    as guarded and one gated on a different question does not. Given the status codes that map
    to ABSENT and to PRESENT, the guard must give None on every ABSENT code and a value on at
    least one PRESENT code: ``None if {status} == 1 else {age}`` with 1 -> PRESENT is reversed,
    not guarded. The test is evaluated by :func:`holds` with ``phv`` bound to each code, so it
    reads exactly as linkml-map does, once per loader typing of the status column (text, number):
    the guard must hold under every typing, since which one the loader picks is not known here.

    Within one typing, an ABSENT code that certainly gets a value, or whose test cannot be
    decided (the test reads another variable), means not guarded: an age may reach ABSENT rows.
    When every ABSENT code certainly gets None but some PRESENT code cannot be decided, the
    structural form decides (guarded).
    """
    tree = parse(expr)
    if tree is None or not isinstance(tree, ast.IfExp):
        return False
    names = {n.id for n in ast.walk(tree.test) if isinstance(n, ast.Name)}
    is_none = lambda n: isinstance(n, ast.Constant) and n.value is None  # noqa: E731
    if phv not in names or not (is_none(tree.body) or is_none(tree.orelse)):
        return False
    none_when = is_none(tree.body)   # None is the branch taken when the test holds

    def gives_none(code: str, typing: str) -> bool | None:
        v = holds(tree.test, {phv: code}, typing)
        return None if v is None else v == none_when

    def guarded_as(typing: str) -> bool:
        absent = [gives_none(str(c), typing) for c in absent_codes]
        present = [gives_none(str(c), typing) for c in present_codes]
        if not all(v is True for v in absent):
            return False
        if None in present:
            return True
        return not present or not all(present)

    return guarded_as("text") and guarded_as("number")
