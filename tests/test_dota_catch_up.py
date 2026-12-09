"""dota/catch_up.py: restarts overdue Dota workflows; tested with a fake `gh` runner."""
from datetime import datetime, timedelta, timezone
import json
import subprocess
from types import SimpleNamespace

import pytest

from dota import catch_up as catch

NOW = datetime(2026, 12, 2, 18, tzinfo=timezone.utc)
HOUR = 3600


def row(minutes, status="completed", branch="main", event="schedule"):
    created = (NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"createdAt": created, "status": status, "event": event, "headBranch": branch}


class FakeGh:
    """Answers `gh run list` from a per-workflow table and records every call."""

    def __init__(self, runs=None, list_rc=0, dispatch_rc=0, raw=None):
        self.runs, self.list_rc, self.dispatch_rc, self.raw = runs or {}, list_rc, dispatch_rc, raw
        self.calls = []

    def __call__(self, cmd, **kwargs):
        assert cmd[0] == "gh" and kwargs.get("timeout")
        self.calls.append(cmd)
        if cmd[1:3] == ["run", "list"]:
            wf = cmd[cmd.index("--workflow") + 1]
            out = self.raw if self.raw is not None else json.dumps(self.runs.get(wf, []))
            return SimpleNamespace(returncode=self.list_rc, stdout=out, stderr="secret-ish detail")
        if cmd[1:3] == ["workflow", "run"]:
            return SimpleNamespace(returncode=self.dispatch_rc, stdout="", stderr="secret-ish detail")
        raise AssertionError(cmd)

    @property
    def dispatches(self):
        return [c for c in self.calls if c[1:3] == ["workflow", "run"]]


def no_sleep(_):
    pass


def test_workflows_and_ages():
    assert dict(catch.WORKFLOWS) == {"dota-watch.yml": 4500, "dota-backup.yml": 26 * HOUR, "dota-props.yml": 1200,
                                     "dota-backfill.yml": 6 * HOUR}


def test_overdue_logic():
    assert catch.overdue([], NOW, 9000)
    assert catch.overdue([row(151)], NOW, 9000)
    assert not catch.overdue([row(149)], NOW, 9000)
    assert not catch.overdue([row(400), row(10)], NOW, 9000)  # the newest run counts
    assert catch.overdue([row(27 * 60)], NOW, 26 * HOUR)
    assert not catch.overdue([row(25 * 60)], NOW, 26 * HOUR)


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "pending", "requested"])
def test_active_run_blocks_dispatch(status):
    assert not catch.overdue([row(400), row(500, status)], NOW, 9000)
    gh = FakeGh({"dota-watch.yml": [row(400), row(500, status)]})
    assert catch.check("o/r", "main", "dota-watch.yml", 9000, NOW, gh, no_sleep) is False
    assert gh.dispatches == []


def test_runs_on_other_branches_are_ignored():
    fresh_elsewhere = [row(400), row(5, branch="fix"), row(1, "in_progress", branch="fix")]
    assert catch.overdue(fresh_elsewhere, NOW, 9000, "main")
    assert catch.overdue([row(5, branch="fix")], NOW, 9000, "main")
    gh = FakeGh({"dota-watch.yml": fresh_elsewhere})
    assert catch.check("o/r", "main", "dota-watch.yml", 9000, NOW, gh, no_sleep) is True
    (listing,) = [c for c in gh.calls if c[1:3] == ["run", "list"]]
    assert listing[listing.index("--branch") + 1] == "main"
    assert "headBranch" in listing[listing.index("--json") + 1]


def test_dispatches_each_overdue_workflow_once_on_the_branch():
    gh = FakeGh({"dota-watch.yml": [row(300)], "dota-backup.yml": [row(30 * 60)], "dota-props.yml": [row(25)],
                 "dota-backfill.yml": [row(7 * 60)]})
    assert catch.main(["--repo", "o/r", "--branch", "main"], NOW, gh, no_sleep) == 0
    assert gh.dispatches == [["gh", "workflow", "run", "dota-watch.yml", "-R", "o/r", "--ref", "main"],
                             ["gh", "workflow", "run", "dota-backup.yml", "-R", "o/r", "--ref", "main"],
                             ["gh", "workflow", "run", "dota-props.yml", "-R", "o/r", "--ref", "main"],
                             ["gh", "workflow", "run", "dota-backfill.yml", "-R", "o/r", "--ref", "main"]]


def test_nothing_dispatched_right_after_a_run():
    """dota-watch finishing triggers the catch-up: a fresh run must never start another."""
    gh = FakeGh({"dota-watch.yml": [row(3)], "dota-backup.yml": [row(60)], "dota-props.yml": [row(2)],
                 "dota-backfill.yml": [row(1, "in_progress")]})
    assert catch.main(["--repo", "o/r", "--branch", "main"], NOW, gh, no_sleep) == 0
    assert gh.dispatches == []


def test_list_failure_never_dispatches(capsys):
    gh = FakeGh(list_rc=1)
    sleeps = []
    assert catch.main(["--repo", "o/r", "--branch", "main"], NOW, gh, sleeps.append) == 1
    assert gh.dispatches == [] and len(gh.calls) == 12 and sleeps == [5, 10] * 4
    out = capsys.readouterr().out
    assert out.count("::error::") == 4 and "secret-ish" not in out


@pytest.mark.parametrize("raw", ["not json", '{"message": "x"}', '[{"status": "completed"}]'])
def test_bad_listing_is_an_error_not_overdue(raw, capsys):
    gh = FakeGh(raw=raw)
    assert catch.main(["--repo", "o/r", "--branch", "main"], NOW, gh, no_sleep) == 1
    assert gh.dispatches == []
    assert "::error::dota-watch.yml" in capsys.readouterr().out


def test_dispatch_failure_is_not_retried_and_fails_the_run(capsys):
    gh = FakeGh(dispatch_rc=1)
    assert catch.main(["--repo", "o/r", "--branch", "main"], NOW, gh, no_sleep) == 1
    assert [c[3] for c in gh.dispatches] == ["dota-watch.yml", "dota-backup.yml", "dota-props.yml",
                                             "dota-backfill.yml"]
    out = capsys.readouterr().out
    assert "::error::dota-watch.yml" in out and "::error::dota-backup.yml" in out and "secret-ish" not in out


def test_timeout_is_reported():
    def runner(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    assert catch.main(["--repo", "o/r", "--branch", "main"], NOW, runner, no_sleep) == 1


def test_refuses_hltv_workflows():
    gh = FakeGh()
    for wf in ("watch.yml", "props.yml", "status.yml"):
        with pytest.raises(ValueError):
            catch.check("o/r", "main", wf, 60, NOW, gh, no_sleep)
    assert gh.calls == []


def test_standard_library_only():
    """The workflow runs it with the runner's python3, without pip install."""
    import ast
    from pathlib import Path

    tree = ast.parse(Path(catch.__file__).read_text(encoding="utf-8"))
    names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert names <= {"argparse", "datetime", "json", "subprocess", "sys", "time"}


def test_props_snapshot_restarted_before_the_grader_drops_it():
    """The grader ignores a Dota PrizePicks snapshot older than 30 minutes: 20 is the limit."""
    gh = FakeGh({"dota-watch.yml": [row(3)], "dota-backup.yml": [row(60)], "dota-props.yml": [row(21)],
                 "dota-backfill.yml": [row(60)]})
    assert catch.main(["--repo", "o/r", "--branch", "main"], NOW, gh, no_sleep) == 0
    assert [c[3] for c in gh.dispatches] == ["dota-props.yml"]


def test_backfill_restarted_after_six_hours():
    """dota-backfill runs until the backfill is complete (up to ~5.5 h); a missed slot is restarted."""
    gh = FakeGh({"dota-watch.yml": [row(3)], "dota-backup.yml": [row(60)], "dota-props.yml": [row(2)],
                 "dota-backfill.yml": [row(6 * 60 + 5)]})
    assert catch.main(["--repo", "o/r", "--branch", "main"], NOW, gh, no_sleep) == 0
    assert [c[3] for c in gh.dispatches] == ["dota-backfill.yml"]
    assert not catch.overdue([row(5 * 60 + 50)], NOW, 6 * HOUR)


def drow(minutes, run_id, event="workflow_dispatch", status="completed", branch="main"):
    return {**row(minutes, status, branch, event), "databaseId": run_id}


def test_unreported_run_is_the_newest_finished_dispatched_run_on_the_branch():
    assert catch.unreported_run([], "main") is None
    assert catch.unreported_run([drow(5, 11), drow(50, 10)], "main") == 11
    assert catch.unreported_run([drow(5, 11, event="schedule"), drow(50, 10)], "main") is None  # reported by itself
    assert catch.unreported_run([drow(1, 12, status="in_progress"), drow(5, 11)], "main") == 11
    assert catch.unreported_run([drow(1, 12, branch="fix"), drow(5, 11)], "main") == 11


class StatusGh(FakeGh):
    """FakeGh that also answers the status file read and the dota-status dispatch."""

    def __init__(self, shown="", shown_rc=0, **kw):
        super().__init__(**kw)
        self.shown, self.shown_rc = shown, shown_rc

    def __call__(self, cmd, **kwargs):
        if cmd[1] == "api":
            self.calls.append(cmd)
            assert "contents/status/dota-watch.md?ref=dota-status" in cmd[2]
            return SimpleNamespace(returncode=self.shown_rc, stdout=self.shown, stderr="")
        return super().__call__(cmd, **kwargs)


def test_a_bot_started_run_is_handed_to_dota_status_once():
    runs = {"dota-watch.yml": [drow(10, 4711)]}
    gh = StatusGh(runs=runs)
    assert catch.check("o/r", "main", "dota-watch.yml", 4500, NOW, gh, no_sleep) is False
    (d,) = gh.dispatches
    assert d[3] == "dota-status.yml" and "run_id=4711" in d and "workflow=dota-watch" in d
    # already on the status page: not handed over again
    gh = StatusGh(runs=runs, shown="- run: https://github.com/o/r/actions/runs/4711\n")
    catch.check("o/r", "main", "dota-watch.yml", 4500, NOW, gh, no_sleep)
    assert gh.dispatches == []
    # status file missing (first run): handed over
    gh = StatusGh(runs=runs, shown_rc=1)
    catch.check("o/r", "main", "dota-watch.yml", 4500, NOW, gh, no_sleep)
    assert len(gh.dispatches) == 1


def test_a_failed_status_hand_off_never_stops_the_restart():
    gh = StatusGh(runs={"dota-watch.yml": [drow(100, 4711)]}, dispatch_rc=1)
    with pytest.raises(RuntimeError):  # the overdue restart itself failed (same fake rc)
        catch.check("o/r", "main", "dota-watch.yml", 4500, NOW, gh, no_sleep)
    assert [c[3] for c in gh.dispatches] == ["dota-status.yml", "dota-watch.yml"]
