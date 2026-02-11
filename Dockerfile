# ============================================================================
# Multi-stage Dockerfile for LuaLaTeX PDF Generation Service
# Optimized for Azure Container Apps deployment
# ============================================================================

# Stage 1: Base image with TeX Live (LuaLaTeX)
FROM ubuntu:22.04 AS tex-base

# Prevent interactive prompts during package installation
ENV DEBIAN_FRONTEND=noninteractive

# Install essential system packages and TeX Live
RUN apt-get update && apt-get install -y \
    # TeX Live full installation (includes lualatex)
    texlive-full \
    # Additional LaTeX packages
    texlive-fonts-extra \
    texlive-lang-all \
    texlive-science \
    # System utilities
    curl \
    wget \
    git \
    # Build tools
    build-essential \
    # Python 3.11
    python3.11 \
    python3.11-venv \
    python3.11-dev \
    python3-pip \
    # Cleanup
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Create symbolic links for python
RUN ln -sf /usr/bin/python3.11 /usr/bin/python3 && \
    ln -sf /usr/bin/python3.11 /usr/bin/python

# Stage 2: Application build
FROM tex-base AS builder

WORKDIR /app

# Copy dependency files first (better layer caching)
COPY pyproject.toml ./

# Install Python dependencies
RUN pip3 install --no-cache-dir --upgrade pip setuptools wheel && \
    pip3 install --no-cache-dir \
    fastapi>=0.128.0 \
    httpx>=0.27.0 \
    pydantic>=2.7.0 \
    uvicorn[standard]>=0.30.0 \
    azure-storage-blob>=12.22.0 \
    python-dotenv>=1.0.1 \
    matplotlib>=3.9.0 \
    langgraph>=0.2.0

# Stage 3: Production runtime
FROM tex-base AS runtime

# Set working directory
WORKDIR /app

# Copy Python packages from builder
COPY --from=builder /usr/local/lib/python3.11/dist-packages /usr/local/lib/python3.11/dist-packages

# Create non-root user for security
RUN useradd -m -u 1000 appuser && \
    mkdir -p /app/temp /app/outputs /app/fonts /app/logos && \
    chown -R appuser:appuser /app

# Copy application code
COPY --chown=appuser:appuser main.py .
COPY --chown=appuser:appuser lualatex_compiler.py .
COPY --chown=appuser:appuser marketintel_endpoints.py .
COPY --chown=appuser:appuser prompts.py .
COPY --chown=appuser:appuser company_data_constants.py .
COPY --chown=appuser:appuser modana_apis.py .
COPY --chown=appuser:appuser latex_retry_graph.py .

# Switch to non-root user
USER appuser

# Environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LOG_LEVEL=INFO \
    PORT=8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# Expose port
EXPOSE 8000

# Run the application
CMD ["python3", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
