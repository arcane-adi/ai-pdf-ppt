"""
LangGraph retry pipeline for LaTeX code generation and compilation.

Three parallel generation tasks run inside a single fan-out node:
  1. LaTeX document code  — the main LuaLaTeX body
  2. reference.bib        — BibTeX entries derived from the query context
  3. Strategy 5W1H text   — a LaTeX *fragment* with strategic recommendations

After all three complete, a **merge** node:
  • Injects the strategy section right before \\end{document}
  • Adds biblatex preamble + \\printbibliography
  • The .bib file is written into the work-dir at compile time

Then the familiar  sanitize → compile → evaluate → retry  loop runs.

Graph topology:

  fan_out ──► merge ─► sanitize ─► compile ─► evaluate
    (3 parallel Claude calls)                    │
                                    ┌────────────┼────────────┐
                                    ▼            ▼            ▼
                               (success)  retry_incomplete  retry_syntax
                                 END            │             │
                                                └──► sanitize◄┘
                                                       │
                                                 (loops back)

  Max 3 attempts before the pipeline gives up.
"""

import asyncio
import logging
import os
import re
import shutil
import subprocess
import tempfile
from typing import TypedDict

from langgraph.graph import END, StateGraph

log = logging.getLogger("market-intelligence-backend")


# ══════════════════════════════════════════════════════════════════════════════
# State schema
# ══════════════════════════════════════════════════════════════════════════════

class LaTeXPipelineState(TypedDict):
    # Inputs (set once by the caller)
    original_prompt: str
    system_prompt: str
    max_tokens: int
    temperature: float
    output_type: str            # "report" | "presentation"
    # Parallel generation outputs
    latex_code: str
    bib_content: str            # raw BibTeX entries for reference.bib
    strategy_text: str          # LaTeX-formatted 5W1H strategy section
    # Post-merge / compilation
    sanitized_latex: str
    pdf_bytes: bytes
    charts_generated: int
    # Retry tracking
    attempt: int
    max_attempts: int
    was_truncated: bool
    error_type: str             # "none" | "incomplete" | "syntax_error"
    error_details: str
    status: str                 # "pending" | "success" | "failed"


# ══════════════════════════════════════════════════════════════════════════════
# Helpers — sanitise raw Claude outputs
# ══════════════════════════════════════════════════════════════════════════════

def _sanitize_bib(raw: str) -> str:
    """Strip markdown fences and non-BibTeX prose from Claude's bib output."""
    text = raw.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text)
    text = text.strip()

    lines = text.split("\n")
    clean: list[str] = []
    inside = False
    depth = 0
    for line in lines:
        s = line.strip()
        if s.startswith("@"):
            inside = True
            depth = 0
        if inside:
            clean.append(line)
            depth += line.count("{") - line.count("}")
            if depth <= 0 and len(clean) > 1:
                inside = False
                depth = 0
    return "\n".join(clean) if clean else text


def _sanitize_strategy(raw: str) -> str:
    """Strip markdown fences and document wrappers from strategy LaTeX fragment."""
    text = raw.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text)
    text = re.sub(r"\\documentclass[^\n]*\n?", "", text)
    text = re.sub(r"\\begin\{document\}\s*\n?", "", text)
    text = re.sub(r"\\end\{document\}\s*\n?", "", text)
    text = re.sub(r"\\usepackage[^\n]*\n?", "", text)
    return text.strip()


# ══════════════════════════════════════════════════════════════════════════════
# Graph nodes
# ══════════════════════════════════════════════════════════════════════════════

async def fan_out_node(state: LaTeXPipelineState) -> dict:
    """Launch three Claude calls in parallel and collect the results."""
    from marketintel_endpoints import _call_claude

    attempt = state["attempt"]
    log.info("[LaTeX Graph · Attempt %d] Fan-out → 3 parallel generations …", attempt)

    # ── 1. LaTeX document ─────────────────────────────────────────────────
    latex_task = _call_claude(
        prompt=state["original_prompt"],
        system_prompt=state["system_prompt"],
        max_tokens=state["max_tokens"],
        temperature=state["temperature"],
    )

    # ── 2. BibTeX references ──────────────────────────────────────────────
    bib_prompt = (
        "Based on the following research request, generate a comprehensive BibTeX "
        "reference file (.bib) with realistic, well-formatted academic and industry "
        "references that would support this research.\n\n"
        f"RESEARCH REQUEST:\n{state['original_prompt']}\n\n"
        "REQUIREMENTS:\n"
        "- Generate 8–15 BibTeX entries covering the key topics\n"
        "- Use standard BibTeX entry types: @article, @inproceedings, @techreport, "
        "@misc, @book, @online\n"
        "- Include realistic author names, titles, journals/publishers, years (2020–2025)\n"
        "- Each entry must have a unique citation key (e.g., smith2024market)\n"
        "- Include fields: author, title, year, and at least one of journal, booktitle, "
        "publisher, howpublished, url\n"
        "- Make references relevant to the specific topic and region\n"
        "- Output ONLY valid BibTeX — no markdown fences, no explanations"
    )
    bib_task = _call_claude(
        prompt=bib_prompt,
        system_prompt=(
            "You are a research librarian. Output ONLY valid BibTeX entries. "
            "No markdown fences, no commentary — pure .bib content."
        ),
        max_tokens=2000,
        temperature=0.3,
    )

    # ── 3. Strategy / 5W1H ────────────────────────────────────────────────
    strategy_prompt = (
        "Based on the following research request, produce a concise, executive-level "
        "strategic analysis using the 5W1H framework (Who, What, When, Where, Why, How), "
        "followed by a brief Conclusion with actionable strategic recommendations.\n\n"
        f"RESEARCH REQUEST:\n{state['original_prompt']}\n\n"
        "REQUIREMENTS:\n"
        "- Output in PURE LaTeX (no markdown fences, no \\documentclass, no preamble)\n"
        "- Start with: \\section{Strategic Recommendations}\n"
        "- Use a professional subsection for each W/H:\n"
        "  \\subsection{Who — Key Stakeholders}\n"
        "  \\subsection{What — Core Findings}\n"
        "  \\subsection{When — Timeline \\& Milestones}\n"
        "  \\subsection{Where — Geographic Scope}\n"
        "  \\subsection{Why — Underlying Drivers}\n"
        "  \\subsection{How — Execution Strategy}\n"
        "- End with: \\subsection{Conclusion} containing 3–5 bullet-point strategic "
        "recommendations\n"
        "- Keep each subsection to 2–4 sentences — crisp and actionable\n"
        "- Use \\begin{itemize} for bullet lists where appropriate\n"
        "- Do NOT include \\begin{document} or \\end{document}\n"
        "- No markdown fences — ONLY compilable LaTeX fragment"
    )
    strategy_task = _call_claude(
        prompt=strategy_prompt,
        system_prompt=(
            "You are a strategy consultant writing a LaTeX section. "
            "Output ONLY the LaTeX fragment — no document wrapper, no markdown."
        ),
        max_tokens=2000,
        temperature=0.4,
    )

    # ── Run all three concurrently ────────────────────────────────────────
    latex_code, bib_content, strategy_text = await asyncio.gather(
        latex_task, bib_task, strategy_task,
    )

    was_truncated = "\\end{document}" not in latex_code
    if was_truncated:
        log.warning(
            "[LaTeX Graph · Attempt %d] LaTeX output truncated (missing \\end{document})",
            attempt,
        )

    log.info(
        "[LaTeX Graph · Attempt %d] Fan-out complete — "
        "LaTeX %d chars | BibTeX %d chars | Strategy %d chars",
        attempt, len(latex_code), len(bib_content), len(strategy_text),
    )

    return {
        "latex_code": latex_code,
        "bib_content": bib_content,
        "strategy_text": strategy_text,
        "was_truncated": was_truncated,
    }


# ── Merge node ────────────────────────────────────────────────────────────────

async def merge_node(state: LaTeXPipelineState) -> dict:
    """
    Merge three parallel outputs into a single compilable LaTeX document.

    Steps:
      1. Inject ``biblatex`` package into the preamble.
      2. Insert strategy section before ``\\end{document}``.
      3. Append ``\\printbibliography`` before ``\\end{document}``.
    """
    latex = state["latex_code"]
    bib_raw = state.get("bib_content", "") or ""
    strategy_raw = state.get("strategy_text", "") or ""

    bib_clean = _sanitize_bib(bib_raw) if bib_raw else ""
    strategy_clean = _sanitize_strategy(strategy_raw) if strategy_raw else ""

    has_bib = bool(bib_clean and "@" in bib_clean)

    log.info(
        "[LaTeX Graph] Merging — strategy %d chars, bib block %d chars",
        len(strategy_clean),
        len(bib_clean),
    )

    # ── 1. Inject biblatex preamble ───────────────────────────────────────
    if has_bib and "biblatex" not in latex and "\\bibliography{" not in latex:
        begin_doc = latex.find("\\begin{document}")
        if begin_doc != -1:
            bib_preamble = (
                "\n% ── Bibliography setup (auto-injected) ──────────────────────\n"
                "\\usepackage[backend=biber,style=authoryear,sorting=nyt,"
                "maxbibnames=3,natbib=true]{biblatex}\n"
                "\\addbibresource{reference.bib}\n\n"
            )
            latex = latex[:begin_doc] + bib_preamble + latex[begin_doc:]
        else:
            log.warning("[merge] \\begin{document} not found — bib preamble skipped")

    # ── 2. Build injection block ──────────────────────────────────────────
    injection = "\n"

    if strategy_clean:
        injection += (
            "\n% ═══ Strategic Recommendations (auto-injected) ═══════════════\n"
            "\\clearpage\n"
            f"{strategy_clean}\n"
        )

    if has_bib:
        injection += (
            "\n% ═══ References (auto-injected) ═════════════════════════════\n"
            "\\clearpage\n"
            "\\printbibliography[title={References}]\n"
        )

    # ── 3. Insert before \end{document} ──────────────────────────────────
    end_doc = re.search(r"\\end\{document\}", latex)
    if end_doc:
        pos = end_doc.start()
        latex = latex[:pos] + injection + "\n\\end{document}\n"
    else:
        latex += injection + "\n\\end{document}\n"

    log.info("[LaTeX Graph] Merge complete — %d chars", len(latex))
    return {"latex_code": latex}


# ── Sanitize node ─────────────────────────────────────────────────────────────

async def sanitize_node(state: LaTeXPipelineState) -> dict:
    """Run the comprehensive LaTeX sanitizer."""
    from marketintel_endpoints import _sanitize_latex

    sanitized = _sanitize_latex(state["latex_code"])
    log.info(
        "[LaTeX Graph · Attempt %d] Sanitized — %d chars",
        state["attempt"], len(sanitized),
    )
    return {"sanitized_latex": sanitized}


# ── Compile node ──────────────────────────────────────────────────────────────

async def compile_node(state: LaTeXPipelineState) -> dict:
    """
    Process charts / logos / fonts, write reference.bib, compile with
    lualatex + biber.
    """
    import lualatex_compiler

    work_dir = tempfile.mkdtemp()
    log.info(
        "[LaTeX Graph · Attempt %d] Compiling in %s",
        state["attempt"], work_dir,
    )

    compile_succeeded = False
    try:
        # Write reference.bib if available
        bib_content = state.get("bib_content", "") or ""
        has_bib = False
        if bib_content:
            bib_clean = _sanitize_bib(bib_content)
            if "@" in bib_clean:
                bib_path = os.path.join(work_dir, "reference.bib")
                with open(bib_path, "w", encoding="utf-8") as f:
                    f.write(bib_clean)
                has_bib = True
                log.info(
                    "[LaTeX Graph · Attempt %d] Wrote reference.bib (%d bytes)",
                    state["attempt"], len(bib_clean),
                )

        modified_latex, charts = lualatex_compiler.process_latex(
            state["sanitized_latex"], work_dir,
        )

        output_pdf = os.path.join(work_dir, "output.pdf")
        _compile_with_biber(modified_latex, output_pdf, work_dir, has_bib=has_bib)

        with open(output_pdf, "rb") as f:
            pdf_bytes = f.read()

        log.info(
            "[LaTeX Graph · Attempt %d] ✅ PDF compiled (%d bytes, %d charts)",
            state["attempt"], len(pdf_bytes), charts,
        )
        compile_succeeded = True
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
            state["attempt"], error_msg[:300],
        )
        # Reset was_truncated: _sanitize_latex now closes all open environments
        # unconditionally, so a compilation failure is always a syntax/structure
        # error — never a simple truncation.  This forces evaluate_edge to route
        # to retry_syntax_node (full document rewrite) rather than
        # retry_incomplete_node (append-only), which made the broken document
        # progressively larger without fixing the root structural fault.
        return {
            "error_type": "syntax_error",
            "error_details": error_msg,
            "status": "pending",
            "was_truncated": False,
        }

    finally:
        keep_on_fail = os.getenv("LATEX_KEEP_TEMP", "0") == "1"
        if keep_on_fail and not compile_succeeded:
            log.info("[LaTeX Graph] Preserving temp dir for debug: %s", work_dir)
        else:
            shutil.rmtree(work_dir, ignore_errors=True)


# ── lualatex + biber compilation ──────────────────────────────────────────────

def _compile_with_biber(
    latex_content: str,
    output_pdf: str,
    work_dir: str,
    has_bib: bool = False,
) -> None:
    """
    Compile LaTeX → PDF with optional biber pass for bibliography.

    When has_bib:
        lualatex → biber → lualatex → lualatex   (4 passes)
    Otherwise:
        lualatex → lualatex                       (2 passes — original behaviour)
    """
    tex_file = os.path.join(work_dir, "document.tex")
    with open(tex_file, "w", encoding="utf-8") as f:
        f.write(latex_content)

    compiled_pdf = os.path.join(work_dir, "document.pdf")
    log_file = os.path.join(work_dir, "document.log")
    pdf_generated = False
    run_logs: list[str] = []  # accumulate stdout/stderr tails for diagnostics

    def _lualatex(label: str) -> subprocess.CompletedProcess:
        nonlocal pdf_generated
        r = subprocess.run(
            ["lualatex", "-interaction=nonstopmode", "document.tex"],
            cwd=work_dir, capture_output=True, text=True, timeout=800,
        )
        if os.path.exists(compiled_pdf):
            pdf_generated = True
            log.info("[compile] %s — PDF %d bytes", label, os.path.getsize(compiled_pdf))
        else:
            log.warning("[compile] %s — no PDF yet", label)
        # Keep only short tails to avoid log spam
        tail = "\n".join((r.stdout or "").splitlines()[-25:])
        err_tail = "\n".join((r.stderr or "").splitlines()[-25:])
        run_logs.append(
            f"--- {label} stdout (tail) ---\n{tail}\n--- {label} stderr (tail) ---\n{err_tail}"
        )
        return r

    def _biber() -> None:
        try:
            r = subprocess.run(
                ["biber", "document"],
                cwd=work_dir, capture_output=True, text=True, timeout=120,
            )
            if r.returncode == 0:
                log.info("[compile] biber succeeded")
            else:
                log.warning("[compile] biber exit %d: %s", r.returncode,
                            (r.stderr or "")[:300])
            tail = "\n".join((r.stdout or "").splitlines()[-25:])
            err_tail = "\n".join((r.stderr or "").splitlines()[-25:])
            run_logs.append(
                f"--- biber stdout (tail) ---\n{tail}\n--- biber stderr (tail) ---\n{err_tail}"
            )
        except FileNotFoundError:
            log.warning("[compile] biber not found — bibliography will be empty")
            run_logs.append("biber not found on PATH")
        except subprocess.TimeoutExpired:
            log.warning("[compile] biber timed out")
            run_logs.append("biber timed out after 120s")

    # ── Sequence ──────────────────────────────────────────────────────────
    if has_bib:
        _lualatex("1/4 initial")
        _biber()
        _lualatex("2/4 post-biber")
        _lualatex("3/4 final")
    else:
        _lualatex("1/2")
        _lualatex("2/2")

    if not pdf_generated:
        log_content = ""
        if os.path.exists(log_file):
            with open(log_file, "r", encoding="utf-8", errors="ignore") as fh:
                log_content = "".join(fh.readlines()[-120:])
        run_log_block = "\n\n".join(run_logs)
        raise RuntimeError(
            "LaTeX compilation failed — no PDF generated.\n\n"
            "=== lualatex/biber tails ===\n"
            f"{run_log_block}\n\n"
            "=== document.log (last 120 lines) ===\n"
            f"{log_content}\n\n"
            f"Working directory preserved for debugging: {work_dir}"
        )

    shutil.copy2(compiled_pdf, output_pdf)
    log.info("[compile] PDF → %s", output_pdf)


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

    # Use sanitized_latex (env-repaired by _sanitize_latex) rather than
    # latex_code (the raw merge output with broken open environments). Appending
    # Claude's continuation to the *broken* base produced a larger but equally
    # broken document on every retry.
    base = state.get("sanitized_latex") or state["latex_code"]
    lines = base.strip().split("\n")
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

    completion = await _call_claude(
        prompt=completion_prompt,
        system_prompt=(
            "You are an expert LuaLaTeX developer completing a truncated document. "
            "Output ONLY the remaining LaTeX code to append. No markdown fences. "
            "Must end with \\end{document}."
        ),
        max_tokens=state["max_tokens"] // 2,
        temperature=0.2,
    )

    if "\\documentclass" in completion:
        merged = completion
    else:
        merged = base.rstrip() + "\n" + completion.strip()

    was_truncated = "\\end{document}" not in merged
    if was_truncated:
        log.warning(
            "⚠️  LaTeX output truncated — missing \\end{document}. Auto-closing."
        )
        merged = merged.rstrip() + "\n\\end{document}\n"
        was_truncated = False

    # Re-inject strategy + bibliography if the retry replaced everything
    if not was_truncated:
        strategy = state.get("strategy_text", "") or ""
        bib = state.get("bib_content", "") or ""
        if strategy and "Strategic Recommendations" not in merged:
            end_doc = merged.rfind("\\end{document}")
            if end_doc != -1:
                strategy_clean = _sanitize_strategy(strategy)
                bib_section = ""
                if bib and "\\printbibliography" not in merged:
                    bib_section = "\\clearpage\n\\printbibliography[title={References}]\n"
                injection = f"\n\\clearpage\n{strategy_clean}\n{bib_section}"
                merged = merged[:end_doc] + injection + "\n\\end{document}\n"

    return {"latex_code": merged, "attempt": attempt, "was_truncated": was_truncated}


async def retry_syntax_node(state: LaTeXPipelineState) -> dict:
    """Re-prompt Claude with code + compilation errors for a syntax fix."""
    from marketintel_endpoints import _call_claude

    attempt = state["attempt"] + 1
    log.info(
        "[LaTeX Graph · Attempt %d] Retrying — fixing syntax errors …",
        attempt,
    )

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
        "- Keep the \\usepackage[…]{biblatex} and \\addbibresource{reference.bib} if present\n"
        "- Keep the \\printbibliography command if present\n"
        "- MUST end with \\end{document}\n"
        "- Return the COMPLETE fixed document (\\documentclass … \\end{document})\n"
        "- No markdown code fences, no explanations — ONLY LaTeX code"
    )

    fixed = await _call_claude(
        prompt=fix_prompt,
        system_prompt=(
            "You are an expert LuaLaTeX debugger. Return ONLY the complete, corrected "
            "LaTeX document. No explanations, no markdown fences."
        ),
        max_tokens=state["max_tokens"],
        temperature=0.1,
    )

    was_truncated = "\\end{document}" not in fixed
    if was_truncated:
        log.warning(
            "⚠️  LaTeX output truncated — missing \\end{document}. Auto-closing."
        )
        fixed = fixed.rstrip() + "\n\\end{document}\n"
        was_truncated = False
    return {"latex_code": fixed, "attempt": attempt, "was_truncated": was_truncated}


async def mark_failed_node(state: LaTeXPipelineState) -> dict:
    """Terminal node — marks the pipeline as failed."""
    return {"status": "failed"}


# ══════════════════════════════════════════════════════════════════════════════
# Build & compile the graph
# ══════════════════════════════════════════════════════════════════════════════

def build_latex_retry_graph():
    """
    Construct and compile the LangGraph state machine.

    fan_out → merge → sanitize → compile → evaluate
                                              ├─► END (success)
                                              ├─► retry_incomplete → sanitize
                                              ├─► retry_syntax    → sanitize
                                              └─► mark_failed     → END
    """
    g = StateGraph(LaTeXPipelineState)

    g.add_node("fan_out", fan_out_node)
    g.add_node("merge", merge_node)
    g.add_node("sanitize", sanitize_node)
    g.add_node("compile", compile_node)
    g.add_node("retry_incomplete", retry_incomplete_node)
    g.add_node("retry_syntax", retry_syntax_node)
    g.add_node("mark_failed", mark_failed_node)

    g.set_entry_point("fan_out")

    g.add_edge("fan_out", "merge")
    g.add_edge("merge", "sanitize")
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
