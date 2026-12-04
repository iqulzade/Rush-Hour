# One image for the Docker demo's Python services: the web app, the cron server's stand-in,
# and the one-shot steps (the secrets, the JOBS stream). Built from the repo root by compose.yaml.
FROM python:3.12-slim

# Baku time (UTC+4, no daylight saving), as on the real servers; no tz database needed.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=<+04>-4

WORKDIR /rush
COPY web-server/requirements.txt web-server/requirements.txt
RUN pip install --no-cache-dir -r web-server/requirements.txt

COPY shared shared
COPY web-server web-server
COPY docker docker
WORKDIR /rush/web-server
