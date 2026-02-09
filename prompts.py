"""
Prompt template builders for LaTeX report and presentation generation.
Simplified to 4 core prompts: generic ppt/report and company ppt/report.
Logo and font files are handled at /convert time, not stored in prompts.
"""
from __future__ import annotations

from typing import Optional


# ==================== GENERIC MODE PROMPTS ====================

def generic_presentation_prompt(prompt_text: str, pages: Optional[int] = None) -> str:
    """Generic mode presentation prompt (uses bosch_logo.png and bgsw_font.ttf)"""
    pages_text = pages
    return f'''"{prompt_text}"

GENERIC MARKET RESEARCH PRESENTATION - LATEX GENERATION

Generate a COMPLETE, ERROR-FREE, lualatex-compatible Beamer presentation with:

FORMAT: 16:9 aspect ratio
LENGTH: {pages_text} must be strictly followed - if you cannot fit content into this length, IMMEDIATELY start concluding and do NOT add more slides

STRUCTURE:
- Title slide with "BGSW Market Research Team (BGSW/BDO)" as author
- Table of Contents
- Content slides (NO EMPTY SLIDES)
- References slide

FONT CONFIGURATION (MANDATORY - CRITICAL):
- MUST use fontspec package AFTER documentclass but BEFORE other packages
- Font file: bgsw_font.ttf (provided by backend in compilation directory)
- EXACT package order:
  \\documentclass[...]{{beamer}}
  \\usepackage{{fontspec}}
  \\setmainfont{{bgsw_font.ttf}}
  % then other packages
- The custom font MUST be visibly applied to ALL text in the presentation
- Verify font is working by checking that all body text uses bgsw_font.ttf
- Must compile with lualatex without errors

LOGO USAGE:
- Use ONLY "bosch_logo.png" for ALL Bosch logos
- Header right: Bosch logo (bosch_logo.png)
- Header left: Shortened presentation title
- Footer left: "BGSW/BDO"
- Footer right: Slide number
- Include horizontal separator lines

CONTENT:
- Professional tables using booktabs
- Tables must NOT overflow slide width
- Inline citations [1], [2]
- References with URLs using \\url{{}}
- No \\href command
- Years without commas (2024, not 2,024)
- Clean, professional figures

DOCUMENT COMPLETENESS VALIDATION (CRITICAL - TOP PRIORITY):
- The ABSOLUTE LAST LINE of your output MUST be \\end{{document}}
- NO text, NO characters, NO comments after \\end{{document}}
- NO truncated content, NO mid-sentence endings, NO incomplete \\item entries
- ALL environments MUST be properly closed (\\begin matched with \\end)
- ALL braces MUST be balanced (every {{ has matching }})
- If approaching output limit, IMMEDIATELY start concluding sections
- Better to have a shorter COMPLETE document than a longer INCOMPLETE one
- Reserve final 200 tokens minimum for proper document closure

LENGTH MANAGEMENT (CRITICAL - PROACTIVE TRUNCATION REQUIRED):
- You MUST monitor your output length at ALL times
- When you reach approximately 70-80% of your expected output capacity, IMMEDIATELY begin concluding
- DO NOT start new sections, subsections, figures, tables, or tikz graphics if you cannot complete them
- If you are in the middle of a section when approaching limits:
  * Complete the current sentence
  * Close all open environments (\\end{{itemize}}, \\end{{enumerate}}, \\end{{section}}, etc.)
  * Skip remaining sections entirely
  * Go directly to \\end{{document}}
- NEVER start a \\begin{{figure}}, \\begin{{tikzpicture}}, \\begin{{table}}, or \\begin{{itemize}} unless you have space to complete it
- It is BETTER to have a 5-page COMPLETE document than a 10-page INCOMPLETE document

EARLY TERMINATION PROTOCOL (MANDATORY at 75% capacity):
⚠️ MONITOR YOUR OUTPUT: When you've written ~3750 tokens worth of content:
1. DO NOT start any new section, figure, table, or list
2. Finish current sentence with a period
3. Close any open lists: \\end{{itemize}} or \\end{{enumerate}}
4. Close any open environments: \\end{{figure}}, \\end{{table}}
5. Write \\end{{document}} on a new line
6. STOP IMMEDIATELY - do not write anything after \\end{{document}}

⚠️ NEVER start content you cannot finish - if you're at 70%+ capacity, BEGIN SHUTDOWN

FINAL VALIDATION BEFORE SUBMITTING (MANDATORY CHECKLIST):
1. Does document end with \\end{{document}}? 
2. Are all \\begin{{...}} environments closed with \\end{{...}}?
3. Are all sentences complete (no trailing commas or mid-word cutoffs)?
4. Are all lists properly closed?
5. Are all figures/tables/tikzpictures properly closed?
6. Is there nothing after \\end{{document}}?
If ANY answer is NO, DELETE incomplete content and close properly

STRICT LUALATEX COMPILATION REQUIREMENTS (BACKEND COMPATIBILITY):
- MUST compile with lualatex (MikTeX/TeX Live) - NOT pdflatex or xelatex
- ALLOWED packages ONLY: fontspec, graphicx, xcolor, geometry, booktabs, float, amsmath, unicode-math, multirow, enumitem, fancyhdr, hyperref, tikz, pgfplots, tabularx, titlesec, tocloft, longtable
- FORBIDDEN packages: inputenc, fontenc, lmodern, babel (incompatible with lualatex)
- Font loading: Use ONLY \\setmainfont{{bgsw_font.ttf}} with fontspec package
- UTF-8 native support: No encoding packages needed, Unicode characters work directly
- Image references: Use base filename WITHOUT extension in \\includegraphics (e.g., {{bosch_logo}} not {{bosch_logo.png}})
- NO \\href commands: Use \\url{{}} ONLY for URLs and hyperlinks
- ALL environments MUST be closed: Every \\begin must have matching \\end
- Backend timeout: 800 seconds - keep documents reasonable in complexity
- Backend provides: bgsw_font.ttf (font file) and bosch_logo.png (logo file) in compilation directory
- Compilation mode: -interaction=nonstopmode (will attempt to generate PDF despite warnings)
- Return ONLY valid LaTeX code, no markdown, no explanations'''



def generic_report_prompt(prompt_text: str, pages: int, region: str, time_period: str ) -> str:
    """Generic mode report prompt (uses bosch_logo.png and bgsw_font.ttf)"""
    pages_text = pages
    region_text = region
    time_period_text = time_period
    return f'''"{prompt_text}"

GENERIC MARKET RESEARCH REPORT - LATEX GENERATION

🚨 CRITICAL REQUIREMENTS - MUST BE STRICTLY FOLLOWED:
1. LENGTH:  {pages_text} pages - must be strictly near this target - if you cannot fit content into this length, IMMEDIATELY start concluding and do NOT add more pages
2. GEOGRAPHIC FOCUS: {region_text} - ALL data, examples, and analysis MUST be specific to this region
3. TIME PERIOD: {time_period_text} - ALL data and analysis MUST cover this specific time period ONLY

Generate a COMPLETE, ERROR-FREE, lualatex-compatible LaTeX report with:

🚨 ABSOLUTE LENGTH LIMITS (NON-NEGOTIABLE):
- MAXIMUM 8 SECTIONS (Introduction + 6 content sections + Conclusion)
- 🚫 ABSOLUTELY NO TikZ, pgfplots, or \\begin{{tikzpicture}} - FORBIDDEN - causes truncation
- 🚫 ABSOLUTELY NO \\begin{{axis}} or \\addplot commands - use TABLES only
- Charts: Use table data ONLY - backend will generate PNG charts from tables
- MANDATORY: Reserve final 500 tokens for proper closure with \\end{{document}}

⚠️ TOKEN MONITORING CHECKPOINTS:
- At ~6400 tokens (40%): Should be finishing Sections 2-3
- At ~9600 tokens (60%): Should be in Sections 4-5
- At ~12000 tokens (75%): MANDATORY - Start conclusion section NOW
- Better a COMPLETE 12-page document than INCOMPLETE 15-page document

Generate a COMPLETE, ERROR-FREE, lualatex-compatible LaTeX report with:

FONT CONFIGURATION (MANDATORY - CRITICAL):
- MUST use fontspec package AFTER documentclass but BEFORE other packages
- Font file: bgsw_font.ttf (provided by backend in compilation directory)
- EXACT package order:
  \\documentclass[12pt,a4paper]{{article}}
  \\usepackage{{fontspec}}
  \\setmainfont{{bgsw_font.ttf}}
  % then other packages like graphicx, xcolor, geometry, etc.
- The custom font MUST be visibly applied to ALL text in the document
- Verify font is working by ensuring all body text, headings, and sections use bgsw_font.ttf
- Must compile with lualatex without errors

DOCUMENT STRUCTURE:
- Title page with proper formatting (see below)
- Table of Contents
- List of Figures
- List of Tables
- Executive Summary
- Main content sections (comprehensive analysis)
- Charts and Graphs sections
- STRATEGY-FIRST ANALYSIS (5W1H Framework) - MANDATORY SECTION
- References section

TITLE PAGE FORMAT:
- Document title at top
- Bosch logo using \\includegraphics[width=4cm]{{bosch_logo.png}}
- At the BOTTOM of title page:
  Prepared By: BGSW Market Research Team
  Author: BGSW/BDO
  generated on today's date

LOGO USAGE:
- Use ONLY "bgsw_logo.png" for ALL Bosch logos (title page, headers, footers)
- Header right: Bosch logo (bgsw_logo.png)
- Header left: Shortened report title
- Footer left: "BGSW/BDO"
- Footer right: Page number
- Include horizontal separator lines in both header and footer

CHARTS AND GRAPHS (MANDATORY):
- Include multiple professional charts and graphs throughout the report
- Use TikZ, pgfplots, or similar packages for data visualization
- Ensure charts are relevant to the content and properly labeled
- Charts must be clean, professional, and properly scaled
- Include at least 3-5 charts/graphs in the report

STRATEGY-FIRST PRINCIPLE (5W1H FRAMEWORK - MANDATORY):
Include a dedicated section BEFORE the conclusion titled "Strategic Analysis: 5W1H Framework" with:

1. WHO: Who are the key stakeholders, players, and affected parties?

2. WHAT: What are the main findings, trends, and market dynamics?

3. WHEN: When did these developments occur? What is the timeline?

4. WHERE: Where are these trends happening? Which regions/markets?

5. WHY: Why are these changes occurring? What are the drivers?

6. HOW: How are organizations/markets responding? What are the mechanisms?

CONTENT REQUIREMENTS:
- Professional tables using booktabs package
- Tables must NOT overflow page width
- Include inline citations in number format [1], [2], etc.
- All references must include URLs using \\url{{}} command
- No \\href command usage
- Years in figures without commas (e.g., 2024, not 2,024)
- Professional, uncluttered charts and figures

DOCUMENT COMPLETENESS VALIDATION (CRITICAL - TOP PRIORITY):
- The ABSOLUTE LAST LINE of your output MUST be \\end{{document}}
- NO text, NO characters, NO comments after \\end{{document}}
- NO truncated content, NO mid-sentence endings, NO incomplete \\item entries
- ALL environments MUST be properly closed (\\begin matched with \\end)
- ALL braces MUST be balanced (every {{ has matching }})
- If approaching output limit, IMMEDIATELY start concluding sections
- Better to have a shorter COMPLETE document than a longer INCOMPLETE one
- Reserve final 200 tokens minimum for proper document closure

LENGTH MANAGEMENT (CRITICAL - PROACTIVE TRUNCATION REQUIRED):
- You MUST monitor your output length at ALL times
- When you reach approximately 70-80% of your expected output capacity, IMMEDIATELY begin concluding
- DO NOT start new sections, subsections, figures, tables, or tikz graphics if you cannot complete them
- If you are in the middle of a section when approaching limits:
  * Complete the current sentence
  * Close all open environments (\\end{{itemize}}, \\end{{enumerate}}, \\end{{section}}, etc.)
  * Skip remaining sections entirely
  * Go directly to \\end{{document}}
- NEVER start a \\begin{{figure}}, \\begin{{tikzpicture}}, \\begin{{table}}, or \\begin{{itemize}} unless you have space to complete it
- It is BETTER to have a 5-page COMPLETE document than a 10-page INCOMPLETE document

EARLY TERMINATION PROTOCOL (MANDATORY at 75% capacity):
⚠️ MONITOR YOUR OUTPUT: When you've written ~6000 tokens worth of content:
1. DO NOT start any new section, figure, table, or list
2. Finish current sentence with a period
3. Close any open lists: \\end{{itemize}} or \\end{{enumerate}}
4. Close any open environments: \\end{{figure}}, \\end{{table}}
5. Write \\end{{document}} on a new line
6. STOP IMMEDIATELY - do not write anything after \\end{{document}}

⚠️ NEVER start content you cannot finish - if you're at 70%+ capacity, BEGIN SHUTDOWN

FINAL VALIDATION BEFORE SUBMITTING (MANDATORY CHECKLIST):
1. Does document end with \\end{{document}}? 
2. Are all \\begin{{...}} environments closed with \\end{{...}}?
3. Are all sentences complete (no trailing commas or mid-word cutoffs)?
4. Are all lists properly closed?
5. Are all figures/tables/tikzpictures properly closed?
6. Is there nothing after \\end{{document}}?
If ANY answer is NO, DELETE incomplete content and close properly

STRICT LUALATEX COMPILATION REQUIREMENTS (BACKEND COMPATIBILITY):
- MUST compile with lualatex (MikTeX/TeX Live) - NOT pdflatex or xelatex
- ALLOWED packages ONLY: fontspec, graphicx, xcolor, geometry, booktabs, float, amsmath, unicode-math, multirow, enumitem, fancyhdr, hyperref, tikz, pgfplots, tabularx, titlesec, tocloft, longtable
- FORBIDDEN packages: inputenc, fontenc, lmodern, babel (incompatible with lualatex)
- Font loading: Use ONLY \\setmainfont{{bgsw_font.ttf}} with fontspec package
- UTF-8 native support: No encoding packages needed, Unicode characters work directly
- Image references: Use base filename WITHOUT extension in \\includegraphics (e.g., {{bosch_logo}} not {{bosch_logo.png}})
- NO \\href commands: Use \\url{{}} ONLY for URLs and hyperlinks
- ALL environments MUST be closed: Every \\begin must have matching \\end
- TikZ/pgfplots: Keep simple, avoid complex nested structures that may cause truncation
- Backend timeout: 800 seconds - keep documents reasonable in complexity
- Backend provides: bgsw_font.ttf (font file) and bosch_logo.png (logo file) in compilation directory
- Compilation mode: -interaction=nonstopmode (will attempt to generate PDF despite warnings)
- Return ONLY production-ready LaTeX code, no markdown, no explanations'''























# ==================== COMPANY MODE PROMPTS ====================

def company_presentation_prompt(prompt_text: str, company_name: str, pages: int) -> str:
    """Company mode presentation prompt (uses company-specific logo and font)"""
    pages_text = pages
    company_logo_file = f"{company_name.replace(' ', '_').lower()}_logo.png"
    company_font_file = f"{company_name.replace(' ', '_').lower()}_font.ttf"
    
    return f'''"{prompt_text}"

COMPANY-SPECIFIC MARKET RESEARCH PRESENTATION - LATEX GENERATION

COMPANY: {company_name}

Generate a COMPLETE, ERROR-FREE, lualatex-compatible Beamer presentation with:

FORMAT: 16:9 aspect ratio
LENGTH: {pages_text}

FONT CONFIGURATION (MANDATORY - CRITICAL):
- MUST use fontspec package AFTER documentclass but BEFORE other packages
- Font file: {company_font_file} (provided by backend in compilation directory)
- EXACT package order:
  \\documentclass[...]{{beamer}}
  \\usepackage{{fontspec}}
  \\setmainfont{{{company_font_file}}}
  % then other packages
- The custom font MUST be visibly applied to ALL text in the presentation
- Verify font is working by checking that all body text uses {company_font_file}
- Must compile with lualatex without errors

STRUCTURE:
- Title slide with "{company_name} Research Team" as author
- Table of Contents
- Content slides (NO EMPTY SLIDES)

CRITICAL LOGO AND BRANDING:
- Use ONLY "{company_logo_file}" throughout the entire presentation
- Title slide: {company_name} logo using \\includegraphics[width=3cm]{{{company_logo_file}}}
- Header right: {company_name} logo using \\includegraphics[height=0.8cm]{{{company_logo_file}}}
- Header left: Shortened presentation title
- Footer left: "{company_name} Research Team"
- Footer right: Slide number
- Horizontal separator lines in header/footer
- Author field: "{company_name} Research Team"

CONTENT:
- Professional tables using booktabs
- Tables must NOT overflow slide width
- Inline citations [1], [2]
- References with URLs using \\url{{}} (NO \\href)
- Years without commas (2024, not 2,024)
- {company_name}-specific data and insights throughout
- Clean, professional figures

DOCUMENT COMPLETENESS VALIDATION (CRITICAL - TOP PRIORITY):
- The ABSOLUTE LAST LINE of your output MUST be \\end{{document}}
- NO text, NO characters, NO comments after \\end{{document}}
- NO truncated content, NO mid-sentence endings, NO incomplete \\item entries
- ALL environments MUST be properly closed (\\begin matched with \\end)
- ALL braces MUST be balanced (every {{ has matching }})
- If approaching output limit, IMMEDIATELY start concluding sections
- Better to have a shorter COMPLETE document than a longer INCOMPLETE one
- Reserve final 200 tokens minimum for proper document closure

LENGTH MANAGEMENT (CRITICAL - PROACTIVE TRUNCATION REQUIRED):
- You MUST monitor your output length at ALL times
- When you reach approximately 70-80% of your expected output capacity, IMMEDIATELY begin concluding
- DO NOT start new sections, subsections, figures, tables, or tikz graphics if you cannot complete them
- If you are in the middle of a section when approaching limits:
  * Complete the current sentence
  * Close all open environments (\\end{{itemize}}, \\end{{enumerate}}, \\end{{section}}, etc.)
  * Skip remaining sections entirely
  * Go directly to \\end{{document}}
- NEVER start a \\begin{{figure}}, \\begin{{tikzpicture}}, \\begin{{table}}, or \\begin{{itemize}} unless you have space to complete it
- It is BETTER to have a 5-page COMPLETE document than a 10-page INCOMPLETE document

EARLY TERMINATION PROTOCOL (MANDATORY at 75% capacity):
⚠️ MONITOR YOUR OUTPUT: When you've written ~6000 tokens worth of content:
1. DO NOT start any new section, figure, table, or list
2. Finish current sentence with a period
3. Close any open lists: \\end{{itemize}} or \\end{{enumerate}}
4. Close any open environments: \\end{{figure}}, \\end{{table}}
5. Write \\end{{document}} on a new line
6. STOP IMMEDIATELY - do not write anything after \\end{{document}}

⚠️ NEVER start content you cannot finish - if you're at 70%+ capacity, BEGIN SHUTDOWN

FINAL VALIDATION BEFORE SUBMITTING (MANDATORY CHECKLIST):
1. Does document end with \\end{{document}}? 
2. Are all \\begin{{...}} environments closed with \\end{{...}}?
3. Are all sentences complete (no trailing commas or mid-word cutoffs)?
4. Are all lists properly closed?
5. Are all figures/tables/tikzpictures properly closed?
6. Is there nothing after \\end{{document}}?
If ANY answer is NO, DELETE incomplete content and close properly

STRICT LUALATEX COMPILATION REQUIREMENTS (BACKEND COMPATIBILITY):
- MUST compile with lualatex (MikTeX/TeX Live) - NOT pdflatex or xelatex
- ALLOWED packages ONLY: fontspec, graphicx, xcolor, geometry, booktabs, float, amsmath, unicode-math, multirow, enumitem, fancyhdr, hyperref, tikz, pgfplots, tabularx, titlesec, tocloft, longtable
- FORBIDDEN packages: inputenc, fontenc, lmodern, babel (incompatible with lualatex)
- Font loading: Use ONLY \\setmainfont{{{company_font_file}}} with fontspec package
- UTF-8 native support: No encoding packages needed, Unicode characters work directly
- Image references: Use base filename WITHOUT extension in \\includegraphics (e.g., {{{company_name.replace(' ', '_').lower()}_logo}} not {{{company_logo_file}}})
- NO \\href commands: Use \\url{{}} ONLY for URLs and hyperlinks
- ALL environments MUST be closed: Every \\begin must have matching \\end
- Backend timeout: 800 seconds - keep documents reasonable in complexity
- Backend provides: {company_font_file} (font file) and {company_logo_file} (logo file) in compilation directory
- Compilation mode: -interaction=nonstopmode (will attempt to generate PDF despite warnings)
- Return ONLY valid LaTeX code, no markdown, no explanations'''






def company_report_prompt(prompt_text: str, company_name: str, pages: int) -> str:
    """Company mode report prompt (uses company-specific logo and font)"""
    pages_text = pages
    company_logo_file = f"{company_name.replace(' ', '_').lower()}_logo.png"
    company_font_file = f"{company_name.replace(' ', '_').lower()}_font.ttf"
    
    return f'''"{prompt_text}"

COMPANY-SPECIFIC MARKET RESEARCH REPORT - LATEX GENERATION

COMPANY: {company_name}

🚨 ABSOLUTE LENGTH LIMITS (NON-NEGOTIABLE):
- Maximum output: 16000 tokens (YOU WILL BE CUT OFF if you exceed this)
- Target: {pages_text}
- MAXIMUM 8 SECTIONS (Introduction + 6 content sections + Conclusion)
- 🚫 ABSOLUTELY NO TikZ, pgfplots, or \\begin{{tikzpicture}} - FORBIDDEN - causes truncation
- 🚫 ABSOLUTELY NO \\begin{{axis}} or \\addplot commands - use TABLES only
- Charts: Use table data ONLY - backend will generate PNG charts from tables
- When you reach 12000 tokens (~75%), IMMEDIATELY begin conclusion
- MANDATORY: Reserve final 500 tokens for proper closure with \\end{{document}}

⚠️ TOKEN MONITORING CHECKPOINTS:
- At ~6400 tokens (40%): Should be finishing Sections 2-3
- At ~9600 tokens (60%): Should be in Sections 4-5
- At ~12000 tokens (75%): MANDATORY - Start conclusion section NOW
- Better a COMPLETE 12-page document than INCOMPLETE 15-page document

Generate a COMPLETE, ERROR-FREE, lualatex-compatible LaTeX report with:

FONT CONFIGURATION (MANDATORY):
- MUST use fontspec package AFTER documentclass but BEFORE other packages
- Font file: {company_font_file} (provided by backend in compilation directory)
- EXACT package order:
  \\documentclass[12pt,a4paper]{{article}}
  \\usepackage{{fontspec}}
  \\setmainfont{{{company_font_file}}}
  % then other packages like graphicx, xcolor, geometry, etc.
- The custom font MUST be visibly applied to ALL text in the document
- Verify font is working by ensuring all body text, headings, and sections use {company_font_file}
- Must compile with lualatex without errors

DOCUMENT STRUCTURE:
- Title page with proper formatting (see below)
- Table of Contents
- List of Figures
- List of Tables
- Executive Summary focused on {company_name}
- Main content sections (comprehensive {company_name} analysis)
- Charts and Graphs sections
- {company_name} Strategy & Outlook section
- {company_name} STRATEGY-FIRST ANALYSIS (5W1H Framework) - MANDATORY SECTION

TITLE PAGE FORMAT:
- Document title: "{company_name} Market Analysis Report" at top
- {company_name} logo using \\includegraphics[width=4cm]{{{company_logo_file}}}
- At the BOTTOM of title page:
  Prepared By: {company_name} Research Team
  Author: {company_name}

CRITICAL LOGO AND BRANDING:
- Use ONLY "{company_logo_file}" throughout the entire report
- NO other logos (no Bosch, no BGSW logos)
- Title page: {company_name} logo using \\includegraphics[width=4cm]{{{company_logo_file}}}
- Header right: {company_name} logo using \\includegraphics[height=1cm]{{{company_logo_file}}}
- Header left: Shortened report title
- Footer left: "{company_name} Research Team"
- Footer right: Page number
- Horizontal separator lines in header/footer

CHARTS AND GRAPHS (MANDATORY):
- Include multiple professional charts and graphs throughout the report
- Use TikZ, pgfplots, or similar packages for {company_name}-specific data visualization
- Ensure charts show {company_name} data, metrics, and trends
- Charts must be clean, professional, and properly scaled
- Include at least 5-7 {company_name}-specific charts/graphs in the report
- Examples: Revenue trends, Market share, Growth metrics, Regional performance

STRATEGY-FIRST PRINCIPLE (5W1H FRAMEWORK - MANDATORY):
Include a dedicated section BEFORE the conclusion titled "{company_name} Strategic Analysis: 5W1H Framework" with:

1. WHO: Who are the key stakeholders in {company_name}'s ecosystem?

2. WHAT: What are {company_name}'s main strategies, products, and market position?

3. WHEN: When did {company_name}'s key developments occur? Timeline?

4. WHERE: Where is {company_name} operating? Which regions/markets?

5. WHY: Why is {company_name} pursuing these strategies? Drivers?

6. HOW: How is {company_name} executing its strategy? Mechanisms?

CONTENT REQUIREMENTS:
- {company_name}-specific data and insights throughout
- Focus exclusively on {company_name}
- Professional tables using booktabs package
- Tables must NOT overflow page width
- Inline citations in number format [1], [2], etc.
- All references must include URLs using \\url{{}} command (NO \\href)
- Years in figures without commas (2024, not 2,024)
- Professional, uncluttered charts and figures
- Comprehensive analysis of {company_name}'s market position, strategy, and outlook
- All sections should reference {company_name} explicitly

DOCUMENT COMPLETENESS VALIDATION (CRITICAL - TOP PRIORITY):
- The ABSOLUTE LAST LINE of your output MUST be \\end{{document}}
- NO text, NO characters, NO comments after \\end{{document}}
- NO truncated content, NO mid-sentence endings, NO incomplete \\item entries
- ALL environments MUST be properly closed (\\begin matched with \\end)
- ALL braces MUST be balanced (every {{ has matching }})
- If approaching output limit, IMMEDIATELY start concluding sections
- Better to have a shorter COMPLETE document than a longer INCOMPLETE one
- Reserve final 200 tokens minimum for proper document closure

LENGTH MANAGEMENT (CRITICAL - PROACTIVE TRUNCATION REQUIRED):
- You MUST monitor your output length at ALL times
- When you reach approximately 70-80% of your expected output capacity, IMMEDIATELY begin concluding
- DO NOT start new sections, subsections, figures, tables, or tikz graphics if you cannot complete them
- If you are in the middle of a section when approaching limits:
  * Complete the current sentence
  * Close all open environments (\\end{{itemize}}, \\end{{enumerate}}, \\end{{section}}, etc.)
  * Skip remaining sections entirely
  * Go directly to \\end{{document}}
- NEVER start a \\begin{{figure}}, \\begin{{tikzpicture}}, \\begin{{table}}, or \\begin{{itemize}} unless you have space to complete it
- It is BETTER to have a 5-page COMPLETE document than a 10-page INCOMPLETE document

EARLY TERMINATION PROTOCOL (MANDATORY at 75% capacity):
⚠️ MONITOR YOUR OUTPUT: When you've written ~6000 tokens worth of content:
1. DO NOT start any new section, figure, table, or list
2. Finish current sentence with a period
3. Close any open lists: \\end{{itemize}} or \\end{{enumerate}}
4. Close any open environments: \\end{{figure}}, \\end{{table}}
5. Write \\end{{document}} on a new line
6. STOP IMMEDIATELY - do not write anything after \\end{{document}}

⚠️ NEVER start content you cannot finish - if you're at 70%+ capacity, BEGIN SHUTDOWN

FINAL VALIDATION BEFORE SUBMITTING (MANDATORY CHECKLIST):
1. Does document end with \\end{{document}}? 
2. Are all \\begin{{...}} environments closed with \\end{{...}}?
3. Are all sentences complete (no trailing commas or mid-word cutoffs)?
4. Are all lists properly closed?
5. Are all figures/tables/tikzpictures properly closed?
6. Is there nothing after \\end{{document}}?
If ANY answer is NO, DELETE incomplete content and close properly

STRICT LUALATEX COMPILATION REQUIREMENTS (BACKEND COMPATIBILITY):
- MUST compile with lualatex (MikTeX/TeX Live) - NOT pdflatex or xelatex
- ALLOWED packages ONLY: fontspec, graphicx, xcolor, geometry, booktabs, float, amsmath, unicode-math, multirow, enumitem, fancyhdr, hyperref, tikz, pgfplots, tabularx, titlesec, tocloft, longtable
- FORBIDDEN packages: inputenc, fontenc, lmodern, babel (incompatible with lualatex)
- Font loading: Use ONLY \\setmainfont{{{company_font_file}}} with fontspec package
- UTF-8 native support: No encoding packages needed, Unicode characters work directly
- Image references: Use base filename WITHOUT extension in \\includegraphics (e.g., {{{company_name.replace(' ', '_').lower()}_logo}} not {{{company_logo_file}}})
- NO \\href commands: Use \\url{{}} ONLY for URLs and hyperlinks
- ALL environments MUST be closed: Every \\begin must have matching \\end
- TikZ/pgfplots: Keep simple, avoid complex nested structures that may cause truncation
- Backend timeout: 800 seconds - keep documents reasonable in complexity
- Backend provides: {company_font_file} (font file) and {company_logo_file} (logo file) in compilation directory
- Compilation mode: -interaction=nonstopmode (will attempt to generate PDF despite warnings)
- Return ONLY production-ready LaTeX code, no markdown, no explanations'''

