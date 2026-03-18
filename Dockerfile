# ============================================================================
# Multi-stage Dockerfile for ReportLab PDF Generation Service
# Optimized for Azure Container Apps deployment
# ============================================================================

# Stage 1: Build Python dependencies
FROM python:3.11-slim AS builder

ENV DEBIAN_FRONTEND=noninteractive

# Minimal system packages for building Python wheels when needed.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    gcc \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Create virtual environment and install Python dependencies
RUN python -m venv /app/venv
ENV PATH="/app/venv/bin:$PATH"

RUN pip install --no-cache-dir --upgrade pip setuptools wheel && \
    pip install --no-cache-dir \
    "fastapi>=0.128.0" \
    "httpx>=0.27.0" \
    "pydantic>=2.7.0" \
    "uvicorn[standard]>=0.30.0" \
    "google-cloud-storage>=3.0.0" \
    "python-dotenv>=1.0.1" \
    "matplotlib>=3.9.0" \
    "langgraph>=0.2.0" \
    "anthropic>=0.84.0" \
    "reportlab>=4.0.0" \
    "plotly>=5.18.0" \
    "plotly-geo" \
    "kaleido>=0.2.1" \
    "python-pptx>=1.0.0"

# Stage 2: Production runtime
FROM python:3.11-slim AS runtime

ENV DEBIAN_FRONTEND=noninteractive

# Runtime system packages used by Plotly/Kaleido/Chrome + PDF/image stack.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libnss3 \
    libatk1.0-0 \
    libatk-bridge2.0-0 \
    libcups2 \
    libdrm2 \
    libxkbcommon0 \
    libxcomposite1 \
    libxdamage1 \
    libxrandr2 \
    libgbm1 \
    libpango-1.0-0 \
    libcairo2 \
    libasound2 \
    libfreetype6 \
    libjpeg62-turbo \
    libpng16-16 \
    fontconfig \
    fonts-dejavu-core \
    curl \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy virtual environment from builder
COPY --from=builder /app/venv /app/venv
ENV PATH="/app/venv/bin:$PATH"

# Create non-root user for security
RUN useradd -m -u 1000 appuser && \
    mkdir -p /app/temp /app/outputs /app/fonts /app/logos && \
    chown -R appuser:appuser /app

# Install Chromium system-wide for Plotly/Kaleido chart export.
# Fallback: if the system package exists use it; otherwise use plotly_get_chrome.
RUN apt-get update && apt-get install -y --no-install-recommends chromium \
    && apt-get clean && rm -rf /var/lib/apt/lists/* \
    || true
# Also run plotly_get_chrome as appuser in case the apt package isn't available.
USER appuser
RUN yes | plotly_get_chrome || true
USER root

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
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# Expose port
EXPOSE 8000

# Run the application
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]