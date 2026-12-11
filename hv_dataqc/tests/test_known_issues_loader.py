"""Resilience tests for the known_issues config loader.

A malformed known_issues YAML is human-edited documentation metadata and must
not abort the whole compare run (regression: a wrapped unquoted evidence value
in ARIC.yaml raised yaml.ScannerError and failed the entire ARIC run even though
both extract steps passed).
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

import yaml

from hv_dataqc.compare import known_issues

# Prose or placeholder suffixes no dbGaP variable name carries: a token ending
# in one names a group of pools rather than a pool, and matches no report row.
_PSEUDO_TOKEN_RE = re.compile(
    r"(_and_related\w*|_related|_sentinel|_pools?|_etc|_others?|_various|_multiple)$",
    re.IGNORECASE,
)
_CHECK_ID_RE = re.compile(r"^C\d+$")


def unreachable_reasons(entry: dict) -> list[str]:
    """Reasons *entry* can never suppress a compare result; empty when it can.

    Reachability is decided by the real matcher, ``known_issues._entry_matches``,
    against the variable field the report renders for the pool the key names
    (``tok1+tok2 [phv... / pht...]``).  On top of that, a token must look like a
    source variable name: no ``[``/``]``/whitespace (a pasted enriched label)
    and no prose or placeholder suffix (``_and_related``, ``_sentinel``, ...).
    """
    reasons: list[str] = []
    key = str(entry.get("variable_key", "")).strip()
    if not key:
        return ["empty variable_key"]
    tokens = [t.strip() for t in key.split("+")]
    if not all(tokens):
        reasons.append(f"empty token in variable_key '{key}'")
    for tok in filter(None, tokens):
        if "[" in tok or "]" in tok:
            reasons.append(f"token '{tok}' contains a bracket (pasted enriched label)")
        if any(c.isspace() for c in tok):
            reasons.append(f"token '{tok}' contains whitespace")
        if _PSEUDO_TOKEN_RE.search(tok):
            reasons.append(f"token '{tok}' is a prose/placeholder pseudo-key, not a variable name")
    checks = entry.get("checks") or []
    if not checks:
        reasons.append("no checks listed")
    rendered = "+".join(t for t in tokens if t) + " [phv00000001.v1 / pht000001.v1]"
    for check in checks:
        if not isinstance(check, str) or not _CHECK_ID_RE.match(check):
            reasons.append(f"check {check!r} is not a check ID like 'C2'")
        elif check in known_issues._NEVER_SUPPRESSED_CHECKS:
            reasons.append(f"check {check} is never suppressed")
        elif not known_issues._entry_matches(entry, check, rendered):
            reasons.append(f"does not match its own pool '{rendered}' under {check}")
    return reasons



class LoadKnownIssuesResilienceTests(unittest.TestCase):
    def _run_with_config(self, filename: str | None, text: str | None) -> list[dict]:
        tmp = tempfile.TemporaryDirectory()
        try:
            if filename is not None and text is not None:
                (Path(tmp.name) / filename).write_text(text, encoding="utf-8")
            orig = known_issues._CONFIG_DIR
            known_issues._CONFIG_DIR = Path(tmp.name)
            try:
                return known_issues.load_known_issues("testco")
            finally:
                known_issues._CONFIG_DIR = orig
        finally:
            tmp.cleanup()

    def test_valid_config_loads_entries(self) -> None:
        entries = self._run_with_config(
            "TESTCO.yaml",
            "known_issues:\n  - checks: [C2]\n    variable_key: 'x'\n",
        )
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["variable_key"], "x")

    def test_malformed_config_returns_empty_not_raises(self) -> None:
        # Exact ARIC failure mode: a "- Label: text" evidence value that wraps
        # onto an unquoted second line, which the YAML scanner cannot parse.
        bad = (
            "known_issues:\n"
            "  - checks: [C2]\n"
            "    variable_key: 'x'\n"
            "    evidence:\n"
            "      - Harmonized JSON: measurement_OMOP:4152194 n_total=208,560\n"
            "        (plain MO across all method_types combined)\n"
        )
        # Must NOT raise; returns [] so the compare run still proceeds.
        self.assertEqual(self._run_with_config("TESTCO.yaml", bad), [])

    def test_missing_config_returns_empty(self) -> None:
        self.assertEqual(self._run_with_config(None, None), [])


class KnownIssuesConfigValidityTests(unittest.TestCase):
    """CI lint: every shipped known_issues/*.yaml must parse and be well-formed.

    Catches config typos (e.g. the ARIC evidence-block quoting failure) at PR
    time, since hv_dataqc_tests.yml runs this suite on any change under
    hv_dataqc/** — which includes the known_issues configs.
    """

    def test_all_known_issues_configs_parse_and_are_well_formed(self) -> None:
        config_dir = known_issues._CONFIG_DIR
        files = sorted(config_dir.glob("*.yaml"))
        self.assertTrue(files, f"no known_issues configs found in {config_dir}")
        for f in files:
            with self.subTest(config=f.name):
                try:
                    data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
                except yaml.YAMLError as exc:
                    self.fail(f"{f.name} is not valid YAML: {exc}")
                self.assertIsInstance(data, dict, f"{f.name}: top level must be a mapping")
                entries = data.get("known_issues")
                self.assertIsInstance(entries, list, f"{f.name}: 'known_issues' must be a list")
                for i, entry in enumerate(entries):
                    self.assertIsInstance(entry, dict, f"{f.name}[{i}]: entry must be a mapping")
                    self.assertIsInstance(
                        entry.get("checks"), list, f"{f.name}[{i}]: 'checks' must be a list"
                    )
                    self.assertIn("variable_key", entry, f"{f.name}[{i}]: missing 'variable_key'")

    def test_all_variable_keys_are_match_reachable(self) -> None:
        """Every entry must be able to suppress a compare result.

        See ``unreachable_reasons`` for the authoring errors rejected; each one
        leaves an entry that silently suppresses nothing.
        """
        config_dir = known_issues._CONFIG_DIR
        for f in sorted(config_dir.glob("*.yaml")):
            data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            for i, entry in enumerate(data.get("known_issues") or []):
                with self.subTest(config=f.name, entry=i):
                    reasons = unreachable_reasons(entry)
                    self.assertEqual(reasons, [], f"{f.name}[{i}]: " + "; ".join(reasons))


class EntryMatchingTests(unittest.TestCase):
    """Matching semantics of _entry_matches / apply_known_issues.

    Covers the single-token path (unchanged) and the pooled ``+``-joined key
    path (previously never matched; now subset-matches the pooled variable).
    """

    def test_single_token_matches_when_present(self) -> None:
        entry = {"checks": ["C2"], "variable_key": "a11mstrk"}
        self.assertTrue(
            known_issues._entry_matches(entry, "C2", "a11mstrk [phv00000001 / pht000001]")
        )

    def test_single_token_does_not_match_different_variable(self) -> None:
        entry = {"checks": ["C2"], "variable_key": "a11mstrk"}
        self.assertFalse(
            known_issues._entry_matches(entry, "C2", "e12hgt [phv00000002 / pht000001]")
        )

    def test_pooled_key_matches_its_pooled_variable(self) -> None:
        """The regression: a '+'-joined key now matches the pooled variable it
        describes (was always False before the subset fix)."""
        entry = {"checks": ["C2"], "variable_key": "crp+crp_1+crp_7+crp_8"}
        report_var = "crp+crp_1+crp_7+crp_8 [phv00000003 / pht000001]"
        self.assertTrue(known_issues._entry_matches(entry, "C2", report_var))

    def test_pooled_key_subset_miss_does_not_match(self) -> None:
        """If the pooled variable is missing one of the named source vars, the
        subset relation fails — no over-suppression of a differently-composed
        pool."""
        entry = {"checks": ["C2"], "variable_key": "crp+crp_1+crp_7+crp_8"}
        report_var = "crp+crp_1+crp_7 [phv00000003 / pht000001]"  # crp_8 absent
        self.assertFalse(known_issues._entry_matches(entry, "C2", report_var))

    def test_pooled_key_does_not_match_unrelated_single_var(self) -> None:
        """A multi-token key cannot be a subset of a single-token variable that
        merely shares one token."""
        entry = {"checks": ["C2"], "variable_key": "crp+crp_1+crp_7+crp_8"}
        self.assertFalse(
            known_issues._entry_matches(entry, "C2", "crp [phv00000003 / pht000001]")
        )

    def test_check_id_scoping_still_enforced(self) -> None:
        entry = {"checks": ["C2"], "variable_key": "crp+crp_1+crp_7+crp_8"}
        report_var = "crp+crp_1+crp_7+crp_8 [phv00000003 / pht000001]"
        self.assertFalse(known_issues._entry_matches(entry, "C7", report_var))

    def test_apply_suppresses_pooled_fail_to_skip(self) -> None:
        from hv_dataqc.compare._common import CheckResult

        results = [
            CheckResult("C2", "crp+crp_1+crp_7+crp_8 [phv00000003 / pht000001]",
                        "FAIL", "N loss detected"),
            CheckResult("C2", "unrelated [phv00000009 / pht000001]",
                        "FAIL", "N loss detected"),
        ]
        entries = [{"checks": ["C2"], "variable_key": "crp+crp_1+crp_7+crp_8",
                    "summary": "known pooled N difference", "related_issues": [651]}]
        out, n = known_issues.apply_known_issues(results, entries)
        self.assertEqual(n, 1)
        by_var = {r.variable.split(" [")[0]: r for r in out}
        self.assertEqual(by_var["crp+crp_1+crp_7+crp_8"].status, "SKIP")
        self.assertEqual(by_var["unrelated"].status, "FAIL")  # untouched


if __name__ == "__main__":
    unittest.main()
