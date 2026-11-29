# Drops Farmer: headless Twitch + Kick drop farmer with a tiny status page on :8089
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DROPSFARMER_DATA_DIR=/data \
    DROPSFARMER_STATUS_PORT=8089

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY dropsfarmer ./dropsfarmer
COPY deploy/config.docker.toml /app/config.toml

RUN useradd --uid 10001 --create-home farmer && mkdir -p /data && chown farmer:farmer /data
USER farmer
VOLUME /data
EXPOSE 8089

HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8089/healthz', timeout=5)"

ENTRYPOINT ["python", "-m", "dropsfarmer", "-c", "/app/config.toml"]
CMD ["run"]
