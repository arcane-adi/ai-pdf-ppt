"""
Prompt template builders for LaTeX report and presentation generation.

4 core prompts: generic ppt/report and company ppt/report.
Shared rules (compilation, completeness, charts) are extracted into helpers
so each prompt carries zero redundancy while preserving every actionable rule.
"""
from __future__ import annotations

from typing import Optional


# ============================================================================
# Shared rule blocks — included once per prompt, zero information loss
# ============================================================================

def _lualatex_rules(font_file: str, logo_file: str, doc_class: str) -> str:
    """Compilation config + font + allowed/forbidden packages."""
    logo_base = logo_file.rsplit(".", 1)[0]
    return f"""LUALATEX CONFIG:
- Document class: {doc_class}
- Immediately after \\documentclass: \\usepackage{{fontspec}} then \\setmainfont{{{font_file}}}
- Then load other packages. Backend provides {font_file} and {logo_file} in compilation dir.
- ALLOWED packages: fontspec, graphicx, xcolor, geometry, booktabs, float, amsmath, unicode-math, multirow, enumitem, fancyhdr, hyperref, tikz, pgfplots, tabularx, titlesec, tocloft, longtable
- FORBIDDEN packages (crash lualatex): inputenc, fontenc, lmodern, babel
- Images: \\includegraphics{{{logo_base}}} (base name, NO extension)
- URLs: use \\url{{}} only — NO \\href
- UTF-8 native — no encoding packages needed
- Return ONLY compilable LuaLaTeX code — no markdown fences, no explanations"""


def _completeness_rules() -> str:
    """Truncation-safety and document completeness (single merged block)."""
    return """COMPLETENESS (CRITICAL):
- LAST LINE of output MUST be \\end{document} — nothing after it
- Every \\begin{...} must have a matching \\end{...}; all braces balanced
- At ~75% of output capacity: STOP starting new sections/figures/tables
  → finish current sentence and complete the current section → close all open environments → write \\end{document}
- Never start a \\begin{...} you cannot finish
- A shorter COMPLETE document is always better than a longer INCOMPLETE one"""


def _chart_rules_table_only() -> str:
    """Chart instructions for reports — use TikZ and pgfplots for all visualizations."""
    return """CHARTS & GRAPHS (USE TIKZ/PGFPLOTS EXCLUSIVELY):
- USE TikZ and pgfplots libraries for ALL charts, graphs, and visualizations
- Include \\usepackage{tikz} and \\usepackage{pgfplots} in preamble, then \\pgfplotsset{compat=1.18}
- Create professional visualizations: bar charts, line graphs, pie charts, scatter plots, etc.
- Use \\begin{tikzpicture}...\\end{tikzpicture} with \\begin{axis}...\\end{axis} for plots
- Charts must fit within page width; use [width=0.9\\textwidth] or similar scaling
- Add descriptive captions and labels to all axes and data series
- Use colors strategically for clarity; include legends where appropriate"""


def _chart_rules_presentation() -> str:
    """Chart instructions for presentations — use TikZ and pgfplots for all visualizations."""
    return """CHARTS & GRAPHS (USE TIKZ/PGFPLOTS EXCLUSIVELY):
- USE TikZ and pgfplots libraries for ALL charts and visualizations
- Include \\usepackage{tikz} and \\usepackage{pgfplots} in preamble, then \\pgfplotsset{compat=1.18}
- Create impactful visualizations: bar charts, line graphs, pie charts, area charts, etc.
- Use \\begin{tikzpicture}...\\end{tikzpicture} with \\begin{axis}...\\end{axis}
- Include 3–5 charts per presentation to visualize key insights
- Charts must fit within slide width and height; use appropriate scaling
- Keep charts clean and readable on slides; use bold fonts and clear colors
- Add legends and axis labels; ensure visibility from a distance"""


def _content_rules() -> str:
    """Formatting rules shared across all prompt types."""
    return """"""
# CONTENT FORMAT:
# - Professional tables with booktabs; must not overflow page/slide width
# - Clean, professional figures

def _5w1h_block(subject: str = "the topic") -> str:
    """Strategy-first 5W1H analysis section instruction.
    
    NOTE: This is now only used by the parallel strategy node in latex_retry_graph.py.
    It is no longer embedded directly in report/presentation prompts.
    """
    return f"""5W1H STRATEGIC ANALYSIS:
- WHO: key stakeholders and players in {subject}
- WHAT: main findings, trends, and market dynamics
- WHEN: timeline of key developments
- WHERE: geographic scope — which regions/markets
- WHY: underlying drivers and root causes
- HOW: response mechanisms and execution strategies"""


# ============================================================================
# GENERIC MODE PROMPTS
# ============================================================================

def generic_presentation_prompt(prompt_text: str, pages: Optional[int] = None) -> str:
    """Generic mode presentation prompt (uses bgsw_logo.png and BoschSansRegular.ttf)."""
    rules = _lualatex_rules("BoschSansRegular.ttf", "bgsw_logo.png",
                            "\\\\documentclass[aspectratio=169]{beamer}")
    charts = _chart_rules_presentation()
    content = _content_rules()
    complete = _completeness_rules()

    return f'''"{prompt_text}"

GENERIC MARKET RESEARCH PRESENTATION — LUALATEX BEAMER

FORMAT: 16:9 | LENGTH: EXACTLY {pages} slides (not more, not less)

STRUCTURE:
- Title slide — author: "BGSW Market Research Team (BGSW/BDO)"
- Table of Contents
- Content slides (NO empty slides)
- References slide

BRANDING:
- Logo: bgsw_logo.png everywhere (header-right, title slide)
- Header-left: shortened title | Footer-left: "BGSW/BDO" | Footer-right: slide number
- Horizontal separator lines in header/footer

{rules}

{charts}

{content}

{complete}'''





def generic_report_prompt(prompt_text: str, pages: int, region: str, time_period: str) -> str:
    """Generic mode report prompt (uses bgsw_logo.png and BoschSansRegular.ttf)."""
    rules = _lualatex_rules("BoschSansRegular.ttf", "bgsw_logo.png",
                            "\\\\documentclass[12pt,a4paper]{article}")
    charts = _chart_rules_table_only()
    content = _content_rules()
    complete = _completeness_rules()

    return f'''"{prompt_text}"

GENERIC MARKET RESEARCH REPORT — LUALATEX

CRITICAL CONSTRAINTS:
- LENGTH: ~{pages} pages of CONTENT (excluding title page & ToC). Count pages as you write. After page {pages}, STOP.
- Max 8 sections. When you reach page {max(1, pages - 1)}, begin conclusion immediately.
- GEOGRAPHIC FOCUS: {region} — all data/analysis specific to this region
- TIME PERIOD: {time_period} — all data/analysis scoped to this period
- Add \\setlength{{\\headheight}}{{40pt}} right after geometry package setup

DOCUMENT STRUCTURE:
- TITLE PAGE (must be the FIRST visible page — NO blank page before it):
  * Do NOT use \\title{{}}, \\author{{}}, \\date{{}}, or \\maketitle
  * Immediately after \\begin{{document}}, write \\begin{{titlepage}}
  * Inside titlepage: title at top, \\includegraphics[width=4cm]{{bgsw_logo}}, bottom: "Prepared By: BGSW Market Research Team / BGSW/BDO" + today's date
  * Close with \\end{{titlepage}} — then ToC follows on the next page
- Table of Contents, List of Figures, List of Tables
- Executive Summary
- Main content sections


BRANDING:
- Logo: bgsw_logo.png (title page, header-right)
- Header-left: shortened title | Footer-left: "BGSW/BDO" | Footer-right: page number
- Horizontal separator lines in header/footer

{rules}

{charts}

{content}

{complete}

NOTE: Do NOT include strategic recommendations or strategic analysis sections — those will be injected separately.
End the main content with a Conclusion section summarizing key findings.''' 


# ============================================================================
# COMPANY MODE PROMPTS
# ============================================================================

def company_presentation_prompt(prompt_text: str, company_name: str, pages: int) -> str:
    """Company mode presentation prompt (uses company-specific logo and font)."""
    logo = f"{company_name.replace(' ', '_').lower()}_logo.png"
    font = f"{company_name.replace(' ', '_').lower()}_font.ttf"
    rules = _lualatex_rules(font, logo, "\\\\documentclass[aspectratio=169]{beamer}")
    charts = _chart_rules_presentation()
    content = _content_rules()
    complete = _completeness_rules()

    return f'''"{prompt_text}"

{company_name.upper()} MARKET RESEARCH PRESENTATION — LUALATEX BEAMER

COMPANY: {company_name}
FORMAT: 16:9 | LENGTH: EXACTLY {pages} slides (not more, not less)

STRUCTURE:
- Title slide — author: "{company_name} Research Team"
- Table of Contents
- Content slides (NO empty slides) — {company_name}-specific data throughout

BRANDING (use ONLY {logo} — no other logos):
- Title slide: \\includegraphics[width=3cm]{{{logo}}}
- Header-right: \\includegraphics[height=0.8cm]{{{logo}}}
- Header-left: shortened title | Footer-left: "{company_name} Research Team" | Footer-right: slide number
- Horizontal separator lines in header/footer

{rules}

{charts}

{content}

{complete}'''







def company_report_prompt(prompt_text: str, company_name: str, pages: int) -> str:
    """Company mode report prompt (uses company-specific logo and font)."""
    logo = f"{company_name.replace(' ', '_').lower()}_logo.png"
    font = f"{company_name.replace(' ', '_').lower()}_font.ttf"
    rules = _lualatex_rules(font, logo, "\\\\documentclass[12pt,a4paper]{article}")
    charts = _chart_rules_table_only()
    content = _content_rules()
    complete = _completeness_rules()

    return f'''"{prompt_text}"

{company_name.upper()} MARKET RESEARCH REPORT — LUALATEX

COMPANY: {company_name}
LENGTH: ~{pages} pages of CONTENT (excluding title page & ToC). Count pages as you write. After page {pages}, STOP.
Max 8 sections. When you reach page {max(1, pages - 1)}, begin conclusion immediately.
Add \\setlength{{\\headheight}}{{40pt}} right after geometry package setup.

DOCUMENT STRUCTURE:
- TITLE PAGE (must be the FIRST visible page — NO blank page before it):
  * Do NOT use \\title{{}}, \\author{{}}, \\date{{}}, or \\maketitle
  * Immediately after \\begin{{document}}, write \\begin{{titlepage}}
  * Inside titlepage: "{company_name} Market Analysis Report", \\includegraphics[width=4cm]{{{logo}}}, bottom: "Prepared By: {company_name} Research Team"
  * Close with \\end{{titlepage}} — then ToC follows on the next page
- Table of Contents, List of Figures, List of Tables
- Executive Summary focused on {company_name}
- Main content sections — comprehensive {company_name} analysis
- Conclusion summarizing key findings


BRANDING (use ONLY {logo} — NO bgsw/BGSW logos):
- Title page + header-right: {company_name} logo
- Header-left: shortened title | Footer-left: "{company_name} Research Team" | Footer-right: page number
- Horizontal separator lines in header/footer

CONTENT FOCUS:
- All sections must reference {company_name} explicitly
- {company_name}-specific data, metrics, and insights throughout
- Revenue trends, market share, growth metrics, regional performance

{rules}

{charts}

{content}

{complete}

NOTE: Do NOT include strategic recommendations or strategic analysis sections — those will be injected separately.
End the main content with a Conclusion section summarizing key findings.'''

