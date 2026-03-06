"""
Prompt template builders for Python (ReportLab) PDF generation.

These prompts ask Claude to generate structured JSON content instead of LaTeX.
The JSON is then rendered into PDF by reportlab_pdf_generator.py.

Design principles:
  - Each page of report ≈ 8-12 content blocks (mix of paragraphs, tables, charts)
  - Prompts enforce page count strictly via per-page token budgets
  - Section ordering: main content → strategy (injected separately) → conclusion
  - Conclusion must always be the LAST section in the main JSON output
  - References are handled by a parallel prompt and merged later
"""
from __future__ import annotations

from typing import Optional


# ============================================================================
# JSON Schema Documentation (embedded in prompts)
# ============================================================================

_JSON_SCHEMA = '''
{
  "metadata": {
    "title": "Report Title",
    "subtitle": "Optional Subtitle",
    "author": "Author Name / Team",
    "date": "Month Year",
    "logo_file": "<logo_filename>.png",
    "font_file": "<font_filename>.ttf",
    "header_left": "Short Title for Header",
    "footer_left": "Organization Name"
  },
  "sections": [
    {
      "title": "Section Title",
      "content": [
        {"type": "paragraph", "text": "Regular paragraph text. Write 3-5 sentences per paragraph for density."},
        {"type": "heading", "level": 2, "text": "Subsection Heading"},
        {"type": "heading", "level": 3, "text": "Sub-subsection Heading"},
        {"type": "bullet_list", "items": ["Item 1", "Item 2", "Item 3"]},
        {"type": "numbered_list", "items": ["First", "Second", "Third"]},
        {
          "type": "table",
          "caption": "Table Caption",
          "headers": ["Column 1", "Column 2", "Column 3"],
          "rows": [["Row1Col1", "Row1Col2", "Row1Col3"], ["Row2Col1", "Row2Col2", "Row2Col3"]]
        },
        {
          "type": "chart",
          "chart_type": "bar",
          "title": "Chart Title",
          "x_label": "X Axis Label",
          "y_label": "Y Axis Label",
          "data": {
            "labels": ["Label1", "Label2", "Label3"],
            "datasets": [
              {"label": "Series 1", "values": [10, 20, 30]},
              {"label": "Series 2", "values": [15, 25, 35]}
            ]
          }
        },
        {"type": "key_insight", "text": "Important finding or highlight..."},
        {"type": "quote", "text": "A notable quotation or excerpt..."}
      ]
    }
  ],
  "references": [
    {
      "key": "author2024title",
      "author": "Author Name",
      "title": "Publication Title",
      "year": "2024",
      "source": "Journal or Publisher Name",
      "url": "https://example.com/source"
    }
  ]
}
'''

_CHART_TYPES_DOC = """SUPPORTED CHART TYPES:
- "bar" or "column": Vertical bar chart (3-8 labels, single or multiple series)
- "stacked_bar": Stacked bar chart (multiple datasets stacked, 3-6 labels)
- "line": Line chart with markers (4-10 data points per series)
- "pie": Pie chart (single dataset, 3-7 slices)
- "scatter": Scatter plot (multiple data points)
- "area": Area chart (single or multiple series)
- "stacked_area": Stacked area chart
- "histogram": Histogram (use 10-30 values)

CHART DATA REQUIREMENTS:
- Every chart MUST have a descriptive "title"
- "labels" array length MUST match "values" array length in each dataset
- Use realistic numbers (not 10, 20, 30 — use e.g. 14.7, 23.2, 31.8)
- Include x_label and y_label for non-pie charts
- Use 1-3 datasets per chart (not more)"""


def _content_rules(num_pages: int) -> str:
    """Rules to ensure dense, high-quality content that fills pages."""
    blocks_per_section = max(8, num_pages)  # more pages = denser sections
    return f"""CONTENT BLOCK RULES (CRITICAL FOR PAGE COUNT):
- Generate {max(5, num_pages - 2)} to {min(8, num_pages)} major sections of content
- Each section MUST have {blocks_per_section}-12 content blocks (paragraphs, tables, charts, lists, insights)
- Every paragraph MUST be 3-5 full sentences (50-100 words) — NO short 1-sentence paragraphs
- Include at LEAST 4-6 charts across the entire document with realistic data
- Include at LEAST 3-4 tables with 4+ data rows each (with meaningful column data)
- Use "key_insight" blocks to highlight critical findings (at least 3 across document)
- Mix content types in every section: paragraph + table OR chart + paragraph + bullet_list
- Each section should be dense enough to fill 1-2 pages of A4 paper
- Tables should have 4-6 columns and 4-8 rows of data for substantial content
- Bullet lists should have 4-8 items each with full sentence descriptions
- TOTAL content blocks across all sections should be at least {num_pages * 8}"""


def _completeness_rules(num_pages: int) -> str:
    """Rules to ensure complete JSON output filling the target page count."""
    return f"""COMPLETENESS AND PAGE COUNT (CRITICAL):
- You MUST generate enough content for {num_pages} pages — this requires approximately {num_pages * 8}-{num_pages * 12} total content blocks
- Each page holds approximately 8-10 content blocks of mixed types
- Count your content blocks as you write — keep generating until you have enough for {num_pages} pages
- The JSON MUST be valid — all braces and brackets properly closed
- Do NOT truncate — if running low on space, reduce detail but COMPLETE the JSON
- The last character of your output must be the closing brace of the root object
- A shorter COMPLETE JSON is always better than a longer INCOMPLETE one
- At ~75% capacity: wrap up remaining sections quickly and close the JSON properly
- NEVER generate fewer than {max(4, num_pages - 2)} sections"""


# ============================================================================
# GENERIC MODE PROMPTS
# ============================================================================

def python_generic_report_prompt(
    prompt_text: str, pages: int, region: str, time_period: str
) -> str:
    """Generic report prompt — asks Claude to output structured JSON."""
    return f'''"{prompt_text}"

GENERATE A STRUCTURED JSON DOCUMENT for a professional market research report.

CRITICAL CONSTRAINTS:
- LENGTH: Generate content for EXACTLY {pages} pages of A4 paper
  Each page = 8-10 content blocks. Total required: ~{pages * 8}-{pages * 10} content blocks
- GEOGRAPHIC FOCUS: {region} — all data/analysis specific to this region
- TIME PERIOD: {time_period} — all data/analysis scoped to this period
- Generate {max(5, pages - 2)} to {min(8, pages)} sections of substantial content

DOCUMENT STRUCTURE (as JSON sections — IN THIS ORDER):
1. "Executive Summary" — comprehensive overview of key findings (8+ blocks: paragraphs, key_insights, bullet_list)
2-{max(5, pages - 2)}. Main content sections — in-depth analysis with data, tables, charts, bullet lists
   Each main section MUST contain: multiple paragraphs (3-5 sentences each), at least 1 table OR chart, key insights
{max(5, pages - 2) + 1}. "Conclusion and Outlook" — summary of key findings, future outlook (MUST be the LAST section)

BRANDING (set in metadata):
- logo_file: "bgsw_logo.png"
- font_file: "bgsw_font.ttf"
- author: "BGSW Market Research Team (BGSW/BDO)"
- footer_left: "BGSW/BDO"

{_CHART_TYPES_DOC}

{_content_rules(pages)}

{_completeness_rules(pages)}

OUTPUT FORMAT:
Return ONLY valid JSON matching this schema — no markdown fences, no explanations, no text before or after the JSON:
{_JSON_SCHEMA}

IMPORTANT:
- Do NOT include strategic recommendations or strategic analysis sections — those will be injected separately
- The LAST section MUST be "Conclusion and Outlook" or "Conclusion"
- Do NOT include a references section — references will be added separately
- Write substantial, data-driven paragraphs — not filler text'''


def python_generic_presentation_prompt(
    prompt_text: str, pages: int
) -> str:
    """Generic presentation prompt — asks Claude to output structured JSON."""
    return f'''"{prompt_text}"

GENERATE A STRUCTURED JSON DOCUMENT for a professional market research presentation.

FORMAT: Each section = one slide
LENGTH: EXACTLY {pages} slides of content (NOT counting title slide and TOC)
Generate exactly {pages} sections in the JSON.

SLIDE STRUCTURE (as JSON sections):
- Each section.title becomes the slide heading
- Keep content per slide focused (3-5 content blocks per slide)
- Use bullet_list and chart types for maximum visual impact
- Include {max(3, pages // 3)} to {max(5, pages // 2)} charts across the presentation
- Every slide must have at least one substantial content block

SECTION ORDERING:
- First slide: Executive Summary or Overview
- Slides 2-{pages - 1}: Main analysis content with data, charts, tables
- Last slide (slide {pages}): MUST be "Conclusion and Outlook"

BRANDING (set in metadata):
- logo_file: "bgsw_logo.png"
- font_file: "bgsw_font.ttf"
- author: "BGSW Market Research Team (BGSW/BDO)"
- footer_left: "BGSW/BDO"

{_CHART_TYPES_DOC}

{_content_rules(pages)}

{_completeness_rules(pages)}

OUTPUT FORMAT:
Return ONLY valid JSON matching this schema — no markdown fences, no explanations:
{_JSON_SCHEMA}

IMPORTANT: Generate EXACTLY {pages} sections. The last must be "Conclusion".'''


# ============================================================================
# COMPANY MODE PROMPTS
# ============================================================================

def python_company_report_prompt(
    prompt_text: str, company_name: str, pages: int
) -> str:
    """Company-specific report prompt — asks Claude to output structured JSON."""
    logo = f"{company_name.replace(' ', '_').lower()}_logo.png"
    font = f"{company_name.replace(' ', '_').lower()}_font.ttf"

    return f'''"{prompt_text}"

GENERATE A STRUCTURED JSON DOCUMENT for a {company_name} market research report.

COMPANY: {company_name}
LENGTH: Generate content for EXACTLY {pages} pages of A4 paper
  Each page = 8-10 content blocks. Total required: ~{pages * 8}-{pages * 10} content blocks
Generate {max(5, pages - 2)} to {min(8, pages)} sections of substantial content.

DOCUMENT STRUCTURE (as JSON sections — IN THIS ORDER):
1. "Executive Summary" — comprehensive {company_name}-focused overview (8+ blocks)
2-{max(5, pages - 2)}. Main content sections — in-depth {company_name} analysis with data, tables, charts
   Topics to cover: revenue analysis, market share, competitive landscape, product portfolio, regional performance, growth drivers
   Each main section MUST contain: multiple paragraphs (3-5 sentences each), at least 1 table OR chart, key insights
{max(5, pages - 2) + 1}. "Conclusion and Outlook" — summary of key {company_name} findings (MUST be LAST section)

BRANDING (set in metadata):
- title: Include "{company_name}" in the title
- logo_file: "{logo}"
- font_file: "{font}"
- author: "{company_name} Research Team"
- footer_left: "{company_name} Research Team"

CONTENT FOCUS:
- All sections MUST reference {company_name} explicitly
- {company_name}-specific data, metrics, and insights throughout
- Use realistic financial data: revenue ($B), market share (%), growth rates, regional breakdowns
- Include competitive comparison tables with {company_name} vs. competitors
- Every chart should include {company_name} data

{_CHART_TYPES_DOC}

{_content_rules(pages)}

{_completeness_rules(pages)}

OUTPUT FORMAT:
Return ONLY valid JSON matching this schema — no markdown fences, no explanations:
{_JSON_SCHEMA}

IMPORTANT:
- Do NOT include strategic recommendations — those will be injected separately
- The LAST section MUST be "Conclusion and Outlook" or "Conclusion"
- Do NOT include a references section — references are added separately
- Write substantial, data-driven paragraphs — not filler text'''


def python_company_presentation_prompt(
    prompt_text: str, company_name: str, pages: int
) -> str:
    """Company-specific presentation prompt — asks Claude to output structured JSON."""
    logo = f"{company_name.replace(' ', '_').lower()}_logo.png"
    font = f"{company_name.replace(' ', '_').lower()}_font.ttf"

    return f'''"{prompt_text}"

GENERATE A STRUCTURED JSON DOCUMENT for a {company_name} market research presentation.

COMPANY: {company_name}
FORMAT: Each section = one slide
LENGTH: EXACTLY {pages} slides of content (NOT counting title slide and TOC)
Generate exactly {pages} sections in the JSON.

SECTION ORDERING:
- Slide 1: "{company_name} Overview" or "Executive Summary"
- Slides 2-{pages - 1}: Main analysis (revenue, market share, competitive analysis, regional data, growth metrics)
- Slide {pages}: MUST be "Conclusion and Outlook"

BRANDING (set in metadata):
- title: Include "{company_name}" in the title
- logo_file: "{logo}"
- font_file: "{font}"
- author: "{company_name} Research Team"
- footer_left: "{company_name} Research Team"

CONTENT FOCUS:
- All slides MUST focus on {company_name}
- Keep content per slide concise but impactful (3-5 content blocks per slide)
- Include {max(3, pages // 3)} to {max(5, pages // 2)} charts with {company_name} data
- Use realistic financial data, not placeholder numbers

{_CHART_TYPES_DOC}

{_content_rules(pages)}

{_completeness_rules(pages)}

OUTPUT FORMAT:
Return ONLY valid JSON matching this schema — no markdown fences, no explanations:
{_JSON_SCHEMA}

IMPORTANT: Generate EXACTLY {pages} sections. The last must be "Conclusion".'''


# ============================================================================
# PARALLEL TASK PROMPTS (References + Strategy)
# ============================================================================

def python_references_prompt(original_prompt: str) -> str:
    """Prompt for generating references as JSON array."""
    return f"""Based on the following research request, generate a JSON array of 
10-18 realistic academic and industry references that would support this research.

RESEARCH REQUEST:
{original_prompt}

OUTPUT FORMAT — Return ONLY a valid JSON array, no markdown fences, no explanations:
[
  {{
    "key": "smith2024market",
    "author": "Smith, J. and Doe, A.",
    "title": "Market Analysis of Global Trends",
    "year": "2024",
    "source": "Journal of Business Analytics, Vol. 12, No. 3",
    "url": "https://example.com/paper"
  }}
]

REQUIREMENTS:
- 10-18 entries covering all key topics from the research request
- Realistic author names, titles, journals/publishers
- Mix of: academic journals, industry reports (Gartner, McKinsey, BCG), government publications, financial filings
- Years between 2021-2026
- Each entry MUST have: key, author, title, year, source
- URL is optional but preferred
- Output ONLY valid JSON — no markdown, no explanations"""


def python_strategy_prompt(original_prompt: str) -> str:
    """Prompt for generating 5W1H strategy section as JSON content blocks."""
    return f"""Based on the following research request, produce a comprehensive strategic analysis 
using the 5W1H framework (Who, What, When, Where, Why, How), followed by 
actionable strategic recommendations.

RESEARCH REQUEST:
{original_prompt}

OUTPUT FORMAT — Return ONLY a valid JSON array of content blocks, no markdown fences:
[
  {{"type": "heading", "level": 2, "text": "Who — Key Stakeholders and Players"}},
  {{"type": "paragraph", "text": "Detailed analysis of key stakeholders, including major corporations, regulatory bodies, and market players. Describe their roles, influence, and strategic positioning in the market. (Write 3-5 full sentences.)"}},
  {{"type": "heading", "level": 2, "text": "What — Core Findings and Trends"}},
  {{"type": "paragraph", "text": "Comprehensive analysis of main findings, emerging trends, and market shifts. Include specific data points and metrics where applicable. (3-5 sentences.)"}},
  {{"type": "bullet_list", "items": ["Key finding 1 with specific data", "Key finding 2 with metrics", "Key finding 3 with impact analysis"]}},
  {{"type": "heading", "level": 2, "text": "When — Timeline and Key Milestones"}},
  {{"type": "paragraph", "text": "Timeline analysis of key developments, projected milestones, and critical inflection points. (3-5 sentences.)"}},
  {{"type": "heading", "level": 2, "text": "Where — Geographic Scope and Regional Analysis"}},
  {{"type": "paragraph", "text": "Regional breakdown covering key markets, emerging geographies, and regional variations in performance. (3-5 sentences.)"}},
  {{"type": "heading", "level": 2, "text": "Why — Underlying Drivers and Root Causes"}},
  {{"type": "paragraph", "text": "Analysis of fundamental drivers, market forces, and root causes behind observed trends. (3-5 sentences.)"}},
  {{"type": "heading", "level": 2, "text": "How — Execution Strategy and Implementation"}},
  {{"type": "paragraph", "text": "Detailed execution approach, implementation roadmap, and tactical recommendations. (3-5 sentences.)"}},
  {{"type": "heading", "level": 2, "text": "Strategic Recommendations"}},
  {{"type": "numbered_list", "items": ["Recommendation 1: Specific, actionable guidance with expected impact", "Recommendation 2: Detailed strategic initiative with timeline", "Recommendation 3: Investment or resource allocation recommendation", "Recommendation 4: Risk mitigation strategy", "Recommendation 5: Growth acceleration approach"]}},
  {{"type": "key_insight", "text": "Summary: The most critical strategic imperative based on this analysis..."}}
]

REQUIREMENTS:
- Each subsection (Who/What/When/Where/Why/How) must have 3-5 full sentences
- Include at least one bullet_list or numbered_list in addition to paragraphs
- End with 4-6 numbered strategic recommendations (specific and actionable)
- End with a key_insight summarizing the most important takeaway
- Total: 15-25 content blocks for substantial coverage
- Output ONLY valid JSON array of content blocks
- No markdown fences, no explanations"""
