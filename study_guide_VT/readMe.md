# Study guides

These files define the BDC priority concepts: which concepts we harmonize, the code for
each one, and how to fill each BDC-HM slot. They replace the V1 and V2 priority-variable
lists.

## Changes and approval

- `main` is the source of truth. A change is approved when its pull request is merged to
  `main`.
- Releases are tagged, so each pipeline run can record which version it used.
- List every renamed concept in the pull request (old name -> new name), so downstream
  users can carry the change over.
- The files hold agreed rules only. Questions and proposals go in the pull request, not in
  the files.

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

## Shared columns

- `target unit` -- the UCUM unit the harmonized value is delivered in.
- `other units and conversion` -- source units seen and how to convert them. Blank when
  none is needed.
- `output file` -- the transform file the concept is written to, without `.yaml`. Several
  concepts may share a file. It decides only where output goes, never what the concept is.
  If production writes a concept to a different file, this column wins.
- `observation set` -- concepts with the same value are written together as one
  `MeasurementObservationSet`. Blank for concepts written on their own.
- `Example source variable labels` and `Example source variable description` -- real dbGaP
  text, copied exactly (typos included) and separated by `|`. They are used to match source
  variables.
- `VT notes` -- optional short notes from the harmonization team, with no tabs, line breaks
  or `|`.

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
- Don't use retired codes: unknown sex, race and ethnicity is `OMOP:45877986`, not
  `OMOP:8552`; moderate severity is `MODERATE` (`OMOP:4285732`), not `OMOP:3272197`.

## Missing vs UNKNOWN

This applies to every class.

- A missing code (a period, `M` or `Missing`) writes no row. For Person and Demography,
  which have one record per participant, the slot is left empty.
- Refused, don't know, and asked-but-not-answered write `UNKNOWN`
  (`UNKNOWN_IF_EVER_SMOKED` for smoking), so a researcher can see the question was asked.
- If the slot has no `UNKNOWN` value, leave it empty.

## Specimen

Use the generic blood code unless the variable says serum or plasma. Use a serum or plasma
code only when the variable names it.
