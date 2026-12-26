"""Exercise rejected public scoreboards locally without a provider or database."""
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from hltv_scraper import hs_backup as backup

MID = 2398326
FIXTURE = Path(__file__).parent / "fixtures" / "cito"


def capture(number=1):
    detail = json.loads((FIXTURE / "match.json").read_bytes())["data"]
    rows = json.loads((FIXTURE / "stats.json").read_bytes())["data"]
    played = detail["maps"][number - 1]
    subset = [r for r in rows if r["mapId"] == played["id"]]
    def roster(source):
        return [(int(r["playerId"].split("-")[-1]), int(r["teamId"].split("-")[-1]), r["kills"])
                for r in source]
    return detail, subset, roster(subset), roster(played["playerStats"])


@pytest.mark.parametrize("number,name,mismatches", [(1, "Dust 2", 2), (2, "Mirage", 1)])
def test_real_cito_responses_disagree_on_kills(number,name,mismatches):
    detail, rows, same, other = capture(number)
    embedded = detail["maps"][number-1]["playerStats"]
    assert len(rows) == len(embedded) == 10
    assert sum(r["headshots"] is None for r in embedded) == 3
    assert all(type(r["headshots"]) is int for r in rows)
    # Neither fixture is official evidence. Use each as a test roster to
    # demonstrate the independent all-ten check and the exact rejection.
    assert len(backup.verified(MID,number,name,detail,rows,same)) == 10
    assert not backup.verified(MID,number,name,detail,rows,other)
    counts = backup._rejection_counts(MID,number,name,detail,rows,other)
    assert counts["kills_mismatch"] == mismatches and counts["rows"] == 10
    assert not ({"team_mismatch","unknown_player","map_name"} & counts.keys())


@pytest.mark.parametrize("code",["duplicate_map","missing_map","map_ineligible","map_name","map_alias",
    "match_ineligible","official_roster","duplicate_player","unknown_player","team_mismatch",
    "kills_mismatch","missing_players","invalid_counts","all_zero_hs","row_ineligible","missing_rows"])
def test_each_rejection_is_counted_and_never_relaxes_verification(code):
    detail, rows, roster, _ = capture()
    played = detail["maps"][0]
    if code == "duplicate_map":
        detail["maps"].append(played)
    elif code == "missing_map":
        detail["maps"].pop(0)
    elif code == "map_ineligible":
        played["isForfeit"] = True
    elif code in ("map_name", "map_alias"):
        played["mapNameCanonical"] = "D2" if code == "map_alias" else "untrusted-text"
    elif code == "match_ineligible":
        detail["status"] = "live"
    elif code == "official_roster":
        roster.pop()
    elif code == "duplicate_player":
        rows.append(rows[0])
    elif code == "unknown_player":
        rows[0]["playerId"] = "untrusted-text"
    elif code == "team_mismatch":
        rows[0]["teamId"] = "untrusted-text"
    elif code == "kills_mismatch":
        rows[0]["kills"] += 1
    elif code == "missing_players":
        rows.pop()
    elif code == "invalid_counts":
        rows[0]["headshots"] = True
    elif code == "all_zero_hs":
        for row in rows:
            row["headshots"] = 0
    elif code == "row_ineligible":
        rows[0]["matchId"] = "untrusted-text"
    elif code == "missing_rows":
        rows.clear()
    args = MID,1,"Dust 2",detail,rows,roster
    assert backup.verified(*args) == []
    counts = backup._rejection_counts(*args)
    assert counts[code] > 0 and all(type(n) is int for n in counts.values())
    assert "untrusted-text" not in json.dumps(counts)
    assert backup.verified(*args) == []


def test_report_uses_existing_query_and_never_prints_rows(capsys):
    detail, rows, roster, _ = capture()
    rows[0].update(playerName="private", playerId="unsafe-output", teamId="private")
    db = MagicMock()
    cursor = db.con.cursor.return_value.__enter__.return_value
    cursor.fetchall.side_effect = [[(1,2,3,"Dust 2","hltv")], [(*r,0,"private") for r in roster]]
    assert backup.apply(db, MID, detail, rows, dry=False) == (0,0)
    assert cursor.execute.call_count == 2
    assert all(c.args[0].startswith("SELECT") for c in cursor.execute.call_args_list)
    out = capsys.readouterr().out.strip()
    assert out.startswith("Backup HS rejected 2398326 map 1 ")
    assert "private" not in out and "unsafe-output" not in out and "cs2-player" not in out
    counts = json.loads(out[out.index("{"):])
    assert counts["unknown_player"] == counts["missing_players"] == 1


def test_ineligible_replay_and_oversized_diagnostics_remain_bounded():
    detail, rows, roster, _ = capture()
    result = backup._rejection_counts(MID,1,"Dust 2",detail,rows,roster,steam_unbound=True)
    assert result.get("unbound_replay") == 1 and "unknown_player" not in result
    assert backup._rejection_counts(MID,1,"Dust 2",detail,rows*13,roster) == {"diagnostic_limit":1}
