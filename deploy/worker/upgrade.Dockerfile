# Fast local upgrade when the locked dependencies did not change.
# For a blank machine, build deploy/worker/Dockerfile instead.
ARG TRACEMIND_BASE_IMAGE=tracemind-ingest:20261101-i1
FROM ${TRACEMIND_BASE_IMAGE}
USER root
COPY --chown=10001:10001 src /app/src
COPY --chown=10001:10001 eval /app/eval
COPY --chown=10001:10001 scripts /app/scripts
COPY --chown=10001:10001 pyproject.toml uv.lock README.md LICENSE /app/
USER tracemind
