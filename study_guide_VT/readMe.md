# Study guides

These files are the authority of record for BDC harmonization targets: which concepts are
harmonized, the code for each, and how every BDC-HM slot is filled. They give unambiguous,
machine-usable rules for matching source variables to concepts and for writing transform
specs, so the same source variable always yields the same harmonized output.

## Changes and approval

- `main` is the source of truth. A change is approved when its pull request is merged to
  `main`.
- Releases are tagged, so each pipeline run can record which version it used.
- List every renamed concept in the pull request (old name -> new name), so downstream
  users can carry the change over.
- The files hold agreed rules only. Questions and proposals go in the pull request, not in
  the files.
- BDC-HM version: these guides are written against BDC-HM `main` at commit `fba4a52`
  (2026-12-03). Each release names the BDC-HM commit or tag it was checked against.

## Files

Each BDC-HM class has its own files, named with the exact class name:

- `<Class> Concepts.tsv` -- one row per concept.
- `<Class> Variables.tsv` -- one row per code, for classes whose concepts can have several
  codes.
- `<Class> Metadata.tsv` -- how to fill each BDC-HM slot, with examples.

Each file's first row names its columns. Every Concepts file names the concept in
`Concept` and describes it in `Concept Description`.

## Concept names

The concept name links the files to each other and to the harmonization pipeline.

- Spell each name exactly the same everywhere, including capitals, punctuation and spaces.
- Every row repeats its concept or slot name. A blank cell never means "same as above".

## Codes

- Prefer ontology codes: Mondo or HPO for conditions; OBA, CMO and similar for
  measurements. Use an OMOP code (LOINC, SNOMED) only when no suitable ontology code exists.
- When a concept has several codes, use the most specific one the source variable supports
  (for example serum vs plasma, or sitting vs standing).
- Only enter a code that has been looked up and confirmed in its source vocabulary.

## Columns

Not every file has every column.

Concepts and Variables files:

- `Concept` -- the concept name, the join key across files (see Concept names).
- `CURIE` -- the concept's code. Its role depends on the class:
  - Condition, Procedure and DrugExposure: the concept code written to the record.
  - MeasurementObservation: codes live in the `Variables` file, one per variable.
  - SdohObservation: the `observation_type` value.
  - Person and Demography: identifies the concept; it is not emitted, the slot carries the
    meaning.
- `Concept Description` -- what the concept is, which BDC-HM slots it fills, and what it
  includes and excludes.
- `target unit` -- the UCUM unit the harmonized value is delivered in.
- `other units and conversion` -- source units seen and how to convert them. Blank when
  none is needed.
- `conversion source` -- where a unit or conversion was checked.
- `data type` -- the value type written (`enum` or `decimal or text`).
- `output file` -- the transform file the concept is written to, without `.yaml`. Several
  concepts may share a file. It decides only where output goes, never what the concept is.
  Where an existing transform file uses a different name, this column wins.
- `observation set` -- the value names a set type. Concepts with the same value are written
  together as `MeasurementObservationSet`s, one set per source table, visit and
  bronchodilator timing (see Observation sets). Blank for concepts written on their own.
- `status class` (Condition) -- `permanent`, `episodic`, or blank. Blank means not yet
  classified; the condition_status rules in Condition Metadata say how each class is used.
- `Example source variable labels` and `Example source variable description` -- real dbGaP
  text, copied exactly (typos included) and separated by `|`. They are used to match source
  variables. The form `DESCRIPTION: code=label`, or `DESCRIPTION: label` for a free-text
  value, is the variable's description plus one value; it is used when one variable is split
  across concepts by value.
- `VT notes` -- optional short notes from the harmonization team, with no tabs, line breaks
  or `|`.
- `Variable` (Variables file) -- names one code of a concept. Required when the concept has
  more than one code; may be blank when it has one.
- `variable description` (Variables file) -- what that code means and when to use it.

Metadata files:

- `bdchm slot` -- the BDC-HM slot. A bare name is a slot of the file's own class. A slot of
  a nested class is written `Class.slot` (for example `Quantity.unit`,
  `CauseOfDeath.order`, `Context.relative_timing`, `Activity.time_duration`). A bare class
  name (`Quantity`, `Context`, `Activity`) heads that class's rows; its `required`,
  `bdchm value enum` and `code` cells are blank.
- `required` -- `yes` if BDC-HM marks the slot required on that class (an identifier slot
  counts as required), otherwise `no`. Blank on enum-value rows.
- `bdchm value enum` -- blank on a slot row; on a value row, the enum value's name.
- `code` -- on a value row of an enum keyed by code, the value's code (for example
  `OMOP:8507` for `MALE`). Blank for enums keyed by name and on slot rows.
- `description` -- how to fill the slot or when to use the value.
- `Example source variable description` -- real dbGaP descriptions of variables that fill
  this slot or value, separated by `|`.

`|` appears only in the two Example columns.

## Observation sets

- Write one set per measurement event: the members measured from the same source table on
  the same occasion. Spirometry before and after a bronchodilator is two sets in the same
  file.
- Sharing an output file does not make a set.
- A set has no code of its own; each member carries its own code. Settings such as body
  position, method and bronchodilator timing go on each member.

## Enum values

- For an enum keyed by code (such as sex, race or ethnicity), the transform may use the
  value's name (for example `MALE`) or its code. Where a value has no name, use the code.
  The ingest writes the code.
- For an enum keyed by name (such as provenance or condition status), use the name.
- Don't use retired codes where BDC-HM has replaced them: unknown sex, race and ethnicity
  is `OMOP:45877986`, not `OMOP:8552`; moderate severity is `MODERATE` (`OMOP:4285732`).
  Exception: OccupationTypeEnum still keys its unknown value as `OMOP:8552`, so occupation
  uses it until BDC-HM changes it.

## Missing vs UNKNOWN

This applies to every class.

- A blank or a period is a missing code and writes no row, even when the codebook labels it
  'UNKNOWN' (FHS), unless the codebook gives it a substantive meaning (ARIC `OCCUPN01` '.' =
  Never worked).
- Any other code is judged by its label in that variable's codebook, never by its character:
  a code whose label or value says missing writes no row (ARIC 'T' and 'A' labelled Missing;
  SPIROMICS code 'Missing', even when its label reads '... use unknown'); a code labelled
  don't know, refused or unknown is `UNKNOWN` (JHS PDSA28A 'M' = Refused, HCHS 'Q' =
  DK/Refuse). The same character means different things across cohorts
  (ARIC sex 'M' = Male; CHS '9' = MISSING in Years 3-4 and DON'T KNOW elsewhere).
- Refused, don't know, and asked-but-not-answered write `UNKNOWN`
  (`UNKNOWN_IF_EVER_SMOKED` for smoking), so a researcher can see the question was asked.
- If the slot has no `UNKNOWN` value, leave it empty.
- In a numeric variable, a number the codebook labels missing, not valid or not calculated
  (for example -9, -99, 999, -999, 9999) is not a value and writes no row.
- A missing code or sentinel in a variable that fills only a secondary slot (an age, date,
  unit or other detail of a record), and any missing code for Person or Demography, leaves
  that slot empty; it does not remove the record.
- Read each variable's codebook for the code that means yes: CARDIA exam variables code
  1 = No and 2 = Yes (only the `ESP_` flags use 0/1).
- An example label matches a source variable only when the description matches too; short
  labels such as EVENT, DIAB, INSULIN, Income or SBPA12 recur in other cohorts with other
  meanings.

## Visits

Cohort visit rules, for every class:

- JHS: VISIT or [Visit N] is a contact occasion; 1, 6, 9 = Exam 1, 2, 3 (trust VISIT over
  the label); any other VISIT value goes to review.
- CARDIA: an exam table, whose name is a letter A-G followed by a digit (A4F09, B2F09HBP,
  F1F10), takes its visit from that letter (A = Year 0, B = Year 2, C = Year 5, D = Year 7,
  E = Year 10, F = Year 15, G = Year 20); '[Exam N]' in a description is the exam's order
  number (Exam 3 = Year 5). Every other table takes no exam visit from its name: Y and Z
  event and death forms, MORBID06, LTSMK, PACKYEARSY0, the follow-up and hospitalisation
  tables (AFLWUP1 to EFLWUP1, AFLWUPT1 to DFLWUPT1), DEATH06, CARE_, CENTER, GENEVA_,
  HeartGO_, PAGE_ and CARDIA_Cohort_ tables.
- MESA: when a label names an exam that belongs to another collection (Air and Family
  tables reuse Classic 'EXAM 1' labels), the source table sets the visit.
- WHI: the visit comes from `*VTYP` and `*VY` (1 = screening; 3 with VY = n = Year n), never
  the form number; any other `*VTYP` value (2 = Semi-Annual visit, 4 = Non-Routine visit)
  goes to review.

## Specimen

Use the generic blood code unless the variable says serum or plasma. Use a serum or plasma
code only when the variable names it.
