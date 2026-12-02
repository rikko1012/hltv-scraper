import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from conftest import load
from dota import dltv, history

NOW = datetime(2026, 12, 1, 18, tzinfo=timezone.utc)


class Store:
    def __init__(self):
        self.state = None
        self.rows = {}
        self.full = False

    def get_state(self, key):
        return self.state

    def set_state(self, key, value):
        self.state = value

    def due_series(self, limit):
        return list(range(100)) if self.full else []

    def save_listing(self, rows):
        self.rows.update({r.series_id: r for r in rows})


def row(sid, day):
    return SimpleNamespace(series_id=sid, status="finished",
                           time=datetime.fromisoformat(day).replace(tzinfo=timezone.utc))


def source(monkeypatch, pages):
    monkeypatch.setattr(history.dltv, "is_gate", lambda h: h == "blocked")
    monkeypatch.setattr(history.dltv, "parse_listing", lambda h: pages[h][0])
    monkeypatch.setattr(history.dltv, "next_page_url", lambda h: pages[h][1])
    return SimpleNamespace(get=lambda url: url)


def test_calendar_month_window():
    assert history.six_months_before(date(2026, 12, 1)) == date(2026, 6, 1)
    assert history.six_months_before(date(2026, 8, 31)) == date(2026, 2, 28)


def test_known_rows_do_not_stop_discovery_and_resume(monkeypatch):
    st = Store()
    st.rows[1] = row(1, "2026-12-01")
    f = source(monkeypatch, {
        "https://dltv.org/results": ([row(1, "2026-12-01")], "https://dltv.org/results/2026-11-30"),
        "https://dltv.org/results/2026-11-30": ([row(2, "2026-11-30")], "https://dltv.org/results/2026-11-29"),
    })
    history.history_step(st, f, NOW, max_pages=1)
    assert json.loads(st.state)["cursor"].endswith("2026-11-30")
    history.history_step(st, f, NOW, max_pages=1)
    assert set(st.rows) == {1, 2}


def test_failure_keeps_cursor(monkeypatch):
    st = Store()
    f = SimpleNamespace(get=lambda u: (_ for _ in ()).throw(RuntimeError("unavailable")))
    with pytest.raises(RuntimeError):
        history.history_step(st, f, NOW)
    assert st.state is None and not st.rows


def test_date_cutoff_and_finished_index_does_not_refetch(monkeypatch):
    st = Store()
    f = source(monkeypatch, {"https://dltv.org/results": (
        [row(1, "2026-06-01"), row(2, "2026-05-31")], "https://dltv.org/results/2026-05-30")})
    state = history.history_step(st, f, NOW)
    assert state["index_complete"] and set(st.rows) == {1}
    f.get = lambda u: pytest.fail("completed history fetched again")
    history.history_step(st, f, NOW)


def test_queue_cap_and_time_budget(monkeypatch):
    st = Store()
    st.full = True
    f = SimpleNamespace(get=lambda u: pytest.fail("queue already full"))
    history.history_step(st, f, NOW)
    assert st.state is None
    st.full = False
    history.history_step(st, f, NOW, seconds=0)
    assert st.state is None


@pytest.mark.parametrize("link", ["https://example.com/results/2026-11-30", "https://dltv.org/teams/x", "https://dltv.org/results/2026-11-30?token=x"])
def test_reject_bad_pagination_without_advancing(monkeypatch, link):
    st = Store()
    f = source(monkeypatch, {"https://dltv.org/results": ([row(1, "2026-12-01")], link)})
    with pytest.raises(ValueError):
        history.history_step(st, f, NOW)
    assert st.state is None


def test_empty_page_does_not_claim_complete(monkeypatch):
    st = Store()
    f = source(monkeypatch, {"https://dltv.org/results": ([], None)})
    with pytest.raises(ValueError):
        history.history_step(st, f, NOW)
    assert st.state is None


def test_repeated_page_retains_last_saved_cursor(monkeypatch):
    st = Store()
    f = source(monkeypatch, {
        "https://dltv.org/results": ([row(1, "2026-12-01")], "https://dltv.org/results/2026-11-30"),
        "https://dltv.org/results/2026-11-30": ([row(1, "2026-12-01")], "https://dltv.org/results/2026-11-29"),
    })
    history.history_step(st, f, NOW, max_pages=1)
    saved = st.state
    with pytest.raises(ValueError, match="repeated"):
        history.history_step(st, f, NOW)
    assert st.state == saved


def test_unknown_date_group_is_skipped_not_a_stall():
    """Old DLTV date pages end with an "Unknown Date" group (series 426682 on /results/2026-06-05
    and /results/2026-06-08). Rejecting the page kept the cursor there for good."""
    html = load("dota/results_unknown_date.html")
    assert any(m.time is None for m in dltv.parse_listing(html))
    st = Store()
    st.state = json.dumps({"start": "2026-06-02", "cursor": "https://dltv.org/results/2026-06-08",
                           "pages": 60, "index_complete": False})
    f = SimpleNamespace(get=lambda url: html)
    state = history.history_step(st, f, datetime(2026, 12, 2, 16, tzinfo=timezone.utc), max_pages=1)
    assert set(st.rows) == {426757, 426762}
    assert state["cursor"] == "https://dltv.org/results/2026-06-05" and state["pages"] == 61
    assert not state["index_complete"]


def test_non_final_rows_still_retain_cursor(monkeypatch):
    st = Store()
    live = SimpleNamespace(series_id=3, status="live", time=None)
    f = source(monkeypatch, {"https://dltv.org/results": (
        [row(1, "2026-12-01"), live], "https://dltv.org/results/2026-11-30")})
    with pytest.raises(ValueError, match="non-final"):
        history.history_step(st, f, NOW)
    assert st.state is None and not st.rows
