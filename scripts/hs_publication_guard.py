"""Gate publication of a complete CS2 grade CSV. Never supply or modify a score.

The prior snapshot is the export on props-data, independent of whether this
runner's database contains the previous prop_grades table. Only a verified
change to the closing offer can retire an earlier settlement.
"""
import argparse
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from hltv_scraper.props.grade import closing_lines

# No seen_at (a payout-only refresh) or matchid (often absent on no_match).
# Preserve literal book IDs, spelling, map ranges and local kickoff as published.
OFFER = ["book", "line_id", "start_time", "player", "team", "opponent",
         "market", "maps", "odds_type", "line"]
SETTLED = {"graded", "void"}


def keys(frame):
    hs = frame.loc[frame["market"] == "headshots"]
    if "odds_type" not in hs:
        hs = hs.assign(odds_type="")
    for *fields, amount in hs[OFFER].itertuples(index=False, name=None):
        line = Decimal(str(amount))
        if not line.is_finite():
            raise ValueError("Invalid headshot line")
        yield (*("" if pd.isna(v) else str(v) for v in fields), line)


def read_grades(path):
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    hs = frame.loc[frame["market"] == "headshots"]
    # prop_grades uses (book, line_id) ON CONFLICT DO NOTHING. A duplicate
    # could silently make an unresolved row win in the shared database.
    if frame.empty or frame.duplicated(["book", "line_id"], keep=False).loc[hs.index].any():
        raise ValueError(f"{path.name}: empty export or duplicate headshot ID")
    if not hs["status"].isin(SETTLED | {"pending", "no_match"}).all():
        raise ValueError(f"{path.name}: unknown headshot status")
    return dict(zip(keys(hs), hs["status"], strict=True))


def check(history, candidate, previous=None, tz="America/New_York"):
    after = read_grades(candidate)
    before = read_grades(previous) if previous else {}
    settled = {key for key, status in before.items() if status in SETTLED}
    lost = {key for key in settled if key in after and after[key] not in SETTLED}
    if lost:
        examples = ", ".join(f"{key[0]}:{key[1]} {before[key]} -> {after[key]}"
                             for key in sorted(lost)[:5])
        raise ValueError(f"{len(lost)} settled headshot offers became unresolved. {examples}")

    retired = settled - after.keys()
    if retired:
        # The CLI grades append-only history. An old close can disappear only
        # if its source row remains and the real closing-line selector superseded it.
        rows = pd.read_csv(history, dtype={"line_id": str})
        absent = retired - set(keys(rows))
        if absent:
            raise ValueError(f"{len(absent)} published headshot offers disappeared from history")
        expected = set(keys(closing_lines(rows, ZoneInfo(tz))))
        if expected != after.keys():
            raise ValueError(f"Headshot closing offers disagree with history: "
                             f"{len(expected - after.keys())} missing, {len(after.keys() - expected)} unexpected")
    print(f"Headshot publication checked: {len(settled)} prior settlements, "
          f"{len(retired)} superseded closes, {len(after)} current offers")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--tz", default="America/New_York")
    args = parser.parse_args()
    try:
        check(args.history, args.candidate, args.previous, args.tz)
    except (OSError, ValueError, ArithmeticError, KeyError) as exc:
        raise SystemExit(f"Headshot publication blocked: {exc}") from exc
