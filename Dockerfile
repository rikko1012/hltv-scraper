FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY pyproject.toml README.md ./
COPY hltv_scraper ./hltv_scraper
RUN pip install ".[spreadsheet]"

# The compose stack runs FlareSolverr next to this container, so no browser is
# needed here. To use Camoufox inside the image instead, add:
#   RUN apt-get update && apt-get install -y libgtk-3-0 libx11-xcb1 libasound2 libdbus-glib-1-2 libxt6 \
#    && pip install "camoufox[geoip]" && python -m camoufox fetch
COPY docker/entrypoint.sh /entrypoint.sh
RUN mkdir -p /app/data
ENTRYPOINT ["/entrypoint.sh"]
# Always-on worker, on a machine you control (NOT Railway / Render: their abuse detection flags
# Cloudflare-bypass tools such as FlareSolverr and suspends the account, 2026-10-11): hltv-scraper serve
CMD ["update", "--browser", "flaresolverr"]
