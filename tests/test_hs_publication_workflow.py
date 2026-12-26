"""Recovery and grading workers must both verify publication before closing an incident."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def steps(filename):
    workflow = yaml.safe_load((WORKFLOWS / filename).read_text(encoding="utf-8"))
    return next(iter(workflow["jobs"].values()))["steps"]


def test_both_close_paths_require_live_published_board():
    recovery = steps("hs-recovery.yml")
    grading = steps("props.yml")
    for job in (recovery, grading):
        verify, = [s for s in job if s.get("id") == "hs_published"]
        close, = [s for s in job if "alert.sh close headshots" in s.get("run", "")]
        assert verify["run"] == "python scripts/hs_ready.py --published"
        assert job.index(verify) < job.index(close)
        assert "steps.hs_published.outputs.published" in str(close)
    verify = next(s for s in recovery if s.get("id") == "hs_published")
    assert "success()" in verify["if"] and "hs-checked" in verify["if"]
    assert verify["env"]["EXTERNAL_DSN"] == "${{ secrets.HLTV_DB_DSN }}"
    assert "gh workflow run props.yml" in recovery[recovery.index(verify) - 1]["run"]


@pytest.mark.parametrize("checked, gap, outcome, published, action, code", [
    (True, False, "success", "true", "close", 0),
    (True, False, "success", "", "", 0),  # the grader is still running
    (True, False, "failure", "", "open", 1),
    (True, False, "skipped", "", "open", 1),  # an earlier step crashed
    (False, False, "skipped", "", "open", 1),
    (True, True, "skipped", "", "open", 0),
    (True, True, "success", "true", "open", 0),  # a gap takes precedence
])
def test_incident_report(tmp_path, checked, gap, outcome, published, action, code):
    report = steps("hs-recovery.yml")[-1]
    assert "always()" in report["if"] and "!cancelled()" in report["if"]
    assert report["env"]["VERIFICATION"] == "${{ steps.hs_published.outcome }}"
    assert report["env"]["PUBLISHED"] == "${{ steps.hs_published.outputs.published }}"
    if checked:
        (tmp_path / "hs-checked").touch()
    if gap:
        (tmp_path / "hs-gap.md").write_text("Unresolved match")
    stub = tmp_path / "scripts" / "alert.sh"
    stub.parent.mkdir()
    stub.write_text('#!/bin/sh\necho "$1" > action\n', newline="\n")
    stub.chmod(0o755)
    bash = shutil.which("bash")
    if os.name == "nt":
        git_bash = Path(os.environ["ProgramFiles"]) / "Git" / "bin" / "bash.exe"
        if git_bash.exists():
            bash = str(git_bash)
    if not bash:
        pytest.skip("GitHub Actions uses Bash")
    env = dict(os.environ, VERIFICATION=outcome, PUBLISHED=published, GITHUB_STEP_SUMMARY="summary",
               GITHUB_SERVER_URL="https://example.test", GITHUB_REPOSITORY="test", GITHUB_RUN_ID="42")
    run = subprocess.run([bash, "-ec", report["run"]], cwd=tmp_path, env=env, text=True, capture_output=True)
    assert run.returncode == code, run.stderr
    marker = tmp_path / "action"
    assert (marker.read_text().strip() if marker.exists() else "") == action
