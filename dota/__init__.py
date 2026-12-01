"""Dota 2 collector for dltv.org (``dota-collector`` / ``python -m dota``).

Lives apart from ``hltv_scraper`` on purpose: it only imports the HLTV page fetchers and
keeps every table in its own Postgres schema (default ``dota``), so nothing set up for HLTV
changes. See dota/COLLECTOR.md.
"""
