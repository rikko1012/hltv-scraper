"""End-to-end CLI runs with fixture pages instead of a browser."""

from conftest import FakeFetcher, load
from hltv_scraper import cli, pipeline

MATCH_URL = "https://www.hltv.org/matches/2394892/tyloo-vs-9z-iem-cologne-major-2026-stage-2"


def run(monkeypatch, pages, *argv):
    monkeypatch.setattr(cli, "_fetcher_factory", lambda args: (lambda: FakeFetcher(pages)))
    return cli.main(list(argv))


def test_match_command_prints_stats(monkeypatch, capsys):
    assert run(monkeypatch, {MATCH_URL: load("match_tyloo_9z.html")}, "match", MATCH_URL) == 0
    out = capsys.readouterr().out
    assert "TYLOO vs 9z" in out and "rating" in out and "JamYoung" not in out  # ids, not names, in stats


def test_match_command_fails_on_broken_page(monkeypatch):
    assert run(monkeypatch, {MATCH_URL: "<html>Just a moment...</html>"}, "match", MATCH_URL, "--retries", "0") == 1


def test_upcoming_command(monkeypatch, capsys):
    pages = {pipeline.MATCHES_URL: load("upcoming_real.html")}
    assert run(monkeypatch, pages, "upcoming", "--date", "2026-10-01", "--tz", "America/Chicago") == 0
    out = capsys.readouterr().out
    assert "B8 vs Luminosity" in out and "2026-10-01 05:00" in out
    assert "The Huns" not in out  # 10 PM on Sep 30 in Chicago


def test_rankings_and_results_commands(monkeypatch, tmp_path):
    pages = {pipeline.RANKINGS_URL: load("rankings.html"), pipeline.results_url(0): load("results.html")}
    assert run(monkeypatch, pages, "rankings", "-o", str(tmp_path / "r.csv")) == 0
    assert run(monkeypatch, pages, "results", "-o", str(tmp_path / "res.csv")) == 0
    assert (tmp_path / "r.csv").read_text().count("\n") == 5
    assert (tmp_path / "res.csv").read_text().count("\n") == 3  # header + 2 (forfeit dropped)
