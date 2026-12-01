# Dota collector health

| | Check | Count | What it means |
|---|---|---|---|
| ✅ | `stale_update` | 0 | last successful update cycle older than 6 h (last: 2026-12-01 23:10 UTC, 0.0 h ago) |
| ✅ | `stale_listing` | 0 | /matches + /results not stored for 6 h (last: 2026-12-01 23:10 UTC, 0.0 h ago) |
| ✅ | `failed_series` | 0 | finished series that reached --max-attempts failures in the last 24 h (retried once a day after that) |
| ✅ | `given_up_series` | 0 | finished series that failed --max-attempts times or more and are still not stored |
| ✅ | `due_backlog` | 0 | series pages waiting to be scraped (more than 50 is a backlog) |
| ✅ | `game_player_count` | 0 | games stored with some player lines but not exactly 10 (a parser or storage fault) |
| ⚠️ | `games_without_stats` | 1 | games still without player lines 3 days after the series ended (DLTV never published that game's stats; rechecked until then) |
| ⚠️ | `zero_game_series` | 2 | finished series stored without any game, ended more than 2 days ago (forfeit, or DLTV never filled the maps in) |
| ✅ | `draft_null_hero` | 0 | draft picks/bans whose hero could not be named |
| ✅ | `stale_ranking` | 0 | no DLTV ranking stored, or the latest is more than 8 days old |
| ✅ | `stuck_upcoming` | 0 | listed series still 'upcoming' more than 12 hours after their start time |

0 errors, 2 warnings out of 11 checks.
