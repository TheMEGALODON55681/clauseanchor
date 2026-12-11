# One image for the live demo: the built frontend and the API on one port, with the model inside.
# .github/workflows/image.yml builds it, tests it and publishes it. Nothing here runs on a laptop.
# The workflow puts the model in model/<MODEL_DIR> before the build and passes MODEL_DIR as a build
# argument. The weights are never in git. The model is v1 (release model-v1). To go back to v0, change
# MODEL_DIR, ARTIFACTS_SHA256 below and the MODEL_* values in image.yml. No code changes.

# Stage 1: the frontend, from its lockfile. pnpm 10.34.3 and Node 22 are what the repo was built with.
FROM node:22-slim AS web
RUN npm install --global pnpm@10.34.3
WORKDIR /web
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
# check:dist fails the build if dist holds a mock adapter or sample contract text (Architecture.md 7.1)
RUN pnpm build && pnpm check:dist

# Stage 2: the API, the core and the model on Python 3.12.
FROM python:3.12-slim
# Links the package on GitHub to this repository, so the workflow's token may push to it
LABEL org.opencontainers.image.source="https://github.com/TheMEGALODON55681/clauseanchor"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# CPU torch first, from the official CPU index, so the pin in requirements-inference.txt is already met
# and no CUDA build is fetched (docs/ml/ReleaseHandoff.md section 3)
COPY ml/requirements-inference.txt ml/requirements-inference.txt
RUN pip install torch==2.9.1 --index-url https://download.pytorch.org/whl/cpu \
 && pip install -r ml/requirements-inference.txt

# requirements.txt ends in an editable install of ../ml. The core goes in below as a normal install.
COPY backend/requirements.txt backend/constraints.txt backend/
RUN grep -v '^-e ' backend/requirements.txt > /tmp/requirements.txt \
 && pip install -r /tmp/requirements.txt -c backend/constraints.txt \
 && rm /tmp/requirements.txt

# The API reads ml/configs/catalogue.json in place, found from backend/app/config.py, so ml/ stays
# at the same place relative to backend/
COPY ml/ ml/
RUN pip install ./ml

# The folder name is a build input. The default is v1's, and image.yml passes it explicitly.
ARG MODEL_DIR=clauseanchor_candidate_v1_a
COPY model/${MODEL_DIR} model/${MODEL_DIR}
COPY backend/app backend/app
COPY --from=web /web/dist frontend-dist
COPY LICENSE LICENSE

# The model and the analyzer's own switches. 2 matches the 2 vCPU the app runs on: torch counts the
# host's cores and not the container's quota, so it would start too many threads. Change both if the vCPU count changes.
ENV CLAUSEANCHOR_ANALYZER=real \
    CLAUSEANCHOR_ARTIFACTS_DIR=/app/model/${MODEL_DIR} \
    CLAUSEANCHOR_ARTIFACTS_SHA256=76e6611fcb9b6c3b35fed67c59c0354dfcaaee5d9137eb81c871ec3fbf82c032 \
    CLAUSEANCHOR_DB_PATH=:memory: \
    CLAUSEANCHOR_FRONTEND_DIST=/app/frontend-dist \
    OMP_NUM_THREADS=2 \
    MKL_NUM_THREADS=2 \
    MALLOC_ARENA_MAX=2 \
    HF_HUB_OFFLINE=1

# The same bundle check the analyzer runs at startup, here at build time, so a missing file or a
# wrong pin fails the build with its message instead of a bare ValueError in the container log. The
# check is the app's own: it reads the bundle's format and uses the verifier of that format (v0 or
# v1), and it refuses any other format.
RUN cd backend && python -c "import os; from pathlib import Path; \
from clauseanchor_core.artifacts import runtime_versions; \
from app.services.analysis import verified_analyzer_class; \
kind = verified_analyzer_class(Path(os.environ['CLAUSEANCHOR_ARTIFACTS_DIR']), os.environ['CLAUSEANCHOR_ARTIFACTS_SHA256']); \
print('model bundle verified for', kind.__name__, runtime_versions())"

# The API and its parse children run as a user that owns nothing under /app. It has a home folder,
# so a library that wants a cache folder does not fail on a missing one.
RUN useradd --system --create-home --shell /usr/sbin/nologin app
USER app

WORKDIR /app/backend
EXPOSE 8000
# Liveness only: /health checks no dependency, so it answers while the model loads
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)"]
# No core dumps (R15): a dump would hold every stored contract. One worker, because sessions live in this process.
CMD ["sh", "-c", "ulimit -c 0 && exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000 --workers 1 --no-server-header"]
