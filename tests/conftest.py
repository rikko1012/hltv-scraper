import os
import uuid
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeFetcher:
    """Serves fixture HTML by URL instead of opening a browser."""

    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.requested: list[str] = []

    def get(self, url, wait_for=None):
        self.requested.append(url)
        if url not in self.pages:
            raise KeyError(url)
        return self.pages[url]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


@pytest.fixture
def db():
    """A throwaway schema in the database named by HLTV_TEST_DSN (skipped when unset)."""
    dsn = os.environ.get("HLTV_TEST_DSN")
    if not dsn:
        pytest.skip("set HLTV_TEST_DSN to run database tests")
    from hltv_scraper.db import Database

    schema = f"test_{uuid.uuid4().hex[:8]}"
    database = Database({"dsn": dsn, "options": f"-c search_path={schema}"})
    with database.con, database.con.cursor() as cur:
        cur.execute(f"CREATE SCHEMA {schema}")
    database.init_schema()
    yield database
    database.con.rollback()
    with database.con, database.con.cursor() as cur:
        cur.execute(f"DROP SCHEMA {schema} CASCADE")
    database.close()


@pytest.fixture(autouse=True)
def no_liquipedia(monkeypatch):
    """Tests never call the real Liquipedia API (scans look up roles as an extra step)."""
    monkeypatch.setattr("hltv_scraper.sources.liquipedia.API", "http://127.0.0.1:9/api.php")


@pytest.fixture(autouse=True)
def fresh_run_block():
    """The run-wide Cloudflare block (hltv_scraper.browser.RUN_BLOCK) lives for a whole process:
    every test starts with it cleared."""
    from hltv_scraper import browser

    browser.RUN_BLOCK.reset()
    yield
    browser.RUN_BLOCK.reset()
