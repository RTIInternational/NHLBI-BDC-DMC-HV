"""Stage 2 of the v2 migration: merge the prose-split outputs into Rules.tsv and Cohort Rules.tsv.

Run after migrate.py:  python study_guide_VT/_migration/apply_prose.py
Inputs:  _migration/prose/<group>_{rules,cohort_rules,concept_patches,ledger}.tsv and X_readMe_v2.md
Outputs: Rules.tsv, Cohort Rules.tsv, patched Concepts/Conversions cells, readMe.md (orientation only),
         _migration/sentence_ledger.tsv; the v1 Metadata files and v1 readMe move to _migration/v1_archive/.
Refuses (exit 1) on a duplicate rule_id, a patch whose target is missing or ambiguous, an unknown cited rule_id,
or a ledger key that names no Cohort Rules row.
"""
import csv
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

GUIDE = Path(__file__).resolve().parent.parent
PROSE = GUIDE / "_migration" / "prose"
ARCHIVE = GUIDE / "_migration" / "v1_archive"
RULES_COLS = ["rule_id", "kind", "class", "slot", "value", "applies_to", "rule", "enforced_by", "ruling"]
COHORT_COLS = ["cohort", "dbgap_version", "rule_id", "applies_to", "variables", "rule", "source"]
KIND_ORDER = {"principle": 0, "slot": 1, "value": 2}
GROUPS = ["X", "C", "M", "D"]
# Principles are listed by topic in this order (a topic is the first word after P-; the bare P-<TOPIC>
# leads its topic). A topic not listed sorts after these, alphabetically.
PRINCIPLE_TOPICS = ["MISSING", "YESNO", "STATUS", "INTERVAL", "NARROWER", "PROVENANCE", "AGE", "RELATIVE",
                    "VISITS", "IDS", "UNUSED", "OUTPUT", "MATCH", "CODES", "ENUMS", "SPECIMEN", "SETS",
                    "CONVERSION", "COMBINATION", "COD"]
V1_SOURCE = "v1 (HV a5b70b39): "


def natural(text):
    """Sort key that orders embedded numbers by value (-2 before -10)."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", text)]


def rule_order(r):
    rid = r["rule_id"].strip()
    if r["kind"].strip() == "principle":
        topic = rid[2:].split("-")[0]
        i = PRINCIPLE_TOPICS.index(topic) if topic in PRINCIPLE_TOPICS else len(PRINCIPLE_TOPICS)
        return (0, i, topic, rid != f"P-{topic}", natural(rid))
    return (KIND_ORDER.get(r["kind"].strip(), 9), 0, r["class"], r["slot"], r["value"], natural(rid))


def split_top(text):
    """Split on '; ' outside parentheses."""
    parts, depth, cur = [], 0, ""
    for i, ch in enumerate(text):
        depth += ch == "("
        depth -= ch == ")"
        if ch == ";" and depth == 0 and text[i + 1:i + 2] == " ":
            parts.append(cur)
            cur = ""
            continue
        cur += ch
    return [p.strip() for p in parts + [cur] if p.strip()]


def v1_source(source, concept_files):
    """Name a v1 location the same way everywhere: 'v1 (HV a5b70b39): <file> <row> <column>; ...'."""
    if not source.strip() or source.startswith(V1_SOURCE) or source.startswith("HV production"):
        return source
    out, cls = [], ""
    for seg in split_top(source):
        m = re.fullmatch(r"cohort_fragments\.tsv \(v1 (.*)\)", seg)
        seg = m.group(1) if m else re.sub(r"^v1 ", "", seg)
        word = seg.split(" ")[0]
        if word in concept_files:
            seg = f"{concept_files[word]} {seg}"
        elif word == "Metadata" and cls:
            seg = f"{cls} Metadata.tsv{seg[len('Metadata'):]}"
        elif word == "readMe":
            seg = "readMe.md" + seg[len("readMe"):]
        seg = re.sub(r"^(\w+) (Metadata|Concepts)(?!\.tsv)\b", r"\1 \2.tsv", seg)
        named = re.match(r"^(\w+) (?:Metadata|Concepts)\.tsv", seg)
        cls = named.group(1) if named else cls
        out.append(seg)
    return V1_SOURCE + "; ".join(out)


def read(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE))


def write(path, cols, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write("\t".join(cols) + "\n")
        for r in rows:
            fh.write("\t".join((r.get(c) or "").strip() for c in cols) + "\n")


def main():
    errors = []
    rules, cohort, patches, ledger = [], [], [], []
    for g in GROUPS:
        for name, bucket in (("rules", rules), ("cohort_rules", cohort), ("concept_patches", patches), ("ledger", ledger)):
            p = PROSE / f"{g}_{name}.tsv"
            if p.exists():
                for r in read(p):
                    r["_group"] = g
                    bucket.append(r)
            elif name in ("rules", "ledger"):
                errors.append(f"missing {p.name}")

    seen = {}
    for r in rules:
        rid = r["rule_id"].strip()
        if rid in seen:
            errors.append(f"duplicate rule_id {rid} ({seen[rid]} and {r['_group']})")
        seen[rid] = r["_group"]
    ids = set(seen)
    cited = re.compile(r"\b(P-[A-Z0-9-]+|(?:CND|DRG|PRC|MO|DEM|PER|SDOH)-[A-Za-z0-9_.-]+)")
    for r in rules + cohort:
        for ref in cited.findall(r.get("rule", "") or ""):
            ref = ref.rstrip(".-")
            if ref not in ids:
                errors.append(f"{r.get('rule_id') or r.get('cohort')}: cites unknown rule {ref}")
    for r in cohort:
        if r["rule_id"].strip() and r["rule_id"].strip() not in ids:
            errors.append(f"cohort rule {r['cohort']} cites unknown rule_id {r['rule_id']}")
    new_principles = sorted(i for i in ids if i.startswith("P-NEW-"))
    # Ledger keys of Cohort Rules rows are COHORT:<rule_id, or concept_id for a concept-level note>[:n],
    # n counting that cohort's rows under the key in Cohort Rules.tsv order; each must name a row.
    keyed = defaultdict(int)
    for r in cohort:
        keyed[(r["cohort"], r["rule_id"].strip() or r["applies_to"].split(";")[0])] += 1
    for r in ledger:
        if r["destination"] != "Cohort Rules":
            continue
        for key in r["dest_key"].split(";"):
            c, _, rest = key.partition(":")
            k, _, n = rest.partition(":")
            count = keyed.get((c, k), 0)
            if not count or (count > 1) != bool(n) or (n and not (n.isdigit() and 1 <= int(n) <= count)):
                errors.append(f"ledger {r['_group']} {r['v1_row_key']}: Cohort Rules key {key!r} names no row "
                              f"({count} rows under {c}:{k})")

    # concept / conversion patches
    for p in patches:
        f = GUIDE / p["file"].strip()
        if not f.exists():
            errors.append(f"patch target file missing: {p['file']}")
            continue
        rows = read(f)
        cols = list(rows[0].keys()) if rows else []
        hits = [r for r in rows if r.get("concept_id") == p["concept_id"].strip()]
        col = p["column"].strip()
        if col not in cols or len(hits) != 1:
            errors.append(f"patch {p['file']}:{p['concept_id']}:{col} -> {len(hits)} rows / column ok={col in cols}")
            continue
        hits[0][col] = p["new_value"]
        write(f, cols, rows)

    if errors:
        print("\n".join(errors))
        sys.exit(1)

    rules.sort(key=rule_order)
    # "HV #842" records where v1 carried the rule, not where it was decided.
    for r in rules:
        r["ruling"] = re.sub(r"^HV #842\b", "v1 (HV #842)", r["ruling"].strip())
    concept_files = {}
    for f in sorted(GUIDE.glob("* Concepts.tsv")):
        for r in read(f):
            concept_files[r["concept_id"]] = f.name
    for r in cohort:
        r["source"] = v1_source(r["source"].strip(), concept_files)
    write(GUIDE / "Rules.tsv", RULES_COLS, rules)
    cohort.sort(key=lambda r: (r["cohort"], r["rule_id"], r["applies_to"], r["variables"]))
    write(GUIDE / "Cohort Rules.tsv", COHORT_COLS, cohort)
    write(GUIDE / "_migration" / "sentence_ledger.tsv",
          ["group", "v1_file", "v1_row_key", "sentence", "destination", "dest_key"],
          [dict(r, group=r["_group"]) for r in ledger])

    ARCHIVE.mkdir(exist_ok=True)
    for f in list(GUIDE.glob("* Metadata.tsv")):
        shutil.move(str(f), ARCHIVE / f.name)
    if (PROSE / "X_readMe_v2.md").exists():
        if not (ARCHIVE / "readMe_v1.md").exists():
            shutil.move(str(GUIDE / "readMe.md"), ARCHIVE / "readMe_v1.md")
        shutil.copy(PROSE / "X_readMe_v2.md", GUIDE / "readMe.md")
    print(f"Rules {len(rules)}, Cohort Rules {len(cohort)}, patches {len(patches)}, ledger {len(ledger)}; "
          f"P-NEW proposals: {new_principles or 'none'}")


if __name__ == "__main__":
    main()
