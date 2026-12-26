# Update the release tag and verified multi-platform digest together.
FROM python:3.12.14-slim-bookworm@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
# The exact packages, so every build of a commit is the same; see docs/development/dependencies.md.
# They include the s3 extra, which lets MODELRYX_STORAGE_BACKEND=s3 work with the standard image.
COPY server/requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY server/pyproject.toml server/README.md server/LICENSE ./
COPY server/src/server ./src/server
COPY worker-sdk /tmp/worker-sdk
RUN pip install --no-cache-dir --no-deps /tmp/worker-sdk . && pip check

RUN groupadd --system --gid 101 modelryx \
    && useradd --system --uid 100 --gid 101 --create-home modelryx \
    && mkdir -p /var/lib/modelryx/objects \
    && chown -R modelryx:modelryx /var/lib/modelryx

FROM base AS test
COPY server/requirements-dev.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements-dev.txt
COPY server/tests ./tests
# AI docs and the panel's guide questions, at their repository-relative paths, for the tests
# that keep docs/ai in step with the code (test_ai_docs.py, test_assistant_user_guide.py).
COPY docs /docs
COPY front/src/assistant/guide.ts /front/src/assistant/guide.ts
CMD ["pytest", "-q"]

FROM base AS runtime
USER modelryx

EXPOSE 8000
CMD ["uvicorn", "modelryx.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
