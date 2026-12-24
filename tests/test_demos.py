"""Unit tests for first-party CS2 demo headshot parsing, matching, and parity checks."""

from __future__ import annotations

import math
import sys
import types
from pathlib import Path

import pandas as pd

from hltv_scraper import demos


def test_demo_link_extracts_data_attr_and_href():
    assert demos.demo_link('<a data-demo-link="/download/demo/114919">Demo</a>') == "https://www.hltv.org/download/demo/114919"
    assert demos.demo_link('<a href="/download/demo/114918">Demo</a>') == "https://www.hltv.org/download/demo/114918"
    assert demos.demo_link("<div>no demo</div>") is None


def test_is_headshot_never_counts_nan_as_true():
    assert demos._is_headshot(True) is True
    assert demos._is_headshot(1) is True
    assert demos._is_headshot("true") is True
    assert demos._is_headshot(False) is False
    assert demos._is_headshot(0) is False
    assert demos._is_headshot(None) is False
    assert demos._is_headshot(float("nan")) is False
    assert demos._is_headshot(math.nan) is False


def test_read_demo_handles_nan_hs_warmup_teamkill_and_zero_kill_player(monkeypatch):
    """NaN headshot flags must not inflate HS, warmup/TK/suicide must be excluded,
    and a 0-kill player who died during live play must still appear in DemoMap.players."""
    deaths_df = pd.DataFrame([
        # Warmup kill (ignored)
        {"tick": 50, "is_warmup_period": True, "attacker_steamid": "101", "attacker_name": "NAVI b1t",
         "attacker_team_num": 2, "user_steamid": "201", "user_name": "donk", "user_team_num": 3, "headshot": True},
        # Knife round before match start tick 200 (ignored)
        {"tick": 150, "is_warmup_period": False, "attacker_steamid": "101", "attacker_name": "NAVI b1t",
         "attacker_team_num": 2, "user_steamid": "201", "user_name": "donk", "user_team_num": 3, "headshot": True},
        # Live headshot kill
        {"tick": 300, "is_warmup_period": False, "attacker_steamid": "101", "attacker_name": "NAVI b1t",
         "attacker_team_num": 2, "user_steamid": "201", "user_name": "donk", "user_team_num": 3, "headshot": True},
        # Live body kill with NaN headshot flag (must NOT count as headshot!)
        {"tick": 350, "is_warmup_period": False, "attacker_steamid": "101", "attacker_name": "NAVI b1t",
         "attacker_team_num": 2, "user_steamid": "202", "user_name": "zero_killer", "user_team_num": 3, "headshot": float("nan")},
        # Teamkill (ignored)
        {"tick": 400, "is_warmup_period": False, "attacker_steamid": "101", "attacker_name": "NAVI b1t",
         "attacker_team_num": 2, "user_steamid": "102", "user_name": "jL", "user_team_num": 2, "headshot": True},
        # Suicide (ignored)
        {"tick": 450, "is_warmup_period": False, "attacker_steamid": "201", "attacker_name": "donk",
         "attacker_team_num": 3, "user_steamid": "201", "user_name": "donk", "user_team_num": 3, "headshot": False},
    ])

    class FakeParser:
        def __init__(self, _path):
            pass

        def parse_header(self):
            return {"map_name": "de_mirage"}

        def parse_event(self, name, **_kw):
            if name == "player_death":
                return deaths_df
            if name == "round_announce_match_start":
                return pd.DataFrame([{"tick": 200}])
            return pd.DataFrame()

    fake_mod = types.ModuleType("demoparser2")
    fake_mod.DemoParser = FakeParser
    monkeypatch.setitem(sys.modules, "demoparser2", fake_mod)

    m = demos.read_demo(Path("m1_mirage.dem"))
    assert m.map == "Mirage"
    assert not m.complete_flags
    assert m.players["101"].kills == 2
    assert m.players["101"].headshots == 1          # NaN was NOT counted as headshot
    assert "202" in m.players                       # 0-kill victim preserved
    assert m.players["202"].kills == 0 and m.players["202"].headshots == 0


def test_assign_handles_team_tags_and_compare_to_known():
    m = demos.DemoMap("m1.dem", "Mirage", {
        "101": demos.DemoPlayer("NAVI b1t", "101", 20, 14),
        "102": demos.DemoPlayer("[G2] m0NESY", "102", 18, 6),
        "103": demos.DemoPlayer("zero_killer", "103", 0, 0),
    })
    nicks = {1: "b1t", 2: "m0NESY", 3: "zero_killer"}
    assigned = demos.assign(m, {1: 20, 2: 18, 3: 0}, nicks)
    assert assigned == {1: (20, 14), 2: (18, 6), 3: (0, 0)}

    ok = demos.compare_to_known(m, {1: (20, 14), 2: (18, 6), 3: (0, 0)}, nicks)
    assert ok["matched"] is True and ok["mismatches"] == []

    bad = demos.compare_to_known(m, {1: (20, 13), 2: (18, 6), 3: (0, 0)}, nicks)
    assert bad["matched"] is False and len(bad["mismatches"]) == 1
    assert bad["mismatches"][0]["playerid"] == 1
