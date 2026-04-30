"""
Gartner API — Standalone FastAPI Server
=======================================

Independent workspace for the Gartner RAG chat endpoints:
  POST   /gartner/chat              — Gartner Chat
  GET    /gartner/uploads            — List Uploads
  POST   /gartner/uploads            — Upload PDFs
  POST   /gartner/index/uploads      — Index Uploads
  DELETE /gartner/history/{thread_id} — Clear Thread History
"""

import logging
import os
import sys
import typing
import asyncio

import orjson
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from loguru import logger

from gartner_api.gartner_chat import router as gartner_router


# ── Logging setup ──────────────────────────────────────────────────────
class InterceptHandler(logging.Handler):
    """Intercept standard Python logging calls and route them to loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        level: str | int
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame = logging.currentframe()
        depth = 2
        while frame.f_code.co_filename == logging.__file__:
            if frame.f_back is None:
                break
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
JSON_LOGS = os.getenv("JSON_LOGS", "false").lower() in ("1", "true", "yes")

intercept_handler = InterceptHandler()
logging.basicConfig(handlers=[intercept_handler], level=LOG_LEVEL)
logging.root.handlers = [intercept_handler]
logging.root.setLevel(LOG_LEVEL)
logger.configure(handlers=[{"sink": sys.stdout, "serialize": JSON_LOGS}])


# ── JSON response class ───────────────────────────────────────────────
class ORJSONResponse(JSONResponse):
    media_type = "application/json"

    def render(self, content: typing.Any) -> bytes:
        return orjson.dumps(content)


# ── FastAPI app ────────────────────────────────────────────────────────
app = FastAPI(
    title="Gartner RAG API",
    description="Standalone Gartner research document chat, upload, and indexing API",
    version="0.1.0",
    default_response_class=ORJSONResponse,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(gartner_router)


# ── Pre-warm Gartner resources at startup ─────────────────────────────
@app.on_event("startup")
async def _prewarm_gartner_resources() -> None:
    if os.getenv("GARTNER_PREWARM_ON_STARTUP", "1") != "1":
        return

    logger_ = logging.getLogger(__name__)
    try:
        from gartner_api.agents.gartner_agent import get_gartner_agent
        from gartner_api.gartner_db import get_cached_gartner_vectorstore

        def _do_warmup() -> None:
            get_gartner_agent()
            get_cached_gartner_vectorstore()

        asyncio.create_task(asyncio.to_thread(_do_warmup))
        logger_.info("[startup] Gartner pre-warm task scheduled")
    except Exception as e:
        logger_.warning("[startup] Gartner pre-warm failed (non-fatal): %s", e)


@app.get("/health")
async def health():
    return {"status": "ok"}


# ── Entry point ───────────────────────────────────────────────────────
def run():
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("gartner_api.main:app", host=host, port=port, reload=True)


if __name__ == "__main__":
    run()
