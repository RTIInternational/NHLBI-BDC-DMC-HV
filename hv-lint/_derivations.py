"""Shared parsing of nested class_derivations for HV-Lint phases.

A nested class derivation list item can take three shapes:

    - name: Quantity        ->  ("Quantity", {"name": "Quantity", ...})
    - Quantity: {...}       ->  ("Quantity", {...})
    - Quantity:             ->  ("Quantity", {})     # null body

The last one is legal YAML that parses as ``{"Quantity": None}``; linkml-map loads it as a class
with no slots, and callers expect a mapping, so it is coerced to ``{}``.

Anything else -- a non-dict item, a mapping with several keys and no ``name``, or a class body
that is neither a mapping nor null (``- Quantity: pht1``, which linkml-map rejects) -- is
*unrecognized*. ``classify_derivation_item`` reports those as a ``None`` class name so callers can
emit a structural finding instead of skipping in silence.
"""

from __future__ import annotations


def classify_derivation_item(cd) -> tuple[str | None, dict]:
    """Return ``(class_name, spec)`` for one class_derivations list item.

    ``class_name`` is ``None`` when the item matches none of the known forms.
    ``spec`` is always a dict so callers can index it unconditionally.
    """
    if not isinstance(cd, dict):
        return None, {}
    if "name" in cd:
        return cd.get("name"), cd
    if len(cd) == 1:
        cls_name, spec = next(iter(cd.items()))
        if spec is None:
            return cls_name, {}
        if isinstance(spec, dict):
            return cls_name, spec
    return None, cd


def iter_nested_class_derivs(slot_def):
    """Yield ``(class_name, class_spec)`` for a slot's nested class derivations.

    Reads the slot's ``class_derivations`` in every form linkml-map loads (a list of
    ``- name: X`` / ``- X: {...}`` items, or a mapping ``{X: {...}}``), plus legacy
    object_derivations. Unrecognized items are skipped -- rule 2.5 reports them.
    """
    if not isinstance(slot_def, dict):
        return
    yield from iter_class_derivations(slot_def.get("class_derivations"))
    ods = slot_def.get("object_derivations")
    for od in ods if isinstance(ods, list) else ():
        if isinstance(od, dict):
            yield from iter_class_derivations(od.get("class_derivations"))


def iter_class_derivations(class_derivs):
    """Yield ``(class_name, class_spec)`` for a ``class_derivations`` value in any form linkml-map
    loads: a mapping ``{Class: spec}``, or a list of items in the forms
    :func:`classify_derivation_item` reads. A null class body reads as ``{}``; a body that is
    neither a mapping nor null, and an unrecognized list item, are skipped here -- a rule that must
    report them (2.5) checks the container itself."""
    if isinstance(class_derivs, dict):
        for name, spec in class_derivs.items():
            if spec is None:
                yield name, {}
            elif isinstance(spec, dict):
                yield name, spec
    elif isinstance(class_derivs, list):
        for cd in class_derivs:
            name, spec = classify_derivation_item(cd)
            if name is not None:
                yield name, spec


class SlotSite:
    """One slot derivation at any nesting depth, with the tables that enclose it.

    ``tables`` lists the ``populated_from`` of the block's class and of every nested class
    derivation down to this slot, outermost first; a nested class with none inherits its
    parent's. A bare ``{phv}`` reads any of them unless one appears twice (see
    :func:`bare_reference_problem`); every other table only qualified, ``{pht.phv}``.
    """

    __slots__ = ("class_name", "slot_name", "slot_def", "tables", "depth", "path")

    def __init__(self, class_name, slot_name, slot_def, tables, depth, path):
        self.class_name = class_name
        self.slot_name = slot_name
        self.slot_def = slot_def
        self.tables = tables
        self.depth = depth
        self.path = path

    @property
    def pht(self):
        """The nearest enclosing ``populated_from`` (the table a bare reference reads)."""
        return self.tables[-1] if self.tables else None


def bare_reference_problem(tables, pht):
    """Why a BARE ``{phv}`` / ``populated_from: phv`` of table ``pht`` does not resolve at a class
    whose ``populated_from`` chain (outermost first, as :attr:`SlotSite.tables`) is ``tables``;
    ``None`` when linkml-map 0.6.1 reads it.

    A nested class's row is its parent's merged with its own table's row
    (``_derive_nested_objects`` -> ``_merge_rows``), so a bare column of the class's own table or
    of any enclosing class's table is in the row. Production source schemas declare every column
    as a global slot (dm-bip's ``schemauto generalize-tsvs``), so the type check
    (``induced_slot``) accepts it and the value resolves; linkml-map's pre-flight warns on an
    enclosing-table name, and a schema with class-local attributes would raise instead. A table
    that appears twice in the chain (re-joined below a class on another table) has its columns
    marked ambiguous in the merged row (``_merge_rows``), and a bare read of one raises. Any other
    table's bare column is not in the row: None in an ``expr``, None or a raise in a
    ``populated_from``. A declared ``joins`` entry adds no bare column; a qualified
    ``{pht.phv}`` reads every enclosing table and any other table through a synthesized join.
    """
    if not tables:
        return None
    chain = [t for i, t in enumerate(tables) if i == 0 or t != tables[i - 1]]
    if chain.count(pht) > 1:
        return (f"{pht} is re-joined below a class on another table, so its columns are "
                f"ambiguous in the merged row and a bare read of one raises")
    if pht in chain:
        return None
    return (f"{pht} is another table, not this class's or an enclosing class's, so a bare read "
            f"is not in the row: None in an expr, None or a raise in a populated_from")


def _walk_class(cls_name, cls_def, tables, depth, prefix):
    pf = cls_def.get("populated_from")
    if isinstance(pf, str) and pf:
        tables = tables + (pf,)
    slot_derivs = cls_def.get("slot_derivations")
    if not isinstance(slot_derivs, dict):
        return
    for slot_name, slot_def in slot_derivs.items():
        if not isinstance(slot_def, dict):
            continue
        path = f"{prefix}{cls_name}.{slot_name}"
        yield SlotSite(cls_name, slot_name, slot_def, tables, depth, path)
        for ncls, ncls_def in iter_nested_class_derivs(slot_def):
            if isinstance(ncls_def, dict):
                yield from _walk_class(ncls, ncls_def, tables, depth + 1, path + ">")


def walk_slot_derivations(block):
    """Yield a :class:`SlotSite` for every slot derivation in ``block``, at every depth.

    The one walker for rules that read slots: a rule that walks only the top level cannot see
    a ``Quantity`` slot, and every ``value_decimal`` / ``value_integer`` on main is nested.
    """
    if not isinstance(block, dict):
        return
    for cls_name, cls_def in iter_class_derivations(block.get("class_derivations")):
        if isinstance(cls_def, dict):
            yield from _walk_class(cls_name, cls_def, (), 0, "")


# linkml-map 0.6.1 ``ObjectTransformer._derive_slot``: the first source key that is set wins, and
# every source after it is never read. ``value`` counts when it is not None, the rest when truthy.
# ``object_derivations`` is flattened into ``class_derivations`` at spec load. Every rule that asks
# "which key does linkml-map read" uses this one table (1.11 / 1.13, 1.12 identity, visit ids).
SOURCE_KEYS: tuple[tuple[str, ...], ...] = (
    ("value",),
    ("unit_conversion",),
    ("pivot_operation",),
    ("expr",),
    ("populated_from",),
    ("sources",),
    ("class_derivations", "object_derivations"),
)
IMPLICIT_SOURCE = "same-name column"


def key_is_set(slot: dict, key: str) -> bool:
    """Whether linkml-map treats ``key`` as set on ``slot`` (its own truthiness test)."""
    if not isinstance(slot, dict) or key not in slot:
        return False
    v = slot[key]
    if key in ("value", "value_if_missing", "value_if_unmapped"):
        return v is not None
    if key == "missing_values":
        # a single sentinel, "" included, is wrapped in a list (coerce_missing_values), so set
        return v is not None and v != []
    if key in ("unit_conversion", "pivot_operation"):
        # loaded as a model object, which is truthy even when empty: `{}` is set
        return v is not None
    return bool(v)


def winning_source(slot: dict) -> str:
    """The source key linkml-map evaluates for ``slot``, or ``IMPLICIT_SOURCE`` when none is set."""
    for keys in SOURCE_KEYS:
        for key in keys:
            if key_is_set(slot, key):
                return key
    return IMPLICIT_SOURCE


def missing_values_of(slot) -> set[str]:
    """The source codes ``slot``'s ``missing_values`` nulls, as the strings linkml-map compares.

    linkml-map 0.6.1 (``SlotDerivation.coerce_missing_values``) wraps a single scalar in a
    one-item list, and ``ObjectTransformer._nullify_missing_values`` matches ``str(value)``
    against ``str()`` of each entry. So ``missing_values: 9`` nulls ``"9"``, and
    ``missing_values: "99"`` nulls ``"99"`` -- not ``"9"``. Every rule that asks which codes a
    slot nulls reads them here; iterating the raw value splits a string into characters and
    raises on a number.
    """
    mv = slot.get("missing_values") if isinstance(slot, dict) else None
    if mv is None:
        return set()
    return {str(m) for m in (mv if isinstance(mv, list) else [mv])}
