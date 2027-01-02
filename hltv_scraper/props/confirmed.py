"""Reviewed HLTV series identities for the old board archive.

Each row is an exact book kickoff (UTC) and two normalized book labels.
The source is https://www.hltv.org/matches/<matchid>/ under Maps and Information.
No time tolerance or global renaming. Exclude the separate late Hacha
listing and the reseeded DraculaN opponents.
"""
from datetime import datetime, timezone


def utc(time, year=2026):
    return datetime.fromisoformat(f"{year}-{time}").replace(tzinfo=timezone.utc)


# The original HLTV match pages record these kickoffs in .timeAndEvent
# data-unix. These repeated pairings predate hs_fixtures. Verify the exact
# listing time and both official team IDs even if only one match was loaded.
REVIEWED_KICKOFFS = {
    2398979: (utc("10-08 09:00"), (9928, 13619)),   # GamerLegion / BET-M
    2399052: (utc("10-10 10:00"), (6667, 10371)),   # FaZe / NAVI Junior
    2399055: (utc("10-10 18:20"), (6667, 10371)),
    2399130: (utc("10-12 10:00"), (10333, 13117)),  # Sangal / Inner Circle
    2399252: (utc("10-12 16:00"), (10333, 13117)),
    2399135: (utc("10-14 10:00"), (4991, 11581)),   # fnatic / HOTU
    2399258: (utc("10-14 16:10"), (4991, 11581)),
    2399136: (utc("10-15 10:00"), (9215, 12878)),   # MIBR / BC.Game
    2399261: (utc("10-15 16:35"), (9215, 12878)),
    2399087: (utc("10-17 08:00"), (13619, 13776)),  # BET-M / Just Players
    2399093: (utc("10-18 14:00"), (9139, 13619)),   # BRUTE / BET-M
    2399593: (utc("10-19 09:00"), (7187, 13683)),   # Nexus / WBT
    2399607: (utc("10-19 19:00"), (7187, 13683)),
    2399806: (utc("10-21 14:00"), (11837, 12677)),  # Fluxo / Galorys
    2399809: (utc("10-21 22:20"), (11837, 12677)),
    2399932: (utc("10-30 09:00"), (13181, 13993)),  # BASEMENT BOYS / Toobisie
    2399934: (utc("10-30 12:30"), (13181, 13993)),
    2400304: (utc("11-07 14:00"), (10278, 14079)),  # 9INE / 6yuBoJlbl
    2400317: (utc("11-08 14:00"), (10278, 14079)),
    2400336: (utc("11-12 12:00"), (12857, 13908)),  # FORZE Reload / Butterfly
    2400509: (utc("11-12 19:50"), (12857, 13908)),
    2400625: (utc("11-21 09:00"), (13924, 14142)),  # Black Phoenix / LUNTIKI
    2400628: (utc("11-21 18:50"), (13924, 14142)),
    2400702: (utc("11-30 11:00"), (12474, 12916)),  # Alliance / Betclic
    2400705: (utc("11-30 17:55"), (12474, 12916)),
    2400707: (utc("12-01 11:00"), (10333, 13104)),  # Sangal / Iberian Soul
    2400710: (utc("12-01 17:30"), (10333, 13104)),
    2400717: (utc("12-03 11:00"), (9928, 10567)),   # GamerLegion / SAW
    2400720: (utc("12-03 17:20"), (9928, 10567)),
    2401325: (utc("12-17 14:00"), (4991, 13592)),   # fnatic / magic
    2401328: (utc("12-18 18:00"), (4991, 13592)),
    2401369: (utc("12-19 04:00"), (8840, 13718)),   # Lynn Vision / 100RA
    2401376: (utc("12-19 11:45"), (8840, 13718)),
}

# Alternate labels are confined to these archived kickoffs and numeric
# team IDs. October's BET-M (13619) is distinct from the later 33 (13297).
REVIEWED_LABELS = {
    (2398979, "betm33"): ("betm", 13619),
    (2399052, "fazeclan"): ("faze", 6667),
    (2399052, "natusvincerejunior"): ("navijunior", 10371),
    (2399136, "madeinbrazil"): ("mibr", 9215),
    (2399087, "betm33"): ("betm", 13619),
    (2399093, "betm33"): ("betm", 13619),
    (2399932, "teletubisie"): ("toobisie", 13993),
    (2400304, "67ubojlbl"): ("6yubojlbl", 14079),
    (2400317, "6yubojbl"): ("6yubojlbl", 14079),
}

# The Underdog bielany offers on both days correspond to the same
# 9INE player. Only the exact fixture determines which maps count.
REVIEWED_PLAYER_IDS = {
    (2400304, "9ine", "bielany"): ("b1elany", 20637, 10278),
    (2400317, "9ine", "bielany"): ("b1elany", 20637, 10278),
}

# Underdog listed vinhy for KZG on Map 1. HLTV 2399235 had all five
# Ground Zero players and only mingovi of the five KZG offers. The same
# nickname in 2399244 belonged to Abyssal against Ground Zero a day later.
KZG_OFFER = (utc("10-09 23:30"), "underdog", "kzg", "groundzeroau", "vinhy", "1", 7.5)
KZG_MATCH = 2399235
KZG_PLAYERS = {
    12152: {20529: "mingovi", 22989: "hassie", 22990: "samuukxs", 23006: "estate", 24016: "kras"},
    8536: {12872: "apocdud", 14294: "hazr", 20881: "sliimey", 22629: "omichella", 23346: "vision"},
}

# https://www.hltv.org/matches/2399183/metanoia-wolves-vs-lp-esl-challenger-league-season-52-south-america-cup-3
# LP led 5-1 on Dust2 when METANOIA forfeited Map 1 and the series.
# Underdog voids picks covering the forfeit. Keep this out of WALKOVERS.
# https://help.underdogsports.com/en/articles/10905524-pick-em-scoring-esports
METANOIA_MATCH = 2399183
METANOIA_START = utc("10-07 21:00")
METANOIA_OFFERS = {
    "11a796a4-fba5-4e83-a0e3-b494414093a6": ("Alisson", "LP", "Metanoia Wolves", 15.5, "standard"),
    "90b04aa0-5878-410f-88fb-2330e155cdbb": ("divine", "LP", "Metanoia Wolves", 9.5, "standard"),
    "b63a6782-ca67-43f8-a8e2-8ab06aaacccb": ("happ", "LP", "Metanoia Wolves", 13.5, "alt"),
    "0f461db4-74c0-43d8-bad8-ffbec8516b88": ("zmb", "LP", "Metanoia Wolves", 17.5, "standard"),
    "b52edf60-9a6a-4004-98bd-0fcdbc56b00b": ("khowy", "Metanoia Wolves", "LP", 12.5, "standard"),
    "7a918c68-bf0d-4b99-b603-21b5c94b6e2e": ("Thuister", "Metanoia Wolves", "LP", 12.5, "standard"),
    "f9f70e97-2d38-4ac3-831e-a905e7990585": ("Tineu", "Metanoia Wolves", "LP", 10.5, "standard"),
}

# On 14 November Underdog still named ex-Zero Tenacity against WW at
# 18:00 UTC. HLTV 2400160 was played at 18:30. Four players from 2400246
# stayed together. brutmonster replaced riil3. Restrict to this listing.
WW_START = utc("11-14 18:00")
WW_LISTING = {
    "ww": {"kelien", "m3wsu", "strogo", "tried"},
    "exzerotenacity": {"cjoffo", "dragon", "riil3", "vldn"},
}
_CORE = {20252: "kind0", 20253: "dragon", 20813: "vldn", 21302: "cjoffo"}
WW_ROSTERS = {
    2400246: (utc("11-13 12:00").date(), 3, {
        13573: ("exzerotenacity", {**_CORE, 22728: "riil3"}),
        11699: ("baks", {17508: "glowiing", 19882: "norwi", 22039: "danistzz", 24316: "whisper", 25509: "turbo"}),
    }),
    2400160: (utc("11-14 18:30").date(), 2, {
        14147: ("hypetech", {**_CORE, 21783: "brutmonster"}),
        12967: ("ww", {19703: "ryujin", 21690: "strogo", 23048: "kelien", 23682: "m3wsu", 23927: "tried"}),
    }),
}

# Mid-map substitutes. The match and individual map scoreboards agree on
# every player, including all six on each listed side (mapstats 244083,
# 245528, 246424). Never accept a different sixth player.
REVIEWED_SUBS = {
    (2400360, 1, 13355): {25424, 22536, 20709, 23047, 18670, 22930},
    (2400390, 1, 14124): {21369, 21689, 24114, 24726, 24818, 26540},
    (2401038, 1, 12609): {18924, 22450, 23636, 23638, 24476, 26937},
    (2401331, 1, 9942): {12588, 14956, 16668, 18195, 18738, 26033},
}


# Five specific Underdog Maps 1-2 offers. The first two spellings also
# appear under the official nickname on the other book, on the same team
# at this exact kickoff. The last three listed the opposing side. They
# remain void, with no stats transferred between teams.
# Value: fixture, listed team ID, opponent ID, official name, player ID,
# actual team ID. No general alias or change to other markets.
REVIEWED_HS_OFFERS = {
    (utc("12-03 11:00"), "eyeballers", "big", "rolf", 13.5):
        (2400716, 11737, 7532, "ro1f", 21012, 11737),
    (utc("12-17 15:30"), "illyrians", "9ine", "rosonerri", 10.5):
        (2401185, 11719, 10278, "rosoneriii", 23300, 11719),
    (utc("12-19 09:00"), "genone", "nt", "fakerealityy", 16.5):
        (2401107, 11609, 14007, "fakerealityy", 24672, 14007),
    (utc("12-19 09:00"), "genone", "nt", "onestly", 10.5):
        (2401107, 11609, 14007, "onestly", 25458, 14007),
    (utc("12-19 00:30"), "marsborne", "withoutaroof", "steel", 13.5):
        (2401388, 13124, 6914, "steel", 7253, 6914),
}

# These two series started at 23:35 UTC, on the day before the book date.
REVIEWED_DATES = {2401386: utc("12-16 23:35").date(), 2401388: utc("12-18 23:35").date()}


# Incomplete pregame offers since December. The player IDs were observed
# for that team within 21 days and were absent from BOTH complete official
# scoreboards in this series. Key on the recorded book time, not an inferred
# time window. At 2400829 and 2401386 the book and HLTV starts differ.
# These entries certify absence only. They cannot assign a score or alias.
REVIEWED_ABSENCES = {
    (utc("12-02 18:10"), "butterfly", "mouznxt"): (2400829, 13908, 11176, {"nickelback": 11498}),
    (utc("12-06 09:00"), "nt", "lunacy"): (2400842, 14007, 14124, {"zogen": 24170, "la1ron": 26001}),
    (utc("12-11 09:00"), "butterfly", "nucleartigeres"): (2400859, 13908, 13027, {"kensi": 19236}),
    (utc("12-04 10:00"), "markandlarry", "5dads"): (2400940, 9942, 14004, {"roflko": 18738, "yourwombat": 14956}),
    (utc("12-06 10:00"), "markandlarry", "abyssal"): (2400944, 9942, 13686, {"sav": 26033}),
    (utc("12-07 10:00"), "markandlarry", "zylic"): (2400949, 9942, 14168, {"damyo": 19906}),
    (utc("12-03 22:00"), "lowcortisol", "turmadopagode"): (2400960, 14051, 9686, {"t9rnay": 18894}),
    (utc("12-03 22:00"), "lowcortisolbr", "turmadopagode"): (2400960, 14051, 9686, {"t9rnay": 18894}),
    (utc("12-03 22:00"), "turmadopagode", "lowcortisol"): (2400960, 9686, 14051, {"matios": 20897}),
    (utc("12-03 22:00"), "turmadopagode", "lowcortisolbr"): (2400960, 9686, 14051, {"matios": 20897}),
    (utc("12-04 22:00"), "alka", "borracheiros"): (2400967, 13756, 13902, {"bnc": 13287, "puni": 19306}),
    (utc("12-04 22:00"), "redcanidsacademy", "isurus"): (2400968, 13029, 7653, {"gtw": 24477}),
    (utc("12-05 14:00"), "alterego", "taichanggu1"): (2401022, 14175, 14170, {"bloody": 23956}),
    (utc("12-05 14:00"), "taichanggu1", "alterego"): (2401022, 14170, 14175, {"hoshino": 26809}),
    (utc("12-03 14:00"), "innercircleacademy", "lavked"): (2401038, 13681, 12609, {"3ippoch": 24245}),
    (utc("12-15 09:00"), "genone", "g2ares"): (2401099, 11609, 12889, {"sixer": 147, "keoz": 15117}),
    (utc("12-15 11:30"), "drama", "nt"): (2401100, 13704, 14007, {"c0llins": 13026}),
    (utc("12-15 11:30"), "nt", "drama"): (2401100, 14007, 13704, {"kr1vda": 20421, "woro2k": 16885}),
    (utc("12-07 14:00"), "alliance", "lazercats"): (2401122, 12474, 12087, {"bobeksde": 21159}),
    (utc("12-15 17:00"), "leose", "or"): (2401250, 13711, 11674, {"milo3k": 25971}),
    (utc("12-19 13:00"), "havu", "masonic"): (2401256, 7865, 10867, {"uli": 9818}),
    (utc("12-19 13:00"), "masonic", "havu"): (2401256, 10867, 7865, {"botman": 24105, "bukhavez": 23334}),
    (utc("12-15 10:00"), "exalterego", "groundzero"): (2401329, 14175, 8536, {"laxiee": 23458}),
    (utc("12-15 10:00"), "exalterego", "groundzeroau"): (2401329, 14175, 8536, {"laxiee": 23458}),
    (utc("12-15 10:00"), "groundzero", "exalterego"): (2401329, 8536, 14175, {"sliimey": 20881}),
    (utc("12-15 10:00"), "groundzeroau", "exalterego"): (2401329, 8536, 14175, {"sliimey": 20881}),
    (utc("12-17 00:30"), "withoutaroof", "detonate"): (2401386, 6914, 11336, {"fang": 17372}),
    # The match page marks Redka and hoolig4n as "Substituting for cool4st, fury5k".
    # Both absent players had played for the team in 2401368 (12-18).
    (utc("01-02 05:00", 2027), "chinggiswarriors", "avengers"):
        (2401432, 12646, 14172, {"cool4st": 19537, "fury5k": 21428}),
}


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
