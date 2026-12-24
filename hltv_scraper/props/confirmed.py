"""Reviewed HLTV series identities for the old board archive.

Each row is an exact book kickoff (UTC) and two normalized book labels.
The source is https://www.hltv.org/matches/<matchid>/ under Maps and Information.
No time tolerance or global renaming. Exclude the partial game at 2399183,
the separate late Hacha listing and the reseeded DraculaN opponents.
"""
from datetime import datetime, timezone


def utc(time):
    return datetime.fromisoformat("2026-" + time).replace(tzinfo=timezone.utc)


# Match-level defaults with no map played. Some books used a second start.
# Alias evidence on the original listings:
# 2400173 PCIFIC matches all five WRAITH PCIFIC players.
# 2400289 Balkan Outlaws has three of the listed players, two marked
# substitutes, and all five Walczaki players on the opposite side.
# 2400428 Coinstep matches all five Coinstep United players.
WALKOVERS = {
    (utc("10-07 21:00"), "isurus", "meianoite"): 2399178,
    (utc("10-07 21:00"), "lowcortisolbr", "yawara"): 2399177,
    (utc("10-08 14:00"), "cybershoke", "nexus"): 2398405,
    (utc("10-08 21:00"), "galorys", "lowcortisolbr"): 2399188,
    (utc("10-08 21:10"), "galorys", "lowcortisolbr"): 2399188,
    (utc("10-09 11:00"), "gothic", "nemiga"): 2398408,
    (utc("10-09 11:10"), "gothic", "nemiga"): 2398408,
    (utc("10-15 13:00"), "bushidowildcats", "johnnyspeeds"): 2399569,
    (utc("10-20 05:00"), "alterego", "rareatom"): 2399577,
    (utc("10-23 08:00"), "exrustec", "exzerotenacity"): 2399331,
    (utc("10-23 08:10"), "exrustec", "exzerotenacity"): 2399331,
    (utc("10-23 13:00"), "hacha", "isurus"): 2399911,
    (utc("10-23 13:10"), "hacha", "isurus"): 2399911,
    (utc("10-25 18:00"), "color", "exzerotenacity"): 2399115,
    (utc("10-26 03:00"), "alterego", "nexvoid"): 2399889,
    (utc("11-03 14:00"), "falconsforce", "wraithpcific"): 2400173,
    (utc("11-05 09:00"), "hyperspirit", "walczaki"): 2400289,
    (utc("11-05 12:00"), "6yubojlbl", "leo"): 2400125,
    (utc("11-06 12:00"), "genone", "megoshort"): 2400129,
    (utc("11-08 18:00"), "azuolas", "baks"): 2400439,
    (utc("11-10 09:00"), "lfo10", "navijunior"): 2400387,
    (utc("11-11 15:00"), "33", "exinox"): 2400333,
    (utc("11-11 22:00"), "borracheiros", "yourend"): 2400104,
    (utc("11-12 15:00"), "exzerotenacity", "nt"): 2400337,
    (utc("11-13 15:00"), "drama", "luntiki"): 2400341,
    (utc("11-13 15:00"), "forzereload", "walczaki"): 2400247,
    (utc("11-13 18:00"), "baks", "exinox"): 2400342,
    (utc("11-13 19:00"), "alka", "lowcortisol"): 2400111,
    (utc("11-13 19:00"), "alka", "lowcortisolbr"): 2400111,
    (utc("11-15 14:00"), "coinstepunited", "xept"): 2400428,
    (utc("11-16 18:00"), "honved", "leo"): 2400259,
    (utc("11-16 18:10"), "honved", "leo"): 2400259,
    (utc("11-20 12:00"), "g2ares", "megoshort"): 2400634,
    (utc("11-22 09:00"), "azuolas", "illyrians"): 2400641,
    (utc("11-30 15:00"), "donstu", "honved"): 2400820,
    (utc("12-03 22:00"), "bestia", "meianoite"): 2400961,
    (utc("12-04 18:00"), "hypetech", "johnnyspeeds"): 2400837,
    (utc("12-04 18:10"), "hypetech", "johnnyspeeds"): 2400837,
    (utc("12-04 22:00"), "lowcortisolbr", "meianoite"): 2400969,
    (utc("12-05 14:00"), "grit", "nexvoid"): 2401021,
    (utc("12-17 11:00"), "m80", "zotix"): 2401230,
}


# Alternate book labels matched to the same kickoff and both lineups.
# Always check the actual played maps and team IDs. The final field lists
# specifically verified nonparticipants, never a general DNP rule.
# 2399932 was a BO1. The 12:30 rematch 2399934 was a separate BO3.
# 2400291 r3kv1em replaced yoki. 2400360 heis999 replaced tex1y during
# map one. Four other listed NT players appeared in both maps at 2401124.
REVIEWED_SERIES = {
    (utc("10-12 13:50"), "nucleartigeres", "xl"): (2399449, 13027, 8947, ()),
    (utc("10-30 09:00"), "basementboys", "teletubisie"): (2399932, 13181, 13993, ()),
    (utc("10-30 12:00"), "fokus", "fokusvsokeorg"): (2399523, 13679, 14084, ()),
    (utc("11-06 09:00"), "natusvincerejunior", "forzereload"): (2400291, 10371, 12857, ("yoki",)),
    (utc("11-20 09:00"), "nemesis", "betm33"): (2400360, 13355, 13297, ("notineki",)),
    (utc("12-07 14:00"), "nicetry", "betclicapogee"): (2401124, 14007, 12916, ("zogen",)),
}
