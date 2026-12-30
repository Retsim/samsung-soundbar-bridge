FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN python -m pip install --no-cache-dir . \
    && chmod +x /usr/local/bin/docker-entrypoint.sh \
    && useradd --uid 1000 --user-group --create-home --shell /usr/sbin/nologin appuser

# Starts as container root only to let the entrypoint grant the single NET_RAW
# ambient capability (and the D-Bus socket group) to appuser, then drops to
# UID/GID 1000.  Configuration comes from environment variables (see Compose).
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["samsung-soundbar-bridge", "--healthcheck"]

ENTRYPOINT ["docker-entrypoint.sh"]
