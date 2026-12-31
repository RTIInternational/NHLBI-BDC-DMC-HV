# Study guides

These files are the authority of record for BDC harmonization targets: which concepts are
harmonized, the code for each, and the agreed rules for matching source variables to concepts
and writing transform specs, so the same source variable always yields the same harmonized
output.

This readMe is orientation only. It holds no harmonization rules and no column definitions:
rules live in `Rules.tsv` and `Cohort Rules.tsv`, and every column is defined in
`_schema/columns.tsv`.

## How the files are organised

One fact lives in one cell of one file. A cell is either a curator decision that the checker
validates, a fact generated from its real source, or prose for people and the matching model.
The guides own judgment; BDC-HM owns structure (classes, slots, required flags, enums), which
the guides reference but never restate.

| File | What it is for |
|---|---|
| `<Class> Concepts.tsv` | One row per harmonized concept, one file per BDC-HM class (Condition, DrugExposure, MeasurementObservation, Procedure, Demography, Person, SdohObservation). `concept_id` is the stable key that joins every file. |
| `Codes.tsv` | Every code that is not a concept's single concept-role code: measurement and observation-type codes, category codes, alternates, and answer codes the guide chooses that no BDC-HM enum defines, with the qualifiers that choose between them. An answer a BDC-HM enum defines (for example a smoking-status value) is read from `_generated/bdchm_slots.tsv` and never copied here. |
| `Conversions.tsv` | One row per concept and source unit: how a source unit converts to the concept's target unit. |
| `Rules.tsv` | Principles and slot rules, each stated once and cohort-free. Other files cite a rule by its `rule_id`. |
| `Cohort Rules.tsv` | Every cohort-specific clause, keyed by cohort and by the rule it is an instance of. |
| `Answer Words.tsv` | The closed word lists the rules name, one row per meaning: which words in a codebook value label, or in a variable's own wording, give a slot which value (for example 'negro' or 'colored' in a race label is BLACK_OR_AFRICAN_AMERICAN), and which words in a source table's dbGaP description or name mark a table fact a rule reads (for example 'ancillary study', or a table-name segment starting 'Ancil', marks an ancillary study's table for P-VISITS-ANCILLARY). Each row cites the Rules.tsv rule it belongs to; the rule still decides precedence and exceptions. |
| `Cohort Tables.tsv` | One row per dbGaP source table: how its data were collected, what one row is, where each row's visit comes from, the variables that give age, day offset and hours fasted, and a body position its name states. The table-level facts the provenance, visit, age, fasting and body-position rules start from. |
| `Cohort Visits.tsv` | One row per visit of a cohort: its label, its order, its visit category, the table whose rows define it, and dbGaP's own wording for it. Cohort Tables rows name their visit by this label. |
| `Slot Examples.tsv` | Examples, mostly real dbGaP variable descriptions, that illustrate a slot or one of its values (for example a death-record provenance or a sister as relative), carried over from v1 exactly and frozen. Reference material, kept until review shows whether it is still needed. |
| `manifest.tsv` | Guide version, the BDC-HM commit (and tag, when there is one) the guides are checked against, and the schema version. |
| `_schema/columns.tsv` | The column dictionary: every file's columns, which are required, and their allowed values. The checker enforces it. |
| `_schema/prefixes.tsv` | Approved CURIE prefixes and the pattern each prefix's local ids must match. |
| `_generated/` | Files built from the pinned BDC-HM (`bdchm_slots.tsv`: every slot, its range, its enum keys and their descriptions). Generated; never edited by hand. |
| `tools/` | `check_guides.py` (the validator), `build_generated.py` (rebuilds `_generated/`), and the fixtures that prove each check fires. |

Every file is tab-separated UTF-8 and its first row names its columns.

## Who edits what

- **Harmonization team (curators):** the Concepts files, `Codes.tsv`, `Conversions.tsv`,
  `Rules.tsv`, `Cohort Rules.tsv` and `Answer Words.tsv`.
- **Whoever harmonizes a study:** that study's `Cohort Tables.tsv` and `Cohort Visits.tsv` rows,
  read from its dbGaP tables and documents and confirmed by that person. A value copied from
  production specs with no dbGaP basis is named in the row's `from_production` cell, so a blind run
  can withhold exactly that cell and keep the rest. Curators review the
  visit-label convention and any row where the evidence disagrees, not every row.
- **Tooling maintainers:** `_schema/` and `tools/`. A change to a column or an allowed value
  changes `_schema/columns.tsv`, the checker and its fixtures together.
- **Whoever tags a release:** `manifest.tsv`, when a release is tagged or the guides move to a new
  BDC-HM commit. After a BDC-HM move, rebuild `_generated/` with `tools/build_generated.py`.
- **Nobody** edits `_generated/` by hand.

A concept is never deleted and its `concept_id` is never renamed or reused: rename a concept by
editing its display name, and retire it by setting `lifecycle` to `retired` (with `replaced_by`
when it merges into another concept).

## Add a concept

1. Pick the Concepts file of the concept's BDC-HM class.
2. Add a row: a new `concept_id` (lowercase snake_case, never used before), the display name,
   the scope `description`, the `output_file`, and `lifecycle` `active`. Fill every other column
   `_schema/columns.tsv` marks required for that file.
3. For Condition, DrugExposure, Procedure, Demography and Person, put the concept's code in
   `curie` and the lookup that confirmed it in `verified`. For MeasurementObservation and
   SdohObservation, leave `curie` blank and add the codes to `Codes.tsv` (see Add a code).
4. Put any cohort-specific clause in `Cohort Rules.tsv`, never in the concept's prose.
5. Run the checker and fix every error.

## Add a code

1. Look the code up in its source vocabulary first: OLS, Athena, WHO ATC or RxNav (see
   P-CODES-VERIFIED in `Rules.tsv`).
2. Add a `Codes.tsv` row: the `concept_id`, the `curie`, its `role`, and the `qualifier` that
   tells it apart from the concept's other codes of the same role. Set `is_default` for an
   observation-type code (at most one `yes` per concept).
3. Record the lookup in `verified` as `<source> <yyyy-mm-dd>`.
4. Do not add an answer a BDC-HM enum already defines: find it in
   `_generated/bdchm_slots.tsv`. `role` `answer` is only for an answer code the guide chooses
   that no enum defines.
5. Run the checker. To list any code BDC-HM does not have yet, add `--gaps-out <file>` with a
   file outside `study_guide_VT/`: the checker rejects any unexpected file inside it.

## How changes are approved

- `main` is the source of truth. A change is approved when its pull request is merged to
  `main`.
- Releases are tagged, so each pipeline run can record which guide version it used. Each
  release names the BDC-HM commit or tag it was checked against (`manifest.tsv`).
- List every renamed or retired concept in the pull request, so downstream users can carry the
  change over.
- The files hold agreed content only. Questions and proposals go in the pull request
  description, not in the files.
- CI runs the checker on every pull request that touches these files. Fix every error it
  reports before asking for review.

## Checking the guides

From the repository root:

```
python study_guide_VT/tools/check_guides.py
```

It validates every file against `_schema/columns.tsv`, the approved prefixes and the BDC-HM
commit named in `manifest.tsv`, and exits non-zero on any error. Warnings are reported but do
not fail the run. Useful options:

- `--bdchm-path <bdchm.yaml>` -- check against a local copy of BDC-HM instead of fetching the
  pinned commit (use this offline).
- `--bdchm-ref <ref>` -- check against another BDC-HM ref, for example before moving the pin.
  `_generated/` is compared with a fresh build only when the ref checked is the pinned one.
- `--baseline-ids <file>` -- fail if a `concept_id` present on the base branch has disappeared.
- `--emit-ids` -- print every `concept_id` (used to produce that baseline).

Rebuild the generated files after changing the BDC-HM pin:

```
python study_guide_VT/tools/build_generated.py
```

`--gaps-out <file>` makes the checker write the guide codes BDC-HM does not list. The file is not
committed; CI writes it on each run and attaches it to the run.

The checker's own tests run with `python -m pytest -q study_guide_VT/tools/`.

## Columns

Every column of every file -- its meaning, whether it is required, and its allowed values -- is
defined in `_schema/columns.tsv`. That file is the only column reference; this readMe does not
repeat it.

## Reading columns.tsv

Each row of `_schema/columns.tsv` names a file, a column, whether the column is required, the
values it allows, and what it means.

`required` is one of:

- `yes` -- the cell may not be blank.
- `no` -- the cell may be blank.
- `if <column>=<a>|<b>` -- required when that column of the same row holds one of the listed
  values, and must be blank otherwise.

`allowed` is one of:

- blank -- any text.
- `a|b|c` -- exactly one of the listed values.
- `re:<pattern>` -- the whole cell must match the regular expression.
- `@curie` -- a `PREFIX:id` code whose prefix is in `_schema/prefixes.tsv` and whose id
  matches that prefix's pattern.
- `@curie_or_key` -- as `@curie`, or an enum key such as `EDUCATIONAL_ATTAINMENT` for a category or
  answer code.
- `@ucum` -- a UCUM unit, such as `mg/dL` or `mm[Hg]`.
- `@blank` -- always blank in this file.

When a cell fails, the checker prints the column's description, so the description says in
words what the pattern allows.
