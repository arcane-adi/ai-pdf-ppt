"""
Additional FastAPI endpoints for prompt building, code generation, and data loading.
These endpoints attach to the existing FastAPI app defined in lualatex_compiler.py.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from typing import Any, Dict, List, Optional, Literal

import httpx
from fastapi import HTTPException
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from lualatex_compiler import LaTeXRequest, app, convert_latex_to_pdf
from company_data_constants import get_company_data

log = logging.getLogger("backend_api")

# In-memory storage for loaded company data
# Key: session_id or request_id, Value: loaded data
loaded_data_store: Dict[str, Any] = {}


# ---------- Config Helpers ----------

def _get_env(name: str, default: Optional[str] = None) -> str:
    value = os.getenv(name, default)
    if value is None or value == "":
        raise HTTPException(status_code=500, detail=f"Missing required environment variable: {name}")
    return value


def _build_messages_url() -> str:
    base = _get_env("ANTHROPIC_ENDPOINT").rstrip("/")
    url = base if base.endswith("/messages") else f"{base}/messages"
    api_version = os.getenv("ANTHROPIC_API_VERSION")
    if api_version and "api-version=" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}api-version={api_version}"
    return url


def _build_headers() -> Dict[str, str]:
    api_key = _get_env("ANTHROPIC_API_KEY")
    headers = {
        "content-type": "application/json",
        "x-api-key": api_key,
        "api-key": api_key,
    }
    version = os.getenv("ANTHROPIC_VERSION")
    if version:
        headers["anthropic-version"] = version
    return headers


def _get_default_model() -> str:
    return os.getenv("ANTHROPIC_DEPLOYMENT") or os.getenv("ANTHROPIC_MODEL") or ""


def _extract_text(payload: Dict[str, Any]) -> str:
    if "content" in payload and isinstance(payload["content"], list):
        parts = [p.get("text", "") for p in payload["content"] if isinstance(p, dict)]
        text = "".join(parts).strip()
        if text:
            return text
    if "output_text" in payload and isinstance(payload["output_text"], str):
        return payload["output_text"].strip()
    if "choices" in payload and isinstance(payload["choices"], list) and payload["choices"]:
        choice = payload["choices"][0]
        if isinstance(choice, dict):
            message = choice.get("message") or {}
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                return message["content"].strip()
            if isinstance(choice.get("text"), str):
                return choice["text"].strip()
    return ""


async def _call_claude(
    prompt: str,
    system_prompt: Optional[str],
    model: Optional[str],
    max_tokens: int,
    temperature: Optional[float],
) -> str:
    url = _build_messages_url()
    headers = _build_headers()
    model_value = model or _get_default_model()
    if not model_value:
        raise HTTPException(status_code=500, detail="Missing model/deployment configuration for Claude")

    payload: Dict[str, Any] = {
        "model": model_value,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    if system_prompt:
        payload["system"] = system_prompt
    if temperature is not None:
        payload["temperature"] = temperature

    timeout = float(os.getenv("ANTHROPIC_TIMEOUT_SECONDS", "120"))
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(url, headers=headers, json=payload)

    if response.status_code >= 400:
        log.error("Claude request failed: %s %s", response.status_code, response.text)
        raise HTTPException(
            status_code=502,
            detail=f"Claude request failed: {response.status_code} {response.text}",
        )

    data = response.json()
    text = _extract_text(data)
    if not text:
        raise HTTPException(status_code=502, detail="Claude response contained no text")
    return text


# ---------- Request/Response Models ----------

class PromptBuildRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    region: Optional[str] = None
    time_period: Optional[str] = None  # e.g., "2024-2025"
    num_pages: Optional[int] = None
    output_type: Literal["ppt", "report"] = "report"  # ppt or report
    system_prompt: Optional[str] = None
    model: Optional[str] = None
    max_tokens: int = 1200
    temperature: Optional[float] = 0.2


class PromptBuildResponse(BaseModel):
    expanded_prompt: str


class GenericCodeGenerateRequest(BaseModel):
    prompt_text: str = Field(..., min_length=1)
    kind: Literal["report", "presentation"] = "report"
    selected_pages: Optional[int] = None
    system_prompt: Optional[str] = None
    model: Optional[str] = None
    max_tokens: int = 16000
    temperature: Optional[float] = 0.2
    return_latex: bool = False


class CompanyCodeGenerateRequest(BaseModel):
    prompt_text: str = Field(..., min_length=1)
    company_name: str = Field(..., min_length=1)
    kind: Literal["report", "presentation"] = "report"
    selected_pages: Optional[int] = None
    system_prompt: Optional[str] = None
    model: Optional[str] = None
    max_tokens: int = 16000
    temperature: Optional[float] = 0.2
    return_latex: bool = False


class DataSourceRequest(BaseModel):
    name: str = Field(..., min_length=1)
    url: str = Field(..., min_length=1)
    method: str = "GET"
    headers: Optional[Dict[str, str]] = None
    body: Optional[Any] = None
    timeout_seconds: Optional[float] = 30.0


class DataLoaderRequest(BaseModel):
    company_name: str = Field(..., min_length=1)
    session_id: str = Field(..., min_length=1)  # Unique session identifier for storing data
    jwt_token: Optional[str] = None  # Required only for BGSW
    data_requests: Optional[List[DataSourceRequest]] = Field(default=None)  # Required only for BGSW


class PromptBuildWithDataRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    company_name: str = Field(..., min_length=1)
    num_pages: Optional[int] = None
    output_type: Literal["ppt", "report"] = "report"  # ppt or report
    session_id: Optional[str] = None  # If provided, uses data from loaded_data_store
    data: Optional[Any] = None  # If provided, uses this data directly (backward compatibility)
    system_prompt: Optional[str] = None
    model: Optional[str] = None
    max_tokens: int = 1200
    temperature: Optional[float] = 0.2


class DataSourceResult(BaseModel):
    name: str
    status: str
    status_code: Optional[int] = None
    data: Optional[Any] = None
    error: Optional[str] = None


# ---------- Data Loader Helpers ----------

async def _fetch_one_source(client: httpx.AsyncClient, token: str, item: DataSourceRequest) -> DataSourceResult:
    headers = dict(item.headers or {})
    if token and "authorization" not in {k.lower() for k in headers}:
        headers["Authorization"] = f"Bearer {token}"

    method = item.method.upper()
    timeout = item.timeout_seconds or 30.0

    try:
        response = await client.request(method, item.url, headers=headers, json=item.body, timeout=timeout)
        content_type = response.headers.get("content-type", "")
        if "application/json" in content_type:
            data = response.json()
        else:
            data = response.text
        return DataSourceResult(
            name=item.name,
            status="success" if response.status_code < 400 else "failure",
            status_code=response.status_code,
            data=data,
            error=None if response.status_code < 400 else response.text,
        )
    except Exception as exc:
        return DataSourceResult(
            name=item.name,
            status="failure",
            status_code=None,
            data=None,
            error=str(exc),
        )


def _format_prompt_with_data(prompt: str, data: Any) -> str:
    data_blob = json.dumps(data, indent=2, ensure_ascii=False)
    return (
        "You are given a user prompt and a data payload.\n"
        "Use the data to enrich and expand the prompt while preserving intent.\n\n"
        f"USER PROMPT:\n{prompt}\n\n"
        f"DATA PAYLOAD (JSON):\n{data_blob}\n"
    )




# ---------- Endpoints ----------

@app.post("/dataloader")
async def dataloader(request: DataLoaderRequest):
    """
    Load company data either from external APIs (BGSW) or static constants (other companies).
    Stores the loaded data in memory with session_id as key.
    """
    company_name = request.company_name.strip()
    session_id = request.session_id
    
    try:
        if company_name.upper() == "BGSW":
            # BGSW: Load data from external APIs
            if not request.jwt_token:
                raise HTTPException(status_code=400, detail="jwt_token is required for BGSW data loading")
            
            if not request.data_requests:
                raise HTTPException(status_code=400, detail="data_requests cannot be empty for BGSW")
            
            log.info(f"Loading BGSW data from APIs for session {session_id}")
            
            async with httpx.AsyncClient() as client:
                tasks = [
                    _fetch_one_source(client, request.jwt_token, item)
                    for item in request.data_requests
                ]
                results = await asyncio.gather(*tasks)
            
            data_payload = [result.model_dump() for result in results]
            
            # Check if all requests failed
            success_count = sum(1 for r in results if r.status == "success")
            failure_count = len(results) - success_count
            
            if success_count == 0:
                log.error(f"All API calls failed for BGSW data loading (session {session_id})")
                return {
                    "status": "failed",
                    "message": "Failed to load BGSW data - all API calls failed",
                    "company_name": company_name,
                    "session_id": session_id,
                    "success_count": 0,
                    "failure_count": failure_count
                }
            
            # Store the loaded data
            loaded_data_store[session_id] = data_payload
            
            log.info(f"Successfully loaded BGSW data: {success_count}/{len(results)} sources (session {session_id})")
            
            return {
                "status": "success",
                "message": f"Successfully loaded BGSW data from {success_count}/{len(results)} sources",
                "company_name": company_name,
                "session_id": session_id,
                "success_count": success_count,
                "failure_count": failure_count,
                "data_summary": [{
                    "source": r.name,
                    "status": r.status
                } for r in results]
            }
        
        else:
            # Other companies: Load static data from constants
            log.info(f"Loading static data for {company_name} (session {session_id})")
            
            company_data_text = get_company_data(company_name)
            
            # Store the loaded data as a formatted text string
            loaded_data_store[session_id] = company_data_text
            
            log.info(f"Successfully loaded static data for {company_name} (session {session_id})")
            
            return {
                "status": "success",
                "message": f"Successfully loaded static data for {company_name}",
                "company_name": company_name,
                "session_id": session_id,
                "data_source": "static_constants"
            }
    
    except HTTPException:
        raise
    except Exception as e:
        log.exception(f"Error loading data for {company_name} (session {session_id})")
        return {
            "status": "failed",
            "message": f"Error loading data: {str(e)}",
            "company_name": company_name,
            "session_id": session_id
        }
    

@app.post("/promptbuild", response_model=PromptBuildResponse)
async def prompt_build(request: PromptBuildRequest):
    """
    Expand a user's simple prompt into a professional detailed prompt.
    This does NOT use template prompts - it just expands the user's text.
    """
    system_prompt = request.system_prompt or (
        "You are an expert at expanding brief prompts into detailed, professional prompts. "
        "Take the user's input and expand it into a comprehensive, well-structured prompt "
        "that maintains the original intent while adding professional detail and clarity."
    )
    expanded = await _call_claude(
        prompt=request.prompt,
        system_prompt=system_prompt,
        model=request.model,
        max_tokens=request.max_tokens,
        temperature=request.temperature,
    )
    return PromptBuildResponse(expanded_prompt=expanded)


@app.post("/promptbuildwithdata", response_model=PromptBuildResponse)
async def prompt_build_with_data(request: PromptBuildWithDataRequest):
    """
    Expand a user's simple prompt with additional data context.
    Data can come from:
    1. session_id: Uses data previously loaded via /dataloader endpoint
    2. data field: Direct data payload (backward compatibility)
    """
    system_prompt = request.system_prompt or (
        "You are an expert at expanding brief prompts with data context. "
        "Take the user's input and the provided data payload, then expand it into a comprehensive, "
        "well-structured prompt that incorporates relevant data insights while maintaining the original intent."
    )
    
    # Determine data source
    data_to_use = None
    
    if request.session_id:
        # Use data from loaded_data_store
        data_to_use = loaded_data_store.get(request.session_id)
        if data_to_use is None:
            log.warning(f"No data found for session_id {request.session_id}. Proceeding without data.")
            # Continue without data - expand prompt only
            expanded = await _call_claude(
                prompt=request.prompt,
                system_prompt=system_prompt,
                model=request.model,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
            )
            return PromptBuildResponse(expanded_prompt=expanded)
    elif request.data is not None:
        # Use direct data payload
        data_to_use = request.data
    else:
        # No data available - expand prompt only
        log.info("No data provided. Expanding prompt without data context.")
        expanded = await _call_claude(
            prompt=request.prompt,
            system_prompt=system_prompt,
            model=request.model,
            max_tokens=request.max_tokens,
            temperature=request.temperature,
        )
        return PromptBuildResponse(expanded_prompt=expanded)
    
    # Expand prompt with data
    combined_prompt = _format_prompt_with_data(request.prompt, data_to_use)
    expanded = await _call_claude(
        prompt=combined_prompt,
        system_prompt=system_prompt,
        model=request.model,
        max_tokens=request.max_tokens,
        temperature=request.temperature,
    )
    return PromptBuildResponse(expanded_prompt=expanded)




@app.post("/codegen-generic")
async def code_generate_generic(request: GenericCodeGenerateRequest):
    """
    Generate LaTeX code and compile to PDF using GENERIC report/presentation templates.
    Uses the expanded prompt from /promptbuild endpoint.
    """
    from prompts import generic_presentation_prompt, generic_report_prompt
    
    if request.kind == "presentation":
        template_prompt = generic_presentation_prompt(request.prompt_text, request.selected_pages)
    else:
        template_prompt = generic_report_prompt(request.prompt_text, request.selected_pages)
    
    # system_prompt = request.system_prompt or os.getenv("CODEGEN_SYSTEM_PROMPT")
    latex_code = await _call_claude(
        prompt=template_prompt,
        # system_prompt=system_prompt,
        model=request.model,
        max_tokens=request.max_tokens,
        temperature=request.temperature,
    )

    pdf_response = await convert_latex_to_pdf(LaTeXRequest(latex_content=latex_code))

    if request.return_latex:
        pdf_bytes = getattr(pdf_response, "body", None) or b""
        pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
        return JSONResponse(
            {
                "latex": latex_code,
                "pdf_base64": pdf_b64,
            }
        )

    headers = dict(pdf_response.headers)
    headers["X-Latex-Length"] = str(len(latex_code))
    return Response(
        content=getattr(pdf_response, "body", b""),
        media_type=pdf_response.media_type,
        headers=headers,
        status_code=pdf_response.status_code,
    )


@app.post("/codegen-company")
async def code_generate_company(request: CompanyCodeGenerateRequest):
    """
    Generate LaTeX code and compile to PDF using COMPANY-SPECIFIC report/presentation templates.
    Uses the expanded prompt from /promptbuild or /promptbuildwithdata endpoint.
    """
    from prompts import company_presentation_prompt, company_report_prompt
    
    if request.kind == "presentation":
        template_prompt = company_presentation_prompt(
            request.prompt_text, request.company_name, request.selected_pages
        )
    else:
        template_prompt = company_report_prompt(
            request.prompt_text, request.company_name, request.selected_pages
        )
    
    system_prompt = request.system_prompt or os.getenv("CODEGEN_SYSTEM_PROMPT")
    latex_code = await _call_claude(
        prompt=template_prompt,
        system_prompt=system_prompt,
        model=request.model,
        max_tokens=request.max_tokens,
        temperature=request.temperature,
    )

    pdf_response = await convert_latex_to_pdf(LaTeXRequest(latex_content=latex_code))

    if request.return_latex:
        pdf_bytes = getattr(pdf_response, "body", None) or b""
        pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
        return JSONResponse(
            {
                "latex": latex_code,
                "pdf_base64": pdf_b64,
            }
        )

    headers = dict(pdf_response.headers)
    headers["X-Latex-Length"] = str(len(latex_code))
    return Response(
        content=getattr(pdf_response, "body", b""),
        media_type=pdf_response.media_type,
        headers=headers,
        status_code=pdf_response.status_code,
    )
