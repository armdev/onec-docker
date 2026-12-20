# syntax=docker/dockerfile:1

# One image for the MCP server, the seeder, the agent and the mock of 1C:Accounting.
# It has no 1C platform: it talks to the infobase over HTTP (OData).
# The same official image is at public.ecr.aws/docker/library/python, if Docker Hub limits pulls
ARG PYTHON_IMAGE=python:3.12-slim

FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LANG=C.UTF-8

WORKDIR /app

COPY pyproject.toml ./
COPY onec_ai ./onec_ai
# The versions are pinned in pyproject.toml
# hadolint ignore=DL3013
RUN pip install ".[test]"

COPY seed ./seed
COPY tests ./tests

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app app \
    && mkdir -p /data && chown app:app /data
USER 10001:10001

EXPOSE 8000 8314

CMD ["python", "-m", "onec_ai.mcp_server"]
