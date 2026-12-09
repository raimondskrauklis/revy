# backend/Dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements/ ./requirements
RUN pip install --upgrade pip && pip install -r requirements/prod.txt

COPY . .

RUN useradd -m appuser && chown -R appuser:appuser /app

# Deploy git SHA. Empty when built without the build-arg — never default to 1.0.0.
# A blank SENTRY_RELEASE from --env-file overrides this ENV; the file does not.
ARG SENTRY_RELEASE=
ENV SENTRY_RELEASE=${SENTRY_RELEASE}
RUN printf '%s\n' "$SENTRY_RELEASE" > /app/sentry_release \
    && chown appuser:appuser /app/sentry_release \
    && chmod 644 /app/sentry_release

USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips=*", "--no-access-log"]
