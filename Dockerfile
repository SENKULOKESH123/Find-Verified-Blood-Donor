FROM python:3.12-slim

WORKDIR /app
COPY server.py .
COPY app ./app

RUN mkdir -p /app/data \
    && useradd --system --uid 10001 --home-dir /app bloodlink \
    && chown -R bloodlink:bloodlink /app

ENV HOST=0.0.0.0 \
    PORT=8000 \
    APP_DB_PATH=/app/data/blood_match.db \
    SESSION_COOKIE_SECURE=true

EXPOSE 8000
VOLUME ["/app/data"]
USER bloodlink
CMD ["python", "server.py"]
