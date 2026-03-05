"""
LangGraph retry pipeline for LaTeX code generation and compilation.

Three parallel generation tasks run inside a single fan-out node:
  1. LaTeX document code  — the main LuaLaTeX body 
  2. reference.bib        — BibTeX entries derived from the query context
  3. Strategy 5W1H text   — a LaTeX *fragment* with strategic recommendations

After all three complete, a **merge** node:
  • Injects the strategy section right before \\end{document}
  • Parses BibTeX entries and builds a self-contained \\begin{thebibliography}
    block (no biber/biblatex package required — works everywhere)
  • Adds \\addcontentsline{toc}{section}{References} for ToC inclusion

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


def _parse_bib_entries(bib_content: str) -> list[dict]:
    """Parse BibTeX content into a list of {type, key, author, title, …} dicts."""
    entries: list[dict] = []
    text = bib_content.strip()
    i = 0
    while i < len(text):
        at_pos = text.find("@", i)
        if at_pos == -1:
            break
        type_match = re.match(r"@(\w+)\s*\{", text[at_pos:])
        if not type_match:
            i = at_pos + 1
            continue
        entry_type = type_match.group(1).lower()
        brace_start = at_pos + type_match.end() - 1
        depth, j = 1, brace_start + 1
        while j < len(text) and depth > 0:
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
            j += 1
        if depth != 0:
            i = at_pos + 1
            continue
        body = text[brace_start + 1 : j - 1].strip()
        comma = body.find(",")
        if comma == -1:
            i = j
            continue
        key = body[:comma].strip()
        fields_text = body[comma + 1 :]
        entry: dict = {"type": entry_type, "key": key}
        field_re = re.compile(r"(\w+)\s*=\s*")
        pos = 0
        while pos < len(fields_text):
            fm = field_re.match(fields_text, pos)
            if not fm:
                pos += 1
                continue
            fname = fm.group(1).lower()
            vs = fm.end()
            if vs < len(fields_text) and fields_text[vs] == "{":
                d, k = 1, vs + 1
                while k < len(fields_text) and d > 0:
                    if fields_text[k] == "{":
                        d += 1
                    elif fields_text[k] == "}":
                        d -= 1
                    k += 1
                value = fields_text[vs + 1 : k - 1]
                pos = k
            elif vs < len(fields_text) and fields_text[vs] == '"':
                cq = fields_text.find('"', vs + 1)
                if cq == -1:
                    pos = vs + 1
                    continue
                value = fields_text[vs + 1 : cq]
                pos = cq + 1
            else:
                ev = fields_text.find(",", vs)
                if ev == -1:
                    ev = len(fields_text)
                value = fields_text[vs:ev].strip()
                pos = ev
            entry[fname] = value.strip()
            while pos < len(fields_text) and fields_text[pos] in " \t\n\r,":
                pos += 1
        entries.append(entry)
        i = j
    return entries


def _format_bib_as_bibitem(entry: dict) -> str:
    """Format one parsed BibTeX entry as a LaTeX ``\\bibitem`` line.

    Output style (matches user requirement)::

        Author. (Year). Title. Retrieved from \\url{URL}
    """
    author = entry.get("author", "Unknown Author")
    title = entry.get("title", "Untitled")
    year = entry.get("year", "n.d.")

    # ── Author. (Year). Title. ────────────────────────────────────────────
    parts: list[str] = [f"{author}. ({year}). {title}."]

    # ── Venue / publisher (optional middle portion) ───────────────────────
    venue_parts: list[str] = []
    if "journal" in entry:
        venue_parts.append(entry["journal"])
    elif "booktitle" in entry:
        venue_parts.append(entry["booktitle"])
    elif "publisher" in entry:
        venue_parts.append(entry["publisher"])
    elif "howpublished" in entry:
        venue_parts.append(entry["howpublished"])
    if "volume" in entry:
        venue_parts.append(f"vol.~{entry['volume']}")
    if "number" in entry:
        venue_parts.append(f"no.~{entry['number']}")
    if "pages" in entry:
        venue_parts.append(f"pp.~{entry['pages']}")
    if venue_parts:
        parts.append(", ".join(venue_parts) + ".")

    # ── Clickable hyperlink — "Retrieved from \url{…}" ────────────────────
    url = entry.get("url") or entry.get("howpublished", "")
    # howpublished sometimes contains \url{…} already; extract raw URL
    url_match = re.match(r"\\url\{(.+?)\}", url)
    if url_match:
        url = url_match.group(1)
    if url and url.startswith("http"):
        parts.append(f"Retrieved from \\url{{{url}}}")
    elif "doi" in entry:
        parts.append(f"\\url{{https://doi.org/{entry['doi']}}}")

    return f"\\bibitem{{{entry['key']}}} " + " ".join(parts)


def _build_thebibliography(bib_raw: str) -> str:
    """
    Convert raw BibTeX content into a self-contained
    ``\\begin{thebibliography}`` block.

    * No ``biblatex`` package or ``biber`` tool required.
    * Adds itself to the Table of Contents via ``\\addcontentsline``.
    """
    clean = _sanitize_bib(bib_raw)
    entries = _parse_bib_entries(clean)
    if not entries:
        return ""
    lines: list[str] = [
        "",
        "% ═══ References (auto-generated from BibTeX entries) ═══════════════",
        "\\clearpage",
        "\\phantomsection",
        "\\addcontentsline{toc}{section}{References}",
        f"\\begin{{thebibliography}}{{{len(entries)}}}",
        "",
    ]
    for entry in entries:
        lines.append(_format_bib_as_bibitem(entry))
        lines.append("")
    lines.append("\\end{thebibliography}")
    return "\n".join(lines)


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
    log.info("[DEBUG] Starting BibTeX reference generation...")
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
    log.info("[DEBUG] BibTeX prompt length: %d characters", len(bib_prompt))
    log.info("[DEBUG] BibTeX prompt (first 200 chars): %s", bib_prompt[:200])
    
    bib_task = _call_claude(
        prompt=bib_prompt,
        system_prompt=(
            "You are a research librarian. Output ONLY valid BibTeX entries. "
            "No markdown fences, no commentary — pure .bib content."
        ),
        max_tokens=2000,
        temperature=0.3,
    )
    log.info("[DEBUG] BibTeX task created (awaiting result...)")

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
    # Bound total fan-out latency so one stuck call cannot hang the request.
    log.info("[DEBUG] Awaiting all three parallel Claude calls...")
    individual_timeout = min(max(120.0, state["max_tokens"] * 0.04), 480.0)
    gather_timeout = individual_timeout + 60.0
    try:
        latex_code, bib_content, strategy_text = await asyncio.wait_for(
            asyncio.gather(latex_task, bib_task, strategy_task),
            timeout=gather_timeout,
        )
    except asyncio.TimeoutError:
        log.error(
            "[LaTeX Graph · Attempt %d] Fan-out timed out after %.0fs",
            attempt,
            gather_timeout,
        )
        raise RuntimeError(
            f"Fan-out timed out after {gather_timeout:.0f}s — one or more Claude API calls did not respond in time"
        )
    log.info("[DEBUG] All three Claude calls completed!")

    # Debug: Log raw BibTeX content
    log.info("[DEBUG] ═══════════════════════════════════════════════════════════")
    log.info("[DEBUG] RAW BibTeX content received (%d chars):", len(bib_content))
    log.info("[DEBUG] First 500 chars: %s", bib_content[:500])
    log.info("[DEBUG] Contains '@' entries: %s", "@" in bib_content)
    log.info("[DEBUG] Number of '@' symbols: %d", bib_content.count("@"))
    log.info("[DEBUG] ═══════════════════════════════════════════════════════════")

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

    Uses a self-contained ``thebibliography`` block (no biber/biblatex needed)
    so that references **always** appear in the PDF and in the Table of Contents.
    """
    latex = state["latex_code"]
    bib_raw = state.get("bib_content", "") or ""
    strategy_raw = state.get("strategy_text", "") or ""

    strategy_clean = _sanitize_strategy(strategy_raw) if strategy_raw else ""

    # Build a self-contained thebibliography block (no biber required)
    bib_block = _build_thebibliography(bib_raw) if bib_raw else ""

    # Strip any conflicting bibliography commands Claude may have generated
    if bib_block:
        latex = re.sub(r"\\bibliography\{[^}]*\}\s*\n?", "", latex)
        latex = re.sub(r"\\bibliographystyle\{[^}]*\}\s*\n?", "", latex)
        latex = re.sub(r"\\printbibliography(?:\[[^\]]*\])?\s*\n?", "", latex)
        latex = re.sub(r"\\addbibresource\{[^}]*\}\s*\n?", "", latex)
        # Remove biblatex package if injected by Claude (we use thebibliography)
        latex = re.sub(
            r"\\usepackage(?:\[[^\]]*\])?\{biblatex\}\s*\n?",
            "% (biblatex removed — using thebibliography instead)\n",
            latex,
        )

        # Ensure hyperref + url packages are loaded (needed for clickable \url{})
        begin_doc = latex.find("\\begin{document}")
        if begin_doc != -1:
            pkg_block = ""
            if not re.search(r"\\usepackage(\[[^\]]*\])?\{url\}", latex):
                pkg_block += "\\usepackage{url}\n"
            if not re.search(r"\\usepackage(\[[^\]]*\])?\{hyperref\}", latex):
                pkg_block += "\\usepackage[colorlinks=true,linkcolor=blue,urlcolor=blue,citecolor=blue]{hyperref}\n"
            if pkg_block:
                latex = latex[:begin_doc] + pkg_block + latex[begin_doc:]

    log.info(
        "[LaTeX Graph] Merging — strategy %d chars, bib block %d chars",
        len(strategy_clean), len(bib_block),
    )

    # ── Build injection block ─────────────────────────────────────────────
    injection = "\n"

    if strategy_clean:
        injection += (
            "\n% ═══ Strategic Recommendations (auto-injected) ═══════════════\n"
            "\\clearpage\n"
            f"{strategy_clean}\n"
        )

    if bib_block:
        injection += f"\n{bib_block}\n"

    # ── Insert before \end{document} ─────────────────────────────────────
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
    Compile LaTeX → PDF with optional biber pass for bibliography.

    When bib_content is available and contains valid @entries:
        lualatex → biber → lualatex → lualatex   (4 passes)
    Otherwise:
        lualatex → lualatex                       (2 passes)
    """
    import lualatex_compiler

    work_dir = tempfile.mkdtemp()
    log.info(
        "[LaTeX Graph · Attempt %d] Compiling in %s",
        state["attempt"], work_dir,
    )

    compile_succeeded = False
    try:
        # Only invoke biber if the LaTeX itself uses biblatex (\addbibresource)
        has_bib = "\\addbibresource" in state["sanitized_latex"]
        if has_bib:
            bib_content = state.get("bib_content", "") or ""
            if bib_content:
                bib_clean = _sanitize_bib(bib_content)
                if "@" in bib_clean:
                    bib_path = os.path.join(work_dir, "reference.bib")
                    with open(bib_path, "w", encoding="utf-8") as f:
                        f.write(bib_clean)
                    log.info("[compile] Wrote reference.bib (%d bytes)", len(bib_clean))
                else:
                    has_bib = False
            else:
                has_bib = False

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
        end_doc = merged.rfind("\\end{document}")
        if end_doc != -1:
            injection_parts: list[str] = []
            if strategy and "Strategic Recommendations" not in merged:
                injection_parts.append(
                    f"\\clearpage\n{_sanitize_strategy(strategy)}"
                )
            if bib and "thebibliography" not in merged:
                bib_block = _build_thebibliography(bib)
                if bib_block:
                    injection_parts.append(bib_block)
            if injection_parts:
                merged = (
                    merged[:end_doc]
                    + "\n"
                    + "\n".join(injection_parts)
                    + "\n\\end{document}\n"
                )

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
        "- Keep the \\begin{thebibliography}...\\end{thebibliography} section if present\n"
        "- Keep \\addcontentsline{toc}{section}{References} if present\n"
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
