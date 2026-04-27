"""Main entrypoint for the Market Intelligence backend."""
 
import logging
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Load environment variables from .env file
load_dotenv()

# ── Logging setup ─────────────────────────────────────────────────────────
# Attach a console handler to the app logger so that all log.info / log.warning
# messages (e.g. [External News], [Python PDF]) are visible in the terminal.
logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s:     %(message)s",
)
log = logging.getLogger("market-intelligence-backend")
log.setLevel(logging.DEBUG)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Market Intelligence backend started")
    yield
    log.warning("Shutdown signal received — allowing in-flight requests to drain")

app = FastAPI(
    title="Market Intelligence PDF Generator",
    description="Generate professional PDF reports and PPTX presentations with dynamic chart generation",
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

# Import all endpoints and include their routers
import marketintel_endpoints

app.include_router(marketintel_endpoints.router)




@app.get("/")
async def root():
    return {
        "message": "Market Intelligence PDF Generator API",
        "version": "2.0.0",
        "engine": "reportlab",
        "features": "Custom fonts (TTF/OTF), Plotly charts, PPTX presentations"
    }



@app.get("/health")
async def health_check():
    return {"status": "healthy", "engine": "reportlab"}

if __name__ == "__main__":
	import uvicorn

	uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)