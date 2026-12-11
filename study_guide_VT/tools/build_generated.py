#!/usr/bin/env python3
"""Build study_guide_VT/_generated/ from the pinned BDC-HM schema.

    python study_guide_VT/tools/build_generated.py [--bdchm-ref REF | --bdchm-path FILE]

Writes _generated/bdchm_slots.tsv (class, slot, required, range, enum key, title, meaning, description) for the
seven study-guide classes, MeasurementObservationSet, and every non-Entity class nested inside them,
plus _generated/README.md. The ref defaults to `bdchm_ref` in manifest.tsv. check_guides.py fails
when the committed files differ from a fresh build, so never edit them by hand.

This module also holds the BDC-HM reader check_guides.py uses (stdlib + PyYAML only). The schema URL
is the one HV-Lint phase 2 reads (hv-lint/phase-2/validate_model_conformance.py BDCHM_URL_TEMPLATE);
HV-Lint resolves it with linkml-runtime, which this tool does not depend on.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path

import yaml

BDCHM_URL_TEMPLATE = (
    "https://raw.githubusercontent.com/RTIInternational/"
    "NHLBI-BDC-DMC-HM/{ref}/src/bdchm/schema/bdchm.yaml"
)
GUIDE_CLASSES = ["Condition", "DrugExposure", "MeasurementObservation", "Procedure",
                 "Demography", "Person", "SdohObservation"]
# Sets are written from MeasurementObservation concepts, so their slots are documented too.
EXTRA_CLASSES = ["MeasurementObservationSet"]
SLOTS_HEADER = ["class", "slot", "required", "range", "enum key", "title", "meaning", "description"]
GUIDES_DIR = Path(__file__).resolve().parent.parent


class Model:
    """A minimal reader for one LinkML schema file: induced slots and resolved enums."""

    def __init__(self, schema: dict):
        self.classes: dict = schema.get("classes") or {}
        self.global_slots: dict = schema.get("slots") or {}
        self.enums: dict = schema.get("enums") or {}
        self.prefixes: dict = schema.get("prefixes") or {}
        self.default_range = schema.get("default_range", "string")
        self._slot_cache: dict = {}
        self._enum_cache: dict = {}

    def ancestors(self, cls: str) -> list[str]:
        """cls and its is_a / mixin ancestors, root first."""
        out: list[str] = []
        c = self.classes.get(cls) or {}
        for parent in ([c["is_a"]] if c.get("is_a") else []) + list(c.get("mixins") or []):
            for a in self.ancestors(parent):
                if a not in out:
                    out.append(a)
        return out + [cls]

    def is_entity(self, cls: str) -> bool:
        return "Entity" in self.ancestors(cls)

    def slots(self, cls: str) -> dict[str, dict]:
        """Induced slots of cls, in schema order, with slot_usage applied."""
        if cls in self._slot_cache:
            return self._slot_cache[cls]
        out: dict[str, dict] = {}
        chain = self.ancestors(cls)
        for a in chain:
            c = self.classes.get(a) or {}
            for name in c.get("slots") or []:
                out[name] = dict(self.global_slots.get(name) or {})
            for name, spec in (c.get("attributes") or {}).items():
                out[name] = {**(self.global_slots.get(name) or {}), **(spec or {})}
        for a in chain:
            for name, usage in ((self.classes.get(a) or {}).get("slot_usage") or {}).items():
                if name in out:
                    out[name] = {**out[name], **(usage or {})}
        for spec in out.values():
            spec.setdefault("range", self.default_range)
        self._slot_cache[cls] = out
        return out

    def nested_classes(self, roots: list[str]) -> list[str]:
        """roots plus every non-Entity class reachable through class-ranged slots."""
        out = list(roots)
        i = 0
        while i < len(out):
            for spec in self.slots(out[i]).values():
                rng = spec["range"]
                if rng in self.classes and not self.is_entity(rng) and rng not in out:
                    out.append(rng)
            i += 1
        return out

    def enum(self, name: str) -> dict:
        """{'pvs': {key: pv}, 'prefixes': {lowercase prefix}} -- prefixes come from reachable_from."""
        if name in self._enum_cache:
            return self._enum_cache[name]
        e = self.enums.get(name) or {}
        info: dict = {"pvs": {}, "prefixes": set()}
        self._enum_cache[name] = info  # guards inherits cycles

        def absorb(block: dict) -> None:
            for k, pv in (block.get("permissible_values") or {}).items():
                info["pvs"][str(k)] = pv or {}
            for k in block.get("concepts") or []:
                info["pvs"].setdefault(str(k), {"meaning": k})
            src = (block.get("reachable_from") or {}).get("source_ontology")
            if src:
                info["prefixes"].add(str(src).split(":")[-1].lower())

        absorb(e)
        for inc in e.get("include") or []:
            absorb(inc or {})
        for parent in e.get("inherits") or []:
            p = self.enum(parent)
            for k, pv in p["pvs"].items():
                info["pvs"].setdefault(k, pv)
            info["prefixes"] |= p["prefixes"]
        return info

    def enum_accepts(self, name: str, code: str) -> bool:
        info = self.enum(name)
        if code in info["pvs"] or any(pv.get("meaning") == code for pv in info["pvs"].values()):
            return True
        return ":" in code and code.split(":", 1)[0].lower() in info["prefixes"]

    def resolve_path(self, cls: str, path: str) -> dict | None:
        """Resolve a dotted slot path (context.activity.activity_type) through each slot's class range."""
        spec = None
        for seg in path.split("."):
            spec = self.slots(cls).get(seg) if cls in self.classes else None
            if spec is None:
                return None
            cls = spec["range"]
        return spec


def load_model(ref: str | None = None, path: str | Path | None = None) -> Model:
    """Read BDC-HM from a local file or the pinned ref. Immutable refs (SHAs, v-tags) are cached."""
    if path:
        return Model(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
    if not ref or not re.fullmatch(r"[A-Za-z0-9._/-]+", ref):
        raise ValueError(f"invalid BDC-HM ref {ref!r}")
    cache = Path(os.environ.get("BDCHM_CACHE", Path(tempfile.gettempdir()) / "bdchm-cache"))
    cached = cache / (ref.replace("/", "_") + ".yaml")
    immutable = re.fullmatch(r"[0-9a-f]{7,40}|v\d+(\.\d+)*", ref) is not None
    if immutable and cached.exists():
        text = cached.read_text(encoding="utf-8")
    else:
        url = BDCHM_URL_TEMPLATE.format(ref=ref)
        with urllib.request.urlopen(url, timeout=60) as resp:
            text = resp.read().decode("utf-8")
        if immutable:
            cache.mkdir(parents=True, exist_ok=True)
            cached.write_text(text, encoding="utf-8")
    return Model(yaml.safe_load(text))


def read_manifest(guides: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    p = guides / "manifest.tsv"
    if p.exists():
        for line in p.read_text(encoding="utf-8-sig").splitlines()[1:]:
            parts = line.rstrip("\r").split("\t")
            if len(parts) >= 2 and parts[0]:
                out[parts[0].strip()] = parts[1].strip()
    return out


def _cell(v) -> str:
    return " ".join(str(v).split()) if v is not None else ""


def build(model: Model, ref_label: str) -> dict[str, str]:
    """Return {filename: text} for every file in _generated/ that this script owns."""
    rows = ["\t".join(SLOTS_HEADER)]
    for cls in model.nested_classes(GUIDE_CLASSES + EXTRA_CLASSES):
        for slot, spec in model.slots(cls).items():
            required = "yes" if spec.get("required") or spec.get("identifier") else "no"
            rng = spec["range"]
            rows.append("\t".join([cls, slot, required, rng, "", "", "", _cell(spec.get("description"))]))
            if rng in model.enums:
                for key, pv in model.enum(rng)["pvs"].items():
                    rows.append("\t".join([cls, slot, "", rng, key, _cell(pv.get("title")),
                                           _cell(pv.get("meaning")), _cell(pv.get("description"))]))
    readme = (
        "# _generated -- do not edit\n\n"
        f"Generated from BDC-HM `{ref_label}` (the pinned `bdchm_ref` in manifest.tsv unless built with\n"
        "`--bdchm-ref`). Rebuild with `python study_guide_VT/tools/build_generated.py`;\n"
        "`tools/check_guides.py` fails when\n"
        "`bdchm_slots.tsv` or this README differs from a fresh build.\n\n"
        "- `bdchm_slots.tsv` -- every slot of the study-guide classes and the classes nested in them:\n"
        "  one slot row (`required`, `range`, the slot's `description`), then one row per permissible\n"
        "  value of an enum range (`enum key`, `title`, `meaning`, the value's `description`). Enums open\n"
        "  over an ontology (`reachable_from`) list no values. Answers a BDC-HM enum defines are read\n"
        "  from here, never copied into `Codes.tsv`.\n"
        "- Ontology-backed enums (MONDO, HP and the other `reachable_from` enums) are checked by CURIE\n"
        "  prefix only: `check_guides.py` accepts any code with the enum's source prefix, without checking\n"
        "  that it lies in the enum's subtree.\n"
        "- Conformance gaps are not stored here: `check_guides.py --gaps-out <file outside study_guide_VT>`\n"
        "  lists the guide codes that are not a permissible value of their slot's range at the pinned ref\n"
        "  (WARN; CI attaches the file to each run).\n"
    )
    return {"bdchm_slots.tsv": "\n".join(rows) + "\n", "README.md": readme}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--bdchm-ref", help="BDC-HM git ref (default: manifest.tsv bdchm_ref)")
    src.add_argument("--bdchm-path", help="local bdchm.yaml instead of fetching the ref")
    ap.add_argument("--guides", type=Path, default=GUIDES_DIR, help="study guide directory")
    args = ap.parse_args(argv)
    # --bdchm-path is taken to be a local copy of the pinned ref, as check_guides.py takes it.
    ref = args.bdchm_ref or read_manifest(args.guides).get("bdchm_ref", "")
    model = load_model(ref, args.bdchm_path)
    out = args.guides / "_generated"
    out.mkdir(exist_ok=True)
    for name, text in build(model, ref).items():
        (out / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {out / name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
