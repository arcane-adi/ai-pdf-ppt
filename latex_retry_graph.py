"""
LangGraph retry pipeline for LaTeX code generation and compilation.

Handles two failure modes:
  1. Truncated output (half code) → sends last 20 lines + original query
     to Claude asking it to complete the document.
  2. Syntax / compilation error → sends full code + error log to Claude
     asking it to fix all errors.

Graph topology:

  generate ─► sanitize ─► compile ─► evaluate
                                       │
                          ┌─────────────┼─────────────┐
                          ▼             ▼             ▼
                     (success)   retry_incomplete  retry_syntax
                        END           │               │
                                      └──► sanitize ◄─┘
                                             │
                                       (loops back)

  Max 3 attempts before the pipeline gives up.
"""

import logging
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from typing import TypedDict

from langgraph.graph import END, StateGraph

log = logging.getLogger("market-intelligence-backend")


# ── State schema ──────────────────────────────────────────────────────────────

class LaTeXPipelineState(TypedDict):
    # Inputs (set once by the caller)
    original_prompt: str
    system_prompt: str
    max_tokens: int
    temperature: float
    # Processing
    latex_code: str
    sanitized_latex: str
    pdf_bytes: bytes
    charts_generated: int
    # Retry tracking
    attempt: int
    max_attempts: int
    was_truncated: bool
    error_type: str        # "none" | "incomplete" | "syntax_error"
    error_details: str
    status: str            # "pending" | "success" | "failed"
    generated_at: str
    generated_monotonic: float


# ── Graph nodes ───────────────────────────────────────────────────────────────

async def generate_node(state: LaTeXPipelineState) -> dict:
    """First-time LaTeX generation via Claude."""
    from marketintel_endpoints import _call_claude

    attempt = state["attempt"]
    log.info("[LaTeX Graph · Attempt %d] Generating LaTeX code …", attempt)

    latex_code = await _call_claude(
        prompt=state["original_prompt"],
        system_prompt=state["system_prompt"],
        max_tokens=state["max_tokens"],
        temperature=state["temperature"],
    )

    generated_at = datetime.now(timezone.utc)
    generated_monotonic = time.monotonic()
    log.info(
        "[LaTeX Graph · Attempt %d] Claude generation completed at %s sending code for compilation",
        attempt,
        generated_at.isoformat(),
    )

    was_truncated = "\\end{document}" not in latex_code
    if was_truncated:
        log.warning(
            "[LaTeX Graph · Attempt %d] Output truncated (missing \\end{document})",
            attempt,
        )

    return {
        "latex_code": latex_code,
        "was_truncated": was_truncated,
        "generated_at": generated_at.isoformat(),
        "generated_monotonic": generated_monotonic,
    }


async def sanitize_node(state: LaTeXPipelineState) -> dict:
    """Run the comprehensive LaTeX sanitizer."""
    from marketintel_endpoints import _sanitize_latex

    sanitized = _sanitize_latex(state["latex_code"])
    log.info("[LaTeX Graph] Sanitized LaTeX (%d chars)", len(sanitized))
    return {"sanitized_latex": sanitized}


async def compile_node(state: LaTeXPipelineState) -> dict:
    """Process charts / logos / fonts, then compile to PDF with lualatex."""
    import lualatex_compiler

    work_dir = tempfile.mkdtemp()
    log.info(
        "[LaTeX Graph · Attempt %d] Compiling in %s",
        state["attempt"],
        work_dir,
    )

    try:
        modified_latex, charts = lualatex_compiler.process_latex(
            state["sanitized_latex"], work_dir
        )

        output_pdf = os.path.join(work_dir, "output.pdf")
        lualatex_compiler.compile_latex_to_pdf(modified_latex, output_pdf, work_dir)

        with open(output_pdf, "rb") as f:
            pdf_bytes = f.read()

        log.info(
            "[LaTeX Graph · Attempt %d] ✅ PDF compiled (%d bytes, %d charts)",
            state["attempt"],
            len(pdf_bytes),
            charts,
        )
        generated_monotonic = state.get("generated_monotonic")
        if generated_monotonic is not None:
            duration_seconds = time.monotonic() - generated_monotonic
            log.info(
                "[LaTeX Graph · Attempt %d] Time after Claude LaTeX code generation to PDF success: %.3fs",
                state["attempt"],
                duration_seconds,
            )
        return {
            "pdf_bytes": pdf_bytes,
            "charts_generated": charts,
            "error_type": "none",
            "error_details": "",
            "status": "success",
        }

    except Exception as exc:
        error_msg = str(exc)
        log.error(
            "[LaTeX Graph · Attempt %d] ❌ Compilation failed: %s",
            state["attempt"],
            error_msg[:300],
        )
        return {
            "error_type": "syntax_error",
            "error_details": error_msg,
            "status": "pending",
        }

    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# ── Routing logic ─────────────────────────────────────────────────────────────

def evaluate_edge(state: LaTeXPipelineState) -> str:
    """Route after compilation: success → END, else → retry or fail."""
    if state["status"] == "success":
        return "success"

    if state["attempt"] >= state["max_attempts"]:
        log.error(
            "[LaTeX Graph] Max attempts (%d) reached — giving up.",
            state["max_attempts"],
        )
        return "failed"

    # Choose retry strategy based on whether output was truncated
    if state["was_truncated"]:
        return "retry_incomplete"

    return "retry_syntax"


# ── Retry nodes ───────────────────────────────────────────────────────────────

async def retry_incomplete_node(state: LaTeXPipelineState) -> dict:
    """Re-prompt Claude with the last 20 lines to complete truncated output."""
    from marketintel_endpoints import _call_claude

    attempt = state["attempt"] + 1
    log.info(
        "[LaTeX Graph · Attempt %d] Retrying — completing truncated output …",
        attempt,
    )

    lines = state["latex_code"].strip().split("\n")
    last_20 = "\n".join(lines[-20:])

    completion_prompt = (
        "The following LaTeX document generation was TRUNCATED and is INCOMPLETE.\n\n"
        "Here are the LAST 20 LINES of the generated code:\n"
        "```latex\n"
        f"{last_20}\n"
        "```\n\n"
        "ORIGINAL REQUEST:\n"
        f"{state['original_prompt']}\n\n"
        "INSTRUCTIONS:\n"
        "- Continue the LaTeX code from EXACTLY where it was cut off above\n"
        "- Complete all remaining sections concisely\n"
        "- Close all open environments properly\n"
        "- MUST end with \\end{document}\n"
        "- Do NOT repeat the preamble or \\begin{document} — only output the CONTINUATION\n"
        "- Be concise — wrap up remaining content quickly and close the document"
    )

    sys_prompt = (
        "You are an expert LuaLaTeX developer completing a truncated document. "
        "Output ONLY the remaining LaTeX code to append. No markdown fences. "
        "Must end with \\end{document}."
    )

    completion = await _call_claude(
        prompt=completion_prompt,
        system_prompt=sys_prompt,
        max_tokens=state["max_tokens"] // 2,
        temperature=0.2,
    )

    # If Claude regenerated the whole document instead of continuing, use it as-is
    if "\\documentclass" in completion:
        merged = completion
    else:
        merged = state["latex_code"].rstrip() + "\n" + completion.strip()

    was_truncated = "\\end{document}" not in merged
    return {"latex_code": merged, "attempt": attempt, "was_truncated": was_truncated}


async def retry_syntax_node(state: LaTeXPipelineState) -> dict:
    """Re-prompt Claude with code + compilation errors for a syntax fix."""
    from marketintel_endpoints import _call_claude

    attempt = state["attempt"] + 1
    log.info(
        "[LaTeX Graph · Attempt %d] Retrying — fixing syntax errors …",
        attempt,
    )

    # Keep error excerpt manageable
    err = state["error_details"]
    if len(err) > 3000:
        err = "…" + err[-3000:]

    fix_prompt = (
        "The following LuaLaTeX code FAILED to compile. "
        "Fix ALL errors and return the COMPLETE corrected document.\n\n"
        "=== COMPILATION ERRORS ===\n"
        f"{err}\n\n"
        "=== LATEX CODE (to fix) ===\n"
        f"{state['sanitized_latex']}\n\n"
        "FIX REQUIREMENTS:\n"
        "- Fix every LaTeX syntax error shown in the compilation log\n"
        "- Ensure every \\begin{…} has a matching \\end{…}\n"
        "- Balance all braces\n"
        "- Remove forbidden packages: inputenc, fontenc, lmodern, babel\n"
        "- Convert \\href → \\url\n"
        "- Do NOT use \\title{}, \\author{}, \\date{}, or \\maketitle\n"
        "- MUST end with \\end{document}\n"
        "- Return the COMPLETE fixed document (\\documentclass … \\end{document})\n"
        "- No markdown code fences, no explanations — ONLY LaTeX code"
    )

    sys_prompt = (
        "You are an expert LuaLaTeX debugger. Return ONLY the complete, corrected "
        "LaTeX document. No explanations, no markdown fences."
    )

    fixed = await _call_claude(
        prompt=fix_prompt,
        system_prompt=sys_prompt,
        max_tokens=state["max_tokens"],
        temperature=0.1,
    )

    was_truncated = "\\end{document}" not in fixed
    return {"latex_code": fixed, "attempt": attempt, "was_truncated": was_truncated}


async def mark_failed_node(state: LaTeXPipelineState) -> dict:
    """Terminal node — marks the pipeline as failed."""
    return {"status": "failed"}


# ── Build & compile the graph ─────────────────────────────────────────────────

def build_latex_retry_graph():
    """Construct and compile the LangGraph state machine."""
    g = StateGraph(LaTeXPipelineState)

    g.add_node("generate", generate_node)
    g.add_node("sanitize", sanitize_node)
    g.add_node("compile", compile_node)
    g.add_node("retry_incomplete", retry_incomplete_node)
    g.add_node("retry_syntax", retry_syntax_node)
    g.add_node("mark_failed", mark_failed_node)

    g.set_entry_point("generate")

    g.add_edge("generate", "sanitize")
    g.add_edge("sanitize", "compile")

    g.add_conditional_edges(
        "compile",
        evaluate_edge,
        {
            "success": END,
            "retry_incomplete": "retry_incomplete",
            "retry_syntax": "retry_syntax",
            "failed": "mark_failed",
        },
    )

    g.add_edge("retry_incomplete", "sanitize")
    g.add_edge("retry_syntax", "sanitize")
    g.add_edge("mark_failed", END)

    return g.compile()


# Pre-compiled singleton — safe for concurrent requests (state is per-invocation)
latex_pipeline = build_latex_retry_graph()
