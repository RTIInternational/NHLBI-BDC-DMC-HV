"""Mechanical v1 -> v2 migration of the study guides (Concepts, Codes, Conversions, manifest).

Reads the v1 guide files from a git revision (default: HV main a5b70b39, the base of the v2 branch)
or from a directory, and writes deterministically into study_guide_VT/:

  <Class> Concepts.tsv     v2 column layout
  Codes.tsv                MeasurementObservation Variables rows + SdohObservation codes (the
                           smoking-status answer rows are BDC-HM value_enum values, so they land in
                           _generated/bdchm_slots.tsv, not Codes.tsv)
  Conversions.tsv          parsed from 'other units and conversion' (+ Sdoh 'conversion source')
  Slot Examples.tsv        the v1 Metadata 'Example source variable description' column, verbatim
  manifest.tsv
  _migration/inferred_cells.tsv    every structured cell inferred rather than copied
  _migration/cohort_fragments.tsv  cohort-named text kept out of Codes/Conversions, for the prose pass
  _migration/cell_ledger.tsv       where every fragment of every non-empty v1 cell landed
                                   (read by loss_check.py)

and removes 'MeasurementObservation Variables.tsv' once every row is represented in Codes.tsv.
The seven '<Class> Metadata.tsv' files and readMe.md are not touched.

Usage (from the HV repo root):
  python study_guide_VT/_migration/migrate.py [--v1-rev a5b70b39 | --v1-dir DIR] [--bdchm PATH]

--bdchm points at a BDC-HM schema YAML; when given, every enum key written to answer_value,
implies_slots and context_activity is verified against it and the run fails on a miss.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

GUIDE_DIR = Path(__file__).resolve().parent.parent
MIG_DIR = GUIDE_DIR / "_migration"
DEFAULT_REV = "a5b70b39"

CLASSES = [
    "Condition",
    "Demography",
    "DrugExposure",
    "MeasurementObservation",
    "Person",
    "Procedure",
    "SdohObservation",
]
VARIABLES_FILE = "MeasurementObservation Variables.tsv"

CORE = [
    "concept_id", "concept", "curie", "description", "output_file", "lifecycle", "replaced_by",
    "vt_notes", "example_labels", "example_descriptions",
]
CLASS_EXTRA = {
    "Condition": ["status_class", "may_refer_to_relative"],
    "MeasurementObservation": ["target_unit", "observation_set", "context_activity"],
    "SdohObservation": ["data_type", "target_unit"],
}
# Classes whose Concepts curie is a code of record; each carries `verified` right after `curie`.
VERIFIED_CLASSES = {"Condition", "DrugExposure", "Procedure", "Demography", "Person"}


def concept_cols(cls: str) -> list[str]:
    cols = list(CORE)
    if cls in VERIFIED_CLASSES:
        cols.insert(cols.index("curie") + 1, "verified")
    return cols + CLASS_EXTRA.get(cls, [])


CODES_COLS = [
    "concept_id", "curie", "role", "qualifier", "is_default", "answer_value", "implies_slots",
    "label", "synonyms", "use_when", "notes", "verified",
]
CONV_COLS = ["concept_id", "from_unit", "operation", "factor", "offset", "applies_when", "source"]

# v1 column -> v2 column, carried verbatim.
VERBATIM = {
    "Concept": "concept",
    "CURIE": "curie",
    "Concept Description": "description",
    "output file": "output_file",
    "VT notes": "vt_notes",
    "Example source variable labels": "example_labels",
    "Example source variable description": "example_descriptions",
    "status class": "status_class",
    "observation set": "observation_set",
    "target unit": "target_unit",
    "data type": "data_type",
}
LEGACY_PIPE_COLS = {"example_labels", "example_descriptions"}

COHORT_RE = re.compile(
    r"\b(ARIC|CARDIA|CHS|COPDGene|FHS|HCHS|SOL|JHS|LTRC|MESA|SPIROMICS|WHI)\b"
)
QUALIFIER_KEYS = {"specimen", "position", "timing", "duration", "method", "site", "analyte", "property"}

# ---------------------------------------------------------------------------------------------
# Curated inference tables. Every entry is written to inferred_cells.tsv with its evidence.
# ---------------------------------------------------------------------------------------------

# Qualifier per Variables CURIE, for concepts with more than one observation_type code.
QUALIFIERS = {
    "OMOP:46235897": ("duration=24h", "v1 Variable '24 hour Urine'; VT note: says 24 hour urine"),
    "OBA:2050068": ("specimen=serum", "v1 VT note: says serum"),
    "OBA:2050075": ("specimen=serum", "v1 VT note: says serum"),
    "OBA:2050062": ("specimen=serum", "v1 VT note: says serum"),
    "OMOP:3000848": ("site=posterior_tibial_artery_left",
                     "v1 Variable 'Posterior tibial artery - left/Brachial artery'"),
    "OMOP:3010175": ("site=posterior_tibial_artery_right",
                     "v1 Variable 'Posterior tibial artery - right/Brachial artery'"),
    "OMOP:3016205": ("site=posterior_tibial_artery",
                     "v1 Variable 'Posterior tibial artery/Brachial artery' (side unstated)"),
    "OBA:2050096": ("specimen=serum", "v1 VT note: says serum"),
    "OMOP:37172928": ("specimen=plasma", "v1 VT note: says plasma"),
    "OMOP:3010404": ("site=brachial_artery", "v1 VT note: says brachial artery"),
    "OBA:2041535": ("specimen=serum", "v1 VT note: says serum"),
    "OMOP:3016527": ("property=predicted", "v1 Variable 'FEV0.5 Predicted'"),
    "OMOP:4294874": ("timing=post_bronchodilator", "v1 Variable 'FEV1 post bronchodilator'"),
    "OMOP:3022891": ("property=predicted", "v1 Variable 'FEV1 Predicted'"),
    "OMOP:42868459": ("timing=post_bronchodilator", "v1 Variable 'FEV1/FVC post bronchodilator'"),
    "OMOP:3024594": ("property=predicted", "v1 Variable 'FEV1/FVC Predicted'"),
    "OMOP:4248526": ("timing=post_bronchodilator", "v1 Variable 'FVC post bronchodilator'"),
    "OMOP:3002094": ("property=predicted", "v1 Variable 'FVC Predicted'"),
    "OMOP:3040436": ("property=predicted", "v1 Variable 'FEV3 Predicted'"),
    "OMOP:40768347": ("property=predicted", "v1 Variable 'FEV6 Predicted'"),
    "OMOP:3017888": ("site=left_ventricle;method=ultrasound",
                     "v1 Variable 'Left ventricular Fractional shortening minor axis by US'"),
    "OBA:2045397": ("specimen=serum", "v1 VT note: says serum"),
    "OMOP:4041720": ("specimen=plasma", "v1 Variable 'Plasma fasting HDL cholesterol measurement'"),
    "OMOP:4041557": ("specimen=serum", "v1 Variable 'Serum fasting HDL cholesterol measurement'"),
    "OMOP:3014111": ("specimen=serum,plasma", "v1 VT note: says serum or plasma"),
    "OBA:2045398": ("specimen=serum", "v1 VT note: says serum"),
    "OMOP:4041721": ("specimen=plasma", "v1 Variable 'Plasma fasting LDL cholesterol measurement'"),
    "OMOP:4042061": ("specimen=serum", "v1 Variable 'Serum fasting LDL cholesterol measurement'"),
    "OMOP:1988928": ("specimen=serum", "v1 VT note: says serum"),
    "OMOP:44812009": ("specimen=plasma", "v1 VT note: says plasma"),
    "OMOP:44812008": ("specimen=serum", "v1 VT note: says serum"),
    "OMOP:3007356": ("property=cell_ratio",
                     "v1 VT note: only for the cell ratio (CD62P cells per 100 cells)"),
    "OMOP:4097822": ("specimen=arterial_blood", "v1 VT note: says arterial"),
    "OMOP:4315792": ("specimen=venous_blood", "v1 VT note: says venous"),
    "OMOP:3003205": ("site=brachial_artery", "v1 VT note: says brachial artery"),
    "OMOP:3018586": ("position=sitting", "v1 VT note: says sitting"),
    "OMOP:3035856": ("position=standing", "v1 VT note: says standing"),
    "OMOP:3009395": ("position=supine", "v1 VT note: says supine"),
    "OMOP:4190897": ("specimen=plasma", "v1 VT note: says plasma"),
    "OMOP:4041722": ("specimen=plasma", "v1 Variable 'Plasma fasting triglyceride measurement'"),
    "OMOP:4042590": ("specimen=serum", "v1 Variable 'Serum fasting triglyceride measurement'"),
    "OMOP:44791053": ("specimen=serum", "v1 Variable 'Serum fasting total cholesterol'"),
    "OMOP:37208543": ("analyte=troponin_i;specimen=plasma", "v1 VT note: says troponin I and plasma"),
}

# Default observation_type for multi-code concepts whose v1 rows carry no 'Default:' VT note.
DEFAULTS = {
    "Ankle brachial pressure index": ("OMOP:40489833", "generic row named as the concept; the other "
                                      "three name a posterior tibial artery"),
    "FEV0.5": ("OMOP:3021930", "generic row named as the concept; the other is Predicted"),
    "FEV1": ("OMOP:4241837", "generic row named as the concept; the others are post bronchodilator "
             "and Predicted"),
    "FEV1/FVC": ("CMO:0000241", "generic row named as the concept; the others are post "
                 "bronchodilator and Predicted"),
    "FVC": ("CMO:0000251", "generic row named as the concept; the others are post bronchodilator "
            "and Predicted"),
    "FEV3": ("OMOP:37072486", "generic row named as the concept; the other is Predicted"),
    "FEV6": ("OMOP:40768346", "generic row named as the concept; the other is Predicted"),
    "Fractional shortening": ("OMOP:37057590", "generic row named as the concept; the other is "
                              "left-ventricular minor axis by ultrasound"),
    "Cigarette smoking status": ("OMOP:43054909", "the only observation_type row; the other four "
                                 "are value_enum answer codes"),
}
# Concepts with no default observation_type code (amendment A2): a no-specimen fasting variable
# takes the plain concept's default code plus Context FASTING, so no code of these concepts applies.
_NO_DEF = ("v1 description: a fasting variable with no specimen named takes the plain concept's "
           "generic blood code plus Context FASTING; this concept has only specimen-specific codes")
NO_DEFAULT = {
    "HDL in blood - fasting": _NO_DEF,
    "LDL in blood - fasting": _NO_DEF,
    "Total triglycerides in blood - fasting": _NO_DEF,
    "Total cholesterol in blood - fasting": _NO_DEF + " (only a serum fasting code; v1 routes a plasma "
                                            "fasting variable to the plain concept's OMOP:4190897)",
}
# Variables VT notes that give a code-choice reason, not a condition of use -> Codes.notes (A1).
VT_NOTE_IS_REASON = {"OMOP:3007359"}
# Variables VT notes that only say BDC-HM does not list the code yet: check_guides.py reports that
# on every run (W-HMGAP), so the note is not carried.
VT_NOTE_IS_HM_GAP = {"OMOP:4294874", "OMOP:42868459"}
_HM_GAP_REASON = ("restates W-HMGAP: the checker reports a code BDC-HM does not list "
                  "on every run")
# Parts of a LOINC long name (system; method) split into synonyms by the ';' separator. Only the
# first part (the component) is a matching hint.
SYNONYM_DROP = {
    ("OMOP:37076446", "Heart ventricle - left"): "LOINC long-name system part, not a name for the measurement",
    ("OMOP:37076446", "Cardiac ultrasound"): "LOINC long-name method part, not a name for the measurement",
    ("OMOP:37050322", "Heart ventricle - left"): "LOINC long-name system part, not a name for the measurement",
    ("OMOP:37050322", "Cardiac ultrasound"): "LOINC long-name method part, not a name for the measurement",
}

POST_BD = "context.relative_timing=AFTER;context.activity.activity_type=BRONCHODILATOR_MEDICATION_USE"
IMPLIES = {
    "OMOP:3018586": ("body_position=SITTING_POSITION", "Variable 'Systolic blood pressure--sitting'; "
                     "BodyPositionEnum SITTING_POSITION"),
    "OMOP:3035856": ("body_position=ORTHOSTATIC_BODY_POSITION", "Variable 'Systolic blood pressure--"
                     "standing'; BodyPositionEnum ORTHOSTATIC_BODY_POSITION (standing)"),
    "OMOP:3009395": ("body_position=SUPINE_BODY_POSITION", "Variable 'Systolic blood pressure--"
                     "supine'; BodyPositionEnum SUPINE_BODY_POSITION"),
    "OMOP:4294874": (POST_BD, "Variable 'FEV1 post bronchodilator'; RelativeTimingEnum AFTER, "
                     "ActivityTypeEnum BRONCHODILATOR_MEDICATION_USE"),
    "OMOP:42868459": (POST_BD, "Variable 'FEV1/FVC post bronchodilator'; RelativeTimingEnum AFTER, "
                      "ActivityTypeEnum BRONCHODILATOR_MEDICATION_USE"),
    "OMOP:4248526": (POST_BD, "Variable 'FVC post bronchodilator'; RelativeTimingEnum AFTER, "
                     "ActivityTypeEnum BRONCHODILATOR_MEDICATION_USE"),
}

# Condition concepts the v1 Condition guide shows in family-history use (a relative named).
RELATIVE_YES = {
    "Stroke": "Condition Concepts example 'Q20a. Did your mother have [or does she have] stroke?'; "
              "Condition Metadata relationship_to_participant rows NATURAL_MOTHER/FATHER/CHILD/"
              "BROTHER/SISTER/SIBLING examples are stroke items; rule (3) on the CARDIA "
              "sibling-stroke count items; rule (4) names stroke",
    "Myocardial infarction": "Condition Metadata relationship_to_participant BLOOD_RELATIVE example "
                             "'Family History of heart attack'",
    "Pulmonary hypertension": "Condition Metadata relationship_to_participant BLOOD_RELATIVE example "
                              "'Have any of your first degree blood relatives (parent, sibling, "
                              "child) had pulmonary hypertension'",
}

# Smoking-status answers are BaseObservationValueEnum values (inherited from
# SmokingStatusObservationTypeEnum): curie -> title, filled by build() and verified by verify_bdchm().
SMOKING_ANSWERS: dict[str, str] = {}
# The v1 answer-row VT note that states a condition of use moves to a value rule.
SMOKING_VALUE_RULE = {"UNKNOWN_IF_EVER_SMOKED": "MO-value_enum-UNKNOWN_IF_EVER_SMOKED"}
GENERATED_SLOTS = "_generated/bdchm_slots.tsv"

# Sdoh category codes (name-keyed GravityDomainEnum), from SdohObservation Metadata category rows.
SDOH_CATEGORY = {
    "Education level": ("EDUCATIONAL_ATTAINMENT", "SdohObservation Metadata category row: "
                        "'Write EDUCATIONAL_ATTAINMENT for Education level'"),
    "Family income": ("FINANCIAL_INSECURITY", "SdohObservation Metadata category row: "
                      "'FINANCIAL_INSECURITY for Family income (the closest domain)'"),
    # Occupation: Metadata says leave category empty (no Gravity domain describes occupation type).
}

# VT notes on Variables rows that the qualifier / is_default columns fully express.
VT_DEFAULT_RE = re.compile(r"^Default: ")
VT_USE_ONLY_RE = re.compile(r"^Use only (when the variable (name or description )?says .+|for the "
                            r"cell ratio \(CD62P cells per 100 cells\), not for a P-selectin "
                            r"amount)\.$")
# Cohort-named parentheticals inside a Variables VT note.
VT_COHORT_FRAGMENTS = {
    "OMOP:4324147": "(LTRC LABALP 'Alpha-1 Antitrypsin result')",
}

# Conversions whose v1 text is not a plain list of '<unit> x<factor>' / '<unit> /<factor>'.
# Each entry: the exact v1 cell (asserted), cohort fragments (full clauses, verbatim), and rows
# (from_unit, operation, factor, offset, applies_when, v1 segment carried in source, evidence).
_ABI = ("% x0.01 only when the stored values are percentages (median above 10); CHS AAI is "
        "labelled '(%)' but stores the ratio and is written as is.")
_FEV1FVC = ("% x0.01 when the variable stores percentages (var_report median above 1); a variable "
            "whose codebook unit or label says percent and whose median is below 1 (LTRC "
            "PRE/POST_FEV1FVC, SPIROMICS PRE_FEV1FVC_DERV, POST_FEV1FVC_DERV) is written as is. A "
            "value above 1 in a fraction variable is impossible (FEV1 cannot exceed FVC) and goes "
            "to review. A percent value above 100 goes to review.")
_FEV1FVC_CLEAN = _FEV1FVC.replace(
    " (LTRC PRE/POST_FEV1FVC, SPIROMICS PRE_FEV1FVC_DERV, POST_FEV1FVC_DERV)", "")
_INSULIN = ("u[IU]/mL x6.00 (mU/L x6.00); 'IU/mL' insulin labels (JHS INSULIN, CHS INS44) mean "
            "uIU/mL (x6.00)")
_INSULIN_ROWS = [
    ("u[IU]/mL", "multiply", "6.00", "", "", "u[IU]/mL x6.00", "v1 'u[IU]/mL x6.00'"),
    ("mU/L", "multiply", "6.00", "", "", "(mU/L x6.00)", "v1 '(mU/L x6.00)'"),
    ("[IU]/mL", "multiply", "6.00", "", "", "'IU/mL' insulin labels mean uIU/mL (x6.00)",
     "v1 clause on 'IU/mL' insulin labels with the cohort list removed; the label always means "
     "uIU/mL, so the row is unconditional, as in v1"),
]
_PER_WEEK = "x1/7 for sources reported per week; the description says per week but the codes are per day"
_PER_WEEK_ROWS = [("{#}/wk", "divide", "7", "", "", _PER_WEEK,
                   "v1 'x1/7 for sources reported per week'; from_unit written as the per-week "
                   "form of the target unit")]
_VO2 = "mL/min / body weight (kg)"
_VO2_ROWS = [("mL/min", "manual", "", "", "", _VO2,
              "v1 divides by the participant's body weight, which is not a fixed factor")]
_NOT_VOLUME = "mm is not a volume unit; do not convert"
CONV_OVERRIDES = {
    "Ankle brachial pressure index": (
        _ABI, ["CHS AAI is labelled '(%)' but stores the ratio and is written as is."],
        [("%", "multiply", "0.01", "", "the stored values are percentages (median above 10)",
          "% x0.01 only when the stored values are percentages (median above 10)",
          "v1 conditional factor; applies_when blocks automatic use")]),
    "CAC volume": (
        "Hounsfield units are not a volume unit; do not convert", [],
        [("[hnsf'U]", "none", "", "", "", "Hounsfield units are not a volume unit; do not convert",
          "v1 'do not convert'; Hounsfield unit written as its UCUM code")]),
    "D-dimer in blood": (
        "ng/mL x0.001; ug/mL x1 (FEU and DDU assays differ)", [],
        [("ng/mL", "multiply", "0.001", "", "", "ng/mL x0.001", "v1 'ng/mL x0.001'"),
         ("ug/mL", "multiply", "1", "", "", "ug/mL x1 (FEU and DDU assays differ)",
          "v1 'ug/mL x1'; the FEU/DDU caveat is kept in source")]),
    "FEV1/FVC": (
        _FEV1FVC,
        ["a variable whose codebook unit or label says percent and whose median is below 1 (LTRC "
         "PRE/POST_FEV1FVC, SPIROMICS PRE_FEV1FVC_DERV, POST_FEV1FVC_DERV) is written as is."],
        [("%", "multiply", "0.01", "",
          "the variable stores percentages (var_report median above 1); a variable whose codebook "
          "unit or label says percent and whose median is below 1 is written as is; a value above "
          "1 in a fraction variable is impossible (FEV1 cannot exceed FVC) and goes to review; a "
          "percent value above 100 goes to review",
          _FEV1FVC_CLEAN, "v1 conditional factor with review conditions; cohort list removed")]),
    "Fruit servings": (_PER_WEEK, [], _PER_WEEK_ROWS),
    "Vegetable servings": (_PER_WEEK, [], _PER_WEEK_ROWS),
    "Hemoglobin A1c": (
        "mmol/mol: % = mmol/mol x0.0915 + 2.15 (IFCC to NGSP)", [],
        [("mmol/mol", "affine", "0.0915", "2.15", "",
          "mmol/mol: % = mmol/mol x0.0915 + 2.15 (IFCC to NGSP)", "v1 linear formula")]),
    "Insulin in blood": (
        _INSULIN, ["'IU/mL' insulin labels (JHS INSULIN, CHS INS44) mean uIU/mL (x6.00)"],
        _INSULIN_ROWS),
    "Insulin in blood - fasting": (
        _INSULIN, ["'IU/mL' insulin labels (JHS INSULIN, CHS INS44) mean uIU/mL (x6.00)"],
        _INSULIN_ROWS),
    "LVEDV": (_NOT_VOLUME, [], [("mm", "none", "", "", "", _NOT_VOLUME, "v1 'do not convert'")]),
    "LVESV": (_NOT_VOLUME, [], [("mm", "none", "", "", "", _NOT_VOLUME, "v1 'do not convert'")]),
    "Red blood cell distribution width": (
        "RDW-CV only; RDW-SD is in fL and does not convert", [],
        [("fL", "none", "", "", "", "RDW-CV only; RDW-SD is in fL and does not convert",
          "v1 'RDW-SD is in fL and does not convert'")]),
    "VCO2": (_VO2, [], _VO2_ROWS),
    "VO2": (_VO2, [], _VO2_ROWS),
    "VO2 max": (_VO2, [], _VO2_ROWS),
}
# Row segments derived from a v1 span by removing cohort names -> the original v1 span.
CLEANED_ORIG = {
    _FEV1FVC_CLEAN: _FEV1FVC,
    "'IU/mL' insulin labels mean uIU/mL (x6.00)":
        "'IU/mL' insulin labels (JHS INSULIN, CHS INS44) mean uIU/mL (x6.00)",
}
SIMPLE_CONV_RE = re.compile(r"^(?P<unit>\S+) (?P<op>[x/])(?P<factor>[0-9]+(?:\.[0-9]+)?)$")

SDOH_CONV = {
    "Family income": [("USD", "multiply", "1", "", "",
                       "unit relabel only: 'USD' is written as the UCUM annotation '{USD}' with no "
                       "change of scale (v1 other units and conversion)")],
}

# ---------------------------------------------------------------------------------------------


def slug(name: str) -> str:
    return re.sub("[^a-z0-9]+", "_", name.lower()).strip("_")


def read_tsv_text(text: str, fname: str) -> tuple[list[str], list[dict[str, str]]]:
    lines = [ln for ln in text.replace("\r\n", "\n").split("\n") if ln != ""]
    header = lines[0].split("\t")
    rows = []
    for i, ln in enumerate(lines[1:], start=2):
        cells = ln.split("\t")
        if len(cells) > len(header):
            raise SystemExit(f"{fname}:{i}: {len(cells)} cells for {len(header)} columns")
        cells += [""] * (len(header) - len(cells))
        rows.append({h: c.strip() for h, c in zip(header, cells)})
    return header, rows


class V1Source:
    """v1 files from a git revision (default) or a directory."""

    def __init__(self, rev: str | None, directory: Path | None):
        self.rev, self.directory = rev, directory

    def describe(self) -> str:
        return f"directory {self.directory}" if self.directory else f"git {self.rev}:study_guide_VT/"

    def read(self, fname: str) -> tuple[list[str], list[dict[str, str]]]:
        if self.directory:
            text = (self.directory / fname).read_text(encoding="utf-8")
        else:
            text = subprocess.run(
                ["git", "show", f"{self.rev}:study_guide_VT/{fname}"], cwd=GUIDE_DIR,
                check=True, capture_output=True,
            ).stdout.decode("utf-8")
        return read_tsv_text(text, fname)


SLOT_EXAMPLE_COLS = ["class", "slot", "value", "example_descriptions"]
# v1 Metadata wrote a nested slot as Class.slot; v2 writes the path from the guide class.
NESTED_SLOT_PATH = {"CauseOfDeath.cause": "cause_of_death.cause", "CauseOfDeath.order": "cause_of_death.order",
                    "Quantity.value_concept": "value_quantity.value_concept",
                    "Quantity.value_decimal": "value_quantity.value_decimal",
                    "Quantity.operator": "value_quantity.operator"}
EXAMPLE_ROW_SUFFIX = re.compile(r"(?: \(example\)| \[example\]|:example)$")


def slot_example_key(cls: str, slot: str, value: str) -> str:
    """The key a sentence-ledger row uses for a Slot Examples row: Class.slot or Class.slot=VALUE."""
    return f"{cls}.{slot}" + (f"={value}" if value else "")


def example_row_key(cls: str, v1_row_key: str) -> str:
    """The Slot Examples key of a ledger row about a v1 Metadata example cell. The prose groups wrote
    the row as slot[=|:VALUE] followed by ' (example)', ' [example]' or ':example'."""
    base = EXAMPLE_ROW_SUFFIX.sub("", v1_row_key.strip())
    sep = "=" if "=" in base else ":" if ":" in base else None
    slot, value = base.split(sep, 1) if sep else (base, "")
    slot = slot.strip()
    return slot_example_key(cls, NESTED_SLOT_PATH.get(slot, slot), value.strip())


def slot_examples(v1: "V1Source") -> list[list[str]]:
    """One row per v1 Metadata row whose example column is filled; the example text is copied exactly."""
    out = []
    for cls in CLASSES:
        _, rows = v1.read(f"{cls} Metadata.tsv")
        for r in rows:
            ex = r["Example source variable description"]
            if ex.strip():
                slot = r["bdchm slot"].strip()
                out.append([cls, NESTED_SLOT_PATH.get(slot, slot), r["bdchm value enum"].strip(), ex])
    return out


def write_tsv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    for r in rows:
        assert len(r) == len(header), (path, r)
        for h, c in zip(header, r):
            if "\t" in c or "\n" in c or "\r" in c:
                raise SystemExit(f"{path.name}: tab/newline in {h}: {c!r}")
            if "|" in c and h not in LEGACY_PIPE_COLS and path.parent == GUIDE_DIR:
                raise SystemExit(f"{path.name}: '|' outside the legacy example columns in {h}: {c!r}")
    out = "\n".join("\t".join(r) for r in [header] + rows) + "\n"
    path.write_bytes(out.encode("utf-8"))


class Recorder:
    def __init__(self):
        self.inferred: list[list[str]] = []
        self.ledger: list[list[str]] = []
        self.fragments: list[list[str]] = []

    def infer(self, file, key, column, value, evidence):
        self.inferred.append([file, key, column, value, evidence])

    def land(self, v1_file, v1_key, v1_col, fragment, disposition, dest_file="", dest_key="",
             dest_col="", dest_value="", reason=""):
        if disposition == "verbatim":
            fragment = dest_value = ""  # the whole v1 cell; loss_check compares the cells directly
        self.ledger.append([v1_file, v1_key, v1_col, fragment, disposition, dest_file, dest_key,
                            dest_col, dest_value, reason])

    def cohort(self, v1_file, concept, column, text):
        self.fragments.append([v1_file, concept, column, text])


def split_segments(text: str) -> list[str]:
    return [s.strip() for s in text.split(";") if s.strip()]


def is_synonym(seg: str) -> bool:
    words = seg.split()
    return (
        words[0] not in ("SNOMED", "LOINC", "The", "A", "An")
        and not seg.startswith("See also")
        and len(seg) <= 60
        and len(words) <= 6
        and not seg.endswith(".")
        and not re.search(r"\b(is|are|that|when|how)\b", seg)
    )


def build(v1: V1Source, rec: Recorder):
    concepts_out: dict[str, list[dict[str, str]]] = {}
    ids_seen: dict[str, str] = {}
    concept_ids: dict[tuple[str, str], str] = {}  # (class, concept) -> id

    raw: dict[str, list[dict[str, str]]] = {}
    for cls in CLASSES:
        fname = f"{cls} Concepts.tsv"
        header, rows = v1.read(fname)
        for h in header:
            if h not in VERBATIM and h not in ("other units and conversion", "conversion source"):
                raise SystemExit(f"{fname}: unmapped v1 column {h!r}")
        raw[cls] = rows
        for r in rows:
            cid = slug(r["Concept"])
            if cid in ids_seen:
                raise SystemExit(f"concept_id collision {cid!r}: {ids_seen[cid]} and {cls}")
            ids_seen[cid] = cls
            concept_ids[(cls, r["Concept"])] = cid

    # ---- Concepts files
    for cls in CLASSES:
        fname = f"{cls} Concepts.tsv"
        out_rows = []
        for r in raw[cls]:
            cid = concept_ids[(cls, r["Concept"])]
            o = {c: "" for c in concept_cols(cls)}
            o["concept_id"] = cid
            o["lifecycle"] = "active"
            for v1c, v2c in VERBATIM.items():
                val = r.get(v1c, "")
                if not val:
                    continue
                if v1c == "CURIE" and cls in ("MeasurementObservation", "SdohObservation"):
                    continue  # moves to Codes.tsv below
                o[v2c] = val
                rec.land(fname, r["Concept"], v1c, val, "verbatim", fname, cid, v2c, val)
            if cls in VERIFIED_CLASSES:
                o["verified"] = "legacy"
            if cls == "Condition" and not o["status_class"]:
                o["status_class"] = "unclassified"
            if cls == "Condition":
                if r["Concept"] in RELATIVE_YES:
                    o["may_refer_to_relative"] = "yes"
                    rec.infer(fname, cid, "may_refer_to_relative", "yes", RELATIVE_YES[r["Concept"]])
                else:
                    o["may_refer_to_relative"] = "no"
            if cls == "MeasurementObservation":
                name = r["Concept"]
                if "fasting" in name.lower():
                    o["context_activity"] = "FASTING"
                    rec.infer(fname, cid, "context_activity", "FASTING",
                              f"concept name '{name}' states fasting")
            out_rows.append(o)
        missing = set(RELATIVE_YES) - {r["Concept"] for r in raw["Condition"]}
        assert not missing or cls != "Condition", missing
        out_rows.sort(key=lambda o: o["concept_id"])
        concepts_out[cls] = out_rows

    codes: list[dict[str, str]] = []
    conversions: list[dict[str, str]] = []

    # ---- Codes from MeasurementObservation Variables
    vh, vrows = v1.read(VARIABLES_FILE)
    assert vh == ["Concept", "Variable", "CURIE", "variable description", "VT notes"], vh
    vf = VARIABLES_FILE
    mo_names = {r["Concept"] for r in raw["MeasurementObservation"]}
    by_concept: dict[str, list[dict[str, str]]] = {}
    curies_seen = set()
    for r in vrows:
        if r["Concept"] not in mo_names:
            raise SystemExit(f"Variables concept {r['Concept']!r} has no MO Concepts row")
        if r["CURIE"] in curies_seen:
            raise SystemExit(f"duplicate Variables CURIE {r['CURIE']}")
        curies_seen.add(r["CURIE"])
        by_concept.setdefault(r["Concept"], []).append(r)

    for concept, rows in by_concept.items():
        cid = concept_ids[("MeasurementObservation", concept)]
        answers = [r for r in rows if "(value_enum code, not observation_type)" in r["Variable"]]
        obs = [r for r in rows if r not in answers]
        explicit_default = [r for r in obs if VT_DEFAULT_RE.match(r["VT notes"])]
        if concept in NO_DEFAULT:
            assert not explicit_default and concept not in DEFAULTS, concept
            default_curie, default_ev = None, NO_DEFAULT[concept]
        elif len(obs) == 1:
            default_curie, default_ev = obs[0]["CURIE"], None
        elif explicit_default:
            assert len(explicit_default) == 1, concept
            assert concept not in DEFAULTS, concept
            default_curie, default_ev = explicit_default[0]["CURIE"], None
        else:
            if concept not in DEFAULTS:
                raise SystemExit(f"no default rule for multi-code concept {concept!r}")
            default_curie, default_ev = DEFAULTS[concept]
            assert default_curie in {r["CURIE"] for r in obs}, concept
        for r in rows:
            curie = r["CURIE"]
            key = f"{concept}@{curie}"
            dkey = f"{cid}@{curie}"
            if r in answers:
                # A BDC-HM enum defines these answers, so they are not Codes rows: the value is read
                # from _generated/bdchm_slots.tsv (MeasurementObservation value_enum).
                m = re.fullmatch(r"SmokingStatus ([A-Z_]+); observation type stays (\S+)",
                                 r["variable description"])
                assert m and m.group(2) == default_curie, r
                gkey = f"MeasurementObservation|value_enum|{curie}"
                SMOKING_ANSWERS[curie] = m.group(1)
                rec.land(vf, key, "Concept", r["Concept"], "dropped",
                         reason=f"the answer {curie} is a BDC-HM value_enum value, not a {r['Concept']} code")
                rec.land(vf, key, "CURIE", curie, "generated", GENERATED_SLOTS, gkey, "title", m.group(1))
                label = r["Variable"].replace(" (value_enum code, not observation_type)", "")
                rec.land(vf, key, "Variable", label, "dropped",
                         reason=f"display name of the BDC-HM value {m.group(1)} (its title)")
                rec.land(vf, key, "Variable", "(value_enum code, not observation_type)", "generated",
                         GENERATED_SLOTS, gkey, "title", m.group(1))
                rec.land(vf, key, "variable description", f"SmokingStatus {m.group(1)}", "generated",
                         GENERATED_SLOTS, gkey, "title", m.group(1))
                rec.land(vf, key, "variable description", f"observation type stays {m.group(2)}",
                         "structured", "Codes.tsv", f"{cid}@{m.group(2)}", "role", "observation_type",
                         reason="the observation_type row of the same concept")
                if r["VT notes"]:
                    rec.land(vf, key, "VT notes", r["VT notes"], "dropped",
                             reason=f"moved to Rules.tsv {SMOKING_VALUE_RULE.get(m.group(1), '?')} "
                                    "(a value rule on value_enum)")
                    assert m.group(1) in SMOKING_VALUE_RULE, m.group(1)
                continue
            c = {k: "" for k in CODES_COLS}
            c.update(concept_id=cid, curie=curie, verified="legacy")
            rec.land(vf, key, "Concept", r["Concept"], "structured", "Codes.tsv", dkey, "concept_id", cid)
            rec.land(vf, key, "CURIE", curie, "verbatim", "Codes.tsv", dkey, "curie", curie)
            use_when: list[str] = []
            notes: list[str] = []
            c["role"] = "observation_type"
            if r["Variable"]:
                c["label"] = r["Variable"]
                rec.land(vf, key, "Variable", r["Variable"], "verbatim", "Codes.tsv", dkey,
                         "label", r["Variable"])
            c["is_default"] = "yes" if curie == default_curie else "no"
            if concept in NO_DEFAULT:
                rec.infer("Codes.tsv", dkey, "is_default", "no", default_ev)
            elif len(obs) > 1 and not explicit_default:
                rec.infer("Codes.tsv", dkey, "is_default", c["is_default"],
                          DEFAULTS[concept][1] if curie == default_curie
                          else f"default is {default_curie}")
            elif default_ev and curie == default_curie:
                rec.infer("Codes.tsv", dkey, "is_default", "yes", default_ev)
            if curie in QUALIFIERS:
                assert len(obs) > 1 or concept in NO_DEFAULT, curie
                q, ev = QUALIFIERS[curie]
                for part in q.split(";"):
                    assert part.split("=")[0] in QUALIFIER_KEYS, q
                c["qualifier"] = q
                rec.infer("Codes.tsv", dkey, "qualifier", q, ev)
            if curie in IMPLIES:
                c["implies_slots"], ev = IMPLIES[curie]
                rec.infer("Codes.tsv", dkey, "implies_slots", c["implies_slots"], ev)
            # description -> synonyms / use_when
            desc = r["variable description"]
            syn: list[str] = []
            desc_rest: list[str] = []
            seen: set[str] = set()
            for seg in split_segments(desc):
                if seg in seen:
                    rec.land(vf, key, "variable description", seg, "dropped",
                             reason="repeats an earlier segment of the same cell")
                    continue
                seen.add(seg)
                if seg in ("SNOMED", "LOINC"):
                    rec.land(vf, key, "variable description", seg, "dropped",
                             reason="bare vocabulary name; the vocabulary is a property of "
                                    "the OMOP code")
                    continue
                if r["Variable"] and seg.casefold() == r["Variable"].casefold():
                    rec.land(vf, key, "variable description", seg, "dropped",
                             reason="identical to the label (v1 Variable)")
                    continue
                if (curie, seg) in SYNONYM_DROP:
                    rec.land(vf, key, "variable description", seg, "dropped",
                             reason=SYNONYM_DROP[(curie, seg)])
                    continue
                if is_synonym(seg):
                    syn.append(seg)
                    rec.land(vf, key, "variable description", seg, "fragment", "Codes.tsv",
                             dkey, "synonyms", seg)
                else:
                    desc_rest.append(seg)
                    rec.land(vf, key, "variable description", seg, "fragment", "Codes.tsv",
                             dkey, "notes", seg)
            c["synonyms"] = "; ".join(syn)
            if syn:
                rec.infer("Codes.tsv", dkey, "synonyms", c["synonyms"],
                          "segments of v1 variable description classified as short names")
            # VT note
            vt = r["VT notes"]
            if vt:
                frag = VT_COHORT_FRAGMENTS.get(curie)
                if frag:
                    assert frag in vt, curie
                    rec.cohort(vf, concept, "VT notes", frag)
                    rec.land(vf, key, "VT notes", frag, "cohort_fragment",
                             "_migration/cohort_fragments.tsv", concept, "text", frag)
                    vt_rest = vt.replace(" " + frag, "")
                    vt_span = vt.split(" " + frag)[0]
                else:
                    vt_rest = vt_span = vt
                if VT_DEFAULT_RE.match(vt_rest):
                    assert c["is_default"] == "yes", (curie, vt)
                    rec.land(vf, key, "VT notes", vt_span, "structured", "Codes.tsv", dkey,
                             "is_default", "yes")
                elif VT_USE_ONLY_RE.match(vt_rest):
                    assert c["qualifier"], (curie, vt)
                    rec.land(vf, key, "VT notes", vt_span, "structured", "Codes.tsv", dkey,
                             "qualifier", c["qualifier"])
                elif curie in VT_NOTE_IS_HM_GAP:
                    assert vt_rest == vt_span and "BDC-HM" in vt_rest, curie
                    rec.land(vf, key, "VT notes", vt_rest, "dropped", reason=_HM_GAP_REASON)
                elif curie in VT_NOTE_IS_REASON:
                    assert vt_rest == vt_span, curie
                    notes.append(vt_rest)
                    rec.land(vf, key, "VT notes", vt_rest, "fragment", "Codes.tsv", dkey,
                             "notes", vt_rest)
                    rec.infer("Codes.tsv", dkey, "notes", vt_rest,
                              "v1 VT note gives a code-choice reason or BDC-HM status, not a "
                              "condition of use")
                else:
                    assert vt_rest == vt_span, curie
                    use_when.append(vt_rest)
                    rec.land(vf, key, "VT notes", vt_rest, "fragment", "Codes.tsv", dkey,
                             "use_when", vt_rest)
                    rec.infer("Codes.tsv", dkey, "use_when", vt_rest,
                              "v1 VT note states when the code applies")
            notes.extend(["; ".join(desc_rest)] if desc_rest else [])
            if desc_rest:
                rec.infer("Codes.tsv", dkey, "notes", "; ".join(desc_rest),
                          "segments of v1 variable description that are definitions or "
                          "vocabulary references, not short names")
            c["use_when"] = "; ".join(use_when)
            c["notes"] = " ".join(notes)
            codes.append(c)
        n_def = sum(1 for c in codes if c["concept_id"] == cid and c["is_default"] == "yes")
        assert n_def == (0 if concept in NO_DEFAULT else 1), (concept, n_def)

    mo_without_codes = sorted(mo_names - set(by_concept))

    # ---- Sdoh codes
    sf = "SdohObservation Concepts.tsv"
    for r in raw["SdohObservation"]:
        cid = concept_ids[("SdohObservation", r["Concept"])]
        if r["CURIE"]:
            dkey = f"{cid}@{r['CURIE']}"
            codes.append({**{k: "" for k in CODES_COLS}, "concept_id": cid, "curie": r["CURIE"],
                          "role": "observation_type", "is_default": "yes", "verified": "legacy"})
            rec.land(sf, r["Concept"], "CURIE", r["CURIE"], "verbatim", "Codes.tsv", dkey, "curie",
                     r["CURIE"])
            rec.infer("Codes.tsv", dkey, "role", "observation_type",
                      "v1 Sdoh Concepts CURIE is the SdohEnum observation_type key")
        if r["Concept"] in SDOH_CATEGORY:
            key, ev = SDOH_CATEGORY[r["Concept"]]
            codes.append({**{k: "" for k in CODES_COLS}, "concept_id": cid, "curie": key,
                          "role": "category", "verified": "legacy"})
            rec.infer("Codes.tsv", f"{cid}@{key}", "role", "category", ev)

    # ---- Conversions
    for cls, convfile in (("MeasurementObservation", "MeasurementObservation Concepts.tsv"),
                          ("SdohObservation", sf)):
        for r in raw[cls]:
            text = r.get("other units and conversion", "")
            if not text:
                assert not r.get("conversion source"), r["Concept"]
                continue
            cid = concept_ids[(cls, r["Concept"])]
            concept = r["Concept"]
            rows_out = []
            if cls == "SdohObservation":
                src_cell = r.get("conversion source", "")
                for (u, op, f, off, aw, ev) in SDOH_CONV[concept]:
                    source = f"{src_cell} -- v1: {text}" if src_cell else f"v1: {text}"
                    rows_out.append(((u, op, f, off, aw, source), ev))
                    dkey = f"{cid}@{u}"
                    rec.land(convfile, concept, "other units and conversion", text, "fragment",
                             "Conversions.tsv", dkey, "source", text)
                    if src_cell:
                        rec.land(convfile, concept, "conversion source", src_cell, "fragment",
                                 "Conversions.tsv", dkey, "source", src_cell)
            elif concept in CONV_OVERRIDES:
                expect, cohort_frags, rows = CONV_OVERRIDES[concept]
                if text != expect:
                    raise SystemExit(f"v1 conversion text changed for {concept!r}: {text!r}")
                for frag in cohort_frags:
                    assert frag in text
                    rec.cohort(convfile, concept, "other units and conversion", frag)
                    rec.land(convfile, concept, "other units and conversion", frag,
                             "cohort_fragment", "_migration/cohort_fragments.tsv", concept, "text",
                             frag)
                for (u, op, f, off, aw, seg, ev) in rows:
                    source = f"v1: {seg}"
                    rows_out.append(((u, op, f, off, aw, source), ev))
                    if seg in CLEANED_ORIG:
                        rec.land(convfile, concept, "other units and conversion", CLEANED_ORIG[seg],
                                 "fragment_cleaned", "Conversions.tsv", f"{cid}@{u}", "source", seg,
                                 reason="cohort names removed; the cohort clause is in "
                                        "cohort_fragments.tsv")
                    else:
                        rec.land(convfile, concept, "other units and conversion", seg, "fragment",
                                 "Conversions.tsv", f"{cid}@{u}", "source", seg)
            else:
                for seg in split_segments(text):
                    m = SIMPLE_CONV_RE.match(seg)
                    if not m:
                        raise SystemExit(f"unparsed conversion for {concept!r}: {seg!r}")
                    op = "multiply" if m.group("op") == "x" else "divide"
                    u = m.group("unit")
                    rows_out.append(((u, op, m.group("factor"), "", "", f"v1: {seg}"),
                                     f"v1 '{seg}'"))
                    rec.land(convfile, concept, "other units and conversion", seg, "fragment",
                             "Conversions.tsv", f"{cid}@{u}", "source", seg)
            units = [ro[0][0] for ro in rows_out]
            assert len(units) == len(set(units)), (concept, units)
            for (u, op, f, off, aw, source), ev in rows_out:
                conversions.append(dict(zip(CONV_COLS, [cid, u, op, f, off, aw, source])))
                rec.infer("Conversions.tsv", f"{cid}@{u}", "operation", op, ev)

    return concepts_out, codes, conversions, mo_without_codes


def verify_bdchm(path: Path, codes, concepts_out) -> list[str]:
    import yaml

    schema = yaml.safe_load(path.read_text(encoding="utf-8"))
    enums = schema["enums"]

    def keys(e):
        return set((enums[e].get("permissible_values") or {}).keys())

    def titles(e):
        return {k: (v or {}).get("title") for k, v in (enums[e].get("permissible_values") or {}).items()}

    problems = []
    smoking = titles("SmokingStatusObservationTypeEnum")
    for curie, title in SMOKING_ANSWERS.items():
        if smoking.get(curie) != title:
            problems.append(f"smoking answer {curie}={title} not in SmokingStatusObservationTypeEnum")
    if "SmokingStatusObservationTypeEnum" not in (enums["BaseObservationValueEnum"].get("inherits") or []):
        problems.append("BaseObservationValueEnum no longer inherits SmokingStatusObservationTypeEnum")
    slot_enum = {
        "body_position": "BodyPositionEnum",
        "context.relative_timing": "RelativeTimingEnum",
        "context.activity.activity_type": "ActivityTypeEnum",
    }
    for c in codes:
        if c["role"] == "answer":
            if smoking.get(c["curie"]) != c["answer_value"]:
                problems.append(f"answer {c['curie']}={c['answer_value']} not in SmokingStatus enum")
        if c["role"] == "category" and c["curie"] not in keys("GravityDomainEnum"):
            problems.append(f"category {c['curie']} not in GravityDomainEnum")
        if c["role"] == "observation_type" and c["concept_id"] in (
                "education_level", "family_income", "occupation") and c["curie"] not in keys("SdohEnum"):
            problems.append(f"Sdoh observation_type {c['curie']} not in SdohEnum")
        for pair in filter(None, c["implies_slots"].split(";")):
            slot, val = pair.split("=")
            if val not in keys(slot_enum[slot]):
                problems.append(f"implies_slots {pair} not in {slot_enum[slot]}")
    for o in concepts_out["MeasurementObservation"]:
        if o["context_activity"] and o["context_activity"] not in keys("ActivityTypeEnum"):
            problems.append(f"context_activity {o['context_activity']} not in ActivityTypeEnum")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--v1-rev", default=DEFAULT_REV, help="git revision holding the v1 guide files")
    g.add_argument("--v1-dir", type=Path, help="directory holding the v1 guide files")
    ap.add_argument("--bdchm", type=Path, help="BDC-HM schema YAML to verify enum keys against")
    args = ap.parse_args(argv)

    v1 = V1Source(None if args.v1_dir else args.v1_rev, args.v1_dir)
    rec = Recorder()
    concepts_out, codes, conversions, mo_without_codes = build(v1, rec)

    for c in codes + conversions:
        for k, v in c.items():
            if k in ("source",):
                continue
            if COHORT_RE.search(v):
                raise SystemExit(f"cohort name in {k}: {v!r}")
    for c in conversions:
        if COHORT_RE.search(c["source"]):
            raise SystemExit(f"cohort name in Conversions source: {c['source']!r}")

    if args.bdchm:
        problems = verify_bdchm(args.bdchm, codes, concepts_out)
        if problems:
            raise SystemExit("BDC-HM verification failed:\n  " + "\n  ".join(problems))
        print(f"BDC-HM enum keys verified against {args.bdchm}")
    else:
        print("WARNING: --bdchm not given; enum keys not verified", file=sys.stderr)

    MIG_DIR.mkdir(exist_ok=True)
    for cls in CLASSES:
        cols = concept_cols(cls)
        write_tsv(GUIDE_DIR / f"{cls} Concepts.tsv", cols,
                  [[o[c] for c in cols] for o in concepts_out[cls]])
    codes.sort(key=lambda c: (c["concept_id"], c["role"], c["curie"]))
    write_tsv(GUIDE_DIR / "Codes.tsv", CODES_COLS, [[c[k] for k in CODES_COLS] for c in codes])
    conversions.sort(key=lambda c: (c["concept_id"], c["from_unit"]))
    write_tsv(GUIDE_DIR / "Conversions.tsv", CONV_COLS,
              [[c[k] for k in CONV_COLS] for c in conversions])
    write_tsv(GUIDE_DIR / "Slot Examples.tsv", SLOT_EXAMPLE_COLS, slot_examples(v1))
    write_tsv(GUIDE_DIR / "manifest.tsv", ["key", "value"],
              [["guide_version", "2.0.0-draft"], ["bdchm_ref", "fba4a521211baee71eeb62d24d2bdf951b87b47c"], ["schema_version", "1"],
               ["bdchm_tag", ""]])

    rec.inferred.sort()
    write_tsv(MIG_DIR / "inferred_cells.tsv", ["file", "key", "column", "value", "evidence"],
              rec.inferred)
    rec.fragments.sort()
    write_tsv(MIG_DIR / "cohort_fragments.tsv", ["v1_file", "concept", "column", "text"],
              rec.fragments)
    write_tsv(MIG_DIR / "cell_ledger.tsv",
              ["v1_file", "v1_key", "v1_column", "v1_fragment", "disposition", "dest_file",
               "dest_key", "dest_column", "dest_value", "reason"], rec.ledger)

    # Remove the Variables file only when every v1 row is a Codes row or a BDC-HM enum value.
    _, vrows = v1.read(VARIABLES_FILE)
    code_keys = {(c["concept_id"], c["curie"]) for c in codes}
    unrep = [r for r in vrows if (slug(r["Concept"]), r["CURIE"]) not in code_keys
             and r["CURIE"] not in SMOKING_ANSWERS]
    if unrep:
        raise SystemExit(f"{len(unrep)} Variables rows not in Codes.tsv; not removing")
    vpath = GUIDE_DIR / VARIABLES_FILE
    if vpath.exists():
        vpath.unlink()

    print(f"v1 source: {v1.describe()}")
    for cls in CLASSES:
        print(f"  {cls} Concepts.tsv: {len(concepts_out[cls])} rows")
    print(f"  Codes.tsv: {len(codes)} rows; Conversions.tsv: {len(conversions)} rows")
    print(f"  inferred cells: {len(rec.inferred)}; cohort fragments: {len(rec.fragments)}")
    if mo_without_codes:
        print(f"  MO concepts with no Variables row (no code): {mo_without_codes}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
