# _generated -- do not edit

Generated from BDC-HM `fba4a521211baee71eeb62d24d2bdf951b87b47c` (the pinned `bdchm_ref` in manifest.tsv unless built with
`--bdchm-ref`). Rebuild with `python study_guide_VT/tools/build_generated.py`;
`tools/check_guides.py` fails when
`bdchm_slots.tsv` or this README differs from a fresh build.

- `bdchm_slots.tsv` -- every slot of the study-guide classes and the classes nested in them:
  one slot row (`required`, `range`, the slot's `description`), then one row per permissible
  value of an enum range (`enum key`, `title`, `meaning`, the value's `description`). Enums open
  over an ontology (`reachable_from`) list no values. Answers a BDC-HM enum defines are read
  from here, never copied into `Codes.tsv`.
- Ontology-backed enums (MONDO, HP and the other `reachable_from` enums) are checked by CURIE
  prefix only: `check_guides.py` accepts any code with the enum's source prefix, without checking
  that it lies in the enum's subtree.
- Conformance gaps are not stored here: `check_guides.py --gaps-out <file outside study_guide_VT>`
  lists the guide codes that are not a permissible value of their slot's range at the pinned ref
  (WARN; CI attaches the file to each run).
