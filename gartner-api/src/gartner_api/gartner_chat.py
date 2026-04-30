"""
Gartner Chat API Router
========================

FastAPI router for Gartner RAG chatbot using LangGraph-based agent.

This module provides REST API endpoints for:
- Chat with Gartner research documents
- PDF uploads management  
- Index management
"""

import os
import io
import re
import gc
import base64
import tempfile
import shutil
import threading
import uuid
import logging
import asyncio
from collections import OrderedDict
from typing import List, Dict, Any, Optional, Literal, Tuple
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile, File as FFile, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from PIL import Image
import fitz  # PyMuPDF
from dotenv import load_dotenv
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
import ssl
import urllib3

try:
    from .shared_resources import get_embeddings, validate_model_name, resolve_model_label
    from .agents.gartner_agent import get_gartner_agent, GartnerResponse
    from .gartner_db import get_cached_gartner_vectorstore
    from .gcp_test import get_bucket
except ImportError:
    from shared_resources import get_embeddings, validate_model_name, resolve_model_label
    from agents.gartner_agent import get_gartner_agent, GartnerResponse
    from gartner_db import get_cached_gartner_vectorstore
    from gcp_test import get_bucket

# Disable SSL warnings for local development
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

load_dotenv()

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/gartner", tags=["Gartner"])


# ==============================================================================
# Configuration
# ==============================================================================

FAISS_STORE_PATH = os.getenv("FAISS_STORE_PATH", "faiss_gartner_index")
FAISS_UPLOADS_PATH = os.getenv("FAISS_UPLOADS_PATH", "faiss_uploads_index")
UPLOADS_DIR = os.getenv("GARTNER_UPLOADS_DIR", "uploads")
GARTNER_YEAR_FOLDERS = {"2023": "G2023", "2024": "G2024", "2025": "G2025"}

YEAR_FROM_PATH_RE = re.compile(r"G(20\d{2})|(?<!\d)(20\d{2})(?!\d)")

PDF_CACHE_DIR = os.getenv(
    "GARTNER_PDF_CACHE_DIR",
    os.path.join(tempfile.gettempdir(), "gartner_pdf_cache")
)

# Maximum disk space (in MB) the PDF cache is allowed to use. Oldest files are
# evicted (by mtime) once the cache exceeds this limit. Prevents the "gartner
# PDFs downloaded to temp forever" disk leak that looks like a memory leak on
# the server (OS page cache holds them in RAM).
PDF_CACHE_MAX_MB = int(os.getenv("GARTNER_PDF_CACHE_MAX_MB", "2048"))  # 2 GB default
# Maximum number of PDFs retained on disk (hard cap independent of size).
PDF_CACHE_MAX_FILES = int(os.getenv("GARTNER_PDF_CACHE_MAX_FILES", "200"))

# Hard server-side timeout (in seconds) for the full Gartner chat pipeline.
# MUST be LOWER than the upstream reverse-proxy idle timeout (Azure App Service
# = 230s hard cap, App Gateway default = 30s/4min, nginx = 60s, Cloudflare = 100s).
# If the pipeline takes longer than this, we return 504 to the client instead
# of letting Python keep burning CPU + LLM tokens on a request whose socket
# has already been closed by the proxy (the "500 on client, still running in
# logs" symptom).
GARTNER_CHAT_TIMEOUT_SECONDS = float(os.getenv("GARTNER_CHAT_TIMEOUT_SECONDS", "180"))

# Per-phase timeout for the post-LLM page-image extraction. Runs after the
# agent has produced an answer, so we give it a much smaller budget.
GARTNER_IMAGE_EXTRACTION_TIMEOUT_SECONDS = float(
    os.getenv("GARTNER_IMAGE_EXTRACTION_TIMEOUT_SECONDS", "20")
)

_pdf_cache_lock = threading.Lock()


def _enforce_pdf_cache_limits() -> None:
    """Evict oldest cached PDFs if we exceed size or file-count limits.

    Uses access-time (falls back to mtime) so recently used PDFs survive.
    Safe to call frequently; cheap when under the limits.
    """
    try:
        if not os.path.isdir(PDF_CACHE_DIR):
            return

        with _pdf_cache_lock:
            entries: List[tuple[float, int, str]] = []
            for root, _dirs, files in os.walk(PDF_CACHE_DIR):
                for fn in files:
                    fp = os.path.join(root, fn)
                    try:
                        st = os.stat(fp)
                        # Use atime if available; mtime as fallback
                        ts = getattr(st, "st_atime", st.st_mtime) or st.st_mtime
                        entries.append((ts, st.st_size, fp))
                    except OSError:
                        continue

            total_bytes = sum(e[1] for e in entries)
            max_bytes = PDF_CACHE_MAX_MB * 1024 * 1024

            if total_bytes <= max_bytes and len(entries) <= PDF_CACHE_MAX_FILES:
                return

            # Oldest first
            entries.sort(key=lambda e: e[0])
            while entries and (
                total_bytes > max_bytes or len(entries) > PDF_CACHE_MAX_FILES
            ):
                _ts, size, fp = entries.pop(0)
                try:
                    os.remove(fp)
                    total_bytes -= size
                    logger.info(f"[gartner-cache] Evicted old PDF: {os.path.basename(fp)}")
                except OSError as e:
                    logger.warning(f"[gartner-cache] Could not evict {fp}: {e}")
    except Exception as e:
        logger.warning(f"[gartner-cache] enforce limits failed: {e}")


def _gartner_skip_quality_review() -> bool:
    """Server-side default: skip extra review LLM to cut latency (override with GARTNER_SKIP_QUALITY_REVIEW=false)."""
    return os.getenv("GARTNER_SKIP_QUALITY_REVIEW", "true").lower() in ("1", "true", "yes")


def _gartner_max_query_expansions() -> Optional[int]:
    """Optional cap on alternate search queries (GARTNER_MAX_QUERY_EXPANSIONS), empty env = agent default."""
    raw = os.getenv("GARTNER_MAX_QUERY_EXPANSIONS", "").strip()
    if not raw:
        return None
    try:
        return max(0, int(raw))
    except ValueError:
        return None


def _gartner_include_page_images(request_wants_images: bool) -> bool:
    """Honor ChatRequest.include_images unless GARTNER_FORCE_NO_PAGE_IMAGES=true (server ops, no payload change)."""
    if os.getenv("GARTNER_FORCE_NO_PAGE_IMAGES", "").lower() in ("1", "true", "yes"):
        return False
    return request_wants_images


# ==============================================================================
# Pydantic Models
# ==============================================================================

class ChatRequest(BaseModel):
    """Chat request payload"""
    question: str
    thread_id: Optional[str] = None
    k: int = 3  # Reduced from 5 for better performance
    allow_gk_fallback: bool = True
    force_ocr: bool = False  # Disabled by default - OCR should be pre-computed during indexing
    min_effective_chars: int = 600
    index_source: str = "Main Gartner Index"
    include_images: bool = True  # Set True to get page images (adds latency)
    model: Optional[str] = None


class PageImage(BaseModel):
    """PDF page image data"""
    filename: str
    page_number: int
    image_base64: str
    content_type: str
    year: str


class SourceInfo(BaseModel):
    """Source document details"""
    filename: str
    page_number: int
    content_type: str
    year: str
    excerpt: str
    source_type: str


class ChatResponse(BaseModel):
    """Chat response payload"""
    assistant_message: str
    thread_id: str
    model_used: str = "default"
    standalone_question: str
    sources_used: List[str]
    source_details: List[SourceInfo]
    page_images: List[PageImage]
    intent: Dict[str, Any]
    context_chars: int
    used_fallback: bool
    review_score: int = 0
    agents_used: List[str] = []


class UploadResult(BaseModel):
    """Upload result"""
    saved: List[str]
    skipped: List[str] = []


class IndexUploadsRequest(BaseModel):
    """Index uploads request"""
    mode: Literal["append", "rebuild"] = "append"
    filenames: Optional[List[str]] = None
    force_ocr: bool = False  # OCR disabled by default - enable only when needed
    chunk_size: int = 1000  # Slightly reduced for better chunking
    chunk_overlap: int = 200  # Increased overlap for better context


class ListUploadsResponse(BaseModel):
    """List uploads response"""
    files: List[Dict[str, Any]]


# ==============================================================================
# Helper Functions
# ==============================================================================

from functools import lru_cache

# No lru_cache here — gartner_db.get_cached_gartner_vectorstore already uses global_cached
def _load_main_vectorstore():
    """Load main vectorstore (delegates to cached Pinecone-backed loader)"""
    return get_cached_gartner_vectorstore()

def _load_uploads_vectorstore():
    """Load uploads vectorstore from local disk (FAISS for user uploads)"""
    try:
        from langchain_community.vectorstores import FAISS as FAISSLocal
        embeddings = get_embeddings()
        if os.path.exists(FAISS_UPLOADS_PATH):
            return FAISSLocal.load_local(
                FAISS_UPLOADS_PATH,
                embeddings,
                allow_dangerous_deserialization=True
            )
    except Exception as e:
        logger.warning(f"Could not load uploads index: {e}")
    return None

def _infer_year(meta: dict) -> Optional[str]:
    """Infer year from document metadata"""
    yr = str(meta.get("year", "") or "").strip()
    if re.fullmatch(r"20\d{2}", yr):
        return yr

    fp = str(meta.get("filepath", "") or "")
    m = YEAR_FROM_PATH_RE.search(fp.replace("\\", "/"))
    if not m:
        return None
    return m.group(1) or m.group(2)


def _cache_path_for_pdf(year: str, filename: str) -> str:
    """Get local cache path for PDF"""
    safe_fn = filename.replace("/", "_").replace("\\", "_")
    year_dir = os.path.join(PDF_CACHE_DIR, year)
    os.makedirs(year_dir, exist_ok=True)
    return os.path.join(year_dir, safe_fn)


def get_pdf_bytes_from_azure(filename: str, year: str) -> Optional[bytes]:
    """Download PDF bytes from Azure Blob Storage."""
    folder = GARTNER_YEAR_FOLDERS.get(year, f"G{year}")
    blob_path = f"{folder}/{filename}"

    try:
        container = get_bucket()
        blob_client = container.get_blob_client(blob_path)
        if not blob_client.exists():
            logger.warning(f"PDF blob not found in Azure Blob Storage: {blob_path}")
            return None
        return blob_client.download_blob().readall()
    except Exception as e:
        logger.warning(f"Could not download PDF {filename} from Azure Blob Storage: {e}")
        return None


def _ensure_pdf_local_from_azure(filename: str, year: str) -> Optional[str]:
    """Ensure PDF is available locally, downloading from Azure if needed.

    After writing a new PDF to the cache, we drop the bytes reference and
    enforce cache size/count limits so the disk cache can't grow forever.
    """
    local_path = _cache_path_for_pdf(year, filename)
    if os.path.exists(local_path) and os.path.getsize(local_path) > 0:
        # Touch access time so LRU eviction keeps recently-used files
        try:
            os.utime(local_path, None)
        except OSError:
            pass
        return local_path

    pdf_bytes = get_pdf_bytes_from_azure(filename, year)
    if not pdf_bytes:
        return None

    try:
        tmp_path = local_path + ".tmp"
        with open(tmp_path, "wb") as f:
            f.write(pdf_bytes)
        os.replace(tmp_path, local_path)
    finally:
        # Explicitly release the downloaded bytes before any further work
        del pdf_bytes

    # Evict old cached PDFs if we're over the limit
    _enforce_pdf_cache_limits()

    return local_path


def resolve_pdf_path(filename: str, year: str) -> Optional[str]:
    """Resolve PDF path, downloading from Azure if needed"""
    # Check local uploads first
    upload_path = os.path.join(UPLOADS_DIR, filename)
    if os.path.exists(upload_path):
        return upload_path

    # Try Azure
    return _ensure_pdf_local_from_azure(filename, year)


# LRU cache for rendered page images (filename, page, year, width) -> base64.
# Bounded to avoid unbounded growth of base64 strings in RAM.
_page_image_cache: "OrderedDict[tuple, str]" = OrderedDict()
_PAGE_IMAGE_CACHE_MAX = int(os.getenv("GARTNER_PAGE_IMAGE_CACHE_MAX", "50"))
_page_image_cache_lock = threading.Lock()


def extract_page_as_image(filename: str, page_number: int, year: str, max_width: int = 600) -> Optional[str]:
    """Extract PDF page as base64-encoded JPEG with an LRU cache.

    Uses try/finally to guarantee the fitz.Document, Pixmap, PIL Image and
    BytesIO buffers are released — the previous version leaked these
    resources whenever any exception was raised mid-render. fitz Pixmaps
    hold large native RGB buffers (up to ~10 MB per page) that the Python
    garbage collector cannot free on its own.
    """
    cache_key = (filename, page_number, year, max_width)
    with _page_image_cache_lock:
        cached = _page_image_cache.get(cache_key)
        if cached is not None:
            _page_image_cache.move_to_end(cache_key)
            return cached

    pdf_path = resolve_pdf_path(filename, year)
    if not pdf_path:
        return None

    page_idx = max(0, page_number - 1)

    doc = None
    pix = None
    img = None
    buffered = None
    try:
        doc = fitz.open(pdf_path)
        if page_idx >= len(doc):
            return None

        page = doc[page_idx]
        page_width = page.rect.width
        zoom = max_width / page_width if page_width > max_width else 1.0
        mat = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

        buffered = io.BytesIO()
        img.save(buffered, format="JPEG", optimize=True, quality=70)
        img_base64 = base64.b64encode(buffered.getvalue()).decode("utf-8")

        with _page_image_cache_lock:
            _page_image_cache[cache_key] = img_base64
            _page_image_cache.move_to_end(cache_key)
            while len(_page_image_cache) > _PAGE_IMAGE_CACHE_MAX:
                _page_image_cache.popitem(last=False)

        return img_base64
    except Exception as e:
        logger.error(f"Error extracting page image: {e}")
        return None
    finally:
        # Release large native buffers deterministically
        try:
            if buffered is not None:
                buffered.close()
        except Exception:
            pass
        try:
            if img is not None:
                img.close()
        except Exception:
            pass
        # fitz Pixmap has no .close() in older versions; del drops the native buf
        del pix
        del img
        del buffered
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass


# ==============================================================================
# API Endpoints
# ==============================================================================

@router.post("/chat", response_model=ChatResponse)
async def gartner_chat(request: ChatRequest, http_request: Request):
    """
    Gartner RAG chatbot endpoint (streaming-wrapped).

    Why this endpoint streams the response body:
    The multi-agent pipeline can easily take 60–120s (FAISS load + GPT-5
    synthesis of a long answer). Every reverse proxy in front of this service
    (Azure App Gateway, nginx ingress, Azure Front Door, CloudFlare, etc.)
    has an idle-timeout — typically 30–60s — and will close the socket and
    send a 5xx to the client if the TCP stream is silent for longer than
    that. The actual symptom is: frontend shows 500 at ~50s while the
    Python coroutine happily keeps running for another 40–60s (wasting
    LLM tokens and CPU).

    We fix that by returning a ``StreamingResponse`` that emits a single
    whitespace byte every few seconds while the agent is still thinking.
    JSON allows insignificant whitespace anywhere between tokens, so the
    final body is still valid JSON and the frontend's ``res.json()`` works
    with **no changes** — it just blocks until the real payload arrives.

    Hard server-side timeout (`GARTNER_CHAT_TIMEOUT_SECONDS`) and client
    disconnect detection (inside `_gartner_chat_impl`) are still enforced
    as a belt-and-braces measure so we never burn tokens for a request
    nobody is waiting for.

    Toggle streaming off with ``GARTNER_CHAT_STREAM_HEARTBEAT=0`` to restore
    the legacy buffered behaviour (useful for debugging).
    """
    heartbeat_enabled = os.getenv("GARTNER_CHAT_STREAM_HEARTBEAT", "1") == "1"

    if not heartbeat_enabled:
        # Legacy path: everything buffered, returns a ChatResponse directly.
        return await _gartner_chat_impl(request, http_request)

    try:
        heartbeat_secs = float(os.getenv("GARTNER_CHAT_HEARTBEAT_SECONDS", "5"))
    except ValueError:
        heartbeat_secs = 5.0
    heartbeat_secs = max(1.0, min(heartbeat_secs, 20.0))

    thread_id_for_error = request.thread_id or str(uuid.uuid4())

    async def _capture() -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, str]]]:
        """Run the real handler and normalise any failure into a (status, detail) tuple."""
        try:
            resp = await _gartner_chat_impl(request, http_request)
            return resp.model_dump(), None
        except HTTPException as e:
            # 504 / 499 / 400 / 500 from inside the impl — carry through as error.
            return None, (e.status_code, str(e.detail))
        except Exception as e:
            logger.exception("[gartner-chat] Unhandled exception in impl")
            return None, (500, f"Agent error: {type(e).__name__}: {e}")

    async def _body_iter():
        import json as _json
        worker = asyncio.create_task(_capture())
        try:
            while True:
                try:
                    payload, err = await asyncio.wait_for(
                        asyncio.shield(worker), timeout=heartbeat_secs
                    )
                    break
                except asyncio.TimeoutError:
                    # Heartbeat — single space. JSON parsers ignore leading/
                    # interstitial whitespace, so the body is still valid once
                    # the real JSON chunk is appended.
                    yield b" "
        except asyncio.CancelledError:
            # Client went away mid-stream. Cancel the worker so we stop
            # paying for an answer nobody will read.
            worker.cancel()
            raise

        if err is not None:
            status, detail = err
            logger.warning(
                "[gartner-chat] Returning error-as-200 body (status=%s): %s",
                status, detail,
            )
            payload = {
                "assistant_message": f"⚠ {detail}",
                "thread_id": thread_id_for_error,
                "model_used": "",
                "standalone_question": "",
                "sources_used": [],
                "source_details": [],
                "page_images": [],
                "intent": {},
                "context_chars": 0,
                "used_fallback": False,
                "review_score": 0,
                "agents_used": [],
                "error": {"status": status, "detail": detail},
            }

        yield _json.dumps(payload, default=str).encode("utf-8")

    return StreamingResponse(
        _body_iter(),
        media_type="application/json",
        headers={
            # Stop intermediary proxies from buffering our heartbeat — that
            # would defeat the whole point of this endpoint.
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


async def _gartner_chat_impl(request: ChatRequest, http_request: Request) -> ChatResponse:
    """
    Core Gartner RAG handler — returns a ``ChatResponse`` or raises ``HTTPException``.

    Separated from the thin streaming wrapper above so we can unit-test the
    business logic without dragging in ``StreamingResponse`` machinery.
    """
    try:
        validated_model = validate_model_name(request.model)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    thread_id = request.thread_id or str(uuid.uuid4())

    agent = get_gartner_agent()

    async def _run_agent() -> GartnerResponse:
        """Run the sync agent in a worker thread (non-blocking)."""
        return await asyncio.to_thread(
            agent.chat,
            question=request.question,
            thread_id=thread_id,
            k=request.k,
            allow_gk_fallback=request.allow_gk_fallback,
            force_ocr=request.force_ocr,
            min_effective_chars=request.min_effective_chars,
            index_source=request.index_source,
            model_name=validated_model,
            skip_quality_review=_gartner_skip_quality_review(),
            max_query_expansions=_gartner_max_query_expansions(),
        )

    response: Optional[GartnerResponse] = None
    import time as _time
    t0 = _time.monotonic()

    # Retry only on genuine exceptions — NOT on timeouts (a retry would
    # obviously time out too and just burn another 3 minutes of LLM tokens).
    last_error: Optional[Exception] = None
    for attempt in range(2):
        try:
            response = await asyncio.wait_for(
                _run_agent(), timeout=GARTNER_CHAT_TIMEOUT_SECONDS
            )
            break
        except asyncio.TimeoutError:
            elapsed = _time.monotonic() - t0
            logger.error(
                "[gartner-chat] Hard timeout after %.1fs (limit=%.1fs). "
                "Aborting — client almost certainly saw a 5xx from the "
                "reverse proxy already. thread_id=%s question=%r",
                elapsed,
                GARTNER_CHAT_TIMEOUT_SECONDS,
                thread_id,
                request.question[:120],
            )
            raise HTTPException(
                status_code=504,
                detail=(
                    "Gartner agent exceeded the server-side time budget "
                    f"({GARTNER_CHAT_TIMEOUT_SECONDS:.0f}s). Please retry with "
                    "a simpler question, disable page images, or reduce k."
                ),
            )
        except Exception as e:
            last_error = e
            logger.warning(
                "[gartner-chat] Attempt %s failed: %s", attempt + 1, e
            )
            if attempt == 0 and not await http_request.is_disconnected():
                await asyncio.sleep(1.5)
                continue
            logger.error(f"[gartner-chat] Agent execution failed: {e}")
            raise HTTPException(status_code=500, detail=f"Agent error: {e}") from e

    if response is None:
        raise HTTPException(
            status_code=500,
            detail=f"Agent returned no response: {last_error}" if last_error else "Agent returned no response",
        )

    # If the client already gave up, don't bother with the expensive
    # post-processing (page image extraction can add 2–10s per source).
    if await http_request.is_disconnected():
        elapsed = _time.monotonic() - t0
        logger.warning(
            "[gartner-chat] Client disconnected after %.1fs; skipping "
            "post-processing. thread_id=%s",
            elapsed,
            thread_id,
        )
        raise HTTPException(status_code=499, detail="Client closed request")

    # Build sources and extract page images
    sources_used = []
    source_details = []
    page_images = []
    seen_pages = set()

    for source in response.sources:
        source_str = f"{source.filename} (p.{source.page_number}, {source.year})"
        if source_str not in sources_used:
            sources_used.append(source_str)

        source_details.append(SourceInfo(
            filename=source.filename,
            page_number=source.page_number,
            content_type=source.content_type,
            year=source.year,
            excerpt=source.content[:500],
            source_type=source.source_type
        ))

        # Extract page image only when explicitly requested (saves 2-10s per query).
        # Bounded by GARTNER_IMAGE_EXTRACTION_TIMEOUT_SECONDS so a slow fitz call
        # can't push us over the outer chat timeout.
        page_key = (source.filename, source.page_number)
        if _gartner_include_page_images(request.include_images) and page_key not in seen_pages and len(page_images) < 1:
            seen_pages.add(page_key)
            try:
                img_base64 = await asyncio.wait_for(
                    asyncio.to_thread(
                        extract_page_as_image,
                        source.filename,
                        source.page_number,
                        source.year,
                        600,  # Reduced resolution for faster processing
                    ),
                    timeout=GARTNER_IMAGE_EXTRACTION_TIMEOUT_SECONDS,
                )
                if img_base64:
                    page_images.append(PageImage(
                        filename=source.filename,
                        page_number=source.page_number,
                        image_base64=img_base64,
                        content_type=source.content_type,
                        year=source.year
                    ))
            except asyncio.TimeoutError:
                logger.warning(
                    "[gartner-chat] Page image extraction timed out after "
                    "%.1fs for %s p.%s; returning answer without image.",
                    GARTNER_IMAGE_EXTRACTION_TIMEOUT_SECONDS,
                    source.filename,
                    source.page_number,
                )
            except Exception as e:
                logger.warning(f"Failed to extract image: {e}")

    return ChatResponse(
        assistant_message=response.answer,
        thread_id=thread_id,
        model_used=resolve_model_label(validated_model),
        standalone_question=response.standalone_question,
        sources_used=sources_used,
        source_details=source_details,
        page_images=page_images,
        intent=response.intent.model_dump(),
        context_chars=response.context_chars,
        used_fallback=response.used_fallback,
        review_score=response.review_score,
        agents_used=response.agents_used
    )


@router.post("/uploads", response_model=UploadResult)
async def upload_pdfs(files: List[UploadFile] = FFile(...)):
    """Upload PDF files for indexing"""
    os.makedirs(UPLOADS_DIR, exist_ok=True)

    saved = []
    skipped = []

    for f in files:
        if not f.filename:
            continue

        if not f.filename.lower().endswith(".pdf"):
            skipped.append(f.filename)
            continue

        dest = os.path.join(UPLOADS_DIR, f.filename)
        with open(dest, "wb") as out:
            shutil.copyfileobj(f.file, out)
        saved.append(f.filename)

    return UploadResult(saved=saved, skipped=skipped)


@router.get("/uploads", response_model=ListUploadsResponse)
async def list_uploads():
    """List all uploaded PDF files"""
    os.makedirs(UPLOADS_DIR, exist_ok=True)

    files = []
    for p in Path(UPLOADS_DIR).glob("*.pdf"):
        files.append({
            "name": p.name,
            "size_bytes": p.stat().st_size
        })
    return ListUploadsResponse(files=files)


@router.post("/index/uploads")
async def index_uploads(request: IndexUploadsRequest):
    """Build or update FAISS index for uploaded PDFs"""
    import pytesseract

    os.makedirs(UPLOADS_DIR, exist_ok=True)

    # Determine which files to process
    if request.filenames:
        pdf_paths = [os.path.join(UPLOADS_DIR, fn) for fn in request.filenames]
        pdf_paths = [p for p in pdf_paths if os.path.exists(p)]
    else:
        pdf_paths = list(Path(UPLOADS_DIR).glob("*.pdf"))
        pdf_paths = [str(p) for p in pdf_paths]

    if not pdf_paths:
        raise HTTPException(status_code=400, detail="No PDF files found to index")

    # Process PDFs into documents
    all_docs = []
    text_splitter = RecursiveCharacterTextSplitter(
        chunk_size=request.chunk_size,
        chunk_overlap=request.chunk_overlap
    )

    for pdf_path in pdf_paths:
        doc = None
        try:
            doc = fitz.open(pdf_path)
            filename = os.path.basename(pdf_path)

            for page_num in range(len(doc)):
                page = doc[page_num]
                text = page.get_text().strip()

                # OCR if needed — guarantee pixmap + PIL Image are released
                if request.force_ocr and len(text) < 50:
                    pix = None
                    img = None
                    try:
                        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
                        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                        ocr_text = pytesseract.image_to_string(img)
                        if len(ocr_text) > len(text):
                            text = ocr_text
                    except Exception:
                        pass
                    finally:
                        try:
                            if img is not None:
                                img.close()
                        except Exception:
                            pass
                        del pix
                        del img

                if text.strip():
                    chunks = text_splitter.split_text(text)
                    for chunk_idx, chunk in enumerate(chunks):
                        all_docs.append(Document(
                            page_content=chunk,
                            metadata={
                                "filename": filename,
                                "filepath": pdf_path,
                                "page_number": page_num + 1,
                                "chunk_index": chunk_idx,
                                "content_type": "text",
                                "source": "upload",
                                "year": _guess_year_from_path(pdf_path)
                            }
                        ))
        except Exception as e:
            logger.error(f"Error processing {pdf_path}: {e}")
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass
    # Free any leftover native buffers held by PyMuPDF / Pillow
    gc.collect()

    if not all_docs:
        raise HTTPException(status_code=400, detail="No text extracted from PDFs")

    # Build or update FAISS index
    embeddings = get_embeddings()

    if request.mode == "rebuild" or not os.path.exists(FAISS_UPLOADS_PATH):
        vectorstore = FAISS.from_documents(all_docs, embeddings)
    else:
        # Append to existing
        try:
            vectorstore = FAISS.load_local(
                FAISS_UPLOADS_PATH,
                embeddings,
                allow_dangerous_deserialization=True
            )
            new_vs = FAISS.from_documents(all_docs, embeddings)
            vectorstore.merge_from(new_vs)
        except Exception:
            vectorstore = FAISS.from_documents(all_docs, embeddings)

    vectorstore.save_local(FAISS_UPLOADS_PATH)

    return {
        "status": "success",
        "mode": request.mode,
        "files_processed": len(pdf_paths),
        "chunks_created": len(all_docs),
        "index_path": FAISS_UPLOADS_PATH
    }


@router.delete("/history/{thread_id}")
async def clear_thread_history(thread_id: str):
    """Clear conversation history for a thread"""
    agent = get_gartner_agent()
    agent.clear_history(thread_id)
    return {"status": "success", "thread_id": thread_id}


# ==============================================================================
# Helper Functions (for index endpoint)
# ==============================================================================

YEAR_IN_NAME = re.compile(r"(20\d{2})")

def _guess_year_from_path(path: str) -> str:
    """Guess year from file path"""
    m = YEAR_IN_NAME.search(os.path.basename(path))
    return m.group(1) if m else "N/A"