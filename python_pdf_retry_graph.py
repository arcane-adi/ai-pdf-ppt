"""
LangGraph retry pipeline for PDF generation using ReportLab + Plotly.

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
import re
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
    num_pages: int              # Requested page/slide count
    news_query: str             # Short user-facing query for the external news agent
    # Parallel generation outputs
    content_json_raw: str       # Raw JSON string from Claude
    references_raw: str         # Raw references JSON from Claude
    strategy_raw: str           # Raw strategy JSON from Claude
    # External news agent (real-time web content + citations)
    external_news_section: dict # Ready-to-merge section dict, or {} on failure
    external_news_refs: list    # Real-URL references, or [] on failure
    # Post-merge
    merged_content: dict        # Parsed and merged content dictionary
    # Rendering
    pdf_bytes: bytes
    pptx_bytes: bytes           # Used when output_type == "presentation"
    charts_generated: int
    actual_pages: int           # Actual page/slide count after render
    # Retry tracking
    attempt: int
    max_attempts: int
    error_type: str             # "none" | "json_parse" | "render_error" | "page_count"
    error_details: str
    status: str                 # "pending" | "success" | "failed"


# ══════════════════════════════════════════════════════════════════════════════
# Graph nodes
# ══════════════════════════════════════════════════════════════════════════════

async def fan_out_node(state: PythonPDFPipelineState) -> dict:
    """Launch parallel tasks: content JSON, references, strategy, and real-time
    external news (with live citations)."""
    from marketintel_endpoints import _call_claude
    from external_news_client import build_news_section

    attempt = state["attempt"]
    log.info("[Python PDF · Attempt %d] Fan-out → 4 parallel generations …", attempt)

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
        max_tokens=8000,
        temperature=0.4,
    )

    # ── 4. External news agent (real-time web content + live citations) ───
    # This hits a 3rd-party API that can be slow or occasionally down.
    # build_news_section() never raises — it returns (None, []) on failure
    # so the rest of the pipeline continues with Claude-only content.
    news_query = state.get("news_query") or state.get("original_prompt") or ""
    news_task = build_news_section(news_query)

    # ── Run all four concurrently ─────────────────────────────────────────
    # Match the per-call timeout in _call_claude (which now retries
    # transient errors internally), then add headroom for the gather.
    individual_timeout = min(max(120.0, state["max_tokens"] * 0.045), 900.0)
    # Each _call_claude may retry up to 3 times with backoff (max ~30s each),
    # so give the gather enough headroom on top of the per-call timeout.
    gather_timeout = individual_timeout + 180.0

    try:
        content_raw, refs_raw, strategy_raw, news_result = await asyncio.wait_for(
            asyncio.gather(content_task, ref_task, strategy_task, news_task),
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

    # Unpack news result (section, references)
    news_section, news_refs = news_result if news_result else (None, [])

    log.info(
        "[Python PDF · Attempt %d] Fan-out complete — "
        "Content %d chars | Refs %d chars | Strategy %d chars | "
        "News section: %s (%d refs)",
        attempt, len(content_raw), len(refs_raw), len(strategy_raw),
        "yes" if news_section else "no", len(news_refs),
    )

    return {
        "content_json_raw": content_raw,
        "references_raw": refs_raw,
        "strategy_raw": strategy_raw,
        "external_news_section": news_section or {},
        "external_news_refs": news_refs or [],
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

    # ── Inject external news section (real-time web content) ──────────────
    # Placed up front — right after the Executive Summary / Overview so
    # readers get the latest reporting before the Claude-synthesised analysis.
    news_section = state.get("external_news_section") or {}
    if news_section and news_section.get("content"):
        sections = content.get("sections", [])
        # Find the first section that is NOT executive-summary/overview/intro
        _head_titles = ("executive summary", "overview", "introduction")
        insert_at = 0
        for idx, sec in enumerate(sections):
            title_lc = (sec.get("title") or "").strip().lower()
            if any(h in title_lc for h in _head_titles):
                insert_at = idx + 1
            else:
                break
        sections.insert(insert_at, news_section)
        content["sections"] = sections
        log.info(
            "[Python PDF] Injected external news section '%s' at position %d "
            "(%d blocks)",
            news_section.get("title", "?"), insert_at,
            len(news_section.get("content", [])),
        )

    # ── Merge external news references (real URLs) ───────────────────────
    # Put external-news refs FIRST so they survive page-trimming (which
    # truncates from the tail).  These carry real clickable URLs while
    # Claude-generated refs are typically synthetic.
    news_refs = state.get("external_news_refs") or []
    if news_refs:
        existing_refs = content.get("references", [])
        existing_keys = {r.get("key") for r in existing_refs}
        new_refs = [r for r in news_refs if r.get("key") not in existing_keys]
        content["references"] = new_refs + existing_refs
        log.info(
            "[Python PDF] Merged %d external-news references with real URLs "
            "(total: %d)",
            len(new_refs), len(content["references"]),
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
    metadata.setdefault("font_file", "BoschSansRegular.ttf")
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
    # ── Check strategy section exists ────────────────────────────────────────
    strategy_found = any(
        any(p.search(sec.get("title", "")) for p in [
            re.compile(r"strategic", re.I),
            re.compile(r"5W1H", re.I),
            re.compile(r"first.?principles?", re.I),
            re.compile(r"who.*what.*when|when.*where.*why", re.I),
        ])
        for sec in sections
    )
    if not strategy_found:
        log.warning(
            "[Python PDF · Attempt %d] No strategy section found — "
            "will retry to get strategic recommendations",
            state["attempt"],
        )
        return {
            "merged_content": content,
            "error_type": "strategy_missing",
            "error_details": (
                "Strategic Recommendations / 5W1H section is missing. "
                "The strategy generation call may have failed."
            ),
            "status": "pending",
        }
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
    """Render merged content into PDF / PPTX.

    **Page-count overflow is handled entirely inside this node** via an
    instant programmatic trim → re-render loop (up to 5 passes).
    This avoids expensive Claude re-generation calls — Claude retries are
    reserved for JSON-parse and render errors only.

    After 5 trim passes the result is accepted regardless of page count
    (graceful degradation is always better than a 500 error).
    """
    import copy
    from reportlab_pdf_generator import (
        process_content_to_pdf,
        trim_content_for_pages,
    )

    attempt = state["attempt"]
    content = state.get("merged_content", {})
    output_type = state["output_type"]
    num_pages = state.get("num_pages", 10)
    max_allowed = (num_pages + 6) if output_type == "presentation" else (num_pages + 3)

    if not content or state.get("error_type") not in ("none", ""):
        return {
            "status": "pending",
            "error_type": state.get("error_type", "json_parse"),
            "error_details": state.get("error_details", "No content to render"),
        }

    log.info("[Python PDF · Attempt %d] Rendering %s …", attempt, output_type)

    try:
        # ── Presentations → PPTX ─────────────────────────────────────
        if output_type == "presentation":
            from reportlab_pdf_generator import build_presentation_pptx

            work_dir = tempfile.mkdtemp(prefix="pptx_")
            try:
                pptx_bytes, charts_generated, slide_count = (
                    build_presentation_pptx(content, work_dir,
                                            target_slides=num_pages)
                )
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)

            if not pptx_bytes:
                return {
                    "error_type": "render_error",
                    "error_details": "PPTX generation produced empty output",
                    "status": "pending",
                }

            # Trim slides if needed (single pass, then accept)
            if slide_count > max_allowed:
                log.warning(
                    "[Python PDF · Attempt %d] Slide count %d > limit %d "
                    "— trimming sections",
                    attempt, slide_count, max_allowed,
                )
                trimmed = trim_content_for_pages(
                    content, num_pages, slide_count, pass_num=3,
                )
                work_dir2 = tempfile.mkdtemp(prefix="pptx_trim_")
                try:
                    pptx_bytes, charts_generated, slide_count = (
                        build_presentation_pptx(trimmed, work_dir2,
                                                target_slides=num_pages)
                    )
                finally:
                    shutil.rmtree(work_dir2, ignore_errors=True)

            log.info(
                "[Python PDF · Attempt %d] ✅ PPTX rendered "
                "(%d bytes, %d slides, %d charts)",
                attempt, len(pptx_bytes), slide_count, charts_generated,
            )
            return {
                "pptx_bytes": pptx_bytes,
                "pdf_bytes": b"",
                "charts_generated": charts_generated,
                "actual_pages": slide_count,
                "error_type": "none",
                "error_details": "",
                "status": "success",
            }

        # ── Reports → PDF ────────────────────────────────────────────
        pdf_bytes, charts_generated, actual_pages = process_content_to_pdf(
            content, output_type, target_pages=num_pages,
        )

        if not pdf_bytes:
            return {
                "error_type": "render_error",
                "error_details": "ReportLab produced empty PDF",
                "status": "pending",
            }

        # ── Instant trim → re-render loop (NO Claude calls) ──────────
        if actual_pages > max_allowed:
            original_pages = actual_pages
            log.warning(
                "[Python PDF · Attempt %d] Page count %d > limit %d — "
                "starting programmatic trim loop …",
                attempt, actual_pages, max_allowed,
            )
            for trim_pass in range(1, 6):
                trimmed = trim_content_for_pages(
                    content, num_pages, actual_pages, trim_pass,
                )
                pdf_bytes, charts_generated, actual_pages = (
                    process_content_to_pdf(
                        trimmed, output_type, target_pages=num_pages,
                    )
                )
                log.info(
                    "[Python PDF · Attempt %d · Trim %d] %d → %d pages "
                    "(target ≤%d)",
                    attempt, trim_pass, original_pages, actual_pages,
                    max_allowed,
                )
                if actual_pages <= max_allowed:
                    break
                # Stop trimming if we've already dropped below target
                min_acceptable = max(num_pages - 3, int(num_pages * 0.7))
                if actual_pages <= min_acceptable:
                    log.warning(
                        "[Python PDF · Attempt %d · Trim %d] Dropped to "
                        "%d pages (floor %d) — stopping trim",
                        attempt, trim_pass, actual_pages, min_acceptable,
                    )
                    break

            # After 5 passes, accept whatever we have.
            # Graceful degradation > 500 error.
            if actual_pages > max_allowed:
                log.warning(
                    "[Python PDF · Attempt %d] After 5 trim passes still "
                    "%d pages (limit %d) — accepting gracefully",
                    attempt, actual_pages, max_allowed,
                )

        log.info(
            "[Python PDF · Attempt %d] ✅ PDF rendered "
            "(%d bytes, %d pages, %d charts)",
            attempt, len(pdf_bytes), actual_pages, charts_generated,
        )

        return {
            "pdf_bytes": pdf_bytes,
            "charts_generated": charts_generated,
            "actual_pages": actual_pages,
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

    - json_parse  → ask Claude to fix the broken JSON
    - render_error → ask Claude to simplify the content structure
    - page_count  → should never reach here (handled in render_node),
                     but as a safety net just bump the attempt counter
                     and let render_node's trim loop handle it.
    """
    from marketintel_endpoints import _call_claude

    attempt = state["attempt"] + 1
    error_type = state.get("error_type", "unknown")
    error_details = state.get("error_details", "Unknown error")
    num_pages = state.get("num_pages", 10)

    log.info(
        "[Python PDF · Attempt %d] Retrying — fixing %s …",
        attempt, error_type,
    )

    if error_type == "strategy_missing":
        # Strategy section is missing but main content is fine.
        # Only re-fetch strategy — preserve the good content_json_raw.
        from python_pdf_prompts import python_strategy_prompt
        strategy_prompt_text = python_strategy_prompt(state["original_prompt"])

        log.info(
            "[Python PDF · Attempt %d] Re-fetching strategy only (preserving %d-char content)",
            attempt, len(state.get("content_json_raw", "")),
        )

        new_strategy = await _call_claude(
            prompt=strategy_prompt_text,
            system_prompt=(
                "You are a strategy consultant. Output ONLY a valid JSON array of content "
                "blocks (headings, paragraphs, bullet_lists, tables, key_insights). "
                "No markdown fences, no commentary — pure JSON. "
                "Ensure the JSON array is COMPLETE — the last character must be ]."
            ),
            max_tokens=8000,
            temperature=0.4,
        )

        return {
            "strategy_raw": new_strategy,
            "attempt": attempt,
            "error_type": "none",
            "error_details": "",
            "status": "pending",
        }

    elif error_type == "json_parse":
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
            "- MUST include a 'Strategic Recommendations' section with 5W1H analysis\n"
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

    elif error_type == "page_count":
        # Page count is now handled inside render_node via trim loop.
        # This branch should never fire, but if it does just bump the
        # attempt so the pipeline can re-render (render_node will trim).
        log.warning(
            "[Python PDF · Attempt %d] page_count reached retry_node "
            "(should not happen) — passing through to re-render",
            attempt,
        )
        return {
            "attempt": attempt,
            "error_type": "none",
            "error_details": "",
            "status": "pending",
        }

    else:
        # Render error — ask Claude to regenerate simpler content
        fix_prompt = (
            "The following content caused a rendering error. "
            "Regenerate the content with simpler structure.\n\n"
            f"=== ERROR ===\n{error_details[:2000]}\n\n"
            f"ORIGINAL REQUEST:\n{state['original_prompt'][:2000]}\n\n"
            f"TARGET: {num_pages} pages/slides.\n"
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
