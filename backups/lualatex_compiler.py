#!/usr/bin/env python3
#Hie
"""
FastAPI server for converting LaTeX code to PDF with dynamic chart generation.
Compatible with lualatex (MikTeX/TeX Live) with custom font support.
"""
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import List, Optional, Tuple
import logging
from io import BytesIO
import base64

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

# Azure Storage imports
from azure.storage.blob import BlobServiceClient
from dotenv import load_dotenv

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("latex_chart_pdf_api")

# Initialize FastAPI app
app = FastAPI(
    title="LaTeX Chart PDF Generator (lualatex)",
    description="Convert LaTeX code to PDF with dynamic chart generation using lualatex/MikTeX with custom fonts",
    version="2.0.0"
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# -------- Pydantic Models --------

class LaTeXRequest(BaseModel):
    latex_content: str

class LaTeXResponse(BaseModel):
    success: bool
    message: str
    charts_generated: int = 0

# -------- Constants and Helper Functions --------

PLACEHOLDER_START = r"START PLACEHOLDER"
PLACEHOLDER_END = r"END PLACEHOLDER"

TABLE_BLOCK_RE = re.compile(
    r"(\\begin\{table\}.*?\\end\{table\})",
    re.DOTALL | re.IGNORECASE
)

TABULAR_RE = re.compile(
    r"\\begin\{tabular\}\{(?P<cols>[^}]*)\}(?P<body>.*?)\\end\{tabular\}",
    re.DOTALL | re.IGNORECASE
)

CAPTION_RE = re.compile(
    r"\\caption\{(?P<caption>.*?)\}",
    re.DOTALL | re.IGNORECASE
)

BOOKTABS_RULES = {"\\toprule", "\\midrule", "\\bottomrule"}

CHART_TYPE_KEYWORDS = {
    "line": ["line chart", "line", "line plot"],
    "bar": ["bar chart", "bar", "column chart", "column"],
    "stacked_bar": ["stacked bar chart", "stacked bar", "stacked column chart", "stacked column"],
    "pie": ["pie chart", "pie"],
    "scatter": ["scatter chart", "scatter plot", "scatter"],
    "area": ["area chart", "area"],
    "stacked_area": ["stacked area chart", "stacked area"],
    "hist": ["histogram", "hist"],
}

LATEX_SPECIALS = {
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    "\\": r"\textbackslash{}",
}

# --- Unicode to LaTeX mapping for pdflatex ---
UNICODE_MAP = {
    "≥": r"$\geq$",
    "≤": r"$\leq$",
    "±": r"$\pm$",
    "×": r"$\times$",
    "–": r"--",       # en dash
    "—": r"---",      # em dash
    "“": r"``",
    "”": r"''",
    "‘": r"`",
    "’": r"'",
    "…": r"\ldots",
    "α": r"$\alpha$",
    "β": r"$\beta$",
    "γ": r"$\gamma$",
    "δ": r"$\delta$",
    "ε": r"$\epsilon$",
    "μ": r"$\mu$",
    "σ": r"$\sigma$",
    "°": r"$^\circ$",
    "∞": r"$\infty$",
    "≠": r"$\neq$",
    "₹": r"\rupee{}",  # Indian Rupee
    "≈": r"$\approx$",
    "€": r"\euro{}",
    "£": r"\pounds{}",
    "§": r"\S",
    "†": r"\dag",
    "‡": r"\ddag",
    "©": r"\copyright",
    "®": r"\textregistered",
    "™": r"\texttrademark",
}


def latex_escape(text: str) -> str:
    """
    Escape LaTeX special characters for pdflatex.
    """
    replacements = {
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
        "\\": r"\textbackslash{}",
    }
    result = text
    for char, replacement in replacements.items():
        # only escape if not already escaped
        result = re.sub(f"(?<!\\\\){re.escape(char)}", replacement, result)
    return result


@dataclass
class ParsedTable:
    full_block: str
    start_idx: int
    end_idx: int
    caption: Optional[str]
    headers: List[str]
    rows: List[List[str]]

def find_placeholders(latex: str) -> List[Tuple[int, int, str]]:
    results = []
    start_iter = [m for m in re.finditer(re.escape(PLACEHOLDER_START), latex)]
    for sm in start_iter:
        endm = re.search(re.escape(PLACEHOLDER_END), latex[sm.end():])
        if endm:
            start_idx = sm.start()
            end_idx = sm.end() + endm.end()
            inner = latex[sm.end(): sm.end() + endm.start()]
            results.append((start_idx, end_idx, inner.strip()))
    return results

def extract_chart_type(text: str) -> Optional[str]:
    t = text.lower()
    
    # First, check for structured format like "Chart Type: Stacked Bar Chart"
    chart_type_match = re.search(r"chart\s+type\s*:\s*([^\n]+)", t, re.IGNORECASE)
    if chart_type_match:
        chart_type_text = chart_type_match.group(1).strip()
        # Extract chart type from structured format
        for key, keywords in CHART_TYPE_KEYWORDS.items():
            for keyword in keywords:
                if keyword in chart_type_text:
                    return key
        # Handle "stacked bar" specifically
        if "stacked bar" in chart_type_text or "stacked column" in chart_type_text:
            return "stacked_bar"
    
    # Fallback to original logic for unstructured format
    m = re.search(r"in\s+([a-zA-Z ]+?)(?:[\].)]|$)", t)
    candidate = m.group(1).strip() if m else t

    for key, keywords in CHART_TYPE_KEYWORDS.items():
        for keyword in keywords:
            if keyword in candidate:
                return key

    # Check for stacked variants
    if "stacked" in t:
        if "bar" in t or "column" in t:
            return "stacked_bar"
        elif "area" in t:
            return "stacked_area"

    for key, keywords in CHART_TYPE_KEYWORDS.items():
        for keyword in keywords:
            if keyword in t:
                return key
    
    return None

def extract_chart_title(text: str, table_caption: Optional[str] = None) -> str:
    """Extract chart title from structured placeholder or build from table caption."""
    t = text.lower()
    
    # Look for "Title: Custom Title" pattern
    title_match = re.search(r"title\s*:\s*([^\n]+)", text, re.IGNORECASE)
    if title_match:
        return title_match.group(1).strip()
    
    # Fallback to original logic
    pt = text.strip("[] \n")
    if pt and len(pt) > 5:
        return pt
    
    return table_caption or "Auto-generated chart"

def list_tables_with_positions(latex: str) -> List[ParsedTable]:
    tables: List[ParsedTable] = []
    for m in TABLE_BLOCK_RE.finditer(latex):
        table_block = m.group(1)
        caption = None
        capm = CAPTION_RE.search(table_block)
        if capm:
            caption = capm.group("caption").strip()

        tabm = TABULAR_RE.search(table_block)
        headers: List[str] = []
        rows: List[List[str]] = []

        if tabm:
            body = tabm.group("body")
            raw_rows = re.split(r"\\\\\s*\n?", body)
            cleaned_rows = []

            for rr in raw_rows:
                line = rr.strip()
                if not line:
                    continue
                if any(br in line for br in BOOKTABS_RULES):
                    line = line.replace("\\toprule", "").replace("\\midrule", "").replace("\\bottomrule", "")
                    line = line.strip()
                    if not line:
                        continue
                cleaned_rows.append(line)

            if cleaned_rows:
                first_cells = [c.strip() for c in cleaned_rows[0].split("&")]
                if not _row_is_mostly_numeric(first_cells):
                    headers = [strip_tex(c) for c in first_cells]
                    data_lines = cleaned_rows[1:]
                else:
                    data_lines = cleaned_rows

                for dl in data_lines:
                    cells = [strip_tex(c.strip()) for c in dl.split("&")]
                    rows.append(cells)

        tables.append(ParsedTable(
            full_block=table_block,
            start_idx=m.start(),
            end_idx=m.end(),
            caption=caption,
            headers=headers,
            rows=rows
        ))
    return tables

def strip_tex(cell: str) -> str:
    # Remove inline math mode completely, to avoid $ issues in parsing
    cell = re.sub(r"\$[^$]*\$", "", cell)
    # Remove LaTeX commands with arguments
    cell = re.sub(r"\\[a-zA-Z]+\{[^}]*\}", "", cell)
    # Remove simple LaTeX commands without args
    cell = re.sub(r"\\[a-zA-Z]+", "", cell)
    # Remove braces
    cell = cell.replace("{", "").replace("}", "")
    return cell.strip()


def _row_is_mostly_numeric(cells: List[str]) -> bool:
    numeric = sum(1 for c in cells if parse_number(c) is not None)
    return numeric >= max(1, len(cells) - 1)

def parse_number(s: str) -> Optional[float]:
    s = s.strip()
    if not s:
        return None
    s2 = s.replace(",", "").replace("%", "")
    try:
        return float(s2)
    except ValueError:
        return None

def select_table_for_placeholder(tables: List[ParsedTable], placeholder_start: int) -> Optional[ParsedTable]:
    prior = [t for t in tables if t.end_idx <= placeholder_start]
    if not prior:
        return None
    prior.sort(key=lambda t: placeholder_start - t.end_idx)
    return prior[0]

def select_columns_for_chart(headers: List[str], rows: List[List[str]], placeholder_text: str, chart_type: str) -> Tuple[int, int, str, str]:
    """Select primary and secondary columns for chart generation."""
    header_map = {i: h.strip() for i, h in enumerate(headers)}
    pt = placeholder_text.lower()
    
    # Find primary column (same logic as before)
    primary_col = 1
    primary_name = "Value"
    
    for i, h in header_map.items():
        if i == 0:
            continue
        if not h:
            continue
        if h.lower() in pt:
            primary_col = i
            primary_name = h
            break
    
    # For stacked charts, try to find a secondary column
    secondary_col = -1
    secondary_name = ""
    
    if chart_type in ["stacked_bar", "stacked_area"]:
        # Look for additional numeric columns
        numeric_cols = []
        for i in range(1, len(headers)):
            if i != primary_col and rows:
                numeric_count = sum(1 for r in rows if i < len(r) and parse_number(r[i]) is not None)
                if numeric_count > len(rows) * 0.5:  # At least 50% numeric
                    numeric_cols.append((i, header_map.get(i, f"Column {i+1}")))
        
        if numeric_cols:
            secondary_col, secondary_name = numeric_cols[0]
    
    return primary_col, secondary_col, primary_name, secondary_name

def select_column(headers: List[str], rows: List[List[str]], placeholder_text: str) -> Tuple[int, str]:
    header_map = {i: h.strip() for i, h in enumerate(headers)}
    pt = placeholder_text.lower()

    for i, h in header_map.items():
        if i == 0:
            continue
        if not h:
            continue
        if h.lower() in pt:
            return i, h

    if rows:
        num_scores = []
        for i in range(1, max(len(r) for r in rows)):
            numeric_count = sum(1 for r in rows if i < len(r) and parse_number(r[i]) is not None)
            num_scores.append((numeric_count, i))
        num_scores.sort(reverse=True)
        if num_scores:
            _, best_i = num_scores[0]
            return best_i, header_map.get(best_i, f"Column {best_i+1}")

    return 1, header_map.get(1, "Value")

def generate_chart(labels: List[str], values: List[float], chart_type: str, title: Optional[str], outpath: str, additional_data: Optional[List[float]] = None):
    log.info("generate_chart: type=%s, points=%d, outpath=%s", chart_type, len(values), outpath)
    
    if not values or (chart_type.lower() != "hist" and not labels):
        raise ValueError("Labels/values cannot be empty")
    
    if chart_type.lower() != "hist" and len(labels) != len(values):
        raise ValueError("labels and values must have the same length")

    outdir = os.path.dirname(outpath)
    if outdir and not os.path.exists(outdir):
        os.makedirs(outdir, exist_ok=True)

    plt.figure(figsize=(8, 4.5), dpi=200)
    chart_type = (chart_type or "bar").lower()

    try:
        if chart_type in ("bar", "column"):
            plt.bar(labels, values, color="#3478bc")
            plt.xticks(rotation=30, ha="right")
        elif chart_type == "stacked_bar":
            # For stacked bar charts, use additional_data if available
            if additional_data and len(additional_data) == len(values):
                plt.bar(labels, values, label="Primary Data", color="#3478bc")
                plt.bar(labels, additional_data, bottom=values, label="Secondary Data", color="#5a9bd4")
                plt.legend()
            else:
                # Fallback to regular bar chart if no additional data
                plt.bar(labels, values, color="#3478bc")
            plt.xticks(rotation=30, ha="right")
        elif chart_type == "line":
            xs = range(len(labels))
            plt.plot(xs, values, marker="o", color="#3478bc", linewidth=2)
            plt.xticks(xs, labels, rotation=30, ha="right")
        elif chart_type == "pie":
            plt.pie(values, labels=labels, autopct="%1.1f%%", startangle=90, counterclock=False)
            plt.axis("equal")
        elif chart_type == "scatter":
            xs = range(len(labels))
            plt.scatter(xs, values, color="#3478bc")
            plt.xticks(xs, labels, rotation=30, ha="right")
        elif chart_type == "area":
            xs = range(len(labels))
            plt.fill_between(xs, values, step=None, alpha=0.4, color="#3478bc")
            plt.plot(xs, values, color="#225a91")
            plt.xticks(xs, labels, rotation=30, ha="right")
        elif chart_type == "stacked_area":
            xs = range(len(labels))
            if additional_data and len(additional_data) == len(values):
                plt.fill_between(xs, values, alpha=0.4, color="#3478bc", label="Primary")
                plt.fill_between(xs, additional_data, alpha=0.4, color="#5a9bd4", label="Secondary")
                plt.legend()
            else:
                plt.fill_between(xs, values, alpha=0.4, color="#3478bc")
            plt.xticks(xs, labels, rotation=30, ha="right")
        elif chart_type == "hist":
            plt.hist(values, bins=min(10, max(5, int(len(values) ** 0.5))), color="#3478bc", edgecolor="white")
        else:
            plt.bar(labels, values, color="#3478bc")
            plt.xticks(rotation=30, ha="right")

        plt.tight_layout()
        plt.savefig(outpath, bbox_inches="tight")
        plt.close()

        if not os.path.exists(outpath):
            raise RuntimeError(f"Chart file missing after save: {outpath}")

    except Exception as e:
        plt.close()
        raise

def replace_placeholder_with_figure(latex: str, start: int, end: int, img_filename: str, caption: str) -> str:
    """
    Replace placeholder text with LaTeX figure block.
    
    Args:
        latex: The LaTeX content
        start: Start position of placeholder
        end: End position of placeholder
        img_filename: Name of the image file (e.g., 'chart_1.png')
        caption: Figure caption text
        
    Returns:
        Modified LaTeX with figure block inserted
    """
    # LuaLaTeX can use full filename with extension
    img_name_no_ext = os.path.splitext(img_filename)[0]
    
    # Build figure block
    fig_block = f"\\begin{{figure}}[H]\n\\centering\n\\includegraphics[width=0.95\\linewidth]{{{img_name_no_ext}}}\n"
    if caption:
        fig_block += f"\\caption{{{caption}}}\n"  # LuaLaTeX handles Unicode in captions
    fig_block += "\\end{figure}\n"
    
    # Replace placeholder with figure
    return latex[:start] + fig_block + latex[end:]

def extract_font_filenames(latex_content: str) -> List[str]:
    """
    Extract all TTF/OTF font filenames referenced in LaTeX content.
    
    Args:
        latex_content: The LaTeX document content
        
    Returns:
        List of unique font filenames (TTF/OTF)
    """
    fonts = set()
    
    # Pattern to match \setmainfont, \setsansfont, \setmonofont commands
    font_patterns = [
        r'\\setmainfont(?:\[.*?\])?\{([^}]+)\}',
        r'\\setsansfont(?:\[.*?\])?\{([^}]+)\}',
        r'\\setmonofont(?:\[.*?\])?\{([^}]+)\}',
        r'\\newfontfamily(?:\[.*?\])?\{[^}]+\}(?:\[.*?\])?\{([^}]+)\}',
        r'\\setmathfont(?:\[.*?\])?\{([^}]+)\}',
        r'\\fontspec(?:\[.*?\])?\{([^}]+)\}',
    ]
    
    for pattern in font_patterns:
        matches = re.findall(pattern, latex_content)
        for match in matches:
            font_name = match.strip()
            # Check if it's a file reference (has extension)
            if font_name.endswith('.ttf') or font_name.endswith('.otf') or font_name.endswith('.TTF') or font_name.endswith('.OTF'):
                fonts.add(font_name)
    
    return list(fonts)

def ensure_lualatex_compatibility(latex: str) -> str:
    """
    Ensure LaTeX is compatible with lualatex by:
    1. Adding necessary packages (fontspec for custom fonts)
    2. Setting appropriate document class options
    3. Ensuring Unicode compatibility
    """
    additions = []
    
    # Check and add essential packages for lualatex
    essential_packages = [
        ("fontspec", r"\usepackage{fontspec}"),  # Essential for lualatex font handling
        ("graphicx", r"\usepackage{graphicx}"),
        ("float", r"\usepackage{float}"),
        ("booktabs", r"\usepackage{booktabs}"),
        ("amsmath", r"\usepackage{amsmath}"),
        ("unicode-math", r"\usepackage{unicode-math}"),  # For Unicode math symbols
        ("multirow", r"\usepackage{multirow}"),
        ("enumitem", r"\usepackage{enumitem}"),
        ("fancyhdr", r"\usepackage{fancyhdr}"),
    ]
    
    for pkg_name, pkg_line in essential_packages:
        # Check if package is already included (with or without options)
        pkg_pattern = r"\\usepackage(?:\[.*?\])?\{" + re.escape(pkg_name) + r"\}"
        if not re.search(pkg_pattern, latex):
            additions.append(pkg_line)
    
    # Remove pdflatex-specific packages that are incompatible with lualatex
    pdflatex_packages = [r"\usepackage[utf8]{inputenc}", r"\usepackage[T1]{fontenc}", r"\usepackage{lmodern}"]
    for pkg in pdflatex_packages:
        if pkg in latex:
            latex = latex.replace(pkg, f"% {pkg} % Not needed for lualatex")
    
    # Check if documentclass already exists
    doc_class_match = re.search(r"\\documentclass(?:\[.*?\])?\{.*?\}", latex, re.DOTALL)
    
    if doc_class_match:
        # Add packages after documentclass
        insert_pos = doc_class_match.end()
        if additions:
            latex = latex[:insert_pos] + "\n" + "\n".join(additions) + "\n" + latex[insert_pos:]
    else:
        # No documentclass found, add at beginning
        if additions:
            latex = "\n".join(additions) + "\n" + latex
    
    return latex

def fix_microtype_for_pdflatex(latex: str) -> str:
    """
    Fix microtype package configuration for pdflatex/MiKTeX compatibility.
    Disable font expansion to avoid scalable font errors.
    """
    # Check if microtype is already configured
    if r"\usepackage[" in latex and "microtype" in latex:
        # Replace existing microtype configuration
        latex = re.sub(
            r"\\usepackage(?:\[.*?\])?\{microtype\}",
            r"\\usepackage[protrusion=true,expansion=false]{microtype}",
            latex
        )
    elif r"\usepackage{microtype}" in latex:
        # Add configuration to existing microtype
        latex = latex.replace(
            r"\usepackage{microtype}",
            r"\usepackage[protrusion=true,expansion=false]{microtype}"
        )
    else:
        # If microtype will be added, ensure it has proper config
        # This is handled in ensure_pdflatex_compatibility
        pass
    
    return latex

def add_logo_to_header(latex: str, logo_filename: str) -> str:
    """
    Add Bosch logo to the header (top right corner) using fancyhdr.
    
    Args:
        latex: The LaTeX content
        logo_filename: Name of the logo file (without path)
        
    Returns:
        Modified LaTeX with logo in header
    """
    # Check if fancyhdr is already configured
    if r"\pagestyle{fancy}" in latex:
        return latex
    
    # Find \begin{document}
    begin_doc_match = re.search(r"\\begin\{document\}", latex)
    if not begin_doc_match:
        return latex
    
    # Prepare fancyhdr configuration
    header_config = f"""
% Configure fancy header with Bosch logo
\\pagestyle{{fancy}}
\\fancyhf{{}}
\\fancyhead[R]{{\\includegraphics[height=1.5cm]{{{logo_filename}}}}}
\\renewcommand{{\\headrulewidth}}{{0pt}}
\\fancyfoot[C]{{\\thepage}}
"""
    
    # Insert before \begin{document}
    insert_pos = begin_doc_match.start()
    return latex[:insert_pos] + header_config + latex[insert_pos:]

def compile_latex_to_pdf(latex_content: str, output_pdf: str, work_dir: str):
    """
    Compile LaTeX content to PDF using lualatex.
    Will generate PDF even if there are non-fatal LaTeX errors.
    
    Args:
        latex_content: The LaTeX document content
        output_pdf: Path to output PDF file
        work_dir: Working directory for compilation
    """
    tex_file = os.path.join(work_dir, "document.tex")
    
    # Write LaTeX content to file
    with open(tex_file, "w", encoding="utf-8") as f:
        f.write(latex_content)
    
    # Run lualatex twice for references (continue even on errors)
    pdf_generated = False
    compilation_warnings = []
    
    for run in range(2):
        result = subprocess.run(
            ["lualatex", "-interaction=nonstopmode", "document.tex"],
            cwd=work_dir,
            capture_output=True,
            text=True,
            timeout=800
        )
        
        # Check if PDF was generated (even with errors)
        compiled_pdf = os.path.join(work_dir, "document.pdf")
        if os.path.exists(compiled_pdf):
            pdf_generated = True
            log.info(f"PDF generated on run {run + 1} (size: {os.path.getsize(compiled_pdf)} bytes)")
        
        # Log warnings but don't fail if PDF exists
        if result.returncode != 0:
            if pdf_generated:
                log.warning(f"Run {run + 1}: LaTeX warnings detected but PDF generated successfully")
                compilation_warnings.append(f"Run {run + 1}: Non-fatal LaTeX warnings")
            else:
                log.error(f"Run {run + 1}: LaTeX errors and no PDF generated")
    
    # Only fail if absolutely no PDF was generated after both runs
    if not pdf_generated:
        stdout_lines = result.stdout.split('\n')
        last_stdout = '\n'.join(stdout_lines[-50:])
        
        log_file = os.path.join(work_dir, "document.log")
        log_content = ""
        if os.path.exists(log_file):
            with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
                log_lines = f.readlines()
                log_content = ''.join(log_lines[-100:])
        
        full_error_msg = f"""
LaTeX compilation failed completely - no PDF generated

=== STDOUT (last 50 lines) ===
{last_stdout}

=== LOG FILE (last 100 lines) ===
{log_content}

Please check your LaTeX syntax and font configuration for lualatex.
"""
        raise RuntimeError(full_error_msg)
    
    # Copy PDF to output location
    shutil.copy2(compiled_pdf, output_pdf)
    
    if compilation_warnings:
        log.warning(f"PDF generated successfully with {len(compilation_warnings)} warning(s): {', '.join(compilation_warnings)}")
    else:
        log.info("PDF successfully generated without any warnings or errors")

def build_caption(table_caption: Optional[str], placeholder_text: str, col_name: str) -> str:
    pt = placeholder_text.strip("[] \n")
    if pt and len(pt) > 5:
        return pt
    base = table_caption or "Auto-generated chart"
    return f"{base} — {col_name}"

# def preprocess_latex_content(latex_content: str) -> str:
#     """
#     Preprocess LaTeX content for lualatex:
#     - LuaLaTeX handles Unicode natively, minimal preprocessing needed
#     - Fix incomplete href commands
#     - Ensure proper structure
#     """
#     # Fix incomplete \href commands before processing
#     latex_content = fix_incomplete_href(latex_content)
    
    # LuaLaTeX handles Unicode natively, so we don't need to replace Unicode characters
    # Just ensure the content is well-formed
    
    return latex_content

# def fix_incomplete_href(latex_content: str) -> str:
#     r"""
#     Fix incomplete or malformed \href commands in LaTeX content.
#     Removes incomplete \href commands that are missing closing braces.
#     """
#     # Find the last \item before \end{document}
#     end_doc_match = re.search(r'\\end\{document\}', latex_content)
#     if not end_doc_match:
#         return latex_content
    
#     # Get content before \end{document}
#     content_before = latex_content[:end_doc_match.start()]
#     end_doc_part = latex_content[end_doc_match.start():]
    
#     # Check for incomplete \href at the end
#     # Pattern: \href{url} without proper closing or \href{url}{text without closing brace
#     incomplete_patterns = [
#         r'\\href\{[^}]*\}\{[^}]*$',  # \href{url}{text without closing
#         r'\\href\{[^}]*$',             # \href{url without closing
#     ]
    
#     for pattern in incomplete_patterns:
#         match = re.search(pattern, content_before)
#         if match:
#             log.warning(f"Found incomplete \\href at position {match.start()}")
#             # Remove everything from the incomplete href onwards
#             content_before = content_before[:match.start()]
            
#             # Properly close any open environments
#             if '\\begin{enumerate}' in content_before:
#                 open_enum = content_before.count('\\begin{enumerate}')
#                 close_enum = content_before.count('\\end{enumerate}')
#                 if open_enum > close_enum:
#                     content_before += '\n\\end{enumerate}\n'
            
#             break
    
#     return content_before + '\n' + end_doc_part

def extract_logo_filenames(latex_content: str) -> List[str]:
    """
    Extract all image filenames referenced in LaTeX content.
    
    Args:
        latex_content: The LaTeX document content
        
    Returns:
        List of unique image filenames (PNG only)
    """
    # Pattern to match \includegraphics commands
    pattern = r'\\includegraphics(?:\[.*?\])?\{([^}]+)\}'
    matches = re.findall(pattern, latex_content)
    
    # Filter for PNG files and remove duplicates
    png_files = set()
    for match in matches:
        # Remove path if present, keep only filename
        filename = os.path.basename(match)
        # Ensure .png extension
        if not filename.endswith('.png'):
            filename += '.png'
        png_files.add(filename)
    
    return list(png_files)

def download_multiple_logos_from_azure(work_dir: str, logo_filenames: List[str]) -> dict:
    """
    Download multiple logos from Azure Blob Storage.
    
    Args:
        work_dir: Directory to save the logos
        logo_filenames: List of logo filenames to download
        
    Returns:
        Dictionary mapping filename to success status
    """
    results = {}
    
    try:
        connection_string = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
        
        if not connection_string:
            log.warning("AZURE_STORAGE_CONNECTION_STRING not found in environment variables")
            return {filename: False for filename in logo_filenames}
        
        container_name = "assets"
        blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        
        for logo_filename in logo_filenames:
            try:
                blob_client = blob_service_client.get_blob_client(
                    container=container_name,
                    blob=logo_filename
                )
                
                dest_logo = os.path.join(work_dir, logo_filename)
                
                with open(dest_logo, "wb") as download_file:
                    download_file.write(blob_client.download_blob().readall())
                
                log.info(f"Logo successfully downloaded: {logo_filename}")
                results[logo_filename] = True
                
            except Exception as e:
                log.error(f"Failed to download {logo_filename}: {str(e)}")
                results[logo_filename] = False
        
        return results
        
    except Exception as e:
        log.error(f"Failed to connect to Azure Blob Storage: {str(e)}")
        return {filename: False for filename in logo_filenames}

def download_multiple_fonts_from_azure(work_dir: str, font_filenames: List[str]) -> dict:
    """
    Download multiple font files (TTF/OTF) from Azure Blob Storage.
    
    Args:
        work_dir: Directory to save the fonts
        font_filenames: List of font filenames to download
        
    Returns:
        Dictionary mapping filename to success status
    """
    results = {}
    
    try:
        connection_string = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
        
        if not connection_string:
            log.warning("AZURE_STORAGE_CONNECTION_STRING not found in environment variables")
            return {filename: False for filename in font_filenames}
        
        container_name = "fonts"  # Fonts stored in 'fonts' container
        blob_service_client = BlobServiceClient.from_connection_string(connection_string)
        
        for font_filename in font_filenames:
            try:
                blob_client = blob_service_client.get_blob_client(
                    container=container_name,
                    blob=font_filename
                )
                
                dest_font = os.path.join(work_dir, font_filename)
                
                with open(dest_font, "wb") as download_file:
                    download_file.write(blob_client.download_blob().readall())
                
                log.info(f"Font successfully downloaded: {font_filename}")
                results[font_filename] = True
                
            except Exception as e:
                log.error(f"Failed to download font {font_filename}: {str(e)}")
                results[font_filename] = False
        
        return results
        
    except Exception as e:
        log.error(f"Failed to connect to Azure Blob Storage for fonts: {str(e)}")
        return {filename: False for filename in font_filenames}

def get_logos_for_latex(work_dir: str, latex_content: str) -> Tuple[int, List[str]]:
    """
    Get all logos referenced in LaTeX content. First tries Azure Blob Storage,
    then falls back to local file system.
    
    Args:
        work_dir: Working directory for compilation
        latex_content: The LaTeX document content
        
    Returns:
        Tuple of (number_of_logos_found: int, list_of_found_filenames: List[str])
    """
    # Extract all logo filenames from LaTeX content
    logo_filenames = extract_logo_filenames(latex_content)
    
    if not logo_filenames:
        log.warning("No logo references found in LaTeX content")
        return 0, []
    
    log.info(f"Found {len(logo_filenames)} logo reference(s): {', '.join(logo_filenames)}")
    
    # Try to download from Azure Blob Storage
    azure_results = download_multiple_logos_from_azure(work_dir, logo_filenames)
    
    found_logos = []
    
    # Check results and try local fallback for failed downloads
    for logo_filename in logo_filenames:
        if azure_results.get(logo_filename, False):
            found_logos.append(logo_filename)
        else:
            # Try local file system fallback
            log.warning(f"Falling back to local file system for {logo_filename}")
            
            possible_paths = [
                os.path.join(os.path.dirname(os.path.abspath(__file__)), logo_filename),
                os.path.join(os.getcwd(), logo_filename),
                os.path.join(os.path.dirname(__file__), logo_filename),
                os.path.join("/app", logo_filename),
                os.path.join(os.getcwd(), "assets", logo_filename),
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", logo_filename),
            ]
            
            logo_found = False
            for logo_path in possible_paths:
                if os.path.exists(logo_path):
                    dest_logo = os.path.join(work_dir, logo_filename)
                    shutil.copy2(logo_path, dest_logo)
                    log.info(f"Logo found and copied from local path: {logo_path}")
                    found_logos.append(logo_filename)
                    logo_found = True
                    break
            
            if not logo_found:
                log.warning(f"Logo not found in Azure or local locations: {logo_filename}")
    
    return len(found_logos), found_logos

def get_fonts_for_latex(work_dir: str, latex_content: str) -> Tuple[int, List[str]]:
    """
    Get all fonts referenced in LaTeX content. First tries Azure Blob Storage,
    then falls back to local file system.
    
    Args:
        work_dir: Working directory for compilation
        latex_content: The LaTeX document content
        
    Returns:
        Tuple of (number_of_fonts_found: int, list_of_found_filenames: List[str])
    """
    # Extract all font filenames from LaTeX content
    font_filenames = extract_font_filenames(latex_content)
    
    if not font_filenames:
        log.info("No custom font references found in LaTeX content")
        return 0, []
    
    log.info(f"Found {len(font_filenames)} font reference(s): {', '.join(font_filenames)}")
    
    # Try to download from Azure Blob Storage
    azure_results = download_multiple_fonts_from_azure(work_dir, font_filenames)
    
    found_fonts = []
    
    # Check results and try local fallback for failed downloads
    for font_filename in font_filenames:
        if azure_results.get(font_filename, False):
            found_fonts.append(font_filename)
        else:
            # Try local file system fallback
            log.warning(f"Falling back to local file system for font {font_filename}")
            
            possible_paths = [
                os.path.join(os.path.dirname(os.path.abspath(__file__)), font_filename),
                os.path.join(os.getcwd(), font_filename),
                os.path.join(os.path.dirname(__file__), font_filename),
                os.path.join("/app", font_filename),
                os.path.join(os.getcwd(), "fonts", font_filename),
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", font_filename),
            ]
            
            font_found = False
            for font_path in possible_paths:
                if os.path.exists(font_path):
                    dest_font = os.path.join(work_dir, font_filename)
                    shutil.copy2(font_path, dest_font)
                    log.info(f"Font found and copied from local path: {font_path}")
                    found_fonts.append(font_filename)
                    font_found = True
                    break
            
            if not font_found:
                log.warning(f"Font not found in Azure or local locations: {font_filename}")
    
    return len(found_fonts), found_fonts

def process_latex(latex_input: str, work_dir: str) -> Tuple[str, int]:
    """Process LaTeX and return modified LaTeX with number of charts generated"""
    
    # First, preprocess the LaTeX content for lualatex
    # latex_input = preprocess_latex_content(latex_input)
    
    # Ensure lualatex compatibility
    latex = ensure_lualatex_compatibility(latex_input)
    
    # Get ALL logos referenced in the LaTeX content
    logos_found, found_filenames = get_logos_for_latex(work_dir, latex)
    
    if logos_found > 0:
        log.info(f"Successfully retrieved {logos_found} logo(s): {', '.join(found_filenames)}")
    else:
        log.warning("No logos available for LaTeX compilation")
    
    # Get ALL fonts referenced in the LaTeX content
    fonts_found, found_font_files = get_fonts_for_latex(work_dir, latex)
    
    if fonts_found > 0:
        log.info(f"Successfully retrieved {fonts_found} font(s): {', '.join(found_font_files)}")
    else:
        log.info("No custom fonts found, using system fonts")
    
    placeholders = find_placeholders(latex)
    
    if not placeholders:
        return latex, 0

    tables = list_tables_with_positions(latex)
    offset = 0
    chart_idx = 1
    charts_generated = 0

    for (ph_start, ph_end, ph_text) in placeholders:
        start = ph_start + offset
        end = ph_end + offset
        
        chart_type = extract_chart_type(ph_text) or "bar"
        table = select_table_for_placeholder(tables, start)
        
        if not table or not table.rows:
            comment = "% Placeholder removed (no table found for chart generation)\n"
            latex = latex[:start] + comment + latex[end:]
            offset += len(comment) - (ph_end - ph_start)
            continue

        headers = table.headers or []
        label_col = 0

        # Enhanced column selection for stacked charts
        primary_col, secondary_col, primary_name, secondary_name = select_columns_for_chart(headers, table.rows, ph_text, chart_type)

        labels: List[str] = []
        primary_values: List[float] = []
        secondary_values: List[float] = []

        for r in table.rows:
            if label_col < len(r) and primary_col < len(r):
                label = r[label_col].strip()
                primary_val = parse_number(r[primary_col])
                
                if label and primary_val is not None:
                    labels.append(label)
                    primary_values.append(primary_val)
                    
                    # Get secondary value if available
                    if secondary_col >= 0 and secondary_col < len(r):
                        secondary_val = parse_number(r[secondary_col])
                        secondary_values.append(secondary_val if secondary_val is not None else 0)

        if not labels or not primary_values:
            comment = "% Placeholder removed (no plottable data)\n"
            latex = latex[:start] + comment + latex[end:]
            offset += len(comment) - (ph_end - ph_start)
            continue

        img_name = f"chart_{chart_idx}.png"
        img_path = os.path.join(work_dir, img_name)

        # Extract custom title from structured placeholder
        title = extract_chart_title(ph_text, table.caption)

        # Generate chart with optional secondary data
        additional_data = secondary_values if secondary_values and len(secondary_values) == len(primary_values) else None
        generate_chart(labels, primary_values, chart_type, title, img_path, additional_data)
        
        # For pdflatex, we need to ensure the image is in the correct format
        # and referenced without extension
        latex = replace_placeholder_with_figure(latex, start, end, img_name, title)
        
        # Recalculate offset and update tables
        replaced_len = end - start
        fig_block = f"\\begin{{figure}}[H]\n\\centering\n\\includegraphics[width=0.95\\linewidth]{{chart_{chart_idx}}}\n"
        if title:
            fig_block += f"\\caption{{{latex_escape(title)}}}\n"
        fig_block += "\\end{figure}\n"
        
        offset += len(fig_block) - replaced_len
        tables = list_tables_with_positions(latex)
        chart_idx += 1
        charts_generated += 1

    return latex, charts_generated

# -------- FastAPI Endpoints --------

@app.get("/")
async def root():
    return {
        "message": "LaTeX Chart PDF Generator API (lualatex/MikTeX)",
        "version": "2.0.0",
        "compiler": "lualatex",
        "compatibility": "MikTeX, TeX Live",
        "features": "Custom fonts (TTF/OTF), Unicode support"
    }

@app.get("/health")
async def health_check():
    # Check if lualatex is available
    try:
        result = subprocess.run(["lualatex", "--version"], 
                              capture_output=True, text=True, timeout=30)
        lualatex_available = result.returncode == 0
    except:
        lualatex_available = False
    
    return {
        "status": "healthy" if lualatex_available else "warning",
        "lualatex_available": lualatex_available,
        "compiler": "lualatex"
    }

@app.post("/convert")
async def convert_latex_to_pdf(request: LaTeXRequest):
    """
    Convert LaTeX content to PDF with dynamic chart generation using lualatex.
    Supports custom TTF/OTF fonts and full Unicode.
    Returns the PDF file directly as response.
    
    - **latex_content**: The LaTeX document content as string
    """
    work_dir = None
    try:
        work_dir = tempfile.mkdtemp()
        log.info("Processing LaTeX content in work_dir: %s", work_dir)
        
        # Process LaTeX and generate charts
        modified_latex, charts_generated = process_latex(request.latex_content, work_dir)
        
        # Compile to PDF using lualatex
        output_pdf = os.path.join(work_dir, "output.pdf")
        compile_latex_to_pdf(modified_latex, output_pdf, work_dir)
        
        # Read PDF file and return as response
        with open(output_pdf, "rb") as f:
            pdf_content = f.read()
        
        # Return PDF as direct response
        return Response(
            content=pdf_content,
            media_type="application/pdf",
            headers={
                "Content-Disposition": "attachment; filename=latex_document.pdf",
                "Content-Length": str(len(pdf_content)),
                "X-Charts-Generated": str(charts_generated)
            }
        )
    
    except RuntimeError as e:
        log.exception("lualatex compilation error")
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        log.exception("General error processing LaTeX")
        raise HTTPException(status_code=500, detail=f"Error processing LaTeX: {str(e)}")
    
    finally:
        if work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)
# Hie
if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    log.info(f"Starting LaTeX Chart PDF Generator with lualatex support on port {port}")
    uvicorn.run(app, host="0.0.0.0", port=port)

