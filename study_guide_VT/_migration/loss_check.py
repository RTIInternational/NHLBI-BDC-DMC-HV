"""Loss check for the v1 -> v2 study-guide migration.

For every v1 file and column in scope (the seven Concepts files and MeasurementObservation
Variables.tsv), counts the non-empty cells and proves each one landed: every fragment recorded in
_migration/cell_ledger.tsv is checked against the actual v2 cell it names, and the fragments of a
cell must together cover the whole v1 text (only separators and punctuation may remain).
Writes _migration/loss_check.md and exits 1 on any unexplained loss.

Usage (from the HV repo root):
  python study_guide_VT/_migration/loss_check.py [--v1-rev a5b70b39 | --v1-dir DIR]

Dispositions in the ledger:
  verbatim         the v2 cell equals the whole v1 cell (fragment left blank in the ledger)
  fragment         the v2 cell contains this part of the v1 cell
  fragment_cleaned this part of the v1 cell, with cohort names removed (dest_value), is in the v2 cell
  structured       this part of the v1 cell is expressed by a structured v2 cell holding dest_value
  cohort_fragment  this part is in _migration/cohort_fragments.tsv for the prose pass
  generated        this part is a BDC-HM fact in _generated/bdchm_slots.tsv: dest_key is
                   class|slot|enum key and dest_value the value's title (checked against the file)
  dropped          deliberately not carried; reason given and listed in the report
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from migrate import CLASSES, DEFAULT_REV, GUIDE_DIR, MIG_DIR, VARIABLES_FILE, V1Source, read_tsv_text  # noqa: E402

KEY_COLS = {
    "Codes.tsv": ("concept_id", "curie"),
    "Conversions.tsv": ("concept_id", "from_unit"),
}
RESIDUE_OK = re.compile(r"^[\s;,.()]*$")


def load_v2(fname: str) -> dict[str, dict[str, str]]:
    path = GUIDE_DIR / fname
    _, rows = read_tsv_text(path.read_text(encoding="utf-8"), fname)
    if fname in KEY_COLS:
        a, b = KEY_COLS[fname]
        return {f"{r[a]}@{r[b]}": r for r in rows}
    return {r["concept_id"]: r for r in rows}


def load_generated_slots() -> dict[str, dict[str, str]]:
    """_generated/bdchm_slots.tsv enum-value rows keyed class|slot|enum key."""
    text = (GUIDE_DIR / "_generated" / "bdchm_slots.tsv").read_text(encoding="utf-8")
    _, rows = read_tsv_text(text, "bdchm_slots.tsv")
    return {f"{r['class']}|{r['slot']}|{r['enum key']}": r for r in rows if r["enum key"]}


def collapse(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--v1-rev", default=DEFAULT_REV)
    g.add_argument("--v1-dir", type=Path)
    args = ap.parse_args(argv)
    v1 = V1Source(None if args.v1_dir else args.v1_rev, args.v1_dir)

    _, ledger_rows = read_tsv_text((MIG_DIR / "cell_ledger.tsv").read_text(encoding="utf-8"),
                                   "cell_ledger.tsv")
    _, frag_rows = read_tsv_text((MIG_DIR / "cohort_fragments.tsv").read_text(encoding="utf-8"),
                                 "cohort_fragments.tsv")
    fragments = {(r["v1_file"], r["concept"], r["column"], r["text"]) for r in frag_rows}
    ledger = defaultdict(list)
    for e in ledger_rows:
        ledger[(e["v1_file"], e["v1_key"], e["v1_column"])].append(e)

    v2_cache: dict[str, dict] = {}

    def v2(fname):
        if fname not in v2_cache:
            v2_cache[fname] = load_v2(fname)
        return v2_cache[fname]

    files = [f"{c} Concepts.tsv" for c in CLASSES] + [VARIABLES_FILE]
    counts: dict[tuple[str, str], Counter] = defaultdict(Counter)
    nonempty: Counter = Counter()
    losses: list[str] = []
    drops: list[tuple[str, str, str, str, str]] = []
    used_ledger = set()

    for fname in files:
        header, rows = v1.read(fname)
        for r in rows:
            key = r["Concept"] if fname != VARIABLES_FILE else f"{r['Concept']}@{r['CURIE']}"
            for col in header:
                cell = r[col]
                if not cell:
                    continue
                nonempty[(fname, col)] += 1
                entries = ledger.get((fname, key, col), [])
                used_ledger.add((fname, key, col))
                if not entries:
                    losses.append(f"{fname} | {key} | {col}: no ledger entry for {cell[:80]!r}")
                    continue
                for e in entries:
                    frag, disp = e["v1_fragment"], e["disposition"]
                    if disp == "verbatim":
                        frag = e["v1_fragment"] = cell
                    if frag not in cell:
                        losses.append(f"{fname} | {key} | {col}: fragment not in v1 cell: {frag[:80]!r}")
                        continue
                    where = f"{e['dest_file']}:{e['dest_column']}" if e["dest_file"] else "dropped"
                    counts[(fname, col)][f"{disp} -> {where}"] += 1
                    if disp == "dropped":
                        if not e["reason"]:
                            losses.append(f"{fname} | {key} | {col}: dropped without reason")
                        drops.append((fname, key, col, frag, e["reason"]))
                        continue
                    if disp == "cohort_fragment":
                        if (fname, r["Concept"], col, frag) not in fragments:
                            losses.append(f"{fname} | {key} | {col}: cohort fragment missing")
                        continue
                    if disp == "generated":
                        g = v2_cache.setdefault("_generated", load_generated_slots()).get(e["dest_key"])
                        if g is None or g.get(e["dest_column"]) != e["dest_value"]:
                            losses.append(f"{fname} | {key} | {col}: {e['dest_key']} "
                                          f"{e['dest_column']}={e['dest_value']!r} not in {e['dest_file']}")
                        continue
                    row = v2(e["dest_file"]).get(e["dest_key"])
                    if row is None:
                        losses.append(f"{fname} | {key} | {col}: no v2 row {e['dest_file']} {e['dest_key']}")
                        continue
                    val = row.get(e["dest_column"])
                    if val is None:
                        losses.append(f"{fname} | {key} | {col}: no v2 column {e['dest_column']}")
                    elif disp == "verbatim" and val != frag:
                        losses.append(f"{fname} | {key} | {col}: v2 {e['dest_column']} differs from v1")
                    elif disp == "fragment" and frag not in val:
                        losses.append(f"{fname} | {key} | {col}: {frag[:60]!r} not in v2 {e['dest_column']}")
                    elif disp == "fragment" and e["dest_column"] == "synonyms" and \
                            not set(frag.split("; ")) <= set(val.split("; ")):
                        losses.append(f"{fname} | {key} | {col}: {frag[:60]!r} is not a whole synonym in v2")
                    elif disp == "fragment_cleaned" and e["dest_value"] not in val:
                        losses.append(f"{fname} | {key} | {col}: cleaned text not in v2 {e['dest_column']}")
                    elif disp == "structured" and val != e["dest_value"]:
                        losses.append(f"{fname} | {key} | {col}: v2 {e['dest_column']}={val!r}, "
                                      f"expected {e['dest_value']!r}")
                # Coverage: the fragments must account for the whole cell.
                residue = cell
                first = [e for e in entries if e["disposition"] in ("cohort_fragment", "dropped", "fragment_cleaned")]
                rest = [e for e in entries if e not in first]
                for e in sorted(first, key=lambda e: -len(e["v1_fragment"])):
                    residue = residue.replace(e["v1_fragment"], " ", 1)
                residue = collapse(residue)
                for e in sorted(rest, key=lambda e: -len(e["v1_fragment"])):
                    residue = residue.replace(collapse(e["v1_fragment"]), " ", 1)
                if not RESIDUE_OK.match(residue):
                    losses.append(f"{fname} | {key} | {col}: text not carried: {residue.strip()[:120]!r}")

    stray = set(ledger) - used_ledger
    for s in sorted(stray):
        losses.append(f"ledger entry for a v1 cell that is empty or absent: {s}")

    out = ["# Study guide v1 -> v2 loss check", "",
           f"v1 source: {v1.describe()}. Scope: the seven `<Class> Concepts.tsv` files and "
           f"`{VARIABLES_FILE}`, as written by `migrate.py` (run before `apply_prose.py`, which then "
           "rewrites cohort-named prose). Metadata, readMe and the rewritten prose are accounted for "
           "sentence by sentence in `sentence_ledger.tsv`.", "",
           "Generated by `_migration/loss_check.py`; do not edit by hand.", "",
           f"**Result: {'PASS' if not losses else 'FAIL'}** -- "
           f"{sum(nonempty.values())} non-empty v1 cells, {len(losses)} unexplained losses, "
           f"{len(drops)} explained drops.", "",
           "## Where each v1 column landed", "",
           "| v1 file | v1 column | non-empty cells | landed (fragments: disposition -> v2 file:column) |",
           "|---|---|---:|---|"]
    for fname in files:
        header, _ = v1.read(fname)
        for col in header:
            n = nonempty[(fname, col)]
            dest = "; ".join(f"{k} x{v}" for k, v in sorted(counts[(fname, col)].items())) or "-"
            out.append(f"| {fname} | {col} | {n} | {dest} |")
    out += ["", "## Unexplained losses", ""]
    out += [f"- {l}" for l in losses] or ["None."]
    out += ["", "## Explained drops", "", "| v1 file | row | column | text | reason |", "|---|---|---|---|---|"]
    for d in drops:
        out.append("| " + " | ".join(x.replace("|", "/") for x in d) + " |")
    (MIG_DIR / "loss_check.md").write_bytes(("\n".join(out) + "\n").encode("utf-8"))
    print(f"{sum(nonempty.values())} non-empty v1 cells; {len(losses)} unexplained losses; "
          f"{len(drops)} explained drops")
    for l in losses[:40]:
        print("  LOSS", l)
    return 1 if losses else 0


if __name__ == "__main__":
    sys.exit(main())
