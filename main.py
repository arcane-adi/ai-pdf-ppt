"""Main entrypoint for the Market Intelligence backend."""
 
import logging
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Load environment variables from .env file
load_dotenv()

log = logging.getLogger("market-intelligence-backend")


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Market Intelligence backend started")
    yield
    log.warning("Shutdown signal received — allowing in-flight requests to drain")

app = FastAPI(
    title="LaTeX Chart PDF Generator (lualatex)",
    description="Convert LaTeX code to PDF with dynamic chart generation using lualatex/MikTeX with custom fonts",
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
        "message": "LaTeX Chart PDF Generator API (lualatex/MikTeX)",
        "version": "2.0.0",
        "compiler": "lualatex",
        "compatibility": "MikTeX, TeX Live",
        "features": "Custom fonts (TTF/OTF), Unicode support"
    }



@app.get("/health")
async def health_check():
    # Check if server is up 
    return {
        "status": "healthy" ,
        "compiler": "lualatex"
    }

if __name__ == "__main__":
	import uvicorn

	uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)