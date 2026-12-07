"""Shared parsing of nested class_derivations for HV-Lint phases.

A nested class derivation list item can take three shapes:

    - name: Quantity        ->  ("Quantity", {"name": "Quantity", ...})
    - Quantity: {...}       ->  ("Quantity", {...})
    - Quantity:             ->  ("Quantity", {})     # null body

The last one is legal YAML that parses as ``{"Quantity": None}``; callers
expect a mapping, so it is coerced to ``{}``.

Anything else -- a non-dict item, or a mapping with several keys and no
``name`` -- is *unrecognized*. ``classify_derivation_item`` reports those as
a ``None`` class name so callers can emit a structural finding instead of
skipping in silence.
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
        return cls_name, spec if isinstance(spec, dict) else {}
    return None, cd


def iter_nested_class_derivs(slot_def):
    """Yield ``(class_name, class_spec)`` for a slot's nested class derivations.

    Handles list-based class_derivations in both ``- name: X`` and dict-keyed
    ``- X: {...}`` form, plus legacy object_derivations. Unrecognized items are
    skipped -- use ``classify_derivation_item`` directly to report them.
    """
    slot_def = slot_def or {}
    for cd in slot_def.get("class_derivations") or []:
        cls_name, spec = classify_derivation_item(cd)
        if cls_name is not None:
            yield cls_name, spec
    for od in slot_def.get("object_derivations") or []:
        inner = (od or {}).get("class_derivations") if isinstance(od, dict) else None
        yield from iter_class_derivations(inner)


def iter_class_derivations(class_derivs):
    """Yield ``(class_name, class_spec)`` for a ``class_derivations`` value in any form linkml-map
    loads: a mapping ``{Class: spec}``, or a list of items in the forms
    :func:`classify_derivation_item` reads. Unrecognized items are skipped here; a rule that must
    report them calls ``classify_derivation_item`` itself."""
    if isinstance(class_derivs, dict):
        for name, spec in class_derivs.items():
            yield name, spec if isinstance(spec, dict) else {}
    elif isinstance(class_derivs, list):
        for cd in class_derivs:
            name, spec = classify_derivation_item(cd)
            if name is not None:
                yield name, spec


class SlotSite:
    """One slot derivation at any nesting depth, with the tables that enclose it.

    ``tables`` lists the ``populated_from`` of the block's class and of every nested class
    derivation down to this slot, outermost first. linkml-map synthesizes a join for a nested
    derivation whose ``populated_from`` names a table, so a bare ``{phv}`` resolves when its table
    is any of these.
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
        # a single sentinel is accepted and wrapped in a list, so a bare 0 is set
        return v is not None and v != "" and v != []
    return bool(v)


def winning_source(slot: dict) -> str:
    """The source key linkml-map evaluates for ``slot``, or ``IMPLICIT_SOURCE`` when none is set."""
    for keys in SOURCE_KEYS:
        for key in keys:
            if key_is_set(slot, key):
                return key
    return IMPLICIT_SOURCE
