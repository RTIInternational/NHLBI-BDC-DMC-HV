"""A yamllint directive in a spec fails Phase 1.

The repo config is the only duplicate-key guard: PyYAML keeps the last of two equal keys, so a
``# yamllint disable`` line in a spec would let a duplicated value_mappings key through.

Run: python -m pytest hv-lint/tests/test_yamllint_directives.py
"""

import importlib
import sys
from pathlib import Path

import pytest

pytest.importorskip("yamllint")

_PHASE1 = Path(__file__).resolve().parent.parent / "phase-1"
sys.path.insert(0, str(_PHASE1))
ry = importlib.import_module("run_yamllint")
sys.path.remove(str(_PHASE1))

_DUPLICATE = (
    "---\n"
    "- class_derivations:\n"
    "    Condition:\n"
    "      populated_from: pht000001\n"
    "      populated_from: pht000002\n"
)


def _spec(tmp_path: Path, text: str) -> Path:
    d = tmp_path / "X-ingest"
    d.mkdir()
    (d / "a.yaml").write_text(text, encoding="utf-8")
    return d


@pytest.mark.parametrize("directive", [
    "# yamllint disable rule:key-duplicates\n",
    "# yamllint disable-file\n",
    "#yamllint disable\n",
])
@pytest.mark.parametrize("runner", ["run_yamllint", "run_yamllint_summary"])
def test_a_directive_in_a_spec_fails(tmp_path, capsys, directive, runner):
    d = _spec(tmp_path, directive + _DUPLICATE)
    assert getattr(ry, runner)([d]) == 1
    assert "yamllint directive in a spec" in capsys.readouterr().out


def test_a_spec_with_no_directive_is_judged_by_the_config_alone(tmp_path, capsys):
    d = _spec(tmp_path, "---\n- class_derivations:\n    Condition:\n"
                        "      populated_from: pht000001\n")
    assert ry.run_yamllint([d]) == 0
    assert "yamllint directive" not in capsys.readouterr().out


_PHASE1_FORMAT_ONLY = """import sys
sys.path.insert(0, {phase1!r})
import run_phase1
run_phase1.COMPONENTS = {{k: run_phase1.COMPONENTS[k] for k in ("yamllint", "quoting")}}
sys.exit(run_phase1.main())
"""


def test_the_phase1_manager_prints_where_a_yamllint_or_quoting_finding_is(tmp_path):
    """CI runs ``run_phase1.py``, so its output is the only place a reader learns where a
    yamllint or quoting finding is. A counts-only summary there names neither file nor line."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _e2e as E
    t = E.Tree(tmp_path, "FHS")
    (t.dir / "dup.yaml").write_text(_DUPLICATE, encoding="utf-8")
    (t.dir / "quote.yaml").write_text(
        "---\n- class_derivations:\n    Condition:\n      slot_derivations:\n"
        "        condition_status:\n          value_mappings:\n"
        "            '1': '''PRESENT'''\n", encoding="utf-8")
    driver = tmp_path / "phase1_driver.py"
    driver.write_text(_PHASE1_FORMAT_ONLY.format(phase1=str(_PHASE1)), encoding="utf-8")
    res = t.run(str(driver), "--cohort", "FHS")
    assert res.returncode == 1, res.stdout + res.stderr
    assert "dup.yaml:5:" in res.stdout and "key-duplicates" in res.stdout, res.stdout
    assert "quote.yaml" in res.stdout and "Rule 1" in res.stdout, res.stdout
