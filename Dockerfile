# ============================================================================
# Multi-stage Dockerfile for LuaLaTeX PDF Generation Service
# Optimized for Azure Container Apps deployment
# ============================================================================

# Stage 1: Base image with TeX Live (LuaLaTeX)
# NOTE: Ubuntu 22.04 ships with Python 3.10 — no PPA needed.
FROM ubuntu:22.04 AS tex-base

# Prevent interactive prompts during package installation
ENV DEBIAN_FRONTEND=noninteractive

# Install essential system packages and TeX Live (lualatex + required packages)
# Using individual texlive packages instead of texlive-full to keep the image
# smaller and avoid dependency issues with --no-install-recommends.
RUN apt-get update && apt-get install -y \
    # TeX Live core + lualatex engine
    texlive-base \
    texlive-luatex \
    texlive-latex-base \
    texlive-latex-recommended \
    texlive-latex-extra \
    texlive-fonts-recommended \
    texlive-fonts-extra \
    texlive-pictures \
    texlive-science \
    texlive-bibtex-extra \
    texlive-plain-generic \
    # Font utilities needed by fontspec / lualatex
    texlive-font-utils \
    # System utilities
    curl \
    wget \
    git \
    build-essential \
    # Python
    python3 \
    python3-venv \
    python3-dev \
    python3-pip \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Ensure 'python' points to python3
RUN ln -sf /usr/bin/python3 /usr/bin/python

# Stage 2: Application build
FROM tex-base AS builder

WORKDIR /app

# Copy dependency files first (better layer caching)
COPY pyproject.toml ./

# Create a virtual environment and install Python dependencies
RUN python3 -m venv /app/venv && \
    /app/venv/bin/pip install --no-cache-dir --upgrade pip setuptools wheel && \
    /app/venv/bin/pip install --no-cache-dir \
    "fastapi>=0.128.0" \
    "httpx>=0.27.0" \
    "pydantic>=2.7.0" \
    "uvicorn[standard]>=0.30.0" \
    "google-cloud-storage>=3.0.0" \
    "python-dotenv>=1.0.1" \
    "matplotlib>=3.9.0" \
    "langgraph>=0.2.0" \
    "google-cloud-storage>=3.0.0"

# Stage 3: Production runtime
FROM tex-base AS runtime

# Set working directory
WORKDIR /app

# Copy virtual environment from builder
COPY --from=builder /app/venv /app/venv

# Put venv on PATH so python3/pip resolve to the venv copies
ENV PATH="/app/venv/bin:$PATH"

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
COPY --chown=appuser:appuser gcs_storage.py .
COPY --chown=appuser:appuser gcp_test.py .
COPY --chown=appuser:appuser reportlab_pdf_generator.py .
COPY --chown=appuser:appuser python_pdf_prompts.py .
COPY --chown=appuser:appuser python_pdf_retry_graph.py .

# Copy GCS service-account key into the image (auto-detected by gcs_storage.py)
COPY --chown=appuser:appuser rbprj-100302-a0eb280a6648.json .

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
CMD ["python3", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--timeout-graceful-shutdown", "120"]