# CS2 props (PrizePicks + Underdog)

Updated 2026-12-06 16:12 UTC by the props workflow.

- `scout.csv`: the board now, each line with its bumps (`open_line`, `prev_line`, `move`, `moves`, `moved_at`, `first_seen` in UTC) and the other book line for the same prop (`other_line`)
- `latest.csv`: current CS2 kills/headshots lines on Map 1, Map 2, Maps 1-2 and Maps 1-3 (start times in New York time)
- `history.csv`: every line when first seen and whenever it moved (`seen_at` in UTC)
- `graded.csv`: each prop at its closing line, settled against HLTV: `graded` (higher/lower/push), `void`, `pending` or `no_match`
- `status.json`: per book, whether the last read worked, the source used and the last good read
