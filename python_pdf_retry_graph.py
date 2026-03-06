"""
LangGraph retry pipeline for Python (ReportLab) PDF generation.

Same architecture as latex_retry_graph.py but:
  - Claude generates structured JSON instead of LaTeX
  - PDF is rendered with ReportLab instead of lualatex
  - Charts are generated with Plotly instead of matplotlib/tikz

Three parallel generation tasks run inside a single fan-out node:
  1. JSON document content  — structured report/presentation content
  2. References JSON        — array of reference objects
  3. Strategy 5W1H JSON     — array of content blocks for strategic analysis

After all three complete, a **merge** node:
  • Injects the strategy section as a new section before references
  • Merges references into the content JSON

Then: validate → render (ReportLab) → evaluate → retry loop.

Graph topology:

  fan_out ──► merge ─► validate ─► render ─► evaluate
    (3 parallel Claude calls)                    │
                                    ┌────────────┼──────────┐
                                    ▼            ▼          ▼
                               (success)      retry      mark_failed
                                 END            │          END
                                                └──► validate
                                                       │
                                                 (loops back)

  Max 3 attempts before the pipeline gives up.
"""

import asyncio
import json
import logging
import os
import shutil
import tempfile
from typing import TypedDict

from langgraph.graph import END, StateGraph

log = logging.getLogger("market-intelligence-backend")


# ══════════════════════════════════════════════════════════════════════════════
# State schema
# ══════════════════════════════════════════════════════════════════════════════

class PythonPDFPipelineState(TypedDict):
    # Inputs (set once by the caller)
    original_prompt: str
    system_prompt: str
    max_tokens: int
    temperature: float
    output_type: str            # "report" | "presentation"
    # Parallel generation outputs
    content_json_raw: str       # Raw JSON string from Claude
    references_raw: str         # Raw references JSON from Claude
    strategy_raw: str           # Raw strategy JSON from Claude
    # Post-merge
    merged_content: dict        # Parsed and merged content dictionary
    # Rendering
    pdf_bytes: bytes
    charts_generated: int
    # Retry tracking
    attempt: int
    max_attempts: int
    error_type: str             # "none" | "json_parse" | "render_error"
    error_details: str
    status: str                 # "pending" | "success" | "failed"


# ══════════════════════════════════════════════════════════════════════════════
# Graph nodes
# ══════════════════════════════════════════════════════════════════════════════

async def fan_out_node(state: PythonPDFPipelineState) -> dict:
    """Launch three Claude calls in parallel: content JSON, references, strategy."""
    from marketintel_endpoints import _call_claude

    attempt = state["attempt"]
    log.info("[Python PDF · Attempt %d] Fan-out → 3 parallel generations …", attempt)

    # ── 1. Main content JSON ──────────────────────────────────────────────
    content_task = _call_claude(
        prompt=state["original_prompt"],
        system_prompt=state["system_prompt"],
        max_tokens=state["max_tokens"],
        temperature=state["temperature"],
    )

    # ── 2. References JSON ────────────────────────────────────────────────
    from python_pdf_prompts import python_references_prompt
    ref_prompt = python_references_prompt(state["original_prompt"])
    
    ref_task = _call_claude(
        prompt=ref_prompt,
        system_prompt=(
            "You are a research librarian. Output ONLY a valid JSON array of references. "
            "No markdown fences, no commentary — pure JSON. "
            "Ensure the JSON is COMPLETE — every bracket must be closed."
        ),
        max_tokens=3000,
        temperature=0.3,
    )

    # ── 3. Strategy 5W1H JSON ────────────────────────────────────────────
    from python_pdf_prompts import python_strategy_prompt
    strategy_prompt_text = python_strategy_prompt(state["original_prompt"])
    
    strategy_task = _call_claude(
        prompt=strategy_prompt_text,
        system_prompt=(
            "You are a strategy consultant. Output ONLY a valid JSON array of content "
            "blocks (headings, paragraphs, bullet_lists, tables, key_insights). "
            "No markdown fences, no commentary — pure JSON. "
            "Ensure the JSON array is COMPLETE — the last character must be ]."
        ),
        max_tokens=5000,
        temperature=0.4,
    )

    # ── Run all three concurrently ────────────────────────────────────────
    individual_timeout = min(max(120.0, state["max_tokens"] * 0.04), 480.0)
    gather_timeout = individual_timeout + 60.0

    try:
        content_raw, refs_raw, strategy_raw = await asyncio.wait_for(
            asyncio.gather(content_task, ref_task, strategy_task),
            timeout=gather_timeout,
        )
    except asyncio.TimeoutError:
        log.error(
            "[Python PDF · Attempt %d] Fan-out timed out after %.0fs",
            attempt, gather_timeout,
        )
        raise RuntimeError(
            f"Fan-out timed out after {gather_timeout:.0f}s — "
            "one or more Claude API calls did not respond in time"
        )

    log.info(
        "[Python PDF · Attempt %d] Fan-out complete — "
        "Content %d chars | Refs %d chars | Strategy %d chars",
        attempt, len(content_raw), len(refs_raw), len(strategy_raw),
    )

    return {
        "content_json_raw": content_raw,
        "references_raw": refs_raw,
        "strategy_raw": strategy_raw,
    }


# ── Merge node ────────────────────────────────────────────────────────────────

async def merge_node(state: PythonPDFPipelineState) -> dict:
    """
    Parse and merge the three parallel outputs into a single content dict.

    - Parse main content JSON
    - Parse references JSON → inject into content["references"]
    - Parse strategy JSON → add as "Strategic Recommendations" section
    - Reorder sections so the final order is:
          [main content] → [strategic recommendations] → [conclusion]
      References live in a separate key and are rendered at the very end.
    """
    from reportlab_pdf_generator import (
        parse_content_json,
        parse_references_json,
        parse_strategy_json,
        reorder_sections,
    )

    attempt = state["attempt"]
    log.info("[Python PDF · Attempt %d] Merging content …", attempt)

    # ── Parse main content ────────────────────────────────────────────────
    try:
        content = parse_content_json(state["content_json_raw"])
    except ValueError as e:
        log.error("[Python PDF · Attempt %d] JSON parse failed: %s", attempt, e)
        return {
            "merged_content": {},
            "error_type": "json_parse",
            "error_details": str(e),
            "status": "pending",
        }

    # ── Parse references ──────────────────────────────────────────────────
    refs_raw = state.get("references_raw", "") or ""
    if refs_raw:
        parsed_refs = parse_references_json(refs_raw)
        if parsed_refs:
            existing_refs = content.get("references", [])
            existing_keys = {r.get("key") for r in existing_refs}
            for ref in parsed_refs:
                if ref.get("key") not in existing_keys:
                    existing_refs.append(ref)
            content["references"] = existing_refs
            log.info(
                "[Python PDF] Merged %d references (total: %d)",
                len(parsed_refs), len(existing_refs),
            )

    # ── Parse strategy ────────────────────────────────────────────────────
    strategy_raw = state.get("strategy_raw", "") or ""
    if strategy_raw:
        strategy_blocks = parse_strategy_json(strategy_raw)
        if strategy_blocks:
            strategy_section = {
                "title": "Strategic Recommendations",
                "content": strategy_blocks,
            }
            sections = content.get("sections", [])
            sections.append(strategy_section)
            content["sections"] = sections
            log.info(
                "[Python PDF] Injected strategy section (%d blocks)",
                len(strategy_blocks),
            )

    # ── Reorder: main → strategy → conclusion ─────────────────────────────
    if content.get("sections"):
        content["sections"] = reorder_sections(content["sections"])
        log.info(
            "[Python PDF] Section order after reorder: %s",
            [s.get("title", "?") for s in content["sections"]],
        )

    log.info(
        "[Python PDF · Attempt %d] Merge complete — %d sections, %d references",
        attempt,
        len(content.get("sections", [])),
        len(content.get("references", [])),
    )

    return {"merged_content": content}


# ── Validate node ─────────────────────────────────────────────────────────────

def _looks_like_raw_json(text: str) -> bool:
    """Detect if a paragraph's text is actually raw JSON array/object."""
    stripped = text.strip()
    if not stripped:
        return False
    # Check if it starts with JSON structural chars and is long
    if len(stripped) > 200 and stripped[0] in ('{', '['):
        return True
    # Check for JSON-like patterns: "type":, "text":, etc.
    if len(stripped) > 200 and '"type"' in stripped and '"text"' in stripped:
        return True
    return False


async def validate_node(state: PythonPDFPipelineState) -> dict:
    """Validate the merged content structure.
    
    Checks for:
    - Empty content / missing sections
    - Missing metadata defaults
    - Raw JSON text dumped as paragraph content (strategy parse failure)
    """
    content = state.get("merged_content", {})

    if not content:
        return {
            "error_type": "json_parse",
            "error_details": "Empty content after merge",
            "status": "pending",
        }

    sections = content.get("sections", [])
    if not sections:
        return {
            "error_type": "json_parse",
            "error_details": "No sections found in content",
            "status": "pending",
        }

    # Ensure metadata exists with defaults
    metadata = content.setdefault("metadata", {})
    metadata.setdefault("title", "Market Research Report")
    metadata.setdefault("author", "Market Research Team")
    metadata.setdefault("logo_file", "bgsw_logo.png")
    metadata.setdefault("font_file", "bgsw_font.ttf")
    metadata.setdefault("footer_left", "BGSW/BDO")

    # ── Detect raw JSON dumped as paragraph text ─────────────────────────
    # If strategy or references parsing failed, their raw text may have been
    # injected as a paragraph.  Detect this and attempt inline re-parse.
    import json as _json
    from reportlab_pdf_generator import _repair_truncated_json

    raw_json_found = False
    for section in sections:
        repaired_blocks = []
        for block in section.get("content", []):
            if (
                block.get("type") == "paragraph"
                and _looks_like_raw_json(block.get("text", ""))
            ):
                raw_text = block["text"].strip()
                log.warning(
                    "[Python PDF] Detected raw JSON in section '%s' — attempting inline re-parse",
                    section.get("title", "?"),
                )
                # Try to parse the raw JSON text as content blocks
                try:
                    parsed_blocks = _json.loads(raw_text)
                    if isinstance(parsed_blocks, list) and parsed_blocks:
                        repaired_blocks.extend(parsed_blocks)
                        log.info("[Python PDF] Inline re-parse recovered %d blocks", len(parsed_blocks))
                        continue
                except _json.JSONDecodeError:
                    # Try repair
                    repaired_text = _repair_truncated_json(raw_text)
                    if repaired_text:
                        try:
                            parsed_blocks = _json.loads(repaired_text)
                            if isinstance(parsed_blocks, list) and parsed_blocks:
                                repaired_blocks.extend(parsed_blocks)
                                log.info("[Python PDF] Inline repair recovered %d blocks", len(parsed_blocks))
                                continue
                        except _json.JSONDecodeError:
                            pass

                # Could not re-parse — flag for retry
                raw_json_found = True
                log.error(
                    "[Python PDF] Raw JSON could not be re-parsed in section '%s'",
                    section.get("title", "?"),
                )
                repaired_blocks.append(block)
            else:
                repaired_blocks.append(block)
        section["content"] = repaired_blocks

    if raw_json_found:
        return {
            "merged_content": content,
            "error_type": "json_parse",
            "error_details": (
                "Strategy or references section contains raw JSON text that "
                "could not be parsed. Regeneration needed."
            ),
            "status": "pending",
        }

    # Validate each section has content
    for i, section in enumerate(sections):
        if not section.get("title"):
            section["title"] = f"Section {i + 1}"
        if not section.get("content"):
            section["content"] = [
                {"type": "paragraph", "text": "Content not available."}
            ]

    # ── Check references exist ────────────────────────────────────────────
    refs = content.get("references", [])
    if not refs:
        log.warning("[Python PDF] No references found after merge")

    log.info(
        "[Python PDF · Attempt %d] Validation passed — %d sections, %d refs",
        state["attempt"], len(sections), len(refs),
    )

    return {
        "merged_content": content,
        "error_type": "none",
        "error_details": "",
    }


# ── Render node ───────────────────────────────────────────────────────────────

async def render_node(state: PythonPDFPipelineState) -> dict:
    """Render the merged content into PDF using ReportLab."""
    from reportlab_pdf_generator import process_content_to_pdf

    attempt = state["attempt"]
    content = state.get("merged_content", {})

    if not content or state.get("error_type") not in ("none", ""):
        return {
            "status": "pending",
            "error_type": state.get("error_type", "json_parse"),
            "error_details": state.get("error_details", "No content to render"),
        }

    log.info("[Python PDF · Attempt %d] Rendering PDF with ReportLab …", attempt)

    try:
        pdf_bytes, charts_generated = process_content_to_pdf(
            content, state["output_type"]
        )

        if not pdf_bytes:
            return {
                "error_type": "render_error",
                "error_details": "ReportLab produced empty PDF",
                "status": "pending",
            }

        log.info(
            "[Python PDF · Attempt %d] ✅ PDF rendered (%d bytes, %d charts)",
            attempt, len(pdf_bytes), charts_generated,
        )

        return {
            "pdf_bytes": pdf_bytes,
            "charts_generated": charts_generated,
            "error_type": "none",
            "error_details": "",
            "status": "success",
        }

    except Exception as exc:
        error_msg = str(exc)
        log.error(
            "[Python PDF · Attempt %d] ❌ Render failed: %s",
            attempt, error_msg[:500],
        )
        return {
            "error_type": "render_error",
            "error_details": error_msg,
            "status": "pending",
        }


# ── Routing logic ─────────────────────────────────────────────────────────────

def evaluate_edge(state: PythonPDFPipelineState) -> str:
    """Route after rendering: success → END, else → retry or fail."""
    if state["status"] == "success":
        return "success"

    if state["attempt"] >= state["max_attempts"]:
        log.error(
            "[Python PDF] Max attempts (%d) reached — giving up.",
            state["max_attempts"],
        )
        return "failed"

    return "retry"


# ── Retry node ────────────────────────────────────────────────────────────────

async def retry_node(state: PythonPDFPipelineState) -> dict:
    """
    Re-prompt Claude to fix the JSON content based on the error.
    
    For json_parse errors: ask Claude to regenerate valid JSON.
    For render_error: ask Claude to simplify the content structure.
    """
    from marketintel_endpoints import _call_claude

    attempt = state["attempt"] + 1
    error_type = state.get("error_type", "unknown")
    error_details = state.get("error_details", "Unknown error")

    log.info(
        "[Python PDF · Attempt %d] Retrying — fixing %s …",
        attempt, error_type,
    )

    if error_type == "json_parse":
        # JSON was invalid — ask Claude to fix it
        raw_content = state.get("content_json_raw", "")
        fix_prompt = (
            "The following JSON content was INVALID and could not be parsed. "
            "Fix ALL JSON syntax errors and return the COMPLETE corrected JSON.\n\n"
            f"=== ERROR ===\n{error_details}\n\n"
            f"=== BROKEN JSON (to fix) ===\n{raw_content[:4000]}\n\n"
            "FIX REQUIREMENTS:\n"
            "- Fix all JSON syntax errors (missing commas, brackets, quotes)\n"
            "- Ensure all strings are properly escaped\n"
            "- Maintain the same content structure with metadata, sections, references\n"
            "- Return ONLY valid JSON — no markdown fences, no explanations\n"
            "- The output must be parseable by json.loads()"
        )

        # Give retry 25% more tokens to avoid hitting the same limit again
        retry_tokens = min(int(state["max_tokens"] * 1.25), 32000)
        fixed = await _call_claude(
            prompt=fix_prompt,
            system_prompt=(
                "You are a JSON formatting expert. Return ONLY the corrected JSON "
                "document. No explanations, no markdown fences — pure JSON. "
                "Ensure the JSON is COMPLETE — every brace and bracket must be closed."
            ),
            max_tokens=retry_tokens,
            temperature=0.1,
        )

        return {
            "content_json_raw": fixed,
            "attempt": attempt,
            "error_type": "none",
            "error_details": "",
            "status": "pending",
        }

    else:
        # Render error — ask Claude to regenerate simpler content
        fix_prompt = (
            "The following content caused a PDF rendering error. "
            "Regenerate the content with simpler structure.\n\n"
            f"=== ERROR ===\n{error_details[:2000]}\n\n"
            f"ORIGINAL REQUEST:\n{state['original_prompt'][:2000]}\n\n"
            "SIMPLIFICATION REQUIREMENTS:\n"
            "- Use shorter text in paragraphs\n"
            "- Simpler tables (max 5 columns, max 10 rows)\n"
            "- Fewer charts (max 3)\n"
            "- Ensure all chart data has matching labels and values\n"
            "- All strings must be plain text (no special characters)\n"
            "- Return ONLY valid JSON — no markdown fences, no explanations"
        )

        fixed = await _call_claude(
            prompt=fix_prompt,
            system_prompt=state["system_prompt"],
            max_tokens=state["max_tokens"],
            temperature=0.2,
        )

        return {
            "content_json_raw": fixed,
            "attempt": attempt,
            "error_type": "none",
            "error_details": "",
            "status": "pending",
        }


async def mark_failed_node(state: PythonPDFPipelineState) -> dict:
    """Terminal node — marks the pipeline as failed."""
    return {"status": "failed"}


# ══════════════════════════════════════════════════════════════════════════════
# Build & compile the graph
# ══════════════════════════════════════════════════════════════════════════════

def build_python_pdf_retry_graph():
    """
    Construct and compile the LangGraph state machine for Python PDF generation.

    fan_out → merge → validate → render → evaluate
                                            ├─► END (success)
                                            ├─► retry → merge → validate → render
                                            └─► mark_failed → END
    """
    g = StateGraph(PythonPDFPipelineState)

    g.add_node("fan_out", fan_out_node)
    g.add_node("merge", merge_node)
    g.add_node("validate", validate_node)
    g.add_node("render", render_node)
    g.add_node("retry", retry_node)
    g.add_node("mark_failed", mark_failed_node)

    g.set_entry_point("fan_out")

    g.add_edge("fan_out", "merge")
    g.add_edge("merge", "validate")
    g.add_edge("validate", "render")

    g.add_conditional_edges(
        "render",
        evaluate_edge,
        {
            "success": END,
            "retry": "retry",
            "failed": "mark_failed",
        },
    )

    # After retry, go back through merge → validate → render
    g.add_edge("retry", "merge")
    g.add_edge("mark_failed", END)

    return g.compile()


# Pre-compiled singleton — safe for concurrent requests (state is per-invocation)
python_pdf_pipeline = build_python_pdf_retry_graph()
