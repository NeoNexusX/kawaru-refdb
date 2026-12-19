FROM python:3.12-slim-bookworm AS builder
COPY --from=ghcr.io/astral-sh/uv:0.11.19 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --no-cache

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=builder /app/.venv /app/.venv
COPY main.py ./
COPY api_services/ api_services/
COPY database/ database/
COPY models/ models/
COPY routers/ routers/
COPY tools/ tools/
RUN useradd -u 1000 --no-create-home refdb
USER refdb
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
