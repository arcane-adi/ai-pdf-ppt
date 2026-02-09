"""Market Intelligence API Endpoints."""
import asyncio
import base64
import json
import logging
import os
import shutil
import tempfile
from typing import Any, Dict, List, Literal, Optional

import httpx
from dotenv import load_dotenv
from fastapi import HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field ,conint

from company_data_constants import get_company_data
from lualatex_compiler import app
import lualatex_compiler

log = logging.getLogger("market-intelligence-backend")

# Load environment variables
load_dotenv()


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
    max_tokens: Optional[int] = Field(16000, description="Maximum tokens for LaTeX generation")
    temperature: Optional[float] = Field(0.3, description="Temperature for generation (lower for code)")


class GenericCodeGenerateRequest(BaseModel):
    """Request model for /codegen-generic endpoint"""
    prompt: str = Field(..., description="The expanded prompt ")
    output_type: Literal["report", "presentation"] = Field(..., description="Type of output to generate")
    num_pages: conint(gt=0) = Field(..., description="Number of pages/slides")
    region: Optional[str] = Field(..., description="Geographic region")
    time_period: Optional[str] = Field(..., description="Time period")
    max_tokens: Optional[int] = Field(16000, description="Maximum tokens for LaTeX generation")
    temperature: Optional[float] = Field(0.3, description="Temperature for generation (lower for code)")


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
    
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            response = await client.post(
                messages_url,
                headers=headers,
                json=payload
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
        log.error(f"Claude API timeout: {e}")
        raise HTTPException(status_code=504, detail="Claude API request timed out")
    except httpx.ConnectError as e:
        log.error(f"Claude API connection error: {e}")
        raise HTTPException(status_code=503, detail="Could not connect to Claude API")
    except HTTPException:
        raise
    except Exception as e:
        log.exception(f"Unexpected error calling Claude API: {e}")
        raise HTTPException(status_code=500, detail=f"Unexpected error: {str(e)}")


    
@app.post("/buildprompt")
async def prompt_build(prompt: str):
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
        prompt=prompt,
        system_prompt=system_prompt,
        max_tokens=500,
        temperature=0.7,
    )

    return expanded


@app.post("/buildpromptwithdata")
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




@app.post("/codegen-generic")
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
    
    # Create strict system prompt with page count enforcement
    page_instruction = f"CRITICAL: You MUST generate EXACTLY {request.num_pages} {page_type}. NOT MORE, NOT LESS." if request.num_pages else ""
    
    system_prompt = f"""You are an expert LuaLaTeX developer. Generate complete, error-free LuaLaTeX code.

{page_instruction}

STRICT REQUIREMENTS:
- Generate COMPLETE LaTeX document that compiles without errors
- MUST end with \\end{{document}} - NO truncated output
- If generating {request.num_pages} {page_type}, structure content to fit EXACTLY that count
- Balance content distribution across all {page_type}
- Do NOT exceed or fall short of the specified {page_type} count
- Quality over quantity - concise, professional content that fits the page limit"""
    
    # Generate LaTeX code using Claude
    log.info(f"Calling Claude to generate LaTeX code for EXACTLY {request.num_pages} {page_type}")
    latex_code = await _call_claude(
        prompt=template_prompt,
        system_prompt=system_prompt,
        max_tokens=request.max_tokens,
        temperature=request.temperature,
    )
    
    # Process and compile LaTeX to PDF
    log.info("Processing and compiling LaTeX to PDF")
    work_dir = None
    try:
        work_dir = tempfile.mkdtemp()
        log.info(f"Processing LaTeX in work_dir: {work_dir}")
        
        # Process LaTeX (handle placeholders, charts, etc.)
        modified_latex, charts_generated = lualatex_compiler.process_latex(latex_code, work_dir)
        log.info(f"LaTeX processing complete, {charts_generated} charts generated")
        
        # Compile to PDF using lualatex
        output_pdf = os.path.join(work_dir, "output.pdf")
        lualatex_compiler.compile_latex_to_pdf(modified_latex, output_pdf, work_dir)
        
        # Read PDF file
        with open(output_pdf, "rb") as f:
            pdf_content = f.read()
        
        log.info(f"Successfully generated PDF ({len(pdf_content)} bytes)")
        
        # Return PDF as response
        return Response(
            content=pdf_content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename={request.output_type}.pdf",
                "Content-Length": str(len(pdf_content)),
                "X-Latex-Length": str(len(latex_code)),
                "X-Charts-Generated": str(charts_generated)
            }
        )
    
    except RuntimeError as e:
        log.exception("Lualatex compilation error")
        raise HTTPException(status_code=500, detail=f"Lualatex compilation failed: {str(e)}")
    except Exception as e:
        log.exception("Error processing Lualatex")
        raise HTTPException(status_code=500, detail=f"Error processing Lualatex: {str(e)}")
    
    finally:
        if work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)


@app.post("/codegen-company")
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
    
    # Create strict system prompt with page count enforcement
    page_instruction = f"CRITICAL: You MUST generate EXACTLY {request.num_pages} {page_type}. under this range."
    
    system_prompt = f"""You are an expert LuaLaTeX developer. Generate complete, error-free LuaLaTeX code.

{page_instruction}

STRICT REQUIREMENTS:
- Generate COMPLETE LaTeX document that compiles without errors
- MUST end with \\end{{document}} - NO truncated output
- If generating {request.num_pages} {page_type}, structure content to fit EXACTLY that count
- Balance content distribution across all {page_type}
- Do NOT exceed or fall short of the specified {page_type} count
- Quality over quantity - concise, professional content that fits the page limit"""
    
    # Generate LaTeX code using Claude
    log.info(f"Calling Claude to generate LaTeX code for EXACTLY {request.num_pages} {page_type}")
    latex_code = await _call_claude(
        prompt=template_prompt,
        system_prompt=system_prompt,
        max_tokens=request.max_tokens,
        temperature=request.temperature,
    )
    
    # Process and compile LaTeX to PDF
    log.info("Processing and compiling LaTeX to PDF")
    work_dir = None
    try:
        work_dir = tempfile.mkdtemp()
        log.info(f"Processing LaTeX in work_dir: {work_dir}")
        
        # Process LaTeX (handle placeholders, charts, etc.)
        modified_latex, charts_generated = lualatex_compiler.process_latex(latex_code, work_dir)
        log.info(f"LaTeX processing complete, {charts_generated} charts generated")
        
        # Compile to PDF using lualatex
        output_pdf = os.path.join(work_dir, "output.pdf")
        lualatex_compiler.compile_latex_to_pdf(modified_latex, output_pdf, work_dir)
        
        # Read PDF file
        with open(output_pdf, "rb") as f:
            pdf_content = f.read()
        
        log.info(f"Successfully generated PDF ({len(pdf_content)} bytes)")
        
        # Return PDF as response
        return Response(
            content=pdf_content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename={request.company_name}_{request.output_type}.pdf",
                "Content-Length": str(len(pdf_content)),
                "X-Latex-Length": str(len(latex_code)),
                "X-Charts-Generated": str(charts_generated)
            }
        )
    
    except RuntimeError as e:
        log.exception("Lualatex compilation error")
        raise HTTPException(status_code=500, detail=f"Lualatex compilation failed: {str(e)}")
    except Exception as e:
        log.exception("Error processing Lualatex")
        raise HTTPException(status_code=500, detail=f"Error processing Lualatex: {str(e)}")
    
    finally:
        if work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)
