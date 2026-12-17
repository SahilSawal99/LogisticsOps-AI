# Backend image.
#
# Two stages so the compiler toolchain needed to build wheels does not ship to
# production. The runtime stage carries the interpreter, the installed
# packages and the application, and nothing else.
#
# No secrets are baked in. API_KEYS, OPENROUTER_API_KEY and DATABASE_URL come
# from the environment at run time; an image with a key in a layer is a key
# published to everyone who can pull it.

# ---- build ---------------------------------------------------------------- #
FROM python:3.12-slim AS build

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

# build-essential for any package without a wheel for this platform.
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first, in their own layer: application code changes on every
# commit, requirements.txt does not, and this is the slow step.
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --upgrade pip \
 && /opt/venv/bin/pip install -r requirements.txt

# ---- runtime -------------------------------------------------------------- #
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH"

# curl is here for the healthcheck below and nothing else.
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*

# A non-root user. The container has no reason to be able to write to its own
# filesystem, and a process that cannot is one fewer thing to worry about.
RUN useradd --create-home --uid 10001 triage

COPY --from=build /opt/venv /opt/venv

WORKDIR /app
COPY --chown=triage:triage app ./app
COPY --chown=triage:triage scripts ./scripts
COPY --chown=triage:triage eval ./eval
COPY --chown=triage:triage pytest.ini alembic.ini ./
COPY --chown=triage:triage migrations ./migrations
COPY --chown=triage:triage entrypoint.sh ./
RUN chmod +x entrypoint.sh

# The export is generated rather than committed. Baking it in keeps the image
# self-contained, so the container starts with something to serve even before
# COMPLAINTS_CSV is pointed at the client's real file.
RUN mkdir -p data && python -m scripts.generate_client_data --count 2000 --seed 7 \
 && chown -R triage:triage /app/data

# The directories the app writes to at run time, created up front and owned by
# the user that will write to them. /app itself stays root-owned and read-only
# to the process, so only these three are writable.
#
# Found by running the image rather than by reading it: the first boot died on
# PermissionError creating /app/uploads, because a non-root user cannot mkdir
# inside a root-owned WORKDIR. Mount volumes over these to keep uploads and
# the document index across a redeploy.
RUN mkdir -p /app/uploads /app/rag_db \
 && chown -R triage:triage /app/uploads /app/rag_db

VOLUME ["/app/uploads", "/app/rag_db"]

USER triage

EXPOSE 8000

# Reports "degraded" rather than failing when the model is unreachable, which
# is the intended behaviour: the service still answers. Only an unreachable
# *service* should fail this.
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -fsS "http://localhost:${PORT:-8000}/api/health" || exit 1

# One worker on purpose. The LLM cost ledger, the circuit breaker and the
# metrics on /api/metrics are per-process, so a second worker would report
# half the numbers and trip its breaker separately. Scale by running more
# containers only once those are in shared storage; the README says so too.
#
# The port comes from $PORT when the platform sets one. Render does (10000 by
# default) and routes traffic only to the port it announced; a hardcoded 8000
# relied on its port auto-detection guessing right. Locally and under compose
# nothing sets PORT, and it stays 8000. The expansion happens in
# entrypoint.sh, because an exec-form CMD never sees a shell.
ENTRYPOINT ["./entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "__PORT__", "--workers", "1"]
