# Multi-stage Dockerfile using official UV image for ultra-fast dependency resolution
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim

# Set environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PORT=8000

# Set working directory
WORKDIR /app

# Install dependencies separately for caching
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

# Copy application source code
COPY . .

# Sync project
RUN uv sync --frozen

# Expose API port
EXPOSE 8000

# Run database migrations and start server
CMD ["sh", "-c", "uv run alembic upgrade head && uv run uvicorn main:app --host 0.0.0.0 --port ${PORT}"]
