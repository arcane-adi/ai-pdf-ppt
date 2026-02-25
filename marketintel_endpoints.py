"""Market Intelligence API Endpoints."""
import asyncio
import base64
import json
import logging
import os
import shutil
import tempfile
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse, Response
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
# Empirical: 5000 tokens ⇒ ~11 pages, so ~450 tokens/page of content
# Anchor points:  10 pages → 4500,  20 pages → 8500,  30 pages → 12500
_TOKEN_ANCHORS = [(10, 4500), (20, 8500), (30, 12500)]


def pages_to_max_tokens(num_pages: int) -> int:
    """
    Map page count to an appropriate max_tokens value for report generation.
    Uses linear interpolation between anchor points and clamps at boundaries.
    """
    if num_pages <= _TOKEN_ANCHORS[0][0]:
        return _TOKEN_ANCHORS[0][1]
    if num_pages >= _TOKEN_ANCHORS[-1][0]:
        # Extrapolate linearly beyond 30 pages
        p1, t1 = _TOKEN_ANCHORS[-2]
        p2, t2 = _TOKEN_ANCHORS[-1]
        slope = (t2 - t1) / (p2 - p1)
        return int(t2 + slope * (num_pages - p2))
    # Interpolate between the two surrounding anchors
    for i in range(len(_TOKEN_ANCHORS) - 1):
        p1, t1 = _TOKEN_ANCHORS[i]
        p2, t2 = _TOKEN_ANCHORS[i + 1]
        if p1 <= num_pages <= p2:
            ratio = (num_pages - p1) / (p2 - p1)
            return int(t1 + ratio * (t2 - t1))
    return 16000  # fallback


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
      9. Close unclosed environments
     10. Guarantee \\end{document} is the last meaningful line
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
    if "\\end{document}" in text:
        return text                        # already complete — done

    log.warning("⚠️  LaTeX output truncated — missing \\end{document}. Auto-closing.")

    # Trim back to last complete line (avoid mid-command splice)
    last_nl = text.rfind("\n")
    if last_nl > len(text) * 0.8:
        text = text[:last_nl]

    # Balance unclosed braces
    open_braces = 0
    for ch in text:
        if ch == '{':
            open_braces += 1
        elif ch == '}':
            open_braces -= 1
    brace_fix = ""
    if open_braces > 0:
        brace_fix = "}" * open_braces
        log.warning("⚠️  Fixing %d unclosed brace(s) in truncated LaTeX.", open_braces)

    # Close unclosed environments
    open_envs: list[str] = []
    for m in re.finditer(r"\\begin\{(\w+)\}", text):
        open_envs.append(m.group(1))
    for m in re.finditer(r"\\end\{(\w+)\}", text):
        env = m.group(1)
        if env in open_envs:
            open_envs.remove(env)

    closing = "\n" + brace_fix + "\n"
    for env in reversed(open_envs):
        if env == "document":
            continue
        closing += f"\\end{{{env}}}\n"
    closing += "\\end{document}\n"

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
    
    # Build the messages URL
    if "/anthropic/v1" in endpoint:
        messages_url = f"{endpoint.rstrip('/')}/messages"
    elif "/anthropic/" in endpoint:
        messages_url = f"{endpoint.rstrip('/')}/v1/messages"
    else:
        messages_url = f"{endpoint.rstrip('/')}/anthropic/v1/messages"
    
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
            "content": prompt
        }
    ]
}

    
    # Add system prompt if provided
    if system_prompt:
        payload["system"] = system_prompt
    
    log.info(f"Calling Claude API at {messages_url} with model {deployment}, max_tokens={max_tokens}")
    
    # Use longer timeout for large LaTeX generation requests
    timeout_seconds = 300.0 if max_tokens > 8000 else 400
    
    request_sent_at = datetime.now(timezone.utc)
    request_start = time.monotonic()
    log.info("Claude request sent at %s", request_sent_at.isoformat())

    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(
                messages_url,
                headers=headers,
                json=payload
            )

            response_received_at = datetime.now(timezone.utc)
            duration_seconds = time.monotonic() - request_start
            log.info(
                "Claude response received at %s (duration %.3fs)",
                response_received_at.isoformat(),
                duration_seconds,
            )
            
            if response.status_code == 200:
                result = response.json()
                
                # Extract text from response
                if "content" in result and len(result["content"]) > 0:
                    text = result["content"][0].get("text", "")
                    log.info(f"Claude API call successful, received {len(text)} characters")
                    return text
                else:
                    raise HTTPException(
                        status_code=500,
                        detail="Claude API returned empty content"
                    )
            else:
                error_detail = f"Claude API error: {response.status_code}"
                try:
                    error_data = response.json()
                    if "error" in error_data:
                        error_detail = f"{error_detail} - {error_data['error'].get('message', 'Unknown error')}"
                except:
                    error_detail = f"{error_detail} - {response.text[:200]}"
                
                log.error(error_detail)
                raise HTTPException(status_code=response.status_code, detail=error_detail)
                
    except httpx.TimeoutException as e:
        duration_seconds = time.monotonic() - request_start
        log.error("Claude API timeout after %.3fs: %s", duration_seconds, e)
        raise HTTPException(status_code=504, detail="Claude API request timed out")
    except httpx.ConnectError as e:
        duration_seconds = time.monotonic() - request_start
        log.error("Claude API connection error after %.3fs: %s", duration_seconds, e)
        raise HTTPException(status_code=503, detail="Could not connect to Claude API")
    except HTTPException:
        raise
    except Exception as e:
        duration_seconds = time.monotonic() - request_start
        log.exception("Unexpected error calling Claude API after %.3fs: %s", duration_seconds, e)
        raise HTTPException(status_code=500, detail=f"Unexpected error: {str(e)}")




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

    log.info(f"Starting LaTeX code generation and compilationpipeline for {request.num_pages} {page_type} (max_tokens={effective_max_tokens})")

    initial_state = {
        "original_prompt": template_prompt,
        "system_prompt": system_prompt,
        "max_tokens": effective_max_tokens,
        "temperature": 0.3,
        "latex_code": "",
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
        "latex_code": "",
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
