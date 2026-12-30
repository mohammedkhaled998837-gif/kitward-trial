# Kitward is a local CLI; the image packages it with its database on a
# volume so `docker compose run --rm kitward --db /data/kitward.db depot list`
# works against persistent data.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    KITWARD_DB=/data/kitward.db \
    KITWARD_LOG_LEVEL=INFO \
    KITWARD_LOG_FORMAT=json

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
# Error tracking is an optional extra and off by default. To use a
# Sentry DSN (preferably a mounted secret file named by
# KITWARD_SENTRY_DSN_FILE, never baked into the image), build with:
#   docker build --build-arg KITWARD_EXTRAS='[sentry]' .
ARG KITWARD_EXTRAS=""
RUN pip install --no-cache-dir ".${KITWARD_EXTRAS}" \
    && useradd --uid 10001 --create-home kitward \
    && mkdir -p /data \
    && chown kitward:kitward /data

USER kitward
VOLUME ["/data"]

# `health` is the check: exit 0 only when integrity, foreign keys,
# schema version and the owner-only database file all pass; overdue
# rentals and maintenance due are warnings and never degrade it.
# Opening the store creates or migrates the database first, so the
# check also passes on a fresh volume. (The previous `init` check
# reported healthy on a degraded database and wrote on every probe.)
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD ["kitward", "--db", "/data/kitward.db", "health"]

ENTRYPOINT ["kitward"]
CMD ["--help"]
