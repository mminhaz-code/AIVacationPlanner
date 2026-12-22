# AI Vacation Planner — Iterative Development & Runtime Container
# Updated across milestones (Milestone 1: CLI + pytest; Milestone 4: Streamlit UI on localhost:8501)

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_SYSTEM_PYTHON=1

# System dependencies for geospatial/HTTP/build tooling (future-ready for later milestones)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install uv for fast, deterministic dependency management
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# 1. Copy dependency metadata first for Docker layer caching
COPY pyproject.toml ./
COPY src/ ./src/
COPY config/ ./config/
COPY docs/ ./docs/
COPY tests/ ./tests/

# Install package + dev/test extras into the container's system Python
RUN uv pip install --system -e ".[dev]"

# Persistent directories (bind-mounted via docker-compose.yml)
RUN mkdir -p /app/trips /app/cache

# Reserved for Milestone 4 Streamlit web UI (http://localhost:8501)
EXPOSE 8501

# Default command runs the unit test suite; override with `vplan ...` or Milestone 4 UI
CMD ["pytest", "-v"]
