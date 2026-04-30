"""Main entrypoint for the Market Intelligence backend."""

import logging
import os
import sys
import asyncio
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Load environment variables from .env file at the project root
load_dotenv()

# Add gartner_api package to sys.path so imports like `gartner_api.xxx` work
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "gartner-api", "src"))

# ── Logging setup ─────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s:     %(message)s",
)
log = logging.getLogger("market-intelligence-backend")
log.setLevel(logging.DEBUG)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Market Intelligence backend started")
    # Pre-warm Gartner resources in background
    try:
        from gartner_api.agents.gartner_agent import get_gartner_agent
        from gartner_api.gartner_db import get_cached_gartner_vectorstore

        def _do_warmup() -> None:
            get_gartner_agent()
            get_cached_gartner_vectorstore()

        asyncio.create_task(asyncio.to_thread(_do_warmup))
        log.info("[startup] Gartner pre-warm task scheduled")
    except Exception as e:
        log.warning("[startup] Gartner pre-warm failed (non-fatal): %s", e)
    yield
    log.warning("Shutdown signal received — allowing in-flight requests to drain")

app = FastAPI(
    title="Market Intelligence & Gartner RAG API",
    description="PDF reports, PPTX presentations, and Gartner RAG chat",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Market Intel endpoints ────────────────────────────────────────────────
import marketintel_endpoints
app.include_router(marketintel_endpoints.router)

# ── Gartner API endpoints ─────────────────────────────────────────────────
from gartner_api.gartner_chat import router as gartner_router
app.include_router(gartner_router)


@app.get("/")
async def root():
    return {
        "message": "Market Intelligence & Gartner RAG API",
        "version": "2.0.0",
        "engines": ["reportlab", "gartner-rag"],
        "features": "PDF reports, PPTX presentations, Gartner RAG chat"
    }


@app.get("/health")
async def health_check():
    return {"status": "healthy", "engines": ["reportlab", "gartner-rag"]}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)