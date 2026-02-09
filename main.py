"""Main entrypoint for the Market Intelligence backend."""

import marketintel_endpoints
from dotenv import load_dotenv
from fastapi import FastAPI

# Load environment variables from .env file
load_dotenv()

from lualatex_compiler import app
import marketintel_endpoints  # noqa: F401


app = FastAPI(
    title="LaTeX Chart PDF Generator (lualatex)",
    description="Convert LaTeX code to PDF with dynamic chart generation using lualatex/MikTeX with custom fonts",
    version="2.0.0"
)


if __name__ == "__main__":
	import uvicorn

	uvicorn.run("lualatex_compiler:app", host="0.0.0.0", port=8001, reload=True)
