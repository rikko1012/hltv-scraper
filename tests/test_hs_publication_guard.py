"""The exported CSV is the publication baseline, even without a previous database."""
import importlib.util
from pathlib import Path

import pandas as pd
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hs_publication_guard", ROOT / "scripts/hs_publication_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

OFFER = dict(line_id="001", book="underdog", player="nick", team="A", opponent="B",
             market="headshots", maps="1-2", line="10.0", odds_type="standard",
             start_time="2026-12-25 12:00", seen_at="2026-12-25 15:00")
OLD = dict(**OFFER, matchid="123", status="graded", actual="11", map_values="5+6", result="higher")


def csv(folder, name, *rows):
    path = folder / name
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


@pytest.mark.parametrize("before", ["graded", "void"])
@pytest.mark.parametrize("after", ["pending", "no_match"])
@pytest.mark.parametrize("day", ["2026-11-01", "2026-12-25"])
def test_regression_across_all_dates_cannot_be_hidden_by_another_new_result(tmp_path, before, after, day):
    original = dict(OLD, status=before, start_time=day + " 12:00")
    if before == "void":
        original.update(actual="", map_values="", result="")
    new = dict(OLD, line_id="1", player="other")
    old = csv(tmp_path, "graded.csv", original)
    candidate = csv(tmp_path, "candidate.csv", new, dict(original, line="10", seen_at=day + " 16:00",
                    status=after, matchid="", actual="", result="", map_values=""))
    raw = (old.read_bytes(), candidate.read_bytes())
    with pytest.raises(ValueError, match="001 .* -> " + after):
        guard.check(tmp_path / "history.csv", candidate, old)
    assert (old.read_bytes(), candidate.read_bytes()) == raw


def test_first_publication_new_unresolved_offers_and_verified_changes(tmp_path):
    new = dict(OFFER, line_id="1", player="other", status="pending")
    kills = dict(OLD, line_id="kill", market="kills")
    old = csv(tmp_path, "graded.csv", OLD, kills)
    after = csv(tmp_path, "new.csv", dict(OLD, actual="8", map_values="4+4", result="lower"),
                dict(kills, status="no_match"), new)
    guard.check(tmp_path / "history.csv", after)
    guard.check(tmp_path / "history.csv", after, old)
    with pytest.raises(FileNotFoundError):
        guard.check(tmp_path / "history.csv", after, tmp_path / "missing.csv")


@pytest.mark.parametrize("new_id", ["001", "002"])
def test_only_real_replacement_closes_can_retire_a_settlement(tmp_path, new_id):
    old = csv(tmp_path, "graded.csv", OLD)
    moved = dict(OFFER, line_id=new_id, line="11.5", seen_at="2026-12-25 16:00")
    after = csv(tmp_path, "candidate.csv", dict(moved, status="pending"))
    guard.check(csv(tmp_path, "history.csv", OFFER, moved), after, old)
    # A post-start move, a concurrent alternative, and an incomplete export must all fail.
    for seen in ("2026-12-25 17:01", "2026-12-25 14:00"):
        history = csv(tmp_path, "history.csv", OFFER, dict(moved, seen_at=seen))
        with pytest.raises(ValueError, match="closing offers"):
            guard.check(history, after, old)
    with pytest.raises(ValueError, match="disappeared from history"):
        guard.check(csv(tmp_path, "history.csv", moved), after, old)


@pytest.mark.parametrize("change", [dict(book="prizepicks"), dict(maps="1-3"), dict(team="C"),
                                    dict(player="NICK"), dict(start_time="2026-12-25 12:05"),
                                    dict(opponent="D"), dict(odds_type="alt"), dict(line_id="1")])
def test_unexplained_identity_changes_do_not_bypass_the_guard(tmp_path, change):
    old = csv(tmp_path, "graded.csv", OLD)
    after = csv(tmp_path, "candidate.csv", dict(OFFER, status="pending", **change))
    with pytest.raises(ValueError, match="closing offers"):
        guard.check(csv(tmp_path, "history.csv", OFFER), after, old)


def test_missing_duplicate_and_unknown_rows_block_publication(tmp_path):
    old = csv(tmp_path, "graded.csv", OLD)
    history = csv(tmp_path, "history.csv", OFFER)
    for rows in ([dict(OLD, market="kills")], [OLD, dict(OLD, status="pending")], [dict(OLD, status="unknown")]):
        with pytest.raises(ValueError):
            guard.check(history, csv(tmp_path, "candidate.csv", *rows), old)
    alternate = dict(OFFER, line_id="002", line=11)
    with pytest.raises(ValueError, match="closing offers"):
        guard.check(csv(tmp_path, "history.csv", OFFER, alternate),
                    csv(tmp_path, "candidate.csv", dict(alternate, status="pending")), old)


def test_workflow_gates_both_publications_but_saves_the_board_before_failing():
    steps = yaml.safe_load((ROOT / ".github/workflows/props.yml").read_text(encoding="utf8"))["jobs"]["snapshot"]["steps"]
    by_id = {s.get("id"): s for s in steps}
    previous, grade, save, db = [by_id[k] for k in ("previous", "grade", "save", "db")]
    assert "graded.csv" in previous["run"] and "FETCH_HEAD" in previous["run"]
    assert grade["continue-on-error"] and "hs_publication_guard.py" in grade["run"]
    assert "--previous /tmp/props/graded.csv" in grade["run"] and "/tmp/props/graded.new.csv" not in grade["run"]
    assert "steps.grade.outcome" in save["run"] and "--force-with-lease" in save["run"]
    assert "steps.grade.outcome != 'success' && '--no-grades'" in db["run"]
    alert = next(s for s in steps if "alert.sh open grade" in s.get("run", ""))
    fail = next(s for s in steps if "steps.grade.outcome == 'failure'" in str(s.get("if")) and "exit 1" in s["run"])
    assert "always()" in alert["if"] and "always()" in fail["if"]
    assert steps.index(grade) < steps.index(save) < steps.index(db) < steps.index(alert) < steps.index(fail)
