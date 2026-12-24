import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

spec = importlib.util.spec_from_file_location("catch_up", Path(__file__).parents[1] / "scripts/catch_up.py")
catch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catch)
NOW = datetime(2026, 10, 28, 18, tzinfo=timezone.utc)


def row(minutes, status="completed"):
    return {"createdAt": (NOW - timedelta(minutes=minutes)).isoformat(), "status": status}


def test_overdue_and_empty_history():
    assert catch.overdue([], NOW, 4200)
    assert catch.overdue([row(180)], NOW, 4200)
    assert not catch.overdue([row(70)], NOW, 4200)
    assert not catch.overdue([row(180), row(5)], NOW, 4200)


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "pending", "requested"])
def test_older_active_run_blocks_duplicate_dispatch(status):
    assert not catch.overdue([row(90), row(180, status)], NOW, 4200)


@pytest.mark.parametrize("end", ["failure", "cancelled", "timed_out", "startup_failure"])
def test_unverified_recovery_checks_retry_with_a_cooldown(end):
    failed = dict(row(50), conclusion=end, updatedAt=row(16)["createdAt"])
    assert catch.overdue([row(100), failed], NOW, 10800, 900)
    assert not catch.overdue([failed], NOW, 10800)
    assert not catch.overdue([failed, dict(row(20),conclusion="success")], NOW, 10800, 900)
    assert not catch.overdue([failed, row(60,"queued")], NOW, 10800, 900)
    failed["updatedAt"] = row(12)["createdAt"]
    assert not catch.overdue([failed], NOW, 10800, 900)


def test_api_failure_cannot_dispatch(monkeypatch):
    monkeypatch.setattr(catch, "gh", Mock(side_effect=RuntimeError("unavailable")))
    dispatch = Mock()
    monkeypatch.setattr(catch.subprocess, "run", dispatch)
    with pytest.raises(RuntimeError):
        catch.check("owner/repo", "main", "props.yml", 4200, NOW)
    dispatch.assert_not_called()


def test_dispatch_failure_is_not_retried_or_hidden(monkeypatch):
    monkeypatch.setattr(catch, "gh", Mock(return_value="[]"))
    dispatch = Mock(return_value=Mock(returncode=1))
    monkeypatch.setattr(catch.subprocess, "run", dispatch)
    with pytest.raises(RuntimeError):
        catch.check("owner/repo", "main", "props.yml", 4200, NOW)
    assert dispatch.call_count == 1


def test_scan_failure_still_checks_props(monkeypatch):
    monkeypatch.setattr("sys.argv", ["catch_up", "--repo", "owner/repo", "--branch", "main"])
    check = Mock(side_effect=[RuntimeError("unavailable"), None, None])
    monkeypatch.setattr(catch, "check", check)
    assert catch.main() == 1
    assert [c.args[2] for c in check.call_args_list] == ["watch.yml", "props.yml", "hs-recovery.yml"]
