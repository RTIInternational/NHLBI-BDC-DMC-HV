"""Coverage gaps from #885 part 6: a check that did not run must not read as a pass.

Run: python -m pytest hv-lint/tests/test_ci_coverage.py
"""

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

HVLINT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HVLINT / "phase-1"))
sys.path.insert(0, str(HVLINT))

import run_yamllint  # noqa: E402


def test_missing_yamllint_fails_instead_of_printing_a_clean_summary(monkeypatch):
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "yamllint" else real(name, *a))
    monkeypatch.setattr(sys, "argv", ["run_yamllint.py", "--summary"])
    with pytest.raises(SystemExit) as exc:
        run_yamllint.main()
    assert exc.value.code == 2


def test_phase2_schema_ref_is_pinned_to_one_commit():
    """Review round 1 B 2: an enforced, ratcheted Phase 2 must not follow BDC-HM main live."""
    src = (HVLINT / "phase-2" / "validate_model_conformance.py").read_text(encoding="utf-8")
    pin = re.search(r'^BDCHM_REF = "([0-9a-f]{40})"$', src, re.M)
    assert pin, "BDCHM_REF must be a full commit SHA"
    assert 'default=BDCHM_REF' in src
    manager = (HVLINT / "phase-2" / "run_phase2.py").read_text(encoding="utf-8")
    assert '"--bdchm-ref", default=None' in manager
    workflow = (HVLINT.parent / ".github" / "workflows" / "hv_lint.yml").read_text(encoding="utf-8")
    assert "bdchm_ref=main" not in workflow and "bdchm_ref || 'main'" not in workflow
    assert '${BDCHM_REF:+--bdchm-ref "$BDCHM_REF"}' in workflow


# -- each version is written in exactly one place ------------------------------------------------
# BDC-HM lives in BDCHM_REF; every package version in requirements-lint.in (compiled into the
# hashed lock). A copy anywhere else goes stale on the next bump or, in the workflow, silently
# overrides the pin.

_REPO = HVLINT.parent
_WORKFLOW = _REPO / ".github" / "workflows" / "hv_lint.yml"


def _locked_pins() -> dict[str, str]:
    text = (HVLINT / "requirements-lint.in").read_text(encoding="utf-8")
    return dict(re.findall(r"^([A-Za-z0-9_.-]+)==(\S+)", text, re.M))


def _prose_files() -> list[Path]:
    """Docs, workflow and hv-lint code: everything that might restate a version."""
    files = [_WORKFLOW, *HVLINT.glob("*.md"), *HVLINT.glob("*.py"), *HVLINT.glob("phase-*/*.py")]
    return [f for f in files if f.is_file()]


def test_the_workflow_never_supplies_a_schema_version():
    """Any ref the workflow writes, even a correct one, overrides BDCHM_REF and becomes a second pin."""
    workflow = _WORKFLOW.read_text(encoding="utf-8")
    inputs = yaml.safe_load(workflow)[True]["workflow_dispatch"]["inputs"]
    assert inputs["bdchm_ref"].get("default", "") == ""
    assert not re.search(r"bdchm_ref=[^$\"\s]", workflow), "a literal ref in the config step"
    assert not re.search(r"bdchm_ref\s*\|\|", workflow), "a fallback ref in an expression"


def test_the_workflow_installs_packages_only_from_the_lock():
    workflow = _WORKFLOW.read_text(encoding="utf-8")
    installs = re.findall(r"pip install[^\n]*", workflow)
    assert installs
    for line in installs:
        assert "--require-hashes -r hv-lint/requirements-lint.txt" in line, line


def test_no_doc_or_code_restates_a_pinned_version():
    sha = re.search(r'^BDCHM_REF = "([0-9a-f]{40})"$',
                    (HVLINT / "phase-2" / "validate_model_conformance.py").read_text(encoding="utf-8"),
                    re.M).group(1)
    stale = []
    for path in _prose_files():
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(_REPO)
        for line_no, line in enumerate(text.splitlines(), 1):
            if sha[:8] in line and not line.startswith("BDCHM_REF = "):
                stale.append(f"{rel}:{line_no}: BDC-HM pin {sha[:8]}")
            for pkg, version in _locked_pins().items():
                if re.search(rf"\b{re.escape(pkg)}\s*(==|\s){re.escape(version)}\b", line) or \
                        re.search(rf"\b{re.escape(pkg)}\s+\d+\.\d+", line):
                    stale.append(f"{rel}:{line_no}: {pkg} version")
    assert not stale, "write where the pin lives, not its value:\n" + "\n".join(stale)


def test_the_repo_wide_linkml_map_range_admits_the_locked_version():
    """pyproject.toml's range serves the repo's other tools; it must not exclude what hv-lint runs."""
    from packaging.specifiers import SpecifierSet

    pyproject = (_REPO / "pyproject.toml").read_text(encoding="utf-8")
    spec = re.search(r'"linkml-map([^"]*)"', pyproject)
    assert spec, "pyproject.toml no longer names linkml-map; drop this test"
    locked = _locked_pins()["linkml-map"]
    assert locked in SpecifierSet(spec.group(1)), f"{locked} is outside pyproject's {spec.group(1)}"


# -- the workflow's Detect step ------------------------------------------------------------------

_FAKE_GIT = r'''
git() {  # git diff --name-only BASE HEAD -- <pathspec>...: the changed files under each pathspec
  local seen=0 renames=1 files="$CHANGED_FILES" p f r
  for p in "$@"; do  # a diff naming $FAIL_PATHSPEC fails, as git does on an unknown base
    if [ -n "$FAIL_PATHSPEC" ] && [ "$p" = "$FAIL_PATHSPEC" ]; then return 128; fi
  done
  for p in "$@"; do
    if [ "$p" = "--" ]; then break; fi
    if [ "$p" = "--no-renames" ]; then renames=0; fi
  done
  # Each $RENAMED_FILES entry is `old=>new`. With rename detection (git's default) a moved file
  # is listed by its destination only; --no-renames lists the deletion and the addition.
  for r in $RENAMED_FILES; do
    if [ "$renames" = 1 ]; then files="$files ${r#*=>}"
    else files="$files ${r%%=>*} ${r#*=>}"; fi
  done
  for p in "$@"; do
    if [ "$seen" = 1 ]; then
      for f in $files; do case "$f" in "$p"*) echo "$f";; esac; done
    fi
    if [ "$p" = "--" ]; then seen=1; fi
  done
  return 0
}
'''


def _posix_bash(tmp_path) -> str:
    """A bash that runs a script given by its native path: the runner's, or Git bash.

    On Windows `shutil.which("bash")` can find WSL's bash.exe, which cannot open a script by
    its Windows path, so every Detect test would fail for a reason that is not the workflow's."""
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash is not on PATH")
    probe = tmp_path / "probe.sh"
    probe.write_text("exit 0\n", encoding="utf-8", newline="\n")
    try:
        ok = subprocess.run([bash, str(probe)], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    if not ok:
        pytest.skip(f"{bash} cannot run a script by its native path (WSL bash, not POSIX or "
                    f"Git bash)")
    return bash


WORKFLOW = HVLINT.parent / ".github" / "workflows" / "hv_lint.yml"


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _detect_run() -> str:
    return next(s for j in _workflow()["jobs"].values() for s in j["steps"]
                if s.get("id") == "detect")["run"]


def _detect(tmp_path, changed: list[str], fail_pathspec: str = "",
            renamed: list[str] = (), run: str | None = None) -> str:
    """Run the workflow's own Detect step (or ``run``) under `bash -e`, as Actions does, on a
    fake diff. ``renamed`` holds `old=>new` moves."""
    bash = _posix_bash(tmp_path)
    script = tmp_path / "detect.sh"
    script.write_text(_FAKE_GIT + (run or _detect_run()).replace(
        "${{ github.event.pull_request.base.sha }}", "base"), encoding="utf-8", newline="\n")
    out = tmp_path / "github_output"
    out.write_text("", encoding="utf-8")
    env = dict(os.environ, GITHUB_OUTPUT=str(out), CHANGED_FILES=" ".join(changed),
               FAIL_PATHSPEC=fail_pathspec, RENAMED_FILES=" ".join(renamed),
               PATH=os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", ""))
    res = subprocess.run([bash, "-e", str(script)], cwd=HVLINT.parent, env=env,
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return out.read_text(encoding="utf-8").strip()


@pytest.mark.parametrize("tooling", ["hv-lint/phase-3/validate_semantic.py",
                                     "hv-lint/baselines/known_issues.yaml",
                                     "hv-lint/baselines/warning_baseline.json",
                                     "study_guide_VT/Codes.tsv",
                                     ".github/workflows/hv_lint.yml"])
def test_detect_lints_all_when_hv_lint_itself_changed(tmp_path, tooling):
    """Review round 2 B F1: a rule change shipped beside one cohort's specs was linted for that
    cohort only, so its new ERRORs and the other cohorts' stale entries were never evaluated."""
    spec = "priority_variables_transform/MESA-ingest/hdl.yaml"
    assert _detect(tmp_path, [spec]) == "cohort=MESA"
    assert _detect(tmp_path, [spec, tooling]) == "cohort=all"


def test_detect_lints_all_when_the_tooling_diff_fails(tmp_path):
    """Review round 3 B D2: a failed hv-lint/ diff must widen to `all`, not read as "no tooling
    change" and narrow the run to the one cohort whose specs changed."""
    spec = "priority_variables_transform/MESA-ingest/hdl.yaml"
    assert _detect(tmp_path, [spec]) == "cohort=MESA"
    assert _detect(tmp_path, [spec], fail_pathspec="hv-lint/") == "cohort=all"


def test_detect_keeps_the_manifest_widening(tmp_path):
    spec = "priority_variables_transform/ARIC-ingest/hdl.yaml"
    manifests = "hv_dataqc/cache_fetcher/manifests/"
    assert _detect(tmp_path, [spec, manifests + "_manifest-mesa.yaml"]) == "cohort=all"
    assert _detect(tmp_path, [spec, manifests + "_manifest-aric.yaml"]) == "cohort=ARIC"
    assert _detect(tmp_path, [spec, ".github/workflows/other.yml"]) == "cohort=ARIC"


def test_detect_lints_both_cohorts_of_a_cross_cohort_move(tmp_path):
    """A rename lists only its destination, so `git mv ARIC-ingest/x MESA-ingest/x` read without
    --no-renames lints MESA alone and ARIC never sees the removal."""
    move = ("priority_variables_transform/ARIC-ingest/hdl.yaml"
            "=>priority_variables_transform/MESA-ingest/hdl.yaml")
    assert _detect(tmp_path, [], renamed=[move]) == "cohort=all"
    # The fake models git's rename detection: the step without the flag narrows to MESA.
    without = _detect_run().replace("--no-renames ", "")
    assert _detect(tmp_path, [], renamed=[move], run=without) == "cohort=MESA"


def test_every_diff_deriving_the_changed_files_disables_rename_detection():
    wf = WORKFLOW.read_text(encoding="utf-8")
    calls = re.compile(r"\bgit\s+diff\s+-")
    # Detect's three diffs (tooling, specs, declarations) are the workflow's only `git diff`
    # invocations, and each lists files with rename detection off.
    assert len(calls.findall(_detect_run())) == 3
    lines = [ln for ln in wf.splitlines() if calls.search(ln) and not ln.lstrip().startswith("#")]
    assert len(lines) == 3, lines
    for ln in lines:
        assert "git diff --no-renames " in ln, ln


# -- the workflow fails closed --------------------------------------------------------------------

def _phase_steps(wf: dict) -> list[dict]:
    return [s for s in wf["jobs"]["hv-lint"]["steps"]
            if "hv-lint/phase-" in (s.get("run") or "")]


def test_every_phase_runs_and_every_phase_failure_fails_the_job():
    """One failing phase must not stop the others from reporting (`if: always()` on every phase
    after the first), and a phase's exit code must survive the `| tee` that saves its log: Actions
    runs `bash -e` without pipefail, so the pipeline's status is tee's."""
    wf = _workflow()
    job = wf["jobs"]["hv-lint"]
    assert not job.get("continue-on-error"), job.get("continue-on-error")
    steps = _phase_steps(wf)
    assert [s["id"] for s in steps] == ["phase1", "phase2", "phase3", "phase5", "phase6"]
    for i, step in enumerate(steps):
        assert not step.get("continue-on-error"), step["id"]
        if i:
            assert str(step.get("if", "")).strip() == "always()", (step["id"], step.get("if"))
        else:
            assert "if" not in step, step["id"]
        assert "shell" not in step, step["id"]  # the default `bash -e`, which the test below runs
        run = step["run"]
        assert "|| true" not in run and "exit 0" not in run, step["id"]
        lines = [ln.strip() for ln in run.strip().splitlines()]
        pipefail = any(ln.startswith("set -") and "pipefail" in ln for ln in lines)
        for i_tee, ln in enumerate(lines):
            if "| tee" in ln and not pipefail:
                # PIPESTATUS is the status of the LAST pipeline, so it must be read right after.
                assert lines[i_tee + 1:i_tee + 2] == ['exit "${PIPESTATUS[0]}"'], (step["id"], ln)


@pytest.mark.parametrize("phase_rc", [0, 1, 2])
def test_each_phase_step_exits_with_its_phase_exit_code(tmp_path, phase_rc):
    """Each phase step's own script, run under `bash -e` as Actions runs it, with `python` a
    function that prints and exits ``phase_rc``: the step exits ``phase_rc``."""
    bash = _posix_bash(tmp_path)
    for step in _phase_steps(_workflow()):
        run = step["run"]
        assert "${{" not in run, run
        script = tmp_path / f"{step['id']}.sh"
        script.write_text(f'python() {{ echo "phase output"; return {phase_rc}; }}\n' + run,
                          encoding="utf-8", newline="\n")
        env = dict(os.environ, COHORT="ARIC", FAIL_ON="error", BDCHM_REF="")
        res = subprocess.run([bash, "-e", str(script)], cwd=tmp_path, env=env,
                             capture_output=True, text=True)
        assert res.returncode == phase_rc, (step["id"], res.returncode, res.stderr)
        assert (tmp_path / f"{step['id']}-output.txt").read_text(encoding="utf-8").strip() == (
            "phase output"), step["id"]


def test_the_unit_test_job_fails_when_pytest_fails():
    job = _workflow()["jobs"]["unit-tests"]
    assert not job.get("continue-on-error")
    runs = [s for s in job["steps"] if "pytest" in (s.get("run") or "")]
    assert len(runs) == 1, runs
    step = runs[0]
    assert not step.get("continue-on-error")
    assert "if" not in step
    run = step["run"].strip()
    assert run.startswith("python -m pytest "), run
    for masking in ("||", "| tee", "exit 0", ";"):
        assert masking not in run, (masking, run)


# -- the workflow's token and its untrusted inputs ------------------------------------------------

def test_the_workflow_token_is_read_only():
    wf = _workflow()
    assert wf.get("permissions") == {"contents": "read"}, wf.get("permissions")
    for name, job in wf["jobs"].items():
        assert "permissions" not in job, name  # a job-level block would widen it again


def test_no_run_script_interpolates_an_input_or_a_step_output():
    """A dispatch input, or a step output carrying one, reaches a script through `env:` only.
    The single expression left in a script is the pull request's base commit SHA."""
    allowed = {"${{ github.event.pull_request.base.sha }}"}
    for name, job in _workflow()["jobs"].items():
        for step in job["steps"]:
            run = step.get("run") or ""
            exprs = set(re.findall(r"\$\{\{.*?\}\}", run))
            assert exprs <= allowed, (name, step.get("name"), exprs - allowed)
            assert "github.event.inputs" not in run, (name, step.get("name"))
