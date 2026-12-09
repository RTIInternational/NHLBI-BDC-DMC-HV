"""Lead's adjudication fixes to the prose-split outputs, applied before apply_prose.py. Idempotent.

Runs only inside run_migration.py, on the Concepts files exactly as migrate.py wrote them: edit_cell
refuses an edit whose old text is not in that v1 cell.
"""
import csv
import sys
from pathlib import Path

P = Path(__file__).resolve().parent / "prose"


def strict_rows(path):
    """Rows of a prose TSV; a row with more cells than the header (a stray tab) is refused, never truncated."""
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE))
    for i, r in enumerate(rows, start=2):
        if None in r or None in r.values():
            raise SystemExit(f"{path.name}:{i}: cell count differs from the header (stray or missing tab)")
    return rows


def rw(name, fn):
    path = P / name
    rows = strict_rows(path)
    cols = list(rows[0].keys())
    rows = [r for r in (fn(r) for r in rows) if r is not None]
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write("\t".join(cols) + "\n")
        for r in rows:
            fh.write("\t".join(r[c] or "" for c in cols) + "\n")


# 1. One home for the interval cohort facts: Condition's rows cite the principle; Procedure's JHS copies are duplicates.
rw("C_cohort_rules.tsv", lambda r: dict(r, rule_id="P-INTERVAL") if r["rule_id"] == "CND-condition_status-8" else r)
rw("D_cohort_rules.tsv", lambda r: None if (r["cohort"] == "JHS" and r["rule_id"] == "P-INTERVAL") else r)


# 2. Rulings and a v1 typo.
def c_rules(r):
    if r["rule_id"] in ("CND-condition_status-3", "CND-condition_status-HISTORICAL"):
        r["ruling"] = "Anne #888/#889 (2026-10-09)"
    r["rule"] = r["rule"].replace("clinican", "clinician")
    return r


rw("C_rules.tsv", c_rules)

# 3. v1 inconsistency: R03AL names an inhaled-steroid record only for a triple inhaler (as the R03AL concept row says).
OLD = "(the ATC:R03AK and ATC:R03AL rows name a Glucocorticoids, inhalants ATC:R03BA record; the ATC:R03AL row also names"
NEW = ("(the ATC:R03AK row names a Glucocorticoids, inhalants ATC:R03BA record, and the ATC:R03AL row names one only for a "
       "triple inhaler that also contains an inhaled corticosteroid; the ATC:R03AL row also names")
rw("D_rules.tsv", lambda r: dict(r, rule=r["rule"].replace(OLD, NEW)))
print("merge fixes applied")

# 4. Context value rules: FASTING and BRONCHODILATOR_MEDICATION_USE are ActivityType keys on Context.activity.activity_type.
rw("M_rules.tsv", lambda r: dict(r, slot="context.activity.activity_type") if (r["slot"] == "context" and r["value"]) else r)
print("context value rules re-anchored")


# ---------------------------------------------------------------------------------------------
# Round 1 (lead-approved fix list fix-v2-r1). Every operation is keyed, so a re-run is a no-op.
# ---------------------------------------------------------------------------------------------
import re  # noqa: E402

GUIDE = P.parent.parent
GROUP_OF_CLASS = {"Condition": "C", "MeasurementObservation": "M", "DrugExposure": "D", "Procedure": "D",
                  "Demography": "X", "Person": "X", "SdohObservation": "X"}


def read(name):
    return strict_rows(P / name)


def write(name, rows, cols):
    with open(P / name, "w", encoding="utf-8", newline="") as fh:
        fh.write("\t".join(cols) + "\n")
        for r in rows:
            fh.write("\t".join(r.get(c) or "" for c in cols) + "\n")


def cols_of(name):
    with open(P / name, encoding="utf-8", newline="") as fh:
        return fh.readline().rstrip("\r\n").split("\t")


def set_rule(group, rule_id, **fields):
    """Set fields of an existing rule, or add the rule when `kind` is given and it is absent."""
    name = f"{group}_rules.tsv"
    rows, cols = read(name), cols_of(name)
    hit = [r for r in rows if r["rule_id"] == rule_id]
    if not hit:
        assert "kind" in fields, f"no rule {rule_id} in {name}"
        rows.append({c: "" for c in cols} | {"rule_id": rule_id} | fields)
    else:
        hit[0].update(fields)
    write(name, rows, cols)


def concept_cell(file, cid, col):
    """The cell as migrate.py wrote it (v1 text)."""
    with open(GUIDE / file, encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE):
            if r["concept_id"] == cid:
                return r[col]
    raise SystemExit(f"{file}: no concept {cid}")


_REPLAYED: dict = {}


def edit_cell(file, cid, col, edits, why=None):
    """Apply (old, new) substring edits to a Concepts cell through its concept patch (one patch per
    cell; an existing patch in any group is edited in place, else the class's group gets one).
    `why` = (destination, dest_key) is recorded in that group's ledger for each replaced fragment."""
    target = None
    for g in ("X", "C", "M", "D"):
        name = f"{g}_concept_patches.tsv"
        for r in read(name):
            if (r["file"], r["concept_id"], r["column"]) == (file, cid, col):
                target = (name, r["new_value"])
    if target is None:
        cls = file[: -len(" Concepts.tsv")]
        target = (f"{GROUP_OF_CLASS[cls]}_concept_patches.tsv", None)
    name, value = target
    # `replayed` is the v1 cell with this run's earlier edits applied, so an edit may act on text an
    # earlier edit wrote; an old text found in neither it nor the v1 cell is a typo and is refused.
    original = concept_cell(file, cid, col)
    replayed = _REPLAYED.setdefault((file, cid, col), original)
    value = original if value is None else value
    for old, new in edits:
        if old not in original and old not in replayed:
            raise SystemExit(f"edit_cell {cid}.{col}: {old[:60]!r} is not in the v1 cell")
        replayed = replayed.replace(old, new)
        value = value.replace(old, new)
    _REPLAYED[(file, cid, col)] = replayed
    rows, cols = read(name), cols_of(name)
    hit = [r for r in rows if (r["file"], r["concept_id"], r["column"]) == (file, cid, col)]
    if hit:
        hit[0]["new_value"] = value
    else:
        rows.append({"file": file, "concept_id": cid, "column": col, "new_value": value})
    write(name, rows, cols)
    if why:
        for old, new in edits:
            ledger(name[0], file, cid, old.strip(), why[0], why[1] if new.strip() == "" else f"{why[1]}; now: {new.strip()}")


def ledger(group, v1_file, row_key, sentence, destination, dest_key):
    """Point the ledger row for this v1 sentence at a destination (added when absent)."""
    name = f"{group}_ledger.tsv"
    rows, cols = read(name), cols_of(name)
    hit = [r for r in rows if (r["v1_file"], r["v1_row_key"], r["sentence"]) == (v1_file, row_key, sentence)]
    for r in hit:
        r["destination"], r["dest_key"] = destination, dest_key
    if not hit:
        rows.append({"v1_file": v1_file, "v1_row_key": row_key, "sentence": sentence,
                     "destination": destination, "dest_key": dest_key})
    write(name, rows, cols)


def ledger_rekey(group, match, new_key, destination=None):
    """Re-key every ledger row whose dest_key equals `match`."""
    name = f"{group}_ledger.tsv"
    rows, cols = read(name), cols_of(name)
    for r in rows:
        if r["dest_key"] == match:
            r["dest_key"] = new_key
            if destination:
                r["destination"] = destination
    write(name, rows, cols)


def ledger_point_rows(group, v1_file, row_key, prefix, destination, dest_key):
    """Point every ledger row of (v1_file, row_key) whose sentence starts with `prefix`."""
    name = f"{group}_ledger.tsv"
    rows, cols = read(name), cols_of(name)
    hit = [r for r in rows if r["v1_file"] == v1_file and r["v1_row_key"] == row_key
           and r["sentence"].startswith(prefix)]
    assert hit, (group, row_key, prefix)
    for r in hit:
        r["destination"], r["dest_key"] = destination, dest_key
    write(name, rows, cols)


# Fix 1. JHS interval clauses: one Cohort Rules row for both Condition and Procedure status.
def fix1(r):
    if r["cohort"] == "JHS" and r["rule_id"] == "P-INTERVAL":
        r["applies_to"] = "Condition.condition_status;Procedure.procedure_status"
        r["source"] = "v1 Condition Metadata.tsv condition_status rule 8; v1 Procedure Metadata.tsv procedure_status"
    return r


rw("C_cohort_rules.tsv", fix1)
for k in ("JHS:P-INTERVAL:25", "JHS:P-INTERVAL:26", "JHS:P-INTERVAL:27"):
    ledger_rekey("D", k, "JHS:P-INTERVAL")

# Fix 15 (with fix 7's WHI merge). Stale Cohort Rules dest_keys.
for cohort in ("JHS", "ARIC", "CHS"):
    ledger_rekey("C", f"{cohort}/CND-condition_status-8/Condition.condition_status",
                 f"{cohort}/P-INTERVAL/Condition.condition_status")
ledger_rekey("C", "JHS/P-INTERVAL/Condition.condition_status",
             "JHS/P-INTERVAL/Condition.condition_status;Procedure.procedure_status")
ledger_rekey("C", "WHI/CND-age_at_condition_start-2/Condition.age_at_condition_start", "WHI/P-AGE")
ledger_rekey("D", "WHI:PRC-age_at_procedure:AGE;F2DAYS", "WHI:P-AGE")
# The WHI age clause appeared three times (Person age_at_death, Procedure age_at_procedure, Condition
# age_at_condition_start); one P-AGE row now names all three slots.
rw("C_cohort_rules.tsv", lambda r: None if (r["cohort"] == "WHI" and r["rule_id"] == "CND-age_at_condition_start-2") else r)
rw("D_cohort_rules.tsv", lambda r: None if (r["cohort"] == "WHI" and r["rule_id"] == "PRC-age_at_procedure") else r)


def whi_age(r):
    if r["cohort"] == "WHI" and r["rule_id"] == "P-AGE":
        r["applies_to"] = "Condition.age_at_condition_start;Person.age_at_death;Procedure.age_at_procedure"
        r["source"] = ("Person Metadata age_at_death; Procedure Metadata age_at_procedure; "
                       "v1 Condition Metadata.tsv age_at_condition_start")
    return r


rw("X_cohort_rules.tsv", whi_age)

# Fix 3. Status-class and relative rules.
set_rule("C", "CND-condition_status-2", applies_to="status_class=episodic;status_class=unclassified", rule=(
    "Ever-had yes + still-have no -> HISTORICAL for reversible conditions (asthma, pneumonia, DVT). Concepts "
    "whose status_class is episodic follow this rule. A concept whose status_class is unclassified is not yet "
    "classified; follow the other condition_status rules. A label that says 'history of X' means ever-had, "
    "not HISTORICAL (see P-STATUS)."))
for n in (1, 2, 3):
    set_rule("C", f"CND-relationship_to_participant-{n}", applies_to="*")

# Fix 4.
set_rule("X", "DEM-ethnicity-6", rule=(
    "When the codebook documents that a combined race/ethnicity variable gives every Hispanic participant "
    "its Hispanic code (recorded in Cohort Rules under this rule), its other race codes are "
    "NOT_HISPANIC_OR_LATINO."))

# Fix 5. One principle for the slots no concept has a source variable for.
set_rule("X", "P-UNUSED-SLOTS", kind="principle", **{"class": "*"}, slot="*", value="", applies_to="*", rule=(
    "Leave identity, refills, related_questionnaire_item and Procedure quantity empty: no concept in these "
    "guides has a source variable for them."), enforced_by="judgment", ruling="HV #842")
for g, f, key, sentence in [
        ("X", "Demography Metadata.tsv", "identity", "Not used by any concept in this guide."),
        ("X", "Demography Metadata.tsv", "identity", "Leave empty."),
        ("X", "SdohObservation Metadata.tsv", "related_questionnaire_item", "No concept in this guide uses it; leave empty."),
        ("C", "Condition Metadata.tsv", "identity [description]", "Not used by any concept in this guide."),
        ("C", "Condition Metadata.tsv", "identity [description]", "Leave empty."),
        ("D", "DrugExposure Metadata.tsv", "refills", "Leave empty; no source variable for these concepts carries it."),
        ("D", "DrugExposure Metadata.tsv", "identity", "Leave it empty for these concepts."),
        ("D", "Procedure Metadata.tsv", "identity", "Not used by any concept in this guide."),
        ("D", "Procedure Metadata.tsv", "identity", "Leave empty."),
        ("D", "Procedure Metadata.tsv", "quantity", "Not used by the current Procedure concepts; leave empty.")]:
    rows = [r for r in read(f"{g}_ledger.tsv") if (r["v1_file"], r["v1_row_key"], r["sentence"]) == (f, key, sentence)]
    assert rows, (g, key, sentence)
    ledger(g, f, key, sentence, "Rules", "P-UNUSED-SLOTS")

# Fix 6.
set_rule("D", "DRG-drug_concept-2", rule=(
    "BDC-HM declares RxNorm codes with the prefix rxnorm; the guides write RxCUI, so drug codes are reported "
    "as BDC-HM gaps (W-HMGAP) until the prefix is aligned (a curator and BDC-HM decision). ATC, VANDF and NDFRT codes "
    "are outside the enum."))

# Fix 7. Class rules that restate a principle become citations; class-specific content stays.
set_rule("M", "MO-observation_type-3", rule=(
    "A variable that names a specimen the concept has no code for follows P-SPECIMEN-FALLBACK; a specimen "
    "rule on a concept row (for example a '- fasting' concept naming plasma) takes precedence."))
set_rule("C", "CND-condition_status-3", applies_to="myocardial_infarction;stroke;transient_ischemic_attack",
         rule="MI and stroke are status_class=permanent; a pure TIA is episodic (see P-STATUS).")
set_rule("C", "CND-condition_status-5", rule="Missing codes write no row: see P-MISSING and P-MISSING-LABEL.")
set_rule("C", "CND-condition_status-6", rule="Refused, don't know and asked-but-unanswered values: see P-MISSING-UNKNOWN.")
set_rule("C", "CND-condition_status-7", rule=(
    "Narrower items (see P-NARROWER) include hard CVD or CHD items. On a per-event review form (one row per "
    "hospitalisation or event), Yes is PRESENT and codes the codebook does not describe go to review."))
set_rule("C", "CND-condition_status-8", rule=(
    "Interval items (see P-INTERVAL and P-INTERVAL-SCOPE) include wording such as 'since the last exam', "
    "'since your last exam', 'since the last visit' and 'since last contacted'."))
set_rule("C", "CND-condition_status-11", rule="Timing categories inside an ever-told item: see P-INTERVAL-SCOPE.")
set_rule("C", "CND-condition_status-HISTORICAL", rule=(
    "The condition status is HISTORICAL if the Participant had the Condition in question before the time of "
    "the report, but no longer. Which concepts may be HISTORICAL: see P-STATUS, CND-condition_status-2 and "
    "CND-condition_status-3."))
set_rule("C", "CND-condition_status-PRESENT", rule=(
    "The condition status is PRESENT if the Participant has the Condition in question at the time of the "
    "report. A permanent concept (see P-STATUS) is PRESENT whenever the participant had the event, even when "
    "the source gives a prior-event date; incident variables are PRESENT when 1 (see CND-condition_status-4)."))
set_rule("D", "DRG-drug_concept-5", rule=(
    "Component records named by combination rows: the ATC:R03AK row names a Glucocorticoids, inhalants "
    "ATC:R03BA record; the ATC:R03AL row names an Anticholinergics, inhalants ATC:R03BB record, and a "
    "Glucocorticoids, inhalants ATC:R03BA record only for a triple inhaler that also contains an inhaled "
    "corticosteroid. When to write them: see P-COMBINATION-COMPONENT."))
set_rule("D", "DRG-drug_concept-6", rule="A drug class followed by parenthetical examples of its members: see P-COMBINATION.")
set_rule("D", "DRG-exposure_status-2", rule=(
    "Narrower drug items (short-acting or long-acting only, a frequency threshold, a per-medication row "
    "flag): see P-NARROWER. A per-medication row flag is narrower because its 0 means only that the listed "
    "medication is not the concept's drug."))
set_rule("D", "PRC-age_at_procedure", rule=(
    "The age when the procedure was done (see P-AGE). Leave empty when the source only asks whether the "
    "procedure was ever done."))
# Ledger rows of the sentences those rules no longer restate now point at the principle.
CM, DM, PM, MM = "Condition Metadata.tsv", "DrugExposure Metadata.tsv", "Procedure Metadata.tsv", "MeasurementObservation Metadata.tsv"
CS = "condition_status [description]"
for prefix, key in [("(5) a missing code", "P-MISSING;P-MISSING-LABEL"), ("(6) refused, don't know", "P-MISSING-UNKNOWN"),
                    ("(7) an item whose definition", "CND-condition_status-7;P-NARROWER"),
                    ("Yes is PRESENT and No writes no row.", "P-NARROWER"),
                    ("A No is ABSENT only when", "P-NARROWER"),
                    ("(8) an interval item", "CND-condition_status-8;P-INTERVAL"),
                    ("'since last contacted', or a fixed", "CND-condition_status-8;P-INTERVAL"),
                    ("An interval item also includes", "P-INTERVAL-SCOPE"),
                    ("a 'NEW X' item on a follow-up form", "P-INTERVAL-SCOPE"),
                    ("and an item asked since a named earlier exam", "P-INTERVAL-SCOPE"),
                    ("Timing categories inside an ever-told item", "P-INTERVAL-SCOPE"),
                    ("do not make it an interval item.", "P-INTERVAL-SCOPE"),
                    ("Concepts whose `status class` is permanent", "P-STATUS"),
                    ("A blank `status class` is not yet classified", "CND-condition_status-2")]:
    ledger_point_rows("C", CM, CS, prefix, "Rules", key)
ledger_point_rows("C", CM, "condition_status:PRESENT [description]", "MI and stroke are PRESENT", "Rules",
                  "CND-condition_status-PRESENT;CND-condition_status-4")
ledger_point_rows("C", CM, "condition_status:HISTORICAL [description]", "Never use HISTORICAL", "Rules",
                  "P-STATUS;CND-condition_status-3")
ledger_point_rows("C", CM, "condition_status:HISTORICAL [description]", "Use it for reversible", "Rules",
                  "CND-condition_status-2")
ledger_point_rows("M", MM, "observation_type", "If the variable names serum or plasma and that specimen", "Rules",
                  "P-SPECIMEN-FALLBACK")
ledger_point_rows("D", DM, "drug_concept", "(2) A drug class followed by", "Rules", "P-COMBINATION")
ledger_point_rows("D", DM, "drug_concept", "Where a combination row names", "Rules",
                  "DRG-drug_concept-5;P-COMBINATION-COMPONENT")
ledger_point_rows("D", DM, "exposure_status", "Yes -> PRESENT, No -> no row.", "Rules", "P-NARROWER")
for prefix in ("Convert years with years * 365.", "Where the source gives an enrollment age",
               "Do not fill it with the age at the visit"):
    ledger_point_rows("D", PM, "age_at_procedure", prefix, "Rules", "P-AGE")

# Fix 8. Smoking-status answers are BDC-HM value_enum values; the guide keeps only the rules about them.
set_rule("M", "MO-value_enum", rule=(
    "Categorical MeasurementObservation (currently only cigarette smoking status) writes value_enum from the "
    "smoking-status values of SmokingStatusObservationTypeEnum, which the value_enum range inherits (see "
    "_generated/bdchm_slots.tsv)."))
set_rule("M", "MO-value_enum-UNKNOWN_IF_EVER_SMOKED", kind="value", **{"class": "MeasurementObservation"},
         slot="value_enum", value="UNKNOWN_IF_EVER_SMOKED", applies_to="cigarette_smoking_status", rule=(
             "A not-current-smoker answer is UNKNOWN_IF_EVER_SMOKED; refused and don't know also write "
             "UNKNOWN_IF_EVER_SMOKED (see P-MISSING-UNKNOWN)."), enforced_by="judgment", ruling="Anne #873")
ledger_point_rows("M", MM, "value_enum", "Categorical MeasurementObservation", "Rules", "MO-value_enum")
MOC = "MeasurementObservation Concepts.tsv"
edit_cell(MOC, "cigarette_smoking_status", "description", [
    (" Observation type is OMOP:43054909.", ""),
    (" Write value_enum from the SmokingStatus values (CURRENT_SMOKER, FORMER_SMOKER, NEVER_SMOKED, "
     "UNKNOWN_IF_EVER_SMOKED; codes in Variables). 'Not current smoker' -> UNKNOWN_IF_EVER_SMOKED. Refused or "
     "don't know -> UNKNOWN_IF_EVER_SMOKED.", " value_enum: see MO-value_enum and MO-value_enum-UNKNOWN_IF_EVER_SMOKED."),
    ("A missing code writes no row (readMe, Missing vs UNKNOWN).", "A missing code writes no row (see P-MISSING).")])
for sentence, dest, key in [
        ("Observation type is OMOP:43054909.", "dropped:restates-Codes", "cigarette_smoking_status@OMOP:43054909"),
        ("Write value_enum from the SmokingStatus values (CURRENT_SMOKER, FORMER_SMOKER, NEVER_SMOKED, "
         "UNKNOWN_IF_EVER_SMOKED; codes in Variables).", "Rules", "MO-value_enum"),
        ("'Not current smoker' -> UNKNOWN_IF_EVER_SMOKED.", "Rules", "MO-value_enum-UNKNOWN_IF_EVER_SMOKED"),
        ("Refused or don't know -> UNKNOWN_IF_EVER_SMOKED.", "Rules", "MO-value_enum-UNKNOWN_IF_EVER_SMOKED"),
        ("A missing code writes no row (readMe, Missing vs UNKNOWN).", "Concepts (patched)", "P-MISSING")]:
    ledger("M", MOC, "cigarette_smoking_status", sentence, dest, key)
ledger("M", "MeasurementObservation Variables.tsv", "Cigarette smoking status@OMOP:45885135",
       "A not-current smoker takes this value. Refused and don't know also use it.", "Rules",
       "MO-value_enum-UNKNOWN_IF_EVER_SMOKED")

# Fix 9.
set_rule("M", "MO-context-BRONCHODILATOR_MEDICATION_USE-3", enforced_by="judgment")

# Fix 10. Nested slots are written as the lower-case path from the class.
NESTED_SLOT = {"Activity.time_duration": "context.activity.time_duration",
               "Quantity.operator": "value_quantity.operator",
               "Quantity.value_concept": "value_quantity.value_concept"}
for g in ("M", "X"):
    rw(f"{g}_rules.tsv", lambda r: dict(r, slot=NESTED_SLOT.get(r["slot"], r["slot"])))

# Fix 13 (with fix 10). rule_id renames: a base id gains -1 when a -2 exists; nested-slot ids follow the
# slot path. Applied once: the guard is the presence of an old base id.
RENAME = {
    "DEM-associated_visit": "DEM-associated_visit-1",
    "DEM-sex": "DEM-sex-1",
    "PER-vital_status": "PER-vital_status-1",
    "PER-vital_status-1": "PER-vital_status-2",
    "PER-vital_status-2": "PER-vital_status-3",
    "SDOH-value_enum": "SDOH-value_enum-1",
    "SDOH-Quantity.value_concept": "SDOH-value_quantity.value_concept-1",
    "SDOH-Quantity.value_concept-2": "SDOH-value_quantity.value_concept-2",
    "MO-Activity.time_duration": "MO-context.activity.time_duration",
    "MO-Quantity.operator": "MO-value_quantity.operator",
    "MO-Quantity.value_concept": "MO-value_quantity.value_concept",
}
ID_RE = re.compile(r"(?<![A-Za-z0-9_.-])(" + "|".join(re.escape(k) for k in sorted(RENAME, key=len, reverse=True))
                   + r")(?![A-Za-z0-9_]|-[A-Za-z0-9]|\.[A-Za-z0-9])")


def renamed(text):
    return ID_RE.sub(lambda m: RENAME[m.group(1)], text or "")


all_ids = {r["rule_id"] for g in ("X", "C", "M", "D") for r in read(f"{g}_rules.tsv")}
if {"DEM-sex", "PER-vital_status", "MO-Quantity.operator"} & all_ids:
    for g in ("X", "C", "M", "D"):
        rw(f"{g}_rules.tsv", lambda r: dict(r, rule_id=renamed(r["rule_id"]), rule=renamed(r["rule"])))
        rw(f"{g}_cohort_rules.tsv", lambda r: dict(r, rule_id=renamed(r["rule_id"]), rule=renamed(r["rule"])))
        rw(f"{g}_ledger.tsv", lambda r: dict(r, destination=renamed(r["destination"]), dest_key=renamed(r["dest_key"])))
        rw(f"{g}_concept_patches.tsv", lambda r: dict(r, new_value=renamed(r["new_value"])))
    print("rule_ids renamed")

# Fix 2. Concepts prose: stale v1 references point at rule_ids; codes restated from Codes.tsv / curie go.
DEC = "DrugExposure Concepts.tsv"
edit_cell(DEC, "ace_inhibitors", "description", [
    ("Counts ACE inhibitors alone (ATC C09A) and", "Counts ACE inhibitors alone and")],
          why=("dropped:restates-curie", "ace_inhibitors"))
edit_cell(DEC, "ace_inhibitors", "description", [
    ("(DrugExposure Metadata, drug_concept rule 1; see ACE inhibitors and diuretics)",
     "(see P-COMBINATION and ACE inhibitors and diuretics)")], why=("Concepts (patched)", "P-COMBINATION"))
edit_cell(DEC, "antihypertensives", "description", [
    ("a chronic Condition is read differently, see the Condition guide condition_status rule)",
     "a chronic Condition is read differently, see P-STATUS)")], why=("Concepts (patched)", "P-STATUS"))
for cid in ("hdl_in_blood", "ldl_in_blood", "total_cholesterol_in_blood", "total_triglycerides_in_blood"):
    edit_cell(MOC, cid, "description", [
        ("Take the CURIE from this concept's generic blood row in Variables;",
         "Take the code from this concept's is_default=yes row in Codes.tsv;")],
              why=("Concepts (patched)", "stale v1 Variables reference"))
for cid in ("fruit_servings", "vegetable_servings"):
    edit_cell(MOC, cid, "description", [("The Variables codes are per day,", "The codes are per day,")],
              why=("Concepts (patched)", "stale v1 Variables reference"))
for cid, codes in (("fev1", "measured, before bronchodilator or status not stated, OMOP:4241837; measured after "
                    "bronchodilator, OMOP:4294874; predicted, OMOP:3022891."),
                   ("fvc", "measured, before bronchodilator or status not stated, CMO:0000251; measured after "
                    "bronchodilator, OMOP:4248526; predicted, OMOP:3002094."),
                   ("fev1_fvc", "measured, before bronchodilator or status not stated, CMO:0000241; measured "
                    "after bronchodilator, OMOP:42868459; predicted, OMOP:3024594.")):
    edit_cell(MOC, cid, "description", [(" Codes (one per Variables row): " + codes, "")])
    rows = [r for r in read("M_ledger.tsv") if r["v1_row_key"] == cid and r["sentence"].startswith("Codes (one per ")]
    for r in rows:
        ledger("M", r["v1_file"], cid, r["sentence"], "dropped:restates-Codes", f"{cid} (Codes.tsv rows)")
edit_cell(MOC, "insulin_in_blood_fasting", "description", [
    ("takes the generic fasting code OBA:2090001 plus Context FASTING",
     "takes the is_default=yes row in Codes.tsv plus Context FASTING")], why=("dropped:restates-Codes", "insulin_in_blood_fasting"))
edit_cell(MOC, "bnp_in_blood", "description", [("BNP here means BNP-32 (OBA:2100274),", "BNP here means BNP-32,")], why=("dropped:restates-Codes", "bnp_in_blood"))
edit_cell(MOC, "nt_pro_bnp", "description", [
    ("means NT pro BNP (OBA:2045349; serum OMOP:44812008, plasma OMOP:44812009), never BNP",
     "means NT pro BNP, never BNP")], why=("dropped:restates-Codes", "nt_pro_bnp"))
edit_cell(MOC, "respiratory_disturbance_index", "description", [
    ("uses Respiratory Disturbance Index OMOP:1175351, file rdi.", "uses this concept, file rdi.")], why=("dropped:restates-Codes", "respiratory_disturbance_index"))
edit_cell(DEC, "ace_inhibitors_and_diuretics", "description", [
    ("write the combination CURIE ATC:C09BA once,", "write this concept's code once,")], why=("dropped:restates-curie", "ace_inhibitors_and_diuretics"))
edit_cell(DEC, "arbs_and_diuretics", "description", [
    ("write the combination CURIE ATC:C09DA once,", "write this concept's code once,")], why=("dropped:restates-curie", "arbs_and_diuretics"))
edit_cell(DEC, "adrenergics_in_combination_with_anticholinergics", "description", [
    ("incl. triple combinations with corticosteroids (WHO ATC R03AL).", "incl. triple combinations with corticosteroids."),
    ("Write ATC:R03AL once, to tak_adrenergics.", "Write this concept's code once, to tak_adrenergics.")], why=("dropped:restates-curie", "adrenergics_in_combination_with_anticholinergics"))
edit_cell(DEC, "adrenergics_in_combination_with_corticosteroids_or_other_drugs_excl_anticholinergics", "description", [
    ("an inhaled corticosteroid and a beta-agonist (ATC R03AK).", "an inhaled corticosteroid and a beta-agonist.")], why=("dropped:restates-curie", "adrenergics_in_combination_with_corticosteroids_or_other_drugs_excl_anticholinergics"))
edit_cell(DEC, "aldosterone_antagonists", "description", [
    (" ATC C03DA. Use when", " Use when"),
    ("(spironolactone RxCUI:9997, eplerenone, ATC:C03DA)", "(spironolactone RxCUI:9997, eplerenone)"),
    ("never C03DA or N0000175557.", "never this concept's code or N0000175557.")], why=("dropped:restates-curie", "aldosterone_antagonists"))
edit_cell(DEC, "alpha_blockers", "description", [
    ("write two records: Alpha blockers VANDF:CV150 in tak_alphablk AND", "write two records: this concept in tak_alphablk AND")], why=("dropped:restates-curie", "alpha_blockers"))
edit_cell(DEC, "beta_blocking_agents", "description", [
    ("write Beta blocking agents ATC:C07A in tak_betablk AND", "write this concept in tak_betablk AND")], why=("dropped:restates-curie", "beta_blocking_agents"))
edit_cell(DEC, "anticholinergics_inhalants", "description", [
    ("bronchodilators (WHO ATC R03BB, Anticholinergics), such as", "bronchodilators, such as")], why=("dropped:restates-curie", "anticholinergics_inhalants"))
edit_cell(DEC, "antihypertensives_and_diuretics_in_combination", "description", [
    ("in combination (WHO ATC C02L).", "in combination.")], why=("dropped:restates-curie", "antihypertensives_and_diuretics_in_combination"))
edit_cell(DEC, "drugs_used_in_diabetes", "description", [("Drugs used in diabetes (WHO ATC A10).", "Drugs used in diabetes.")], why=("dropped:restates-curie", "drugs_used_in_diabetes"))
edit_cell(DEC, "glucocorticoids", "description", [("This code (VA class HS051) covers", "This code covers")], why=("dropped:restates-curie", "glucocorticoids"))
edit_cell(DEC, "hmg_coa_reductase_inhibitors", "description", [("also known as statins (WHO ATC C10AA).", "also known as statins.")], why=("dropped:restates-curie", "hmg_coa_reductase_inhibitors"))
edit_cell(DEC, "peripheral_vasodilators", "description", [
    ("Peripheral vasodilators (WHO ATC C04). C04 does not contain", "Peripheral vasodilators. This class does not contain")], why=("dropped:restates-curie", "peripheral_vasodilators"))
edit_cell("Condition Concepts.tsv", "allergic_asthma", "vt_notes", [
    ("(renamed from Seasonal asthma; MONDO:0004784 is labelled allergic asthma)",
     "(renamed from Seasonal asthma; the code is labelled allergic asthma)")], why=("dropped:restates-curie", "allergic_asthma"))
print("round 1 fixes applied")
# Fix 15 (same defect): the insulin cohort clauses are P-CONVERSION rows keyed by concept_id, not 'insulin'.
ledger_rekey("M", "JHS/insulin;CHS/insulin", "JHS/P-CONVERSION;CHS/P-CONVERSION")
# Fix 3 (consequence): may_refer_to_relative is a matching hint, not a restriction, so no rule is enforced by it.
set_rule("X", "P-RELATIVE", enforced_by="judgment")
set_rule("C", "CND-relationship_to_participant-1", enforced_by="judgment")


# ---------------------------------------------------------------------------------------------
# Round 2 (lead-approved fix list fix-v2-r2). Every operation is keyed or replaces to a fixed
# final text, so a re-run is a no-op.
# ---------------------------------------------------------------------------------------------
def edit_rule(group, rule_id, old, new):
    """Replace `old` with `new` in a rule's text; a rule already holding `new` is left as it is."""
    rule = next(r for r in read(f"{group}_rules.tsv") if r["rule_id"] == rule_id)["rule"]
    if new in rule:
        return
    if old not in rule:
        raise SystemExit(f"edit_rule {rule_id}: {old[:60]!r} not found")
    set_rule(group, rule_id, rule=rule.replace(old, new))


def edit_cohort_row(group, cohort, rid, target, **fields):
    """Set fields of the (cohort, rule_id, applies_to) row; a row already holding the new key is edited again."""
    keys = {(cohort, rid, target), (cohort, fields.get("rule_id", rid), fields.get("applies_to", target))}
    hit = []

    def fn(r):
        if (r["cohort"], r["rule_id"], r["applies_to"]) in keys:
            hit.append(r)
            return dict(r, **fields)
        return r

    rw(f"{group}_cohort_rules.tsv", fn)
    if not hit:
        raise SystemExit(f"edit_cohort_row: no {cohort} {rid} {target} row in {group}")


# R2-1. P-UNUSED-SLOTS names every slot v1 told the reader to leave empty for want of a source variable.
set_rule("X", "P-UNUSED-SLOTS", rule=(
    "Leave these slots empty, because no concept in these guides has a source variable for them: identity, refills, "
    "related_questionnaire_item, Procedure quantity, MeasurementObservation category and focus, SdohObservation "
    "value_string, value_boolean, focus, performed_by and context, and Person breed (not used for human cohorts)."))
for g, f, keys in [("M", MM, ("category", "focus")),
                   ("X", "SdohObservation Metadata.tsv", ("value_string", "value_boolean", "focus", "performed_by", "context")),
                   ("X", "Person Metadata.tsv", ("breed",))]:
    for key in keys:
        for prefix in ("Not used", "Leave empty."):
            ledger_point_rows(g, f, key, prefix, "Rules", "P-UNUSED-SLOTS")

# R2-2. operation none: the unit cannot be converted, so the value is never written as this concept.
NONE_OP = ("operation none means the source unit cannot be converted to target_unit: never write the value as this "
           "concept; the variable goes to review. Operation manual means review.")
edit_rule("X", "P-CONVERSION", "operation none means do not convert, and manual means review.", NONE_OP)

# R2-3. The not-current-smoker answer is UNKNOWN_IF_EVER_SMOKED only when no ever-smoked item separates
# former from never smokers (v1 builds the status from the cohort's own 'ever' and 'current' items; Anne #873).
set_rule("M", "MO-value_enum-UNKNOWN_IF_EVER_SMOKED", rule=(
    "A not-current-smoker answer with no ever-smoked item that separates former from never smokers is "
    "UNKNOWN_IF_EVER_SMOKED; refused and don't know also write UNKNOWN_IF_EVER_SMOKED (see P-MISSING-UNKNOWN)."))

# R2-4. P-AGE: which age slots are event ages, and which may take the age at the visit.
edit_rule("X", "P-AGE",
          "An event's age slot is filled only from a variable that gives that event's age or day offset, never from "
          "the age at the visit.",
          "Event age slots (age_at_condition_start, age_at_condition_end, age_at_procedure, age_at_exposure_start, "
          "age_at_exposure_end, age_at_death) are filled only from a variable that gives that event's age or day "
          "offset, never from the age at the visit; age_at_condition_report and age_at_observation may be the age "
          "at the visit.")

# R2-5. DEATH_RECORD and HEALTH_RECORD are ProvenanceEnum values (Condition, Procedure); drugs have their own.
set_rule("X", "P-PROVENANCE-DEATH", **{"class": "Condition;Procedure"}, rule=(
    "A record from a death certificate, autopsy, or medical-examiner or coroner report is DEATH_RECORD. A record "
    "abstracted from a hospital or medical record without a committee is HEALTH_RECORD; HOSPITAL_RECORD is not a "
    "BDC-HM value. DrugExposure uses the DRG-exposure_provenance values."))

# R2-6. The FASTING exclusions hold for every FASTING rule.
for rid in ("MO-context-FASTING-2", "MO-context-FASTING-3"):
    rule = next(r for r in read("M_rules.tsv") if r["rule_id"] == rid)["rule"]
    tail = " Never on post-load (OGTT) or urine values (see MO-context-FASTING-1)."
    if not rule.endswith(tail):
        set_rule("M", rid, rule=rule + tail)

# R2-7. ARIC spirometry (correction of a v1 fact, from the phs000280.v8 var_reports: PULP2 holds only P and
# PULB2 only B, so each table holds one timing; PULP26 is PULP's position variable, as PULB26 is PULB's).
ARIC_V8 = "dbGaP phs000280.v8 var_reports PULP (pht006468.v2) and PULB (pht006467.v2)"
edit_cohort_row("M", "ARIC", "MO-context-BRONCHODILATOR_MEDICATION_USE-2", "MeasurementObservation.context",
                variables="PULP2;PULB2",
                rule=("PULP and PULB each hold one timing despite the shared table label: the test-type variable "
                      "PULP2 = P is pre-bronchodilator (BEFORE) and PULB2 = B is post-bronchodilator (AFTER)."),
                source=f"v1 (HV a5b70b39): MeasurementObservation Concepts.tsv FEV1 description rule (2); "
                       f"corrected from {ARIC_V8}")
edit_cohort_row("M", "ARIC", "MO-body_position", "MeasurementObservation.body_position",
                variables="PULP26;PULB26",
                rule="PULP26 and PULB26 are row-level position variables: write body_position per row from them.",
                source=f"v1 (HV a5b70b39): MeasurementObservation Metadata.tsv body_position; PULP26 added from {ARIC_V8}")

# R2-8. Unclassified concepts.
edit_rule("C", "CND-condition_status-2",
          "A concept whose status_class is unclassified is not yet classified; follow the other condition_status rules.",
          "A concept whose status_class is unclassified follows this rule when the condition is reversible, "
          "otherwise PRESENT; flag it for classification.")

# R2-9. Citations name the principle that holds the rule.
MISSING_CITE = "Missing codes: see P-MISSING; refused, don't know and unanswered: see P-MISSING-UNKNOWN."
edit_cohort_row("D", "MESA", "P-MISSING", "aspirin", rule_id="P-MISSING-UNKNOWN")
ledger_rekey("D", "MESA:P-MISSING:12", "MESA:P-MISSING-UNKNOWN")
edit_rule("D", "DRG-exposure_status-1", "Refused, don't know, unanswered and missing codes: see P-MISSING.", MISSING_CITE)
edit_rule("D", "PRC-procedure_status-1", "Missing and unknown codes: see P-MISSING.", MISSING_CITE)
edit_rule("M", "MO-value_quantity-1", "Missing-value numbers: see P-MISSING.", "Missing-value numbers: see P-MISSING-SENTINEL.")
for g, f, key, prefix, dest in [
        ("D", PM, "procedure_status", "Timing categories inside an ever-done item", "P-INTERVAL-SCOPE"),
        ("D", PM, "procedure_status", "Interval items include (a) a sub-item", "P-INTERVAL-SCOPE"),
        ("D", PM, "procedure_status", "(b) a 'NEW X' item on a follow-up form", "P-INTERVAL-SCOPE"),
        ("D", DM, "exposure_status", "Refused, don't know or any asked-but-unanswered", "P-MISSING-UNKNOWN"),
        ("D", DM, "exposure_status=UNKNOWN", "Source value is refused, don't know", "P-MISSING-UNKNOWN"),
        ("M", MM, "value_quantity", "In a numeric variable, a number the codebook labels missing", "P-MISSING-SENTINEL"),
        ("C", CM, "condition_status:UNKNOWN [description]", "A code is judged by its label", "P-MISSING-LABEL")]:
    ledger_point_rows(g, f, key, prefix, f"dropped:duplicate-of-{dest}", dest)

# R2-10. v1 accepted ATC, VANDF and NDFRT drug codes; the round-1 wording dropped "accepted".
edit_rule("D", "DRG-drug_concept-2", "ATC, VANDF and NDFRT codes are outside the enum.",
          "ATC, VANDF and NDFRT codes are accepted, although they are outside the enum.")

# R2-13. v1 states the alpha-blocker-with-diuretic rule for every cohort ("every cohort: CHS, FHS, MESA"), so
# the description keeps "(every cohort)" and the three per-cohort P-COMBINATION copies go.
rw("D_cohort_rules.tsv", lambda r: None if (r["rule_id"] == "P-COMBINATION" and r["applies_to"] == "alpha_blockers;diuretics") else r)
ledger_point_rows("D", "DrugExposure Concepts.tsv", "alpha_blockers.description", "(every cohort: CHS, FHS, MESA)",
             "Concepts (patched)", "alpha_blockers.description")

# R2-14.
edit_cohort_row("X", "ARIC", "P-MISSING-LABEL", "sex",
                rule="In sex, 'M' = Male (the same character other cohorts use for a missing or refused code).")
print("round 2 data fixes applied")

# R2-15. Ledger dest_keys of Cohort Rules rows: `COHORT:<rule_id>[:n]`, `;`-separated, no spaces. A
# concept-level note (blank rule_id) is keyed by its concept_id. n (1-based, in Cohort Rules.tsv order) is
# added only when the cohort has more than one row under that key. apply_prose.py refuses a key that does
# not resolve.
COHORT_NAMES = ["ARIC", "CARDIA", "CHS", "COPDGene", "FHS", "HCHS_SOL", "JHS", "LTRC", "MESA", "SPIROMICS", "WHI"]
from collections import defaultdict  # noqa: E402

SEGMENT_RE = re.compile(r"(?:^|(?<=[;\s]))(" + "|".join(COHORT_NAMES) + r")[/:]")


def cohort_index():
    """{(cohort, key): [row, ...]} over every group's cohort rows, in the order apply_prose.py writes them."""
    rows = [r for g in ("X", "C", "M", "D") for r in read(f"{g}_cohort_rules.tsv")]
    rows.sort(key=lambda r: (r["cohort"], r["rule_id"], r["applies_to"], r["variables"]))
    index = defaultdict(list)
    for r in rows:
        index[(r["cohort"], r["rule_id"] or r["applies_to"].split(";")[0])].append(r)
    return index


def resolve_cohort_key(seg, sentence, index):
    """The normalised keys of the Cohort Rules rows one old ledger segment names.

    Old forms: COHORT/rule_id/applies_to, COHORT/concept_id, COHORT/-/concept_id, COHORT:rule_id:variable,
    COHORT:rule_id:<old row number>. A row is picked by the segment's applies_to or variables, else by the
    words the ledger sentence shares with the row's rule."""
    cohort, rest = re.split(r"[/:]", seg, maxsplit=1)
    token, detail = (re.split(r"[/:]", rest, maxsplit=1) + [""])[:2]
    token, detail = (re.sub(r"\s*\(.*\)$", "", t).strip() for t in (token, detail))
    if token == "-":
        token, detail = detail.split(";")[0], ""
    if (cohort, token) not in index:  # a concept named instead of the rule: the one key whose rows apply to it
        found = sorted({k for k, rows in index.items() if k[0] == cohort
                        for r in rows if set(token.split(";")) & set(r["applies_to"].split(";"))})
        if len(found) != 1:
            raise SystemExit(f"ledger key {seg!r}: {len(found)} candidate keys {found}")
        token = found[0][1]
    rows = index[(cohort, token)]
    if len(rows) == 1:
        return [f"{cohort}:{token}"]
    if detail.isdigit() and 1 <= int(detail) <= len(rows):  # already normalised
        return [f"{cohort}:{token}:{detail}"]
    if "(two rows)" in seg:
        return [f"{cohort}:{token}:{i}" for i in range(1, len(rows) + 1)]
    picks = [i for i, r in enumerate(rows, 1)
             if detail and set(detail.split(";")) & set(r["variables"].split(";") + r["applies_to"].split(";"))]
    if len(picks) != 1:  # the row whose variables the sentence names
        picks = [i for i, r in enumerate(rows, 1)
                 if any(re.search(rf"\b{re.escape(v)}\b", sentence) for v in filter(None, r["variables"].split(";")))]
    if len(picks) != 1:  # the row whose words the sentence covers best
        words = set(re.findall(r"[a-z0-9_']{4,}", sentence.lower()))
        share = [len(words & w) / len(w) for w in (set(re.findall(r"[a-z0-9_']{4,}", r["rule"].lower())) for r in rows)]
        picks = [i for i, n in enumerate(share, 1) if n == max(share)]  # a tie: the sentence holds each row
    return [f"{cohort}:{token}:{i}" for i in picks]


# Sentences the matcher cannot place: (group, v1_row_key, sentence prefix, old key) -> key.
COHORT_KEY_OVERRIDES = {
    ("X", "Missing vs UNKNOWN", "Any other code is judged by its label", "ARIC:P-MISSING-LABEL"): "ARIC:P-MISSING-LABEL:1",
}


def normalise_cohort_keys():
    index = cohort_index()
    for g in ("X", "C", "M", "D"):
        name = f"{g}_ledger.tsv"
        rows, cols = read(name), cols_of(name)
        for r in rows:
            if r["destination"] != "Cohort Rules":
                continue
            for (og, key, prefix, old), new in COHORT_KEY_OVERRIDES.items():
                if (og, key, old) == (g, r["v1_row_key"], r["dest_key"]) and r["sentence"].startswith(prefix):
                    r["dest_key"] = new
            starts = [m.start(1) for m in SEGMENT_RE.finditer(r["dest_key"])] + [len(r["dest_key"])]
            segs = [r["dest_key"][a:b].strip().rstrip(";").strip() for a, b in zip(starts, starts[1:])]
            keys = list(dict.fromkeys(k for seg in segs for k in resolve_cohort_key(seg, r["sentence"], index)))
            new = ";".join(keys)
            if new != r["dest_key"]:
                print(f"  {g} {r['dest_key']}  ->  {new}")
            r["dest_key"] = new
        write(name, rows, cols)


normalise_cohort_keys()
print("round 2 ledger keys normalised")


# ---------------------------------------------------------------------------------------------
# Round 3 (final review). Keyed and idempotent.
# ---------------------------------------------------------------------------------------------
_u = [r for r in read("X_rules.tsv") if r["rule_id"] == "P-UNUSED-SLOTS"][0]["rule"]
if "except Person identity" not in _u:
    set_rule("X", "P-UNUSED-SLOTS",
             rule=_u.replace("identity, refills", "identity (except Person identity, which P-IDS fills), refills"))
_v = [r for r in read("X_rules.tsv") if r["rule_id"] == "P-VISITS"][0]["rule"]
_old = "How each cohort's tables and variables set the visit is recorded in Cohort Rules under this rule, and applies to every class."
if _old in _v:
    set_rule("X", "P-VISITS", rule=_v.replace(_old, "Cohort-specific visit rules are recorded in Cohort Rules under this rule and apply to every class; a cohort with no row follows this principle."))
_cr = read("X_cohort_rules.tsv")
if not any(r["cohort"] == "HCHS_SOL" and r["rule_id"] == "P-IDS" for r in _cr):
    _cols = cols_of("X_cohort_rules.tsv")
    _cr.append({c: "" for c in _cols} | {
        "cohort": "HCHS_SOL", "rule_id": "P-IDS", "applies_to": "*",
        "rule": "The associated_participant suffix is ':HCHS', not the cohort key HCHS_SOL.",
        "source": "HV production specs (priority_variables_transform, 110 expressions use ':HCHS')"})
    write("X_cohort_rules.tsv", _cr, _cols)
print("round 3 fixes applied")


# ---------------------------------------------------------------------------------------------
# Round 4 (completeness review). Keyed and idempotent.
# ---------------------------------------------------------------------------------------------
_m = [r for r in read("X_rules.tsv") if r["rule_id"] == "P-MATCH"][0]["rule"]
if "for example EVENT" not in _m:
    assert _m.endswith("short labels recur in other cohorts with other meanings."), _m
    set_rule("X", "P-MATCH", rule=_m[:-1] + " (for example EVENT, DIAB, INSULIN, Income, SBPA12).")
# The LOINC answer codes (LA...) of the occupation groups are crosswalks of the OMOP answer codes
# BDC-HM lists; the LOINC observation code is kept as a note on the occupation Codes row.
_l, _lc = read("X_ledger.tsv"), cols_of("X_ledger.tsv")
for r in _l:
    if r["sentence"].endswith(")") and "(LOINC answer LA" in r["sentence"] and r["destination"] == "dropped:restates-BDC-HM":
        r["destination"] = "dropped:restates-curie"
write("X_ledger.tsv", _l, _lc)
_p, _pc = read("X_concept_patches.tsv"), cols_of("X_concept_patches.tsv")
if not any((r["file"], r["concept_id"], r["column"]) == ("Codes.tsv", "occupation", "notes") for r in _p):
    _p.append({"file": "Codes.tsv", "concept_id": "occupation", "column": "notes", "new_value": "LOINC 85658-3"})
    write("X_concept_patches.tsv", _p, _pc)
# The total_cholesterol_in_blood_fasting sentence on its serum code moved whole to Rules (ledger rows of
# the full sentence); a fragment row claiming a rewording that never landed in the cell is removed.
_l = [r for r in read("M_ledger.tsv")
      if not (r["v1_row_key"] == "total_cholesterol_in_blood_fasting"
              and r["sentence"] == "This concept has only a serum fasting code (OMOP:44791053):")]
write("M_ledger.tsv", _l, cols_of("M_ledger.tsv"))
print("round 4 fixes applied")


# ---------------------------------------------------------------------------------------------
# Round 5 (owner 2026-12-08): the v1 Metadata example column is kept, as Slot Examples.tsv, not dropped.
# ---------------------------------------------------------------------------------------------
sys.path.insert(0, str(Path(__file__).resolve().parent))
from migrate import example_row_key, slot_example_key  # noqa: E402

with open(GUIDE / "Slot Examples.tsv", encoding="utf-8", newline="") as _fh:
    _se = {slot_example_key(r["class"], r["slot"], r["value"]): {i.strip() for i in r["example_descriptions"].split("|")}
           for r in csv.DictReader(_fh, delimiter="\t", quoting=csv.QUOTE_NONE)}
for _g in ("C", "D", "M", "X"):
    _name = f"{_g}_ledger.tsv"
    _rows, _cols = read(_name), cols_of(_name)
    for r in _rows:
        if r["destination"] not in ("dropped:example-column", "Slot Examples"):
            continue
        if r["v1_file"] == "readMe.md":
            r["destination"], r["dest_key"] = "_schema/columns.tsv", "Slot Examples.tsv example_descriptions"
            continue
        key = example_row_key(r["v1_file"].split(" ")[0], r["v1_row_key"])
        if r["sentence"].strip() not in _se.get(key, set()):
            raise SystemExit(f"{_name}: example {r['sentence'][:60]!r} is not in its own Slot Examples row {key!r}")
        r["destination"], r["dest_key"] = "Slot Examples", key
    write(_name, _rows, _cols)
print("round 5 fixes applied")
