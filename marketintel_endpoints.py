"""Market Intelligence API Endpoints."""
import asyncio
import base64
import json
import logging
import os
import shutil
import tempfile
import uuid
import time
from typing import Any, Dict, List, Literal, Optional

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field ,conint

from company_data_constants import get_company_data
import lualatex_compiler

log = logging.getLogger("market-intelligence-backend")

router = APIRouter()

# Load environment variables
load_dotenv()


# ============================================================================
# Page-to-Token Mapping (for reports)
# ============================================================================

# Interpolates max_tokens based on num_pages using known anchor points.
# JSON format is more verbose than LaTeX (~600-800 tokens/page).
# Anchor points tuned so Claude never truncates mid-JSON.
_TOKEN_ANCHORS = [(10, 12000), (20, 20000), (30, 28000)]


def pages_to_max_tokens(num_pages: int) -> int:
    """
    Map page count to an appropriate max_tokens value for report generation.
    Uses linear interpolation between anchor points and clamps at boundaries.
    """
    if num_pages <= _TOKEN_ANCHORS[0][0]:
        return _TOKEN_ANCHORS[0][1]
    if num_pages >= _TOKEN_ANCHORS[-1][0]:
        p1, t1 = _TOKEN_ANCHORS[-2]
        p2, t2 = _TOKEN_ANCHORS[-1]
        slope = (t2 - t1) / (p2 - p1)
        return int(t2 + slope * (num_pages - p2))
    for i in range(len(_TOKEN_ANCHORS) - 1):
        p1, t1 = _TOKEN_ANCHORS[i]
        p2, t2 = _TOKEN_ANCHORS[i + 1]
        if p1 <= num_pages <= p2:
            ratio = (num_pages - p1) / (p2 - p1)
            return int(t1 + ratio * (t2 - t1))
    return 16000  # fallback


_PRES_TOKEN_ANCHORS = [(5, 6000), (10, 10000), (15, 14000), (20, 18000), (30, 24000)]


def slides_to_max_tokens(num_slides: int) -> int:
    """Map slide count to max_tokens for presentation JSON generation.

    Presentations use fewer tokens per slide than reports per page,
    but still need enough budget for charts, tables, and bullet lists.
    """
    if num_slides <= _PRES_TOKEN_ANCHORS[0][0]:
        return _PRES_TOKEN_ANCHORS[0][1]
    if num_slides >= _PRES_TOKEN_ANCHORS[-1][0]:
        p1, t1 = _PRES_TOKEN_ANCHORS[-2]
        p2, t2 = _PRES_TOKEN_ANCHORS[-1]
        slope = (t2 - t1) / (p2 - p1)
        return int(t2 + slope * (num_slides - p2))
    for i in range(len(_PRES_TOKEN_ANCHORS) - 1):
        p1, t1 = _PRES_TOKEN_ANCHORS[i]
        p2, t2 = _PRES_TOKEN_ANCHORS[i + 1]
        if p1 <= num_slides <= p2:
            ratio = (num_slides - p1) / (p2 - p1)
            return int(t1 + ratio * (t2 - t1))
    return 14000


def _ensure_latex_complete(latex: str) -> str:
    """Backward-compatible alias — delegates to the full sanitizer."""
    return _sanitize_latex(latex)


def _sanitize_latex(latex: str) -> str:
    """
    Comprehensive pre-compilation sanitizer for Claude-generated LaTeX.

    Fixes every known failure pattern so that the code passed to
    ``lualatex_compiler.process_latex`` / ``compile_latex_to_pdf`` is
    always compilable.

    Fixes applied (in order):
      1. Strip markdown code fences (```latex … ```)
      2. Remove packages that crash lualatex (inputenc, fontenc, lmodern, babel)
      3. Convert \\href{url}{text} → \\url{url}  (\\href crashes without hyperref loaded properly)
      4. Remove \\title{}, \\author{}, \\date{}, \\maketitle (cause blank first page)
      5. Strip .png / .jpg / .pdf extensions from \\includegraphics (lualatex base-name convention)
      6. Inject \\setlength{\\headheight}{40pt} if fancyhdr is used but headheight is missing
      7. Fix commas inside 4-digit years  (2,024 → 2024)
      8. Balance unclosed braces
      9. Close unclosed environments  (LIFO stack — always runs, not just on truncated docs)
     10. Guarantee \\end{document} is the last meaningful line

    NOTE: Steps 8–10 now run unconditionally, even when \\end{document} is already present.
    ``merge_node`` can inject \\end{document} onto a body that still has open environments
    (e.g. a \\begin{itemize} that was cut off mid-token), causing lualatex to crash with
    "You can't use \\end in internal vertical mode".  Stripping and rebuilding the closing
    section every time is the only safe approach.
    """
    import re

    text = latex.strip()

    # ── 1. Strip markdown code fences ──────────────────────────────────────
    #    Claude sometimes wraps output in ```latex … ``` or ```tex … ```
    text = re.sub(r"^```[a-zA-Z]*\s*\n", "", text)     # opening fence
    text = re.sub(r"\n?```\s*$", "", text)              # closing fence
    text = text.strip()

    # ── 2. Remove forbidden packages ───────────────────────────────────────
    forbidden_pkgs = [
        r"\\usepackage(?:\[[^\]]*\])?\{inputenc\}",
        r"\\usepackage(?:\[[^\]]*\])?\{fontenc\}",
        r"\\usepackage(?:\[[^\]]*\])?\{lmodern\}",
        r"\\usepackage(?:\[[^\]]*\])?\{babel\}",
    ]
    for pat in forbidden_pkgs:
        text = re.sub(pat, r"% (removed — incompatible with lualatex)", text)

    # ── 3. Convert \href → \url ────────────────────────────────────────────
    #    \href{URL}{display text}  →  \url{URL}
    text = re.sub(
        r"\\href\{([^}]*)\}\{[^}]*\}",
        r"\\url{\1}",
        text,
    )
    # Also fix bare broken \href{url  (no closing brace / no display arg)
    text = re.sub(r"\\href\{([^}]*?)(?:\}?)$", r"\\url{\1}", text, flags=re.MULTILINE)

    # ── 4. Remove \title / \author / \date / \maketitle ────────────────────
    #    These cause a blank first page when combined with titlepage env.
    text = re.sub(r"\\title\{[^}]*\}\s*\n?", "", text)
    text = re.sub(r"\\author\{[^}]*\}\s*\n?", "", text)
    text = re.sub(r"\\date\{[^}]*\}\s*\n?", "", text)
    text = re.sub(r"\\maketitle\s*\n?", "", text)

    # ── 5. Strip image extensions (.png, .jpg, .pdf) ──────────────────────
    text = re.sub(
        r"(\\includegraphics(?:\[[^\]]*\])?\{[^}]+)\.(png|jpg|jpeg|pdf)\}",
        r"\1}",
        text,
    )

    # ── 6. Inject headheight if fancyhdr loaded but not set ────────────────
    if r"\usepackage{fancyhdr}" in text or r"\usepackage[" in text and "fancyhdr" in text:
        if r"\setlength{\headheight}" not in text:
            # Insert right after \usepackage{geometry...} or after \usepackage{fancyhdr}
            anchor = re.search(r"(\\usepackage(?:\[[^\]]*\])?\{geometry\}[^\n]*\n)", text)
            if anchor:
                text = text[:anchor.end()] + "\\setlength{\\headheight}{40pt}\n" + text[anchor.end():]
            else:
                anchor2 = re.search(r"(\\usepackage(?:\[[^\]]*\])?\{fancyhdr\}[^\n]*\n)", text)
                if anchor2:
                    text = text[:anchor2.end()] + "\\setlength{\\headheight}{40pt}\n" + text[anchor2.end():]

    # ── 7. Fix comma-separated years (2,024 → 2024, etc.) ─────────────────
    text = re.sub(r"\b(\d),(\d{3})\b", r"\1\2", text)

    # ── 8 & 9 & 10. Completeness — braces, environments, \end{document} ──
    #
    # ALWAYS strip any existing \end{document}, fix open environments/braces,
    # then re-attach \end{document} as the last line.
    #
    # Why: merge_node injects \end{document} onto a body that was truncated
    # mid-environment (e.g. inside \begin{itemize}).  The old guard
    #   "if \end{document} in text: return"
    # caused the sanitizer to skip all structure checks, which left orphan
    # \begin{...} tags and caused lualatex to abort with:
    #   "! You can't use \end' in internal vertical mode"

    # Locate the last \end{document} and work on the body before it
    end_doc_matches = list(re.finditer(r"\\end\{document\}", text))
    if not end_doc_matches:
        log.warning("⚠️  LaTeX output truncated — missing \\end{document}. Auto-closing.")
        # Trim back to last complete line (avoid mid-command splice)
        last_nl = text.rfind("\n")
        if last_nl > len(text) * 0.8:
            text = text[:last_nl]
    else:
        # Strip from the last \end{document} onward so we can rebuild cleanly
        text = text[:end_doc_matches[-1].start()].rstrip()

    # Balance unclosed braces (character scan for accuracy)
    open_braces = 0
    for ch in text:
        if ch == '{':
            open_braces += 1
        elif ch == '}':
            open_braces -= 1
    brace_fix = ""
    if open_braces > 0:
        brace_fix = "}" * open_braces
        log.warning("⚠️  Fixing %d unclosed brace(s) in LaTeX.", open_braces)

    # Close unclosed environments using a proper LIFO stack.
    # Only scan inside \begin{document}…\end{document} to avoid false positives
    # from preamble definitions like \newenvironment{itemize}{...}{...}.
    doc_body_start = text.find("\\begin{document}")
    scan_region = text[doc_body_start:] if doc_body_start != -1 else text
    env_stack: list[str] = []
    for m in re.finditer(r"\\(begin|end)\{([^}]+)\}", scan_region):
        tag = m.group(1)
        env = m.group(2).strip()
        if env == "document":
            if tag == "begin":
                env_stack.clear()   # reset on entering document body
            continue
        if tag == "begin":
            env_stack.append(env)
        elif tag == "end":
            if env_stack and env_stack[-1] == env:
                # Normal LIFO close
                env_stack.pop()
            elif env in env_stack:
                # Out-of-order close — unwind stack up to the matching \begin
                while env_stack and env_stack[-1] != env:
                    env_stack.pop()
                if env_stack:
                    env_stack.pop()
            # else: spurious \end{} with no matching \begin — ignore

    if env_stack:
        log.warning(
            "⚠️  Auto-closing %d open environment(s): %s",
            len(env_stack), ", ".join(reversed(env_stack)),
        )

    closing = "\n" + brace_fix
    for env in reversed(env_stack):
        closing += f"\n\\end{{{env}}}"
    closing += "\n\\end{document}\n"

    return text + closing


# ============================================================================
# Pydantic Models
# ============================================================================


class PromptBuildRequest(BaseModel):
    prompt: str = Field(..., description="The user's brief prompt to expand")

class PromptBuildResponse(BaseModel):
    """Response model for /buildprompt endpoint"""
    expanded_prompt: str = Field(..., description="The professionally expanded prompt")

class PromptBuildWithDataRequest(BaseModel):
    """Request model for /buildpromptwithdata endpoint"""
    prompt: str = Field(..., description="The user's brief prompt to expand")
    company_name: str = Field(..., description="Company name for data loading")
    load_data: Literal["yes", "no"] = Field(..., description="Whether to load company data")


class CompanyCodeGenerateRequest(BaseModel):
    """Request model for /codegen-company endpoint"""
    prompt: str = Field(..., description="The expanded prompt")
    company_name: str = Field(..., description="Company name for branding")
    num_pages: int = Field(..., description="Number of pages/slides")
    output_type: Literal["report", "presentation"] = Field(..., description="Type of output to generate")


class GenericCodeGenerateRequest(BaseModel):
    """Request model for /codegen-generic endpoint"""
    prompt: str = Field(..., description="The expanded prompt ")
    output_type: Literal["report", "presentation"] = Field(..., description="Type of output to generate")
    num_pages: conint(gt=0) = Field(..., description="Number of pages/slides")
    region: Optional[str] = Field(..., description="Geographic region")
    time_period: Optional[str] = Field(..., description="Time period")



# ============================================================================
# In-memory storage
# ============================================================================

# Store expanded prompts by session_id
prompt_build_store: Dict[str, str] = {}

# ── Async task store for long-running PDF/PPTX generation ──────────────────
# Each entry: {"status": "processing"|"done"|"error", "started_at": float,
#              "file_bytes": bytes, "media_type": str, "filename": str,
#              "detail": str, "charts_generated": int, "pipeline_attempts": int,
#              "page_count": int}
_pdf_tasks: Dict[str, Dict[str, Any]] = {}

# Auto-cleanup: discard finished tasks older than this (seconds).
_TASK_TTL = 600  # 10 minutes


def _cleanup_stale_tasks() -> None:
    """Remove finished tasks older than _TASK_TTL."""
    now = time.time()
    stale = [
        tid for tid, t in _pdf_tasks.items()
        if t["status"] in ("done", "error") and now - t["started_at"] > _TASK_TTL
    ]
    for tid in stale:
        _pdf_tasks.pop(tid, None)


async def _run_pdf_pipeline(task_id: str, pipeline, initial_state: dict,
                            output_type: str, filename_prefix: str) -> None:
    """Run the Python PDF pipeline in the background and store the result."""
    try:
        result = await pipeline.ainvoke(initial_state)
    except asyncio.CancelledError:
        _pdf_tasks[task_id].update(status="error", detail="Request cancelled")
        return
    except Exception as exc:
        log.exception("[Python PDF] Pipeline error for task %s", task_id)
        _pdf_tasks[task_id].update(
            status="error", detail=f"Pipeline error: {str(exc)[:500]}"
        )
        return

    if result["status"] != "success":
        _pdf_tasks[task_id].update(
            status="error",
            detail=(
                f"Generation failed after {result['attempt']} attempts: "
                f"{result['error_details'][:500]}"
            ),
        )
        return

    # ── Determine file type ──────────────────────────────────────────
    if output_type == "presentation" and result.get("pptx_bytes"):
        file_bytes = result["pptx_bytes"]
        media = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        fname = f"{filename_prefix}.pptx"
        pages = result.get("actual_pages", 0)
        log.info(
            "[Python PDF] Task %s succeeded — PPTX %d bytes, %s slides, %d charts",
            task_id, len(file_bytes), pages, result["charts_generated"],
        )
    else:
        file_bytes = result["pdf_bytes"]
        media = "application/pdf"
        fname = f"{filename_prefix}.pdf"
        pages = result.get("actual_pages", 0)
        log.info(
            "[Python PDF] Task %s succeeded — PDF %d bytes, %d pages, %d charts",
            task_id, len(file_bytes), pages, result["charts_generated"],
        )

    _pdf_tasks[task_id].update(
        status="done",
        file_bytes=file_bytes,
        media_type=media,
        filename=fname,
        charts_generated=result["charts_generated"],
        pipeline_attempts=result["attempt"],
        page_count=pages,
    )


# ============================================================================
# Helper Functions
# ============================================================================

async def _call_claude(
    prompt: str,
    system_prompt: Optional[str] = None,
    model: Optional[str] = None,
    max_tokens: int = 1000,
    temperature: float = 0.7,
) -> str:
    """
    Call Azure Anthropic Claude API to generate text.

    Uses **streaming mode** for large token budgets (≥ 8 000) so that the
    Azure gateway sees data flowing and does not kill the connection at
    its ~300 s idle timeout.  Smaller requests use the normal non-streaming
    path for simplicity.

    Args:
        prompt: The user prompt to send to Claude
        system_prompt: Optional system prompt to guide Claude's behavior
        model: Optional model name (defaults to env variable or default model)
        max_tokens: Maximum tokens in response
        temperature: Generation temperature

    Returns:
        The generated text from Claude

    Raises:
        HTTPException: If the API call fails
    """
    # Get configuration from environment
    endpoint = os.getenv("ANTHROPIC_ENDPOINT")
    deployment = model or os.getenv("ANTHROPIC_DEPLOYMENT", "claude-sonnet-4-5-saarathi02")
    api_key = os.getenv("ANTHROPIC_API_KEY") or os.getenv("AZURE_OPENAI_API_KEY")
    version = os.getenv("ANTHROPIC_VERSION", "2023-06-01")

    if not endpoint:
        raise HTTPException(status_code=500, detail="ANTHROPIC_ENDPOINT not configured")

    if not api_key:
        raise HTTPException(status_code=500, detail="API key not configured")

    # Build the messages URL from any supported base format:
    #   1) https://.../anthropic/v1/messages
    #   2) https://.../anthropic/v1
    #   3) https://.../anthropic
    #   4) https://... (resource root)
    endpoint = endpoint.strip().rstrip("/")
    if endpoint.endswith("/anthropic/v1/messages"):
        messages_url = endpoint
    elif endpoint.endswith("/anthropic/v1"):
        messages_url = f"{endpoint}/messages"
    elif endpoint.endswith("/anthropic"):
        messages_url = f"{endpoint}/v1/messages"
    else:
        messages_url = f"{endpoint}/anthropic/v1/messages"

    # Build headers
    headers = {
        "content-type": "application/json",
        "x-api-key": api_key,
        "api-key": api_key,
    }
    if version:
        headers["anthropic-version"] = version

    # Build request payload
    payload = {
        "model": deployment,
        "max_tokens": max_tokens or 100,
        "temperature": temperature,
        "messages": [
            {
                "role": "user",
                "content": prompt,
            }
        ],
    }

    # Add system prompt if provided
    if system_prompt:
        payload["system"] = system_prompt

    # Use streaming for large token budgets to avoid the Azure gateway
    # ~300 s idle-connection timeout (kills non-streaming calls > ~5 min).
    use_streaming = max_tokens >= 8000

    if use_streaming:
        payload["stream"] = True

    log.info(
        "Calling Claude API at %s with model %s, max_tokens=%d%s",
        messages_url, deployment, max_tokens,
        " (streaming)" if use_streaming else "",
    )

    # Scale timeout with token budget.
    # Streaming keeps the connection alive but we still need a generous
    # upper bound for the full generation time.
    timeout_seconds = min(max(120.0, max_tokens * 0.045), 900.0)

    # Retry transient errors (server disconnect, read errors) with backoff.
    max_retries = 3
    last_exc: Optional[Exception] = None

    for retry_attempt in range(max_retries + 1):
        try:
            if use_streaming:
                text = await _call_claude_streaming(
                    messages_url, headers, payload, timeout_seconds,
                )
            else:
                text = await _call_claude_non_streaming(
                    messages_url, headers, payload, timeout_seconds,
                )
            log.info("Claude API call successful, received %d characters", len(text))
            return text

        except (httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError) as e:
            last_exc = e
            log.warning(
                "Claude API transient error (attempt %d/%d): %s",
                retry_attempt + 1, max_retries, e,
            )
        except httpx.TimeoutException as e:
            last_exc = e
            log.warning(
                "Claude API timeout (attempt %d/%d): %s",
                retry_attempt + 1, max_retries, e,
            )
        except HTTPException:
            raise
        except Exception as e:
            log.exception("Unexpected error calling Claude API: %s", e)
            raise HTTPException(status_code=500, detail=f"Unexpected error: {str(e)}")

        # If we still have retries left, back off and try again
        if retry_attempt < max_retries:
            backoff = min(30.0, (2 ** retry_attempt) * 5)
            log.info("Retrying Claude API call in %.0fs …", backoff)
            await asyncio.sleep(backoff)
        else:
            # Exhausted all retries
            if isinstance(last_exc, httpx.TimeoutException):
                raise HTTPException(status_code=504, detail="Claude API request timed out after retries")
            elif isinstance(last_exc, (httpx.RemoteProtocolError, httpx.ReadError)):
                raise HTTPException(
                    status_code=503,
                    detail=f"Claude API server disconnected after {max_retries} retries: {last_exc}",
                )
            elif isinstance(last_exc, httpx.ConnectError):
                raise HTTPException(status_code=503, detail="Could not connect to Claude API after retries")
            else:
                raise HTTPException(
                    status_code=500,
                    detail=f"Claude API failed after {max_retries} retries: {last_exc}",
                )


async def _call_claude_streaming(
    url: str, headers: dict, payload: dict, timeout_seconds: float,
) -> str:
    """Execute an Anthropic streaming request and reassemble the full text.

    The response is a stream of Server-Sent Events (SSE).  We only care
    about ``content_block_delta`` events whose delta type is ``text_delta``.
    """
    collected_text: list[str] = []

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_seconds, connect=60.0),
    ) as client:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            if resp.status_code != 200:
                # Read the body so we can report the error
                await resp.aread()
                error_detail = f"Claude API error: {resp.status_code}"
                try:
                    error_data = resp.json()
                    if "error" in error_data:
                        error_detail += f" - {error_data['error'].get('message', 'Unknown error')}"
                except Exception:
                    error_detail += f" - {resp.text[:200]}"
                log.error(error_detail)
                if resp.status_code == 529:
                    raise httpx.ReadError("API overloaded (529)")
                raise HTTPException(status_code=resp.status_code, detail=error_detail)

            # Parse SSE events line by line
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line or line.startswith("event:"):
                    continue
                if not line.startswith("data:"):
                    continue
                data_str = line[len("data:"):].strip()
                if data_str == "[DONE]":
                    break
                try:
                    event = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                etype = event.get("type", "")

                if etype == "content_block_delta":
                    delta = event.get("delta", {})
                    if delta.get("type") == "text_delta":
                        collected_text.append(delta.get("text", ""))

                elif etype == "error":
                    err_msg = event.get("error", {}).get("message", "Unknown streaming error")
                    log.error("Claude streaming error event: %s", err_msg)
                    raise HTTPException(status_code=500, detail=f"Claude streaming error: {err_msg}")

    full_text = "".join(collected_text)
    if not full_text:
        raise HTTPException(status_code=500, detail="Claude API streaming returned empty content")
    return full_text


async def _call_claude_non_streaming(
    url: str, headers: dict, payload: dict, timeout_seconds: float,
) -> str:
    """Execute a normal (non-streaming) Anthropic request."""
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_seconds, connect=60.0),
    ) as client:
        response = await client.post(url, headers=headers, json=payload)

        if response.status_code == 200:
            result = response.json()
            if "content" in result and len(result["content"]) > 0:
                return result["content"][0].get("text", "")
            raise HTTPException(status_code=500, detail="Claude API returned empty content")

        elif response.status_code == 529:
            raise httpx.ReadError("API overloaded (529)")

        error_detail = f"Claude API error: {response.status_code}"
        try:
            error_data = response.json()
            if "error" in error_data:
                error_detail += f" - {error_data['error'].get('message', 'Unknown error')}"
        except Exception:
            error_detail += f" - {response.text[:200]}"
        log.error(error_detail)
        raise HTTPException(status_code=response.status_code, detail=error_detail)




# FastAPI endpoints     

@router.post("/buildprompt")
async def prompt_build(request: PromptBuildRequest):
    """
    Expand a brief prompt into a clear, professional prompt.
    
    Args:
        prompt: The user's brief prompt to expand (as plain string in request body)
    
    Returns:
        The expanded prompt as a plain string
    """
    system_prompt = (
        "You are an expert at expanding brief prompts into clear, professional prompts. "
        "Expand the user's input by adding necessary detail and structure in a single, well-structured paragraph. "
        "Focus on clarifying the request, specifying key objectives, and outlining what should be included. "
        "Keep it concise and professional."
    )

    expanded = await _call_claude(
        prompt=request.prompt,
        system_prompt=system_prompt,
        max_tokens=500,
        temperature=0.7,
    )

    return expanded


@router.post("/buildpromptwithdata")
async def prompt_build_with_data(request: PromptBuildWithDataRequest):
    """
    Expand a user's prompt with company-specific data context.
    
    If company is BGSW, uses pass logic (placeholder for now).
    For other companies, loads data from company_data_constants.py if matched.
    
    Parameters:
    - prompt: The user's brief prompt to expand
    - company_name: Company name for data loading
    - load_data: "yes" or "no" - whether to load company data
    
    Returns:
    - The expanded prompt as a plain string
    """
    log.info(f"Building prompt with data for company: {request.company_name}, load_data: {request.load_data}")
    
    # Determine if we should load data
    company_data_text = None
    
    if request.load_data == "yes":
        if request.company_name.upper() == "BGSW":
            # BGSW: Pass logic for now (placeholder)
            log.info("BGSW company detected - using pass logic (no data loaded)")
            pass
        else:
            # Other companies: Load data from company_data_constants.py
            log.info(f"Loading company data for: {request.company_name}")
            company_data_text = get_company_data(request.company_name)
            log.info(f"Company data loaded ({len(company_data_text)} characters)")
    else:
        log.info("load_data is 'no' - skipping data loading")
    
    # Build the combined prompt
    if company_data_text:
        # Include company data in the prompt
        combined_prompt = f"{request.prompt}\n\n{company_data_text}"
    else:
        # No data to include
        combined_prompt = request.prompt
    
    # System prompt for expansion
    system_prompt = (
        "You are an expert at expanding brief prompts into comprehensive, professional prompts. "
        "When company data is provided, incorporate relevant insights and context from the data. "
        "Expand the user's input by adding necessary detail, structure, and data-driven insights. "
        "Focus on clarifying the request, specifying key objectives based on available data, "
        "and outlining what should be included. Keep it concise, professional, and well-structured."
    )
    
    # Call Claude to expand the prompt
    log.info("Calling Claude to expand the prompt")
    expanded = await _call_claude(
        prompt=combined_prompt,
        system_prompt=system_prompt,
        max_tokens=1000,
        temperature=0.7,
    )
    
    log.info(f"Prompt expansion complete ({len(expanded)} characters)")
    
    return expanded




@router.post("/codegen-generic")
async def code_generate_generic(request: GenericCodeGenerateRequest):
    """
    Generate LaTeX code and compile to PDF using GENERIC report/presentation templates.
    Uses the expanded prompt from /buildprompt endpoint.
    Parameters:
    - prompt: The expanded prompt generated by /buildprompt
    - output_type: "report" or "presentation"
    - num_pages: Optional number of pages/slides
    - region:  geographic region
    - time_period: time period
    """
    from prompts import generic_presentation_prompt, generic_report_prompt
    
    log.info(f"Generating {request.output_type} with {request.num_pages} pages")
    
    # Select the appropriate prompt template based on output type
    if request.output_type == "presentation":
        template_prompt = generic_presentation_prompt(request.prompt, request.num_pages)
        page_type = "slides"
    else:
        template_prompt = generic_report_prompt(request.prompt, request.num_pages,request.region, request.time_period)
        page_type = "pages"
    
    # Compute max_tokens: for reports, derive from page count; for presentations, use request value
    if request.output_type == "report":
        effective_max_tokens = pages_to_max_tokens(request.num_pages)
    else:
        effective_max_tokens = 8000
    
    # Token budget per page to enforce strict page count
    tokens_per_page = effective_max_tokens // request.num_pages if request.num_pages else 800
    
    # Create strict system prompt with page count enforcement
    system_prompt = f"""You are an expert LuaLaTeX developer. Generate complete, error-free LuaLaTeX code.

PAGE COUNT ENFORCEMENT (NON-NEGOTIABLE):
- You MUST generate EXACTLY {request.num_pages} {page_type} of CONTENT (excluding title page and ToC)
- Budget: ~{tokens_per_page} tokens per {page_type[:-1]}. Do NOT exceed this.
- Count your pages as you write. After page {request.num_pages}, STOP and close the document.
- When you reach page {max(1, request.num_pages - 1)}, begin your final section/conclusion.

STRICT REQUIREMENTS:
- Generate COMPLETE LaTeX document that compiles without errors
- MUST end with \\end{{document}} — NO truncated output
- Add \\setlength{{\\headheight}}{{40pt}} after geometry package to prevent fancyhdr warnings
- Balance content distribution across all {page_type}
- Quality over quantity — concise, professional content that fits the page limit

TITLE PAGE (CRITICAL — NO blank first page):
- Do NOT use \\title{{}}, \\author{{}}, \\date{{}}, or \\maketitle — they create blank pages
- Immediately after \\begin{{document}}, write \\begin{{titlepage}} with visible content
- The very first PDF page must show the title, logo, and author info — NEVER a blank page"""
    
    # Run LaTeX generation pipeline with LangGraph retry logic
    from latex_retry_graph import latex_pipeline

    log.info(f"Starting LaTeX retry pipeline for {request.num_pages} {page_type} (max_tokens={effective_max_tokens})")

    initial_state = {
        "original_prompt": template_prompt,
        "system_prompt": system_prompt,
        "max_tokens": effective_max_tokens,
        "temperature": 0.3,
        "output_type": request.output_type,
        "latex_code": "",
        "bib_content": "",
        "strategy_text": "",
        "sanitized_latex": "",
        "pdf_bytes": b"",
        "charts_generated": 0,
        "attempt": 1,
        "max_attempts": 3,
        "was_truncated": False,
        "error_type": "none",
        "error_details": "",
        "status": "pending",
    }

    try:
        result = await latex_pipeline.ainvoke(initial_state)
    except asyncio.CancelledError:
        log.warning("Pipeline cancelled (server shutting down or client disconnected)")
        raise HTTPException(status_code=503, detail="Request cancelled — server is shutting down")
    except HTTPException:
        raise
    except Exception as e:
        log.exception("LaTeX pipeline error")
        raise HTTPException(status_code=500, detail=f"LaTeX pipeline error: {str(e)}")

    if result["status"] == "success":
        log.info(
            f"Pipeline succeeded on attempt {result['attempt']} "
            f"({len(result['pdf_bytes'])} bytes, {result['charts_generated']} charts)"
        )
        return Response(
            content=result["pdf_bytes"],
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename={request.output_type}.pdf",
                "Content-Length": str(len(result["pdf_bytes"])),
                "X-Charts-Generated": str(result["charts_generated"]),
                "X-Pipeline-Attempts": str(result["attempt"]),
            }
        )
    else:
        raise HTTPException(
            status_code=500,
            detail=(
                f"LaTeX generation failed after {result['attempt']} attempts: "
                f"{result['error_details'][:500]}"
            ),
        )


# ============================================================================
# PYTHON (ReportLab) PDF GENERATION ENDPOINTS
# ============================================================================
# These endpoints mirror /codegen-generic and /codegen-company but generate
# PDFs using Python ReportLab + Plotly instead of LaTeX compilation.
# The content is the same; only the PDF rendering engine changes.
# ============================================================================

@router.post("/python-codegen-generic")
async def python_code_generate_generic(request: GenericCodeGenerateRequest):
    """
    Generate PDF using Python ReportLab (no LaTeX) with GENERIC report/presentation templates.
    
    Same as /codegen-generic but uses ReportLab for PDF rendering and Plotly for charts.
    
    Parameters:
    - prompt: The expanded prompt generated by /buildprompt
    - output_type: "report" or "presentation"
    - num_pages: Number of pages/slides
    - region: Geographic region
    - time_period: Time period
    """
    from python_pdf_prompts import (
        python_generic_report_prompt,
        python_generic_presentation_prompt,
    )

    log.info(f"[Python PDF] Generating generic {request.output_type} with {request.num_pages} pages")

    # Select the appropriate prompt template
    if request.output_type == "presentation":
        template_prompt = python_generic_presentation_prompt(
            request.prompt, request.num_pages
        )
        page_type = "slides"
    else:
        template_prompt = python_generic_report_prompt(
            request.prompt, request.num_pages, request.region, request.time_period
        )
        page_type = "pages"

    # Compute max_tokens — scale with page count for both formats
    np = request.num_pages
    if request.output_type == "report":
        effective_max_tokens = pages_to_max_tokens(np)
    else:
        effective_max_tokens = slides_to_max_tokens(np)

    if request.output_type == "presentation":
        content_sections = max(5, np - 2)
        system_prompt = f"""You are an expert content architect generating structured JSON for professional presentations.

SLIDE COUNT ENFORCEMENT (NON-NEGOTIABLE):
- The user requested {np} total slides.
- The renderer adds Title, Table of Contents, References, and Thank-You slides automatically.
- YOU must generate EXACTLY {content_sections} content sections in the JSON.
- Each section = one content slide with 3-5 content blocks.
- Total content blocks: ~{content_sections * 4} across all sections.
- DISTRIBUTE content EVENLY — every slide must have similar density (3-5 blocks each).
- Do NOT front-load content into the first few slides and leave later slides sparse.
- Paragraphs: 2-3 concise sentences (30-60 words). Not report-style dense prose.
- Balance content types: mix paragraphs, bullet_lists, tables, charts, key_insights across slides.

STRICT REQUIREMENTS:
- Output ONLY valid JSON — parseable by json.loads()
- NO markdown code fences, NO explanations before or after the JSON
- All chart data must have matching labels and realistic numeric values
- Every table must have headers and 3-5 data rows with meaningful data
- The LAST section MUST be "Conclusion" or "Conclusion and Outlook"
- Ensure the JSON is COMPLETE — all braces and brackets properly closed
- The LAST character must be the closing brace of the root JSON object"""
    else:
        if np <= 10:
            blocks_hint = f"~{np * 5}-{np * 6}"
            sections_hint = f"{max(4, np - 3)}-{min(6, np)}"
            blocks_per_section = "5-7"
        elif np <= 20:
            blocks_hint = f"~{np * 6}-{np * 7}"
            sections_hint = f"{max(5, np - 4)}-{min(8, np - 2)}"
            blocks_per_section = "6-9"
        else:
            blocks_hint = f"~{np * 7}-{np * 9}"
            sections_hint = f"{max(6, np - 5)}-{min(12, np - 2)}"
            blocks_per_section = "8-12"

        system_prompt = f"""You are an expert content architect generating structured JSON for professional PDF reports.

PAGE COUNT ENFORCEMENT (NON-NEGOTIABLE):
- Target: EXACTLY {np} pages
- Each page holds ~5-7 content blocks. Generate {blocks_hint} total blocks.
- {blocks_per_section} content blocks per section, {sections_hint} sections
- Every paragraph must be 3-5 full sentences (50-80 words). No short paragraphs.
- Balance content distribution across all pages
- NEVER exceed {int(np * 7)} total content blocks — excess will be trimmed

STRICT REQUIREMENTS:
- Output ONLY valid JSON — parseable by json.loads()
- NO markdown code fences, NO explanations before or after the JSON
- Include diverse content types: paragraphs, tables, charts, bullet_lists, key_insights, quotes
- All chart data must have matching labels and realistic numeric values (not 10, 20, 30)
- Every table must have headers and 3-5 data rows with meaningful data
- Include 3-5 charts with realistic data spread across the document
- Tables should have 3-5 columns
- The LAST section MUST be "Conclusion" or "Conclusion and Outlook"
- Ensure the JSON is COMPLETE — all braces and brackets properly closed
- The LAST character must be the closing brace of the root JSON object"""

    # Run Python PDF pipeline
    from python_pdf_retry_graph import python_pdf_pipeline

    log.info(
        f"[Python PDF] Starting pipeline for {request.num_pages} {page_type} "
        f"(max_tokens={effective_max_tokens})"
    )

    initial_state = {
        "original_prompt": template_prompt,
        "system_prompt": system_prompt,
        "max_tokens": effective_max_tokens,
        "temperature": 0.3,
        "output_type": request.output_type,
        "num_pages": request.num_pages,
        "content_json_raw": "",
        "references_raw": "",
        "strategy_raw": "",
        "merged_content": {},
        "pdf_bytes": b"",
        "pptx_bytes": b"",
        "charts_generated": 0,
        "actual_pages": 0,
        "attempt": 1,
        "max_attempts": 3,
        "error_type": "none",
        "error_details": "",
        "status": "pending",
    }

    # ── Launch pipeline as a background task ──────────────────────────
    # Returns immediately with a task_id.  Client polls /python-pdf-status
    # and downloads from /python-pdf-download when ready.
    _cleanup_stale_tasks()
    task_id = uuid.uuid4().hex
    _pdf_tasks[task_id] = {"status": "processing", "started_at": time.time()}

    asyncio.create_task(
        _run_pdf_pipeline(
            task_id, python_pdf_pipeline, initial_state,
            request.output_type, f"{request.output_type}_python",
        )
    )

    return JSONResponse({"task_id": task_id, "status": "processing"})


@router.post("/python-codegen-company")
async def python_code_generate_company(request: CompanyCodeGenerateRequest):
    """
    Generate PDF using Python ReportLab (no LaTeX) with COMPANY-SPECIFIC templates.
    
    Same as /codegen-company but uses ReportLab for PDF rendering and Plotly for charts.
    
    Parameters:
    - prompt: The expanded prompt
    - company_name: Company name for branding (logo, font)
    - num_pages: Number of pages/slides
    - output_type: "report" or "presentation"
    """
    from python_pdf_prompts import (
        python_company_report_prompt,
        python_company_presentation_prompt,
    )

    log.info(
        f"[Python PDF] Generating company-specific {request.output_type} "
        f"for {request.company_name} with {request.num_pages} pages"
    )

    # Select the appropriate prompt template
    if request.output_type == "presentation":
        template_prompt = python_company_presentation_prompt(
            request.prompt, request.company_name, request.num_pages
        )
        page_type = "slides"
    else:
        template_prompt = python_company_report_prompt(
            request.prompt, request.company_name, request.num_pages
        )
        page_type = "pages"

    # Compute max_tokens — scale with page count for both formats
    if request.output_type == "report":
        effective_max_tokens = pages_to_max_tokens(request.num_pages)
    else:
        effective_max_tokens = slides_to_max_tokens(request.num_pages)

    np = request.num_pages
    company = request.company_name

    if request.output_type == "presentation":
        content_sections = max(5, np - 2)
        system_prompt = f"""You are an expert content architect generating structured JSON for professional {company} presentations.

SLIDE COUNT ENFORCEMENT (NON-NEGOTIABLE):
- The user requested {np} total slides.
- The renderer adds Title, Table of Contents, References, and Thank-You slides automatically.
- YOU must generate EXACTLY {content_sections} content sections in the JSON.
- Each section = one content slide with 3-5 content blocks.
- Total content blocks: ~{content_sections * 4} across all sections.
- DISTRIBUTE content EVENLY — every slide must have similar density (3-5 blocks each).
- Do NOT front-load content into the first few slides and leave later slides sparse.
- Paragraphs: 2-3 concise sentences (30-60 words). Not report-style dense prose.
- All content MUST reference {company} explicitly.

STRICT REQUIREMENTS:
- Output ONLY valid JSON — parseable by json.loads()
- NO markdown code fences, NO explanations before or after the JSON
- All chart data must have matching labels and realistic {company} numeric values
- Every table must have headers and 3-5 data rows with meaningful data
- Include 4-6 charts with realistic {company} data spread across sections
- The LAST section MUST be "Conclusion" or "Conclusion and Outlook"
- Ensure the JSON is COMPLETE — all braces and brackets properly closed
- The LAST character must be the closing brace of the root JSON object"""
    else:
        total_blocks = np * 9
        system_prompt = f"""You are an expert content architect generating structured JSON for professional {company} PDF reports.

PAGE COUNT ENFORCEMENT (NON-NEGOTIABLE):
- You MUST generate enough content for EXACTLY {np} pages
- Each page holds ~8-10 content blocks. Generate ~{total_blocks} total blocks.
- 8-12 content blocks per section, {max(5, np - 2)}-{min(8, np)} sections
- Every paragraph must be 3-5 full sentences (50-100 words). No short paragraphs.
- All content MUST reference {company} explicitly

STRICT REQUIREMENTS:
- Output ONLY valid JSON — parseable by json.loads()
- NO markdown code fences, NO explanations before or after the JSON
- Include diverse content types: paragraphs, tables, charts, bullet_lists, key_insights, quotes
- All chart data must have matching labels and realistic {company} numeric values
- Every table must have headers and at least 4 data rows with meaningful data
- Include 4-6 charts with realistic {company} data spread across sections
- The LAST section MUST be "Conclusion" or "Conclusion and Outlook"
- Ensure the JSON is COMPLETE — all braces and brackets properly closed
- The LAST character must be the closing brace of the root JSON object"""

    # Run Python PDF pipeline
    from python_pdf_retry_graph import python_pdf_pipeline

    log.info(
        f"[Python PDF] Starting pipeline for {request.company_name} "
        f"{request.output_type} — {request.num_pages} {page_type} "
        f"(max_tokens={effective_max_tokens})"
    )

    initial_state = {
        "original_prompt": template_prompt,
        "system_prompt": system_prompt,
        "max_tokens": effective_max_tokens,
        "temperature": 0.3,
        "output_type": request.output_type,
        "num_pages": request.num_pages,
        "content_json_raw": "",
        "references_raw": "",
        "strategy_raw": "",
        "merged_content": {},
        "pdf_bytes": b"",
        "pptx_bytes": b"",
        "charts_generated": 0,
        "actual_pages": 0,
        "attempt": 1,
        "max_attempts": 3,
        "error_type": "none",
        "error_details": "",
        "status": "pending",
    }

    # ── Launch pipeline as a background task ──────────────────────────
    _cleanup_stale_tasks()
    task_id = uuid.uuid4().hex
    _pdf_tasks[task_id] = {"status": "processing", "started_at": time.time()}

    asyncio.create_task(
        _run_pdf_pipeline(
            task_id, python_pdf_pipeline, initial_state,
            request.output_type,
            f"{request.company_name}_{request.output_type}_python",
        )
    )

    return JSONResponse({"task_id": task_id, "status": "processing"})


# ============================================================================
# STATUS + DOWNLOAD ENDPOINTS  (serves both generic and company tasks)
# ============================================================================

@router.get("/python-pdf-status/{task_id}")
async def python_pdf_status(task_id: str):
    """Poll the status of a running Python PDF/PPTX generation task.

    Returns:
        - ``{"status": "processing"}`` while the pipeline is running.
        - ``{"status": "done", "filename": "...", ...}`` when the file is ready.
        - ``{"status": "error", "detail": "..."}`` on failure.
    """
    task = _pdf_tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found or expired")

    if task["status"] == "processing":
        elapsed = int(time.time() - task["started_at"])
        return JSONResponse({"status": "processing", "elapsed_seconds": elapsed})

    if task["status"] == "error":
        return JSONResponse(
            {"status": "error", "detail": task.get("detail", "Unknown error")},
            status_code=500,
        )

    # status == "done"
    return JSONResponse({
        "status": "done",
        "filename": task["filename"],
        "media_type": task["media_type"],
        "charts_generated": task.get("charts_generated", 0),
        "pipeline_attempts": task.get("pipeline_attempts", 0),
        "page_count": task.get("page_count", 0),
    })


@router.get("/python-pdf-download/{task_id}")
async def python_pdf_download(task_id: str):
    """Download the generated PDF/PPTX file.

    Returns the raw binary with the correct Content-Type so that the browser
    triggers a file download automatically.
    """
    task = _pdf_tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found or expired")

    if task["status"] == "processing":
        raise HTTPException(status_code=202, detail="File is still being generated")

    if task["status"] == "error":
        raise HTTPException(status_code=500, detail=task.get("detail", "Generation failed"))

    file_bytes = task["file_bytes"]
    filename = task["filename"]
    media_type = task["media_type"]

    return Response(
        content=file_bytes,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(file_bytes)),
            "X-Charts-Generated": str(task.get("charts_generated", 0)),
            "X-Pipeline-Attempts": str(task.get("pipeline_attempts", 0)),
            "X-Page-Count": str(task.get("page_count", 0)),
            "X-PDF-Engine": "reportlab",
        },
    )


@router.post("/codegen-company")
async def code_generate_company(request: CompanyCodeGenerateRequest):
    """
    Generate LaTeX code and compile to PDF using COMPANY-SPECIFIC report/presentation templates.
    
    Parameters:
    - prompt: The expanded prompt
    - company_name: Company name for branding (logo, font)
    - num_pages: Number of pages/slides
    - output_type: "report" or "presentation"
    - max_tokens: Maximum tokens for LaTeX generation
    - temperature: Temperature for generation
    """
    from prompts import company_presentation_prompt, company_report_prompt
    
    log.info(f"Generating company-specific {request.output_type} for {request.company_name} with {request.num_pages} pages")
    
    # Select the appropriate prompt template based on output type
    if request.output_type == "presentation":
        template_prompt = company_presentation_prompt(
            request.prompt, request.company_name, request.num_pages
        )
        page_type = "slides"
    else:
        template_prompt = company_report_prompt(
            request.prompt, request.company_name, request.num_pages
        )
        page_type = "pages"
    
    # Compute max_tokens: for reports, derive from page count; for presentations, use request value
    if request.output_type == "report":
        effective_max_tokens = pages_to_max_tokens(request.num_pages)
    else:
        effective_max_tokens = 8000
    
    # Token budget per page to enforce strict page count
    tokens_per_page = effective_max_tokens // request.num_pages if request.num_pages else 800
    
    # Create strict system prompt with page count enforcement
    system_prompt = f"""You are an expert LuaLaTeX developer. Generate complete, error-free LuaLaTeX code.

PAGE COUNT ENFORCEMENT (NON-NEGOTIABLE):
- You MUST generate EXACTLY {request.num_pages} {page_type} of CONTENT (excluding title page and ToC)
- Budget: ~{tokens_per_page} tokens per {page_type[:-1]}. Do NOT exceed this.
- Count your pages as you write. After page {request.num_pages}, STOP and close the document.
- When you reach page {max(1, request.num_pages - 1)}, begin your final section/conclusion.

STRICT REQUIREMENTS:
- Generate COMPLETE LaTeX document that compiles without errors
- MUST end with \\end{{document}} — NO truncated output
- Add \\setlength{{\\headheight}}{{40pt}} after geometry package to prevent fancyhdr warnings
- Balance content distribution across all {page_type}
- Quality over quantity — concise, professional content that fits the page limit

TITLE PAGE (CRITICAL — NO blank first page):
- Do NOT use \\title{{}}, \\author{{}}, \\date{{}}, or \\maketitle — they create blank pages
- Immediately after \\begin{{document}}, write \\begin{{titlepage}} with visible content
- The very first PDF page must show the title, logo, and author info — NEVER a blank page"""
    
    # Run LaTeX generation pipeline with LangGraph retry logic
    from latex_retry_graph import latex_pipeline

    log.info(
        f"Starting LaTeX retry pipeline for {request.company_name} "
        f"{request.output_type} — {request.num_pages} {page_type} (max_tokens={effective_max_tokens})"
    )

    initial_state = {
        "original_prompt": template_prompt,
        "system_prompt": system_prompt,
        "max_tokens": effective_max_tokens,
        "temperature": 0.3,
        "output_type": request.output_type,
        "latex_code": "",
        "bib_content": "",
        "strategy_text": "",
        "sanitized_latex": "",
        "pdf_bytes": b"",
        "charts_generated": 0,
        "attempt": 1,
        "max_attempts": 3,
        "was_truncated": False,
        "error_type": "none",
        "error_details": "",
        "status": "pending",
    }

    try:
        result = await latex_pipeline.ainvoke(initial_state)
    except asyncio.CancelledError:
        log.warning("Pipeline cancelled (server shutting down or client disconnected)")
        raise HTTPException(status_code=503, detail="Request cancelled — server is shutting down")
    except HTTPException:
        raise
    except Exception as e:
        log.exception("LaTeX pipeline error")
        raise HTTPException(status_code=500, detail=f"LaTeX pipeline error: {str(e)}")

    if result["status"] == "success":
        log.info(
            f"Pipeline succeeded on attempt {result['attempt']} "
            f"({len(result['pdf_bytes'])} bytes, {result['charts_generated']} charts)"
        )
        return Response(
            content=result["pdf_bytes"],
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename={request.company_name}_{request.output_type}.pdf",
                "Content-Length": str(len(result["pdf_bytes"])),
                "X-Charts-Generated": str(result["charts_generated"]),
                "X-Pipeline-Attempts": str(result["attempt"]),
            }
        )
    else:
        raise HTTPException(
            status_code=500,
            detail=(
                f"LaTeX generation failed after {result['attempt']} attempts: "
                f"{result['error_details'][:500]}"
            ),
        )
