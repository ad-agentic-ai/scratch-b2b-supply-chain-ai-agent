FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Build argument to control dev dependencies
ARG DEV=false

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    libpq-dev \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Configure uv environment variables
ENV UV_COMPILE_BYTECODE=1

# Force uv to construct the environment straight into the global system python path
ENV UV_PROJECT_ENVIRONMENT="/usr/local"

# Ensure 'app.*' imports resolve from WORKDIR /app regardless of how the process is invoked
# (uvicorn, python -m, pytest, etc.)
ENV PYTHONPATH=.

# Cache dependencies layer
COPY pyproject.toml uv.lock ./
RUN if [ "$DEV" = "true" ]; then \
    uv sync --frozen --no-install-project; \
    else \
    uv sync --frozen --no-install-project --no-dev; \
    fi

# Copy source code
COPY . .
RUN if [ "$DEV" = "true" ]; then \
    uv sync --frozen; \
    else \
    uv sync --frozen --no-dev; \
    fi

# Expose port
EXPOSE 8000

# Start server natively
CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "8000"]
