"""
PDF generation using ReportLab and Plotly.

Generates professional reports and presentations from structured JSON content.
Downloads fonts and logos from Azure Blob Storage.
Charts are generated using Plotly and embedded as images.

Quality-critical: proper font handling, section numbering, table formatting,
professional title pages, and correct section ordering.
"""

import os
import re
import json
import shutil
import tempfile
import logging
from io import BytesIO
from typing import List, Dict, Any, Optional, Tuple
from datetime import datetime

# ReportLab imports
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch, cm, mm
from reportlab.lib.enums import TA_LEFT, TA_CENTER, TA_RIGHT, TA_JUSTIFY
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    PageBreak, Image, ListFlowable, ListItem, KeepTogether,
    BaseDocTemplate, PageTemplate, Frame, NextPageTemplate,
    Flowable, HRFlowable,
)
from reportlab.platypus.tableofcontents import TableOfContents
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfbase.pdfmetrics import registerFontFamily

# Plotly for chart generation
import plotly.graph_objects as go

# Azure Blob Storage imports (shared helper)
from gcs_storage import download_from_gcs, find_bold_font_in_gcs
from dotenv import load_dotenv

load_dotenv()

log = logging.getLogger("market-intelligence-backend")


# ════════════════════════════════════════════════════════════════════════════
# Color Constants
# ════════════════════════════════════════════════════════════════════════════

BRAND_PRIMARY    = colors.HexColor("#003366")
BRAND_SECONDARY  = colors.HexColor("#3478BC")
BRAND_ACCENT     = colors.HexColor("#5A9BD4")
BRAND_LIGHT      = colors.HexColor("#E8F0FE")
BRAND_LIGHTER    = colors.HexColor("#F4F8FD")
BRAND_DARK       = colors.HexColor("#1A1A2E")
BRAND_GRAY       = colors.HexColor("#666666")
BRAND_LIGHT_GRAY = colors.HexColor("#EEEEEE")

TABLE_HEADER_BG  = colors.HexColor("#003366")
TABLE_HEADER_FG  = colors.white
TABLE_ALT_ROW    = colors.HexColor("#F5F8FC")
TABLE_BORDER     = colors.HexColor("#BBCCDD")

PLOTLY_COLORS = [
    "#3478BC", "#5A9BD4", "#FF6B6B", "#4ECDC4",
    "#FFA07A", "#98D8C8", "#F06292", "#AED581",
    "#FFD54F", "#7986CB", "#A1887F", "#4DB6AC",
]

DEFAULT_FONT      = "Helvetica"
DEFAULT_FONT_BOLD = "Helvetica-Bold"

# Module-level state: populated by register_custom_font_family()
_ACTIVE_FONT      = DEFAULT_FONT
_ACTIVE_FONT_BOLD = DEFAULT_FONT_BOLD


# ════════════════════════════════════════════════════════════════════════════
# GCS Download Helpers (logos from assets/, fonts from fonts/)
# ════════════════════════════════════════════════════════════════════════════

def get_logo(work_dir: str, logo_filename: str) -> Optional[str]:
    """Download logo from GCS 'assets/' prefix or find locally."""
    dest = os.path.join(work_dir, logo_filename)
    if download_from_gcs("BoardLogos", logo_filename, dest):
        return dest
    for base in (
        os.path.dirname(os.path.abspath(__file__)),
        os.getcwd(),
        "/app",
        os.path.join(os.getcwd(), "assets"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets"),
    ):
        p = os.path.join(base, logo_filename)
        if os.path.exists(p):
            shutil.copy2(p, dest)
            log.info("Logo found locally: %s", p)
            return dest
    log.warning("Logo not found: %s", logo_filename)
    return None


def get_font(work_dir: str, font_filename: str) -> Optional[str]:
    """Download font from GCS 'fonts/' prefix or find locally."""
    dest = os.path.join(work_dir, font_filename)
    if download_from_gcs("BoardFonts", font_filename, dest):
        return dest
    for base in (
        os.path.dirname(os.path.abspath(__file__)),
        os.getcwd(),
        "/app",
        os.path.join(os.getcwd(), "fonts"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts"),
    ):
        p = os.path.join(base, font_filename)
        if os.path.exists(p):
            shutil.copy2(p, dest)
            log.info("Font found locally: %s", p)
            return dest
    log.warning("Font not found: %s", font_filename)
    return None


# ════════════════════════════════════════════════════════════════════════════
# Font Registration  (supports font families — regular + bold)
# ════════════════════════════════════════════════════════════════════════════

def _find_bold_in_gcs(font_filename: str) -> Optional[str]:
    """
    Check if a bold variant of font_filename exists in GCS 'fonts/' prefix
    by listing blobs once (single API call) instead of trying multiple downloads.
    Returns the blob name (without 'fonts/' prefix) if found, else None.
    """
    return find_bold_font_in_gcs(font_filename)


def register_custom_font_family(
    work_dir: str,
    font_filename: str,
    family_name: str = "CustomFont",
) -> Tuple[str, str]:
    """
    Download font (regular + bold if available) from GCS and register
    a ReportLab font family.  Returns (regular_name, bold_name).
    """
    global _ACTIVE_FONT, _ACTIVE_FONT_BOLD

    reg_path = get_font(work_dir, font_filename)
    if not reg_path:
        log.warning("Custom font not available — falling back to Helvetica")
        _ACTIVE_FONT = DEFAULT_FONT
        _ACTIVE_FONT_BOLD = DEFAULT_FONT_BOLD
        return DEFAULT_FONT, DEFAULT_FONT_BOLD

    # Register regular weight
    reg_name = family_name
    try:
        pdfmetrics.registerFont(TTFont(reg_name, reg_path))
    except Exception as e:
        log.error("Failed to register regular font %s: %s", reg_path, e)
        _ACTIVE_FONT = DEFAULT_FONT
        _ACTIVE_FONT_BOLD = DEFAULT_FONT_BOLD
        return DEFAULT_FONT, DEFAULT_FONT_BOLD

    # Try to find and register bold weight (single list call, not N download attempts)
    bold_name = f"{family_name}-Bold"
    bold_registered = False
    bold_blob = _find_bold_in_gcs(font_filename)
    if bold_blob:
        bold_path = get_font(work_dir, bold_blob)
        if bold_path:
            try:
                pdfmetrics.registerFont(TTFont(bold_name, bold_path))
                bold_registered = True
                log.info("Registered bold font: %s from %s", bold_name, bold_path)
            except Exception:
                pass

    if not bold_registered:
        # Use same file as bold (won't look different but won't crash)
        try:
            pdfmetrics.registerFont(TTFont(bold_name, reg_path))
            log.info("No bold variant found — using regular weight as bold")
        except Exception:
            bold_name = DEFAULT_FONT_BOLD

    # Register font family so <b> tags in Paragraphs use the bold variant
    try:
        registerFontFamily(
            family_name,
            normal=reg_name,
            bold=bold_name,
            italic=reg_name,       # use regular for italic if unavailable
            boldItalic=bold_name,  # use bold for boldItalic
        )
    except Exception as e:
        log.warning("registerFontFamily failed: %s", e)

    log.info("Registered font family '%s' (regular=%s, bold=%s)", family_name, reg_name, bold_name)
    _ACTIVE_FONT = reg_name
    _ACTIVE_FONT_BOLD = bold_name
    return reg_name, bold_name


# ════════════════════════════════════════════════════════════════════════════
# HTML Escape Helper
# ════════════════════════════════════════════════════════════════════════════

def _html_escape(text: str) -> str:
    """Escape text for use in ReportLab Paragraph (which parses a subset of HTML)."""
    if not text:
        return ""
    text = str(text)
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    return text


def _safe_paragraph(text: str, style) -> Paragraph:
    """Create a Paragraph with safe HTML-escaped text."""
    return Paragraph(_html_escape(text), style)


def _rich_paragraph(text: str, style) -> Paragraph:
    """Create a Paragraph allowing basic HTML like <b>, <i> for already-safe text."""
    return Paragraph(text, style)


# ════════════════════════════════════════════════════════════════════════════
# Plotly Chart Generation
# ════════════════════════════════════════════════════════════════════════════

# One-time flag: skip Plotly if Chrome/Kaleido is unavailable.
_PLOTLY_AVAILABLE: Optional[bool] = None


def _check_plotly_chrome() -> bool:
    """Check once whether Plotly can export images (Chrome + Kaleido).

    First performs a fast filesystem check for the Chrome binary;
    only falls through to a real render test when the binary exists.
    """
    global _PLOTLY_AVAILABLE
    if _PLOTLY_AVAILABLE is not None:
        return _PLOTLY_AVAILABLE

    # ── Fast pre-check: look for Chrome binary before attempting render ──
    import shutil
    chrome_found = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chrome")
    if not chrome_found:
        # Also check common Kaleido / Playwright download locations
        import pathlib
        home = pathlib.Path.home()
        candidate_dirs = [
            home / ".cache" / "ms-playwright",
            home / ".cache" / "chromium",
            home / ".local" / "share" / "pyppeteer",
        ]
        chrome_found = any(d.exists() and any(d.rglob("chrome*")) for d in candidate_dirs)

    if not chrome_found:
        _PLOTLY_AVAILABLE = False
        log.warning("Chrome binary not found — Plotly chart export disabled (using matplotlib)")
        return _PLOTLY_AVAILABLE

    # ── Chrome binary seems present — validate with a tiny render ──
    try:
        fig = go.Figure(data=[go.Bar(x=["test"], y=[1])])
        fig.to_image(format="png", width=100, height=100)
        _PLOTLY_AVAILABLE = True
        log.info("Plotly + Chrome/Kaleido available for chart export")
    except Exception as e:
        _PLOTLY_AVAILABLE = False
        log.warning("Plotly chart export unavailable (will use matplotlib): %s", e)
    return _PLOTLY_AVAILABLE


def _normalize_chart_data(chart_data: Dict[str, Any]) -> Tuple[List, List[Dict]]:
    """Extract and normalize labels + datasets from various Claude chart formats.

    Claude may output chart data in several structures:
      A) Canonical: {"data": {"labels": [...], "datasets": [{"label": ..., "values": [...]}]}}
      B) Flat:      {"labels": [...], "datasets": [...]}
      C) Alt keys:  {"data": {"categories": [...], "series": [...]}}
      D) Values as "data" per dataset: {"datasets": [{"label": ..., "data": [...]}]}

    Returns (labels, datasets) where each dataset dict is guaranteed to
    have a "values" key with a numeric list matching the length of labels.
    """
    # ── Locate the data mapping ──────────────────────────────────────
    # Try nested "data" key first, then fall back to chart_data root.
    data: Dict = chart_data.get("data", {})
    if not isinstance(data, dict):
        data = {}

    # ── Extract labels ───────────────────────────────────────────────
    labels = (
        data.get("labels")
        or data.get("categories")
        or data.get("x")
        or chart_data.get("labels")
        or chart_data.get("categories")
        or chart_data.get("x")
        or []
    )

    # ── Extract datasets ─────────────────────────────────────────────
    raw_datasets = (
        data.get("datasets")
        or data.get("series")
        or chart_data.get("datasets")
        or chart_data.get("series")
        or []
    )

    # Normalise each dataset: accept "values", "data", or "y" as the value array
    datasets: List[Dict] = []
    for ds in raw_datasets:
        if not isinstance(ds, dict):
            continue
        vals = ds.get("values") or ds.get("data") or ds.get("y") or []
        label = ds.get("label") or ds.get("name") or ""
        # Coerce stringified numbers to floats
        clean_vals: list = []
        for v in vals:
            try:
                clean_vals.append(float(v))
            except (ValueError, TypeError):
                clean_vals.append(0)
        datasets.append({"label": label, "values": clean_vals})

    # ── Match lengths ────────────────────────────────────────────────
    if labels and datasets:
        n = len(labels)
        for ds in datasets:
            vs = ds["values"]
            if len(vs) < n:
                vs.extend([0] * (n - len(vs)))
            elif len(vs) > n:
                ds["values"] = vs[:n]

    return labels, datasets


def generate_plotly_chart(chart_data: Dict[str, Any], output_path: str) -> bool:
    """Generate a chart using Plotly and save as PNG.
    
    Falls back to matplotlib if Chrome/Kaleido is not available.
    """
    # Skip Plotly entirely if Chrome isn't available — go straight to matplotlib.
    if not _check_plotly_chrome():
        return _generate_matplotlib_chart_fallback(chart_data, output_path)

    try:
        chart_type = chart_data.get("chart_type", "bar").lower()
        title = chart_data.get("title", "")
        x_label = chart_data.get("x_label", "")
        y_label = chart_data.get("y_label", "")
        labels, datasets = _normalize_chart_data(chart_data)

        if not datasets or not any(ds["values"] for ds in datasets):
            log.warning("Chart '%s' has no plottable data, skipping", title)
            return False

        fig = go.Figure()

        if chart_type in ("bar", "column"):
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Bar(
                    x=labels, y=ds["values"],
                    name=ds["label"] or f"Series {i+1}",
                    marker_color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)],
                ))

        elif chart_type == "stacked_bar":
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Bar(
                    x=labels, y=ds["values"],
                    name=ds["label"] or f"Series {i+1}",
                    marker_color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)],
                ))
            fig.update_layout(barmode="stack")

        elif chart_type == "line":
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Scatter(
                    x=labels, y=ds["values"],
                    mode="lines+markers",
                    name=ds["label"] or f"Series {i+1}",
                    line=dict(color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)], width=2.5),
                    marker=dict(size=8),
                ))

        elif chart_type == "pie":
            values = datasets[0]["values"]
            fig.add_trace(go.Pie(
                labels=labels, values=values,
                marker=dict(colors=PLOTLY_COLORS[:len(labels)]),
                textinfo="percent+label",
                hole=0.3,
            ))

        elif chart_type == "scatter":
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Scatter(
                    x=labels, y=ds["values"],
                    mode="markers",
                    name=ds["label"] or f"Series {i+1}",
                    marker=dict(color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)], size=10),
                ))

        elif chart_type in ("area", "stacked_area"):
            stackgroup = "one" if chart_type == "stacked_area" else None
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Scatter(
                    x=labels, y=ds["values"],
                    mode="lines",
                    fill="tonexty" if i > 0 else "tozeroy",
                    name=ds["label"] or f"Series {i+1}",
                    line=dict(color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)]),
                    stackgroup=stackgroup,
                ))

        elif chart_type in ("histogram", "hist"):
            values = datasets[0]["values"]
            fig.add_trace(go.Histogram(x=values, marker_color=PLOTLY_COLORS[0]))

        else:
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Bar(
                    x=labels, y=ds["values"],
                    name=ds["label"] or f"Series {i+1}",
                    marker_color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)],
                ))

        fig.update_layout(
            title=dict(text=title, font=dict(size=14, color="#003366")),
            xaxis_title=x_label,
            yaxis_title=y_label,
            template="plotly_white",
            width=900,
            height=480,
            margin=dict(l=70, r=50, t=60, b=70),
            legend=dict(
                orientation="h", yanchor="bottom", y=-0.25,
                xanchor="center", x=0.5,
                font=dict(size=11),
            ),
            font=dict(family="Arial, sans-serif", size=12, color="#333333"),
            plot_bgcolor="white",
            paper_bgcolor="white",
        )

        fig.write_image(output_path, format="png", scale=2)
        log.info("Plotly chart generated: %s", output_path)
        return True

    except Exception as e:
        log.error("Failed to generate Plotly chart: %s", e)
        return _generate_matplotlib_chart_fallback(chart_data, output_path)


def _generate_matplotlib_chart_fallback(
    chart_data: Dict[str, Any], output_path: str
) -> bool:
    """Fallback chart generation using matplotlib if Plotly/kaleido fails."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        chart_type = chart_data.get("chart_type", "bar").lower()
        title = chart_data.get("title", "")
        labels, datasets = _normalize_chart_data(chart_data)
        if not datasets or not any(ds["values"] for ds in datasets):
            log.warning("Matplotlib fallback: no plottable data for '%s'", title)
            return False

        values = datasets[0]["values"]
        plt.figure(figsize=(9, 4.8), dpi=200)

        if chart_type in ("bar", "column", "stacked_bar"):
            plt.bar(range(len(labels)), values, color="#3478bc")
            plt.xticks(range(len(labels)), labels, rotation=30, ha="right")
        elif chart_type == "line":
            plt.plot(range(len(labels)), values, marker="o", color="#3478bc", linewidth=2)
            plt.xticks(range(len(labels)), labels, rotation=30, ha="right")
        elif chart_type == "pie":
            plt.pie(values, labels=labels, autopct="%1.1f%%", startangle=90)
            plt.axis("equal")
        elif chart_type == "scatter":
            plt.scatter(range(len(labels)), values, color="#3478bc")
            plt.xticks(range(len(labels)), labels, rotation=30, ha="right")
        else:
            plt.bar(range(len(labels)), values, color="#3478bc")
            plt.xticks(range(len(labels)), labels, rotation=30, ha="right")

        if title:
            plt.title(title, fontsize=13, color="#003366")
        plt.tight_layout()
        plt.savefig(output_path, bbox_inches="tight")
        plt.close()
        log.info("Matplotlib fallback chart generated: %s", output_path)
        return True
    except Exception as e:
        log.error("Matplotlib fallback also failed: %s", e)
        return False


# ════════════════════════════════════════════════════════════════════════════
# Style Builders
# ════════════════════════════════════════════════════════════════════════════

def _build_styles(font_name: str, bold_font: str) -> Dict[str, ParagraphStyle]:
    """Build a comprehensive set of paragraph styles for reports."""
    return {
        "Title": ParagraphStyle(
            "Title", fontName=bold_font, fontSize=28, leading=36,
            alignment=TA_CENTER, textColor=BRAND_PRIMARY, spaceAfter=6,
        ),
        "Subtitle": ParagraphStyle(
            "Subtitle", fontName=font_name, fontSize=15, leading=20,
            alignment=TA_CENTER, textColor=BRAND_SECONDARY, spaceAfter=4,
        ),
        "Author": ParagraphStyle(
            "Author", fontName=font_name, fontSize=11, leading=16,
            alignment=TA_CENTER, textColor=BRAND_GRAY, spaceAfter=4,
        ),
        "DateStyle": ParagraphStyle(
            "DateStyle", fontName=font_name, fontSize=11, leading=16,
            alignment=TA_CENTER, textColor=BRAND_GRAY, spaceAfter=4,
        ),
        "Confidential": ParagraphStyle(
            "Confidential", fontName=font_name, fontSize=9, leading=12,
            alignment=TA_CENTER, textColor=colors.HexColor("#999999"),
        ),
        "SectionTitle": ParagraphStyle(
            "SectionTitle", fontName=bold_font, fontSize=16, leading=22,
            textColor=BRAND_PRIMARY, spaceBefore=18, spaceAfter=6,
            borderWidth=0, borderPadding=0,
        ),
        "SubsectionTitle": ParagraphStyle(
            "SubsectionTitle", fontName=bold_font, fontSize=13, leading=17,
            textColor=BRAND_SECONDARY, spaceBefore=14, spaceAfter=5,
        ),
        "SubsubsectionTitle": ParagraphStyle(
            "SubsubsectionTitle", fontName=bold_font, fontSize=11, leading=15,
            textColor=BRAND_DARK, spaceBefore=10, spaceAfter=4,
        ),
        "BodyText": ParagraphStyle(
            "BodyText", fontName=font_name, fontSize=10, leading=15,
            alignment=TA_JUSTIFY, textColor=colors.HexColor("#2A2A2A"),
            spaceAfter=6,
        ),
        "BulletText": ParagraphStyle(
            "BulletText", fontName=font_name, fontSize=10, leading=14,
            textColor=colors.HexColor("#2A2A2A"), leftIndent=0, spaceAfter=3,
        ),
        "TableCell": ParagraphStyle(
            "TableCell", fontName=font_name, fontSize=8.5, leading=11,
            textColor=colors.HexColor("#2A2A2A"), alignment=TA_LEFT,
        ),
        "TableHeader": ParagraphStyle(
            "TableHeader", fontName=bold_font, fontSize=8.5, leading=11,
            textColor=TABLE_HEADER_FG, alignment=TA_CENTER,
        ),
        "Caption": ParagraphStyle(
            "Caption", fontName=font_name, fontSize=9, leading=12,
            alignment=TA_CENTER, textColor=BRAND_GRAY,
            spaceBefore=4, spaceAfter=10,
        ),
        "KeyInsightLabel": ParagraphStyle(
            "KeyInsightLabel", fontName=bold_font, fontSize=10, leading=14,
            textColor=BRAND_PRIMARY,
        ),
        "KeyInsightBody": ParagraphStyle(
            "KeyInsightBody", fontName=font_name, fontSize=10, leading=14,
            textColor=colors.HexColor("#2A2A2A"),
        ),
        "Quote": ParagraphStyle(
            "Quote", fontName=font_name, fontSize=10, leading=14,
            alignment=TA_LEFT, textColor=colors.HexColor("#444444"),
            leftIndent=12, rightIndent=12, spaceBefore=6, spaceAfter=6,
        ),
        "TOCHeading": ParagraphStyle(
            "TOCHeading", fontName=bold_font, fontSize=18, leading=24,
            alignment=TA_CENTER, textColor=BRAND_PRIMARY,
            spaceBefore=20, spaceAfter=14,
        ),
        "ReferenceItem": ParagraphStyle(
            "ReferenceItem", fontName=font_name, fontSize=9, leading=13,
            textColor=colors.HexColor("#333333"),
            leftIndent=24, firstLineIndent=-24, spaceAfter=5,
        ),
        "FooterText": ParagraphStyle(
            "FooterText", fontName=font_name, fontSize=8, leading=10,
            textColor=BRAND_GRAY,
        ),
    }


def _build_presentation_styles(
    font_name: str, bold_font: str
) -> Dict[str, ParagraphStyle]:
    """Build larger paragraph styles for presentation slides."""
    return {
        "SlideTitle": ParagraphStyle(
            "SlideTitle", fontName=bold_font, fontSize=32, leading=40,
            alignment=TA_CENTER, textColor=BRAND_PRIMARY, spaceAfter=16,
        ),
        "SlideSubtitle": ParagraphStyle(
            "SlideSubtitle", fontName=font_name, fontSize=20, leading=26,
            alignment=TA_CENTER, textColor=BRAND_SECONDARY, spaceAfter=10,
        ),
        "SlideAuthor": ParagraphStyle(
            "SlideAuthor", fontName=font_name, fontSize=16, leading=22,
            alignment=TA_CENTER, textColor=BRAND_GRAY, spaceAfter=6,
        ),
        "SlideSectionTitle": ParagraphStyle(
            "SlideSectionTitle", fontName=bold_font, fontSize=26, leading=32,
            textColor=BRAND_PRIMARY, spaceBefore=8, spaceAfter=14,
        ),
        "SlideBody": ParagraphStyle(
            "SlideBody", fontName=font_name, fontSize=16, leading=22,
            alignment=TA_LEFT, textColor=colors.HexColor("#2A2A2A"),
            spaceAfter=8,
        ),
        "SlideBullet": ParagraphStyle(
            "SlideBullet", fontName=font_name, fontSize=15, leading=21,
            textColor=colors.HexColor("#2A2A2A"), leftIndent=0, spaceAfter=5,
        ),
        "SlideCaption": ParagraphStyle(
            "SlideCaption", fontName=font_name, fontSize=12, leading=16,
            alignment=TA_CENTER, textColor=BRAND_GRAY,
            spaceBefore=4, spaceAfter=8,
        ),
        "SlideTableCell": ParagraphStyle(
            "SlideTableCell", fontName=font_name, fontSize=12, leading=16,
            textColor=colors.HexColor("#2A2A2A"), alignment=TA_LEFT,
        ),
        "SlideTableHeader": ParagraphStyle(
            "SlideTableHeader", fontName=bold_font, fontSize=12, leading=16,
            textColor=TABLE_HEADER_FG, alignment=TA_CENTER,
        ),
        "SlideKeyInsight": ParagraphStyle(
            "SlideKeyInsight", fontName=font_name, fontSize=14, leading=19,
            textColor=BRAND_PRIMARY,
        ),
    }


# ════════════════════════════════════════════════════════════════════════════
# Custom Flowables
# ════════════════════════════════════════════════════════════════════════════

class ColorBar(Flowable):
    """A horizontal colored bar (used on title pages and section breaks)."""
    def __init__(self, width, height=3, color=BRAND_PRIMARY):
        super().__init__()
        self.width = width
        self.height = height
    def wrap(self, aW, aH):
        return (self.width, self.height)
    def draw(self):
        self.canv.setFillColor(BRAND_PRIMARY)
        self.canv.rect(0, 0, self.width, self.height, fill=1, stroke=0)


class GradientBar(Flowable):
    """A gradient bar from primary to accent color."""
    def __init__(self, width, height=4):
        super().__init__()
        self.width = width
        self.height = height
    def wrap(self, aW, aH):
        return (self.width, self.height)
    def draw(self):
        steps = 60
        sw = self.width / steps
        r1, g1, b1 = 0x00 / 255, 0x33 / 255, 0x66 / 255
        r2, g2, b2 = 0x5A / 255, 0x9B / 255, 0xD4 / 255
        for i in range(steps):
            t = i / steps
            r = r1 + (r2 - r1) * t
            g = g1 + (g2 - g1) * t
            b = b1 + (b2 - b1) * t
            self.canv.setFillColorRGB(r, g, b)
            self.canv.rect(i * sw, 0, sw + 1, self.height, fill=1, stroke=0)


class SectionSeparator(Flowable):
    """A thin horizontal line separator below section titles."""
    def __init__(self, width, color=BRAND_SECONDARY, thickness=1.2):
        super().__init__()
        self.width = width
        self.color = color
        self.thickness = thickness
    def wrap(self, aW, aH):
        return (self.width, self.thickness + 4)
    def draw(self):
        self.canv.setStrokeColor(self.color)
        self.canv.setLineWidth(self.thickness)
        self.canv.line(0, 2, self.width, 2)


class QuoteBar(Flowable):
    """A quote block with a colored left bar."""
    def __init__(self, text: str, width: float, font_name: str, font_size: float = 10):
        super().__init__()
        self.text = text
        self.box_width = width
        self.font_name = font_name
        self.font_size = font_size
        self._para = None
        self.height = 0
        self._calc()

    def _calc(self):
        style = ParagraphStyle(
            "quote_inner", fontName=self.font_name,
            fontSize=self.font_size, leading=self.font_size + 4,
            textColor=colors.HexColor("#444444"),
            alignment=TA_LEFT,
        )
        content_width = self.box_width - 20  # 4px bar + 16px padding
        self._para = Paragraph(
            f'<i>"{_html_escape(self.text)}"</i>', style
        )
        _, h = self._para.wrap(content_width, 2000)
        self.height = h + 16  # top + bottom padding

    def wrap(self, aW, aH):
        return (self.box_width, self.height)

    def draw(self):
        # Light background
        self.canv.setFillColor(BRAND_LIGHTER)
        self.canv.rect(0, 0, self.box_width, self.height, fill=1, stroke=0)
        # Left color bar
        self.canv.setFillColor(BRAND_SECONDARY)
        self.canv.rect(0, 0, 4, self.height, fill=1, stroke=0)
        # Text
        if self._para:
            self._para.drawOn(self.canv, 16, 8)


class KeyInsightBox(Flowable):
    """A highlighted box for key insights with icon-style header."""
    def __init__(self, text: str, width: float, font_name: str, bold_font: str):
        super().__init__()
        self.text = text
        self.box_width = width
        self.font_name = font_name
        self.bold_font = bold_font
        self._label = None
        self._body = None
        self.height = 0
        self._calc()

    def _calc(self):
        label_style = ParagraphStyle(
            "ki_label", fontName=self.bold_font, fontSize=9.5,
            leading=13, textColor=BRAND_PRIMARY,
        )
        body_style = ParagraphStyle(
            "ki_body", fontName=self.font_name, fontSize=10,
            leading=14, textColor=colors.HexColor("#2A2A2A"),
        )
        inner_w = self.box_width - 24
        self._label = Paragraph("KEY INSIGHT", label_style)
        self._body = Paragraph(_html_escape(self.text), body_style)
        _, lh = self._label.wrap(inner_w, 400)
        _, bh = self._body.wrap(inner_w, 2000)
        self.height = lh + bh + 24  # padding

    def wrap(self, aW, aH):
        return (self.box_width, self.height)

    def draw(self):
        # Background
        self.canv.setFillColor(BRAND_LIGHT)
        self.canv.roundRect(0, 0, self.box_width, self.height, 4, fill=1, stroke=0)
        # Left accent bar
        self.canv.setFillColor(BRAND_PRIMARY)
        self.canv.rect(0, 0, 4, self.height, fill=1, stroke=0)
        # Draw text
        y = self.height - 14
        if self._label:
            self._label.drawOn(self.canv, 14, y - 10)
            y -= 16
        if self._body:
            self._body.drawOn(self.canv, 14, 8)


# ════════════════════════════════════════════════════════════════════════════
# Header / Footer Callbacks
# ════════════════════════════════════════════════════════════════════════════

def _make_header_footer(
    logo_path: Optional[str], header_left: str, footer_left: str,
    font_name: str = DEFAULT_FONT, bold_font: str = DEFAULT_FONT_BOLD,
):
    """Return a function for drawing headers and footers on content pages."""

    def _draw(canvas_obj, doc):
        canvas_obj.saveState()
        w, h = doc.pagesize

        y_header = h - doc.topMargin + 18
        # Header line
        canvas_obj.setStrokeColor(BRAND_PRIMARY)
        canvas_obj.setLineWidth(1.2)
        canvas_obj.line(doc.leftMargin, y_header, w - doc.rightMargin, y_header)

        # Header-left text (uses custom font)
        canvas_obj.setFont(bold_font, 9)
        canvas_obj.setFillColor(BRAND_PRIMARY)
        canvas_obj.drawString(doc.leftMargin, y_header + 6, header_left[:50])

        # Header-right logo
        if logo_path and os.path.exists(logo_path):
            try:
                canvas_obj.drawImage(
                    logo_path,
                    w - doc.rightMargin - 1.8 * cm, y_header + 2,
                    width=1.6 * cm, height=0.9 * cm,
                    preserveAspectRatio=True, mask="auto",
                )
            except Exception:
                pass

        # Footer line
        y_footer = doc.bottomMargin - 18
        canvas_obj.setStrokeColor(BRAND_LIGHT_GRAY)
        canvas_obj.setLineWidth(0.8)
        canvas_obj.line(doc.leftMargin, y_footer, w - doc.rightMargin, y_footer)

        # Footer-left text
        canvas_obj.setFont(font_name, 8)
        canvas_obj.setFillColor(BRAND_GRAY)
        canvas_obj.drawString(doc.leftMargin, y_footer - 12, footer_left)

        # Footer-center: confidential
        canvas_obj.setFont(font_name, 7)
        canvas_obj.setFillColor(colors.HexColor("#999999"))
        canvas_obj.drawCentredString(w / 2, y_footer - 12, "Confidential")

        # Footer-right page number
        canvas_obj.setFont(font_name, 8)
        canvas_obj.setFillColor(BRAND_GRAY)
        canvas_obj.drawRightString(
            w - doc.rightMargin, y_footer - 12, f"Page {doc.page}"
        )

        canvas_obj.restoreState()

    return _draw


def _make_presentation_header_footer(
    logo_path: Optional[str], header_left: str, footer_left: str,
    font_name: str = DEFAULT_FONT, bold_font: str = DEFAULT_FONT_BOLD,
):
    """Return a function for drawing headers/footers on presentation slides."""

    def _draw(canvas_obj, doc):
        canvas_obj.saveState()
        w, h = doc.pagesize

        # Header line
        y_header = h - 1 * cm
        canvas_obj.setStrokeColor(BRAND_PRIMARY)
        canvas_obj.setLineWidth(1.5)
        canvas_obj.line(1 * cm, y_header, w - 1 * cm, y_header)

        canvas_obj.setFont(bold_font, 10)
        canvas_obj.setFillColor(BRAND_PRIMARY)
        canvas_obj.drawString(1.2 * cm, y_header + 6, header_left[:45])

        if logo_path and os.path.exists(logo_path):
            try:
                canvas_obj.drawImage(
                    logo_path,
                    w - 1 * cm - 2 * cm, y_header + 2,
                    width=2 * cm, height=1 * cm,
                    preserveAspectRatio=True, mask="auto",
                )
            except Exception:
                pass

        # Footer line
        y_footer = 0.8 * cm
        canvas_obj.setStrokeColor(BRAND_LIGHT_GRAY)
        canvas_obj.setLineWidth(0.8)
        canvas_obj.line(1 * cm, y_footer, w - 1 * cm, y_footer)

        canvas_obj.setFont(font_name, 9)
        canvas_obj.setFillColor(BRAND_GRAY)
        canvas_obj.drawString(1.2 * cm, y_footer - 11, footer_left)

        canvas_obj.drawRightString(
            w - 1.2 * cm, y_footer - 11, f"Slide {doc.page}"
        )

        canvas_obj.restoreState()

    return _draw


# ════════════════════════════════════════════════════════════════════════════
# Document Template Classes
# ════════════════════════════════════════════════════════════════════════════

class ReportDocTemplate(BaseDocTemplate):
    """Custom doc template that tracks headings for TOC generation and
    maintains a section counter for numbered headings."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._section_counter = 0
        self._subsection_counter = 0

    def afterFlowable(self, flowable):
        """Register TOC entries from heading paragraphs."""
        if isinstance(flowable, Paragraph):
            sn = flowable.style.name
            text = flowable.getPlainText()
            if sn == "SectionTitle":
                key = f"section_{self.page}_{id(flowable)}"
                self.canv.bookmarkPage(key)
                self.notify("TOCEntry", (0, text, self.page, key))
            elif sn == "SubsectionTitle":
                key = f"subsection_{self.page}_{id(flowable)}"
                self.canv.bookmarkPage(key)
                self.notify("TOCEntry", (1, text, self.page, key))


# ════════════════════════════════════════════════════════════════════════════
# Content Renderers
# ════════════════════════════════════════════════════════════════════════════

def _render_content_block(
    block: Dict[str, Any],
    styles: Dict[str, ParagraphStyle],
    work_dir: str,
    chart_counter: List[int],
    available_width: float,
    font_name: str = DEFAULT_FONT,
    bold_font: str = DEFAULT_FONT_BOLD,
    section_counter: Optional[List[int]] = None,
) -> List[Any]:
    """
    Render a single content block into a list of ReportLab flowables.
    """
    block_type = block.get("type", "paragraph")
    flowables: List[Any] = []

    if block_type == "paragraph":
        text = block.get("text", "")
        if text:
            flowables.append(_safe_paragraph(text, styles["BodyText"]))

    elif block_type == "heading":
        level = block.get("level", 2)
        text = block.get("text", "")
        if level <= 1:
            flowables.append(Spacer(1, 6))
            flowables.append(_safe_paragraph(text, styles["SectionTitle"]))
            flowables.append(SectionSeparator(available_width))
            flowables.append(Spacer(1, 4))
        elif level == 2:
            flowables.append(_safe_paragraph(text, styles["SubsectionTitle"]))
        else:
            flowables.append(_safe_paragraph(text, styles["SubsubsectionTitle"]))

    elif block_type == "bullet_list":
        items = block.get("items", [])
        if items:
            bullet_items = [
                ListItem(
                    _safe_paragraph(it, styles["BulletText"]),
                    bulletColor=BRAND_SECONDARY,
                )
                for it in items
            ]
            flowables.append(
                ListFlowable(
                    bullet_items, bulletType="bullet",
                    bulletFontSize=7, leftIndent=20,
                    spaceBefore=4, spaceAfter=8,
                    bulletOffsetY=-1,
                )
            )

    elif block_type == "numbered_list":
        items = block.get("items", [])
        if items:
            num_items = [
                ListItem(_safe_paragraph(it, styles["BulletText"]))
                for it in items
            ]
            flowables.append(
                ListFlowable(
                    num_items, bulletType="1",
                    bulletFontSize=10, leftIndent=20,
                    spaceBefore=4, spaceAfter=8,
                )
            )

    elif block_type == "table":
        caption = block.get("caption", "")
        headers = block.get("headers", [])
        rows = block.get("rows", [])

        if headers or rows:
            num_cols = max(
                len(headers) if headers else 0,
                max((len(r) for r in rows), default=0),
            )
            if num_cols == 0:
                return flowables

            col_width = available_width / num_cols

            # Build table with Paragraph cells for proper text wrapping
            table_data = []
            if headers:
                hdr_row = [
                    Paragraph(_html_escape(str(h)), styles["TableHeader"])
                    for h in headers
                ]
                # Pad if short
                while len(hdr_row) < num_cols:
                    hdr_row.append(Paragraph("", styles["TableHeader"]))
                table_data.append(hdr_row)

            for row in rows:
                data_row = [
                    Paragraph(_html_escape(str(c)), styles["TableCell"])
                    for c in row
                ]
                while len(data_row) < num_cols:
                    data_row.append(Paragraph("", styles["TableCell"]))
                table_data.append(data_row)

            t = Table(table_data, colWidths=[col_width] * num_cols, repeatRows=1)

            cmds = [
                ("BACKGROUND", (0, 0), (-1, 0), TABLE_HEADER_BG),
                ("TEXTCOLOR", (0, 0), (-1, 0), TABLE_HEADER_FG),
                ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                # Booktabs-style rules: thick top, thin mid, thick bottom
                ("LINEABOVE", (0, 0), (-1, 0), 1.5, BRAND_PRIMARY),
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, BRAND_PRIMARY),
                ("LINEBELOW", (0, -1), (-1, -1), 1.5, BRAND_PRIMARY),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
            # Alternating row colors
            for i in range(1, len(table_data)):
                if i % 2 == 0:
                    cmds.append(("BACKGROUND", (0, i), (-1, i), TABLE_ALT_ROW))

            t.setStyle(TableStyle(cmds))
            flowables.append(Spacer(1, 4))
            flowables.append(t)
            if caption:
                flowables.append(_safe_paragraph(caption, styles["Caption"]))
            flowables.append(Spacer(1, 6))

    elif block_type == "chart":
        chart_counter[0] += 1
        chart_path = os.path.join(work_dir, f"chart_{chart_counter[0]}.png")

        if generate_plotly_chart(block, chart_path):
            img_width = min(available_width * 0.92, 6.2 * inch)
            img_height = img_width * 0.53
            try:
                img = Image(chart_path, width=img_width, height=img_height)
                img.hAlign = "CENTER"
                flowables.append(Spacer(1, 8))
                flowables.append(img)
                caption = block.get("title", "")
                if caption:
                    fig_label = f"Figure {chart_counter[0]}: {caption}"
                    flowables.append(_safe_paragraph(fig_label, styles["Caption"]))
                flowables.append(Spacer(1, 8))
            except Exception as e:
                log.error("Failed to embed chart image: %s", e)

    elif block_type == "key_insight":
        text = block.get("text", "")
        if text:
            flowables.append(Spacer(1, 4))
            flowables.append(
                KeyInsightBox(text, available_width - 10, font_name, bold_font)
            )
            flowables.append(Spacer(1, 6))

    elif block_type == "quote":
        text = block.get("text", "")
        if text:
            flowables.append(Spacer(1, 4))
            flowables.append(QuoteBar(text, available_width - 20, font_name))
            flowables.append(Spacer(1, 6))

    elif block_type == "spacer":
        height = block.get("height", 12)
        flowables.append(Spacer(1, height))

    return flowables


def _render_presentation_block(
    block: Dict[str, Any],
    styles: Dict[str, ParagraphStyle],
    work_dir: str,
    chart_counter: List[int],
    available_width: float,
    font_name: str = DEFAULT_FONT,
    bold_font: str = DEFAULT_FONT_BOLD,
) -> List[Any]:
    """Render a content block for presentation slides."""
    block_type = block.get("type", "paragraph")
    flowables: List[Any] = []

    if block_type == "paragraph":
        text = block.get("text", "")
        if text:
            flowables.append(_safe_paragraph(text, styles["SlideBody"]))

    elif block_type == "heading":
        text = block.get("text", "")
        if text:
            flowables.append(_safe_paragraph(text, styles["SlideSectionTitle"]))

    elif block_type == "bullet_list":
        items = block.get("items", [])
        if items:
            bullet_items = [
                ListItem(
                    _safe_paragraph(it, styles["SlideBullet"]),
                    bulletColor=BRAND_SECONDARY, bulletFontSize=10,
                )
                for it in items
            ]
            flowables.append(
                ListFlowable(
                    bullet_items, bulletType="bullet",
                    bulletFontSize=10, leftIndent=30,
                    spaceBefore=6, spaceAfter=10,
                )
            )

    elif block_type == "numbered_list":
        items = block.get("items", [])
        if items:
            num_items = [
                ListItem(_safe_paragraph(it, styles["SlideBullet"]))
                for it in items
            ]
            flowables.append(
                ListFlowable(
                    num_items, bulletType="1",
                    bulletFontSize=14, leftIndent=30,
                    spaceBefore=6, spaceAfter=10,
                )
            )

    elif block_type == "table":
        headers = block.get("headers", [])
        rows = block.get("rows", [])
        if headers or rows:
            num_cols = max(
                len(headers) if headers else 0,
                max((len(r) for r in rows), default=0),
            )
            if num_cols == 0:
                return flowables

            col_width = available_width / num_cols
            table_data = []

            if headers:
                hdr_row = [
                    Paragraph(_html_escape(str(h)), styles["SlideTableHeader"])
                    for h in headers
                ]
                while len(hdr_row) < num_cols:
                    hdr_row.append(Paragraph("", styles["SlideTableHeader"]))
                table_data.append(hdr_row)

            for row in rows:
                data_row = [
                    Paragraph(_html_escape(str(c)), styles["SlideTableCell"])
                    for c in row
                ]
                while len(data_row) < num_cols:
                    data_row.append(Paragraph("", styles["SlideTableCell"]))
                table_data.append(data_row)

            t = Table(table_data, colWidths=[col_width] * num_cols)
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), TABLE_HEADER_BG),
                ("TEXTCOLOR", (0, 0), (-1, 0), TABLE_HEADER_FG),
                ("LINEABOVE", (0, 0), (-1, 0), 1.5, BRAND_PRIMARY),
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, BRAND_PRIMARY),
                ("LINEBELOW", (0, -1), (-1, -1), 1.5, BRAND_PRIMARY),
                ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]))
            for i in range(1, len(table_data)):
                if i % 2 == 0:
                    t.setStyle(TableStyle([
                        ("BACKGROUND", (0, i), (-1, i), TABLE_ALT_ROW),
                    ]))
            flowables.append(t)

    elif block_type == "chart":
        chart_counter[0] += 1
        chart_path = os.path.join(work_dir, f"chart_{chart_counter[0]}.png")
        if generate_plotly_chart(block, chart_path):
            img_width = min(available_width * 0.85, 9 * inch)
            img_height = img_width * 0.5
            try:
                img = Image(chart_path, width=img_width, height=img_height)
                img.hAlign = "CENTER"
                flowables.append(Spacer(1, 6))
                flowables.append(img)
                caption = block.get("title", "")
                if caption:
                    flowables.append(
                        _safe_paragraph(
                            f"Figure {chart_counter[0]}: {caption}",
                            styles["SlideCaption"],
                        )
                    )
            except Exception as e:
                log.error("Failed to embed chart: %s", e)

    elif block_type == "key_insight":
        text = block.get("text", "")
        if text:
            para = Paragraph(
                f"<b>KEY INSIGHT:</b> {_html_escape(text)}",
                styles.get("SlideKeyInsight", styles["SlideBody"]),
            )
            t = Table([[para]], colWidths=[available_width - 40])
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), BRAND_LIGHT),
                ("LINEABOVE", (0, 0), (-1, 0), 2, BRAND_PRIMARY),
                ("TOPPADDING", (0, 0), (-1, -1), 12),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 12),
                ("LEFTPADDING", (0, 0), (-1, -1), 12),
                ("RIGHTPADDING", (0, 0), (-1, -1), 12),
            ]))
            flowables.append(t)

    elif block_type == "quote":
        text = block.get("text", "")
        if text:
            flowables.append(
                QuoteBar(text, available_width - 40, font_name, font_size=14)
            )

    return flowables


# ════════════════════════════════════════════════════════════════════════════
# Report PDF Builder
# ════════════════════════════════════════════════════════════════════════════

# Max references rendered — keeps the References section to a single page.
_MAX_RENDERED_REFS = 12


def build_report_pdf(content: Dict[str, Any], work_dir: str) -> bytes:
    """Build a professional A4 report PDF from structured JSON content."""
    metadata   = content.get("metadata", {})
    sections   = content.get("sections", [])
    references = content.get("references", [])[:_MAX_RENDERED_REFS]

    title       = metadata.get("title", "Market Research Report")
    subtitle    = metadata.get("subtitle", "")
    author      = metadata.get("author", "Market Research Team")
    date_str    = metadata.get("date", datetime.now().strftime("%B %Y"))
    logo_file   = metadata.get("logo_file", "bgsw_logo.png")
    font_file   = metadata.get("font_file", "BoschSansRegular.ttf")
    header_left = metadata.get("header_left", title[:45])
    footer_left = metadata.get("footer_left", "BGSW/BDO")

    # ── Download assets & register font ──────────────────────────────────
    logo_path = get_logo(work_dir, logo_file)
    font_name, bold_font = register_custom_font_family(
        work_dir, font_file, "ReportFont"
    )

    styles = _build_styles(font_name, bold_font)

    # ── Document setup ───────────────────────────────────────────────────
    output_path = os.path.join(work_dir, "report_output.pdf")
    page_w, page_h = A4

    content_frame = Frame(
        2.2 * cm, 2.2 * cm,
        page_w - 4.4 * cm, page_h - 5 * cm,
        id="content_frame",
    )
    title_frame = Frame(
        2 * cm, 2 * cm,
        page_w - 4 * cm, page_h - 4 * cm,
        id="title_frame",
    )

    hf_fn = _make_header_footer(
        logo_path, header_left, footer_left, font_name, bold_font
    )

    title_template = PageTemplate(
        id="TitlePage", frames=[title_frame],
        onPage=lambda c, d: None,
    )
    content_template = PageTemplate(
        id="ContentPage", frames=[content_frame],
        onPage=hf_fn,
    )

    doc = ReportDocTemplate(
        output_path, pagesize=A4,
        topMargin=2.8 * cm, bottomMargin=2.2 * cm,
        leftMargin=2.2 * cm, rightMargin=2.2 * cm,
    )
    doc.addPageTemplates([title_template, content_template])

    story: List[Any] = []
    chart_counter = [0]
    available_width = page_w - 4.4 * cm

    # ════════════════════════════════════════════════════════════════════
    # TITLE PAGE
    # ════════════════════════════════════════════════════════════════════
    story.append(Spacer(1, 1.5 * cm))

    if logo_path and os.path.exists(logo_path):
        try:
            logo_img = Image(logo_path, width=4.5 * cm, height=2.8 * cm)
            logo_img.hAlign = "CENTER"
            story.append(logo_img)
            story.append(Spacer(1, 1.5 * cm))
        except Exception:
            story.append(Spacer(1, 2.5 * cm))
    else:
        story.append(Spacer(1, 2.5 * cm))

    # Gradient accent bar
    story.append(GradientBar(available_width, 4))
    story.append(Spacer(1, 1 * cm))

    story.append(_safe_paragraph(title, styles["Title"]))
    if subtitle:
        story.append(Spacer(1, 0.3 * cm))
        story.append(_safe_paragraph(subtitle, styles["Subtitle"]))

    story.append(Spacer(1, 1.2 * cm))
    story.append(GradientBar(available_width, 2))
    story.append(Spacer(1, 1 * cm))

    story.append(
        _safe_paragraph(f"Prepared By: {author}", styles["Author"])
    )
    story.append(Spacer(1, 0.2 * cm))
    story.append(_safe_paragraph(date_str, styles["DateStyle"]))
    story.append(Spacer(1, 1 * cm))
    story.append(
        _safe_paragraph(
            "Confidential — For Internal Use Only", styles["Confidential"]
        )
    )

    # Switch to content template
    story.append(NextPageTemplate("ContentPage"))
    story.append(PageBreak())

    # ════════════════════════════════════════════════════════════════════
    # TABLE OF CONTENTS
    # ════════════════════════════════════════════════════════════════════
    story.append(_safe_paragraph("Table of Contents", styles["TOCHeading"]))
    story.append(Spacer(1, 0.4 * cm))

    toc = TableOfContents()
    toc.levelStyles = [
        ParagraphStyle(
            "TOC1", fontName=font_name, fontSize=12, leading=20,
            leftIndent=0, spaceBefore=4, spaceAfter=2,
            textColor=BRAND_PRIMARY,
        ),
        ParagraphStyle(
            "TOC2", fontName=font_name, fontSize=10, leading=16,
            leftIndent=24, spaceBefore=1, spaceAfter=1,
            textColor=colors.HexColor("#555555"),
        ),
    ]
    # dot leader
    toc.dotsMinLevel = 0
    story.append(toc)
    story.append(PageBreak())

    # ════════════════════════════════════════════════════════════════════
    # CONTENT SECTIONS (numbered)
    # ════════════════════════════════════════════════════════════════════
    section_num = 0
    for section in sections:
        section_title = section.get("title", "")
        section_content = section.get("content", [])
        section_num += 1

        if section_title:
            numbered_title = f"{section_num}. {section_title}"
            story.append(
                _safe_paragraph(numbered_title, styles["SectionTitle"])
            )
            story.append(SectionSeparator(available_width))
            story.append(Spacer(1, 6))

        subsection_num = 0
        for block in section_content:
            # Auto-number sub-headings
            bt = block.get("type", "")
            if bt == "heading" and block.get("level", 2) == 2:
                subsection_num += 1
                orig_text = block.get("text", "")
                block = dict(block)
                block["text"] = f"{section_num}.{subsection_num} {orig_text}"

            rendered = _render_content_block(
                block, styles, work_dir, chart_counter, available_width,
                font_name, bold_font,
            )
            story.extend(rendered)

    # ════════════════════════════════════════════════════════════════════
    # REFERENCES
    # ════════════════════════════════════════════════════════════════════
    if references:
        story.append(PageBreak())
        section_num += 1
        story.append(
            _safe_paragraph(
                f"{section_num}. References", styles["SectionTitle"]
            )
        )
        story.append(SectionSeparator(available_width))
        story.append(Spacer(1, 8))

        for i, ref in enumerate(references, 1):
            r_author = _html_escape(ref.get("author", "Unknown"))
            r_title  = _html_escape(ref.get("title", "Untitled"))
            r_year   = _html_escape(ref.get("year", "n.d."))
            r_source = _html_escape(ref.get("source", ""))
            r_url    = (ref.get("url") or "").strip()

            ref_html = f"[{i}] {r_author}. ({r_year}). {r_title}."
            if r_source:
                ref_html += f" {r_source}."
            if r_url:
                safe_url = _html_escape(r_url)
                ref_html += f' <a href="{safe_url}" color="blue">{safe_url}</a>'

            story.append(Paragraph(ref_html, styles["ReferenceItem"]))

    # ════════════════════════════════════════════════════════════════════
    # BUILD PDF (multiBuild for TOC page numbers)
    # ════════════════════════════════════════════════════════════════════
    actual_pages = 0
    try:
        doc.multiBuild(story)
        actual_pages = doc.page
    except Exception as e:
        log.error("multiBuild failed, trying single build: %s", e)
        doc2 = SimpleDocTemplate(
            output_path, pagesize=A4,
            topMargin=2.8 * cm, bottomMargin=2.2 * cm,
            leftMargin=2.2 * cm, rightMargin=2.2 * cm,
        )
        story_no_toc = [f for f in story if not isinstance(f, TableOfContents)]
        doc2.build(
            story_no_toc,
            onFirstPage=lambda c, d: None,
            onLaterPages=hf_fn,
        )
        actual_pages = doc2.page

    with open(output_path, "rb") as f:
        pdf_bytes = f.read()

    log.info(
        "Report PDF generated: %d bytes, %d pages, %d charts",
        len(pdf_bytes), actual_pages, chart_counter[0],
    )
    return pdf_bytes, actual_pages


# ════════════════════════════════════════════════════════════════════════════
# Presentation PDF Builder
# ════════════════════════════════════════════════════════════════════════════

def build_presentation_pdf(content: Dict[str, Any], work_dir: str) -> bytes:
    """Build a 16:9 landscape presentation PDF from structured JSON content."""
    metadata   = content.get("metadata", {})
    sections   = content.get("sections", [])
    references = content.get("references", [])[:_MAX_RENDERED_REFS]

    title       = metadata.get("title", "Market Research Presentation")
    subtitle    = metadata.get("subtitle", "")
    author      = metadata.get("author", "Market Research Team")
    date_str    = metadata.get("date", datetime.now().strftime("%B %Y"))
    logo_file   = metadata.get("logo_file", "bgsw_logo.png")
    font_file   = metadata.get("font_file", "BoschSansRegular.ttf")
    header_left = metadata.get("header_left", title[:40])
    footer_left = metadata.get("footer_left", "BGSW/BDO")

    logo_path = get_logo(work_dir, logo_file)
    font_name, bold_font = register_custom_font_family(
        work_dir, font_file, "PresentationFont"
    )
    styles = _build_presentation_styles(font_name, bold_font)

    output_path = os.path.join(work_dir, "presentation_output.pdf")
    page_w = 33.867 * cm
    page_h = 19.05 * cm

    slide_frame = Frame(
        1.5 * cm, 1.5 * cm,
        page_w - 3 * cm, page_h - 3 * cm,
        id="slide_frame",
    )
    title_frame = Frame(
        2 * cm, 2 * cm,
        page_w - 4 * cm, page_h - 4 * cm,
        id="title_frame",
    )

    pres_hf = _make_presentation_header_footer(
        logo_path, header_left, footer_left, font_name, bold_font
    )

    title_template = PageTemplate(
        id="TitleSlide", frames=[title_frame],
        onPage=lambda c, d: None,
    )
    content_template = PageTemplate(
        id="ContentSlide", frames=[slide_frame],
        onPage=pres_hf,
    )

    doc = BaseDocTemplate(
        output_path, pagesize=(page_w, page_h),
        topMargin=1.5 * cm, bottomMargin=1.5 * cm,
        leftMargin=1.5 * cm, rightMargin=1.5 * cm,
    )
    doc.addPageTemplates([title_template, content_template])

    story: List[Any] = []
    chart_counter = [0]
    available_width = page_w - 3 * cm

    # ── TITLE SLIDE ──────────────────────────────────────────────────
    story.append(Spacer(1, 2.5 * cm))

    if logo_path and os.path.exists(logo_path):
        try:
            logo_img = Image(logo_path, width=4.5 * cm, height=2.8 * cm)
            logo_img.hAlign = "CENTER"
            story.append(logo_img)
            story.append(Spacer(1, 1 * cm))
        except Exception:
            story.append(Spacer(1, 1.5 * cm))

    story.append(GradientBar(available_width * 0.6, 4))
    story.append(Spacer(1, 0.6 * cm))

    story.append(_safe_paragraph(title, styles["SlideTitle"]))
    if subtitle:
        story.append(_safe_paragraph(subtitle, styles["SlideSubtitle"]))

    story.append(Spacer(1, 0.6 * cm))
    story.append(_safe_paragraph(author, styles["SlideAuthor"]))
    story.append(_safe_paragraph(date_str, styles["SlideAuthor"]))

    # ── TABLE OF CONTENTS SLIDE ──────────────────────────────────────
    story.append(NextPageTemplate("ContentSlide"))
    story.append(PageBreak())

    story.append(
        _safe_paragraph("Table of Contents", styles["SlideSectionTitle"])
    )
    story.append(Spacer(1, 0.5 * cm))

    toc_items = []
    for i, section in enumerate(sections, 1):
        toc_items.append(
            ListItem(
                _safe_paragraph(
                    f"{section.get('title', f'Section {i}')}",
                    styles["SlideBody"],
                ),
                bulletColor=BRAND_SECONDARY,
            )
        )
    if toc_items:
        story.append(
            ListFlowable(
                toc_items, bulletType="1",
                bulletFontSize=14, leftIndent=40,
                spaceBefore=6, spaceAfter=6,
            )
        )

    # ── CONTENT SLIDES ───────────────────────────────────────────────
    for section in sections:
        story.append(PageBreak())
        section_title = section.get("title", "")
        section_content = section.get("content", [])

        if section_title:
            story.append(
                _safe_paragraph(section_title, styles["SlideSectionTitle"])
            )
            story.append(Spacer(1, 8))

        for block in section_content:
            rendered = _render_presentation_block(
                block, styles, work_dir, chart_counter, available_width,
                font_name, bold_font,
            )
            story.extend(rendered)

    # ── REFERENCES SLIDE ─────────────────────────────────────────────
    if references:
        story.append(PageBreak())
        story.append(
            _safe_paragraph("References", styles["SlideSectionTitle"])
        )
        story.append(Spacer(1, 8))

        for i, ref in enumerate(references, 1):
            ref_text = (
                f"[{i}] {ref.get('author', 'Unknown')}. "
                f"({ref.get('year', 'n.d.')}). "
                f"{ref.get('title', 'Untitled')}."
            )
            source = ref.get("source", "")
            if source:
                ref_text += f" {source}."
            story.append(_safe_paragraph(ref_text, styles["SlideBody"]))

    # ── THANK YOU SLIDE ──────────────────────────────────────────────
    story.append(PageBreak())
    story.append(Spacer(1, 3.5 * cm))
    story.append(_safe_paragraph("Thank You", styles["SlideTitle"]))
    story.append(Spacer(1, 0.8 * cm))
    story.append(
        _safe_paragraph(
            f"Questions? Contact: {author}", styles["SlideSubtitle"]
        )
    )

    # ── BUILD ────────────────────────────────────────────────────────
    doc.build(story)

    with open(output_path, "rb") as f:
        pdf_bytes = f.read()

    log.info(
        "Presentation PDF generated: %d bytes, %d charts",
        len(pdf_bytes), chart_counter[0],
    )
    return pdf_bytes


# ════════════════════════════════════════════════════════════════════════════
# PPTX Presentation Builder (python-pptx)
# ════════════════════════════════════════════════════════════════════════════

def build_presentation_pptx(
    content: Dict[str, Any],
    work_dir: str,
    target_slides: int = 10,
) -> Tuple[bytes, int, int]:
    """
    Build a 16:9 PPTX presentation from structured JSON content.

    Returns (pptx_bytes, charts_generated, slide_count).
    """
    from pptx import Presentation as PptxPresentation
    from pptx.util import Inches, Pt, Emu
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    from pptx.enum.chart import XL_CHART_TYPE

    metadata   = content.get("metadata", {})
    sections   = content.get("sections", [])
    references = content.get("references", [])[:_MAX_RENDERED_REFS]

    title       = metadata.get("title", "Market Research Presentation")
    subtitle    = metadata.get("subtitle", "")
    author      = metadata.get("author", "Market Research Team")
    date_str    = metadata.get("date", datetime.now().strftime("%B %Y"))
    logo_file   = metadata.get("logo_file", "bgsw_logo.png")
    font_file   = metadata.get("font_file", "BoschSansRegular.ttf")

    logo_path = get_logo(work_dir, logo_file)
    chart_counter = [0]

    # ── Brand colors ─────────────────────────────────────────────────
    PRIMARY   = RGBColor(0x00, 0x33, 0x66)
    SECONDARY = RGBColor(0x34, 0x78, 0xBC)
    ACCENT    = RGBColor(0x5A, 0x9B, 0xD4)
    LIGHT_BG  = RGBColor(0xE8, 0xF0, 0xFE)
    DARK_TEXT  = RGBColor(0x1A, 0x1A, 0x2E)
    GRAY_TEXT  = RGBColor(0x66, 0x66, 0x66)
    WHITE      = RGBColor(0xFF, 0xFF, 0xFF)

    # ── Trim sections to target_slides ───────────────────────────────
    # target_slides = user's desired TOTAL slide count.
    # Overhead: title(1) + TOC(1) + references(1) + thank-you(1) = 4
    overhead_slides = 2 + (1 if references else 0) + 1  # title + TOC + refs? + thank-you
    max_content_slides = max(4, target_slides - overhead_slides + 2)
    if len(sections) > max_content_slides:
        log.info(
            "Trimming sections from %d to %d for %d-slide target "
            "(%d overhead slides)",
            len(sections), max_content_slides, target_slides, overhead_slides,
        )
        keep_head = min(2, len(sections))
        keep_tail = min(2, len(sections) - keep_head)
        middle = sections[keep_head:len(sections) - keep_tail] if keep_tail else sections[keep_head:]
        middle_allowed = max(1, max_content_slides - keep_head - keep_tail)
        middle = middle[:middle_allowed]
        sections = (
            sections[:keep_head]
            + middle
            + (sections[-keep_tail:] if keep_tail else [])
        )

    # ── Create presentation ──────────────────────────────────────────
    prs = PptxPresentation()
    prs.slide_width  = Inches(13.333)
    prs.slide_height = Inches(7.5)

    blank_layout = prs.slide_layouts[6]  # Blank layout

    def _add_textbox(slide, left, top, width, height, text, font_size=18,
                     bold=False, color=DARK_TEXT, alignment=PP_ALIGN.LEFT):
        """Add a text box to a slide and return the text frame."""
        txBox = slide.shapes.add_textbox(left, top, width, height)
        tf = txBox.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.text = text
        p.font.size = Pt(font_size)
        p.font.bold = bold
        p.font.color.rgb = color
        p.alignment = alignment
        return tf

    def _add_accent_bar(slide, left, top, width, height=Pt(4)):
        """Add a colored accent bar."""
        shape = slide.shapes.add_shape(
            1,  # MSO_SHAPE.RECTANGLE
            left, top, width, height,
        )
        shape.fill.solid()
        shape.fill.fore_color.rgb = SECONDARY
        shape.line.fill.background()
        return shape

    # ════════════════════════════════════════════════════════════════
    # TITLE SLIDE
    # ════════════════════════════════════════════════════════════════
    slide = prs.slides.add_slide(blank_layout)

    # Background gradient (solid dark blue for simplicity)
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = RGBColor(0xF4, 0xF8, 0xFD)

    # Logo
    if logo_path and os.path.exists(logo_path):
        try:
            slide.shapes.add_picture(
                logo_path,
                Inches(5.2), Inches(0.5), Inches(3), Inches(1.8),
            )
        except Exception:
            pass

    # Accent bar
    _add_accent_bar(slide, Inches(2), Inches(2.6), Inches(9.333), Pt(6))

    # Title
    _add_textbox(
        slide, Inches(1.5), Inches(3), Inches(10.333), Inches(1.5),
        title, font_size=36, bold=True, color=PRIMARY,
        alignment=PP_ALIGN.CENTER,
    )

    # Subtitle
    if subtitle:
        _add_textbox(
            slide, Inches(2), Inches(4.3), Inches(9.333), Inches(0.8),
            subtitle, font_size=20, color=SECONDARY,
            alignment=PP_ALIGN.CENTER,
        )

    # Author & date
    _add_textbox(
        slide, Inches(2), Inches(5.5), Inches(9.333), Inches(0.5),
        f"{author}  |  {date_str}", font_size=14, color=GRAY_TEXT,
        alignment=PP_ALIGN.CENTER,
    )

    # ════════════════════════════════════════════════════════════════
    # TABLE OF CONTENTS SLIDE
    # ════════════════════════════════════════════════════════════════
    slide = prs.slides.add_slide(blank_layout)

    # Left decorative accent strip
    accent_strip = slide.shapes.add_shape(
        1, Inches(0), Inches(0), Inches(0.35), Inches(7.5),
    )
    accent_strip.fill.solid()
    accent_strip.fill.fore_color.rgb = PRIMARY
    accent_strip.line.fill.background()

    _add_textbox(
        slide, Inches(0.8), Inches(0.3), Inches(11.733), Inches(0.8),
        "Table of Contents", font_size=30, bold=True, color=PRIMARY,
        alignment=PP_ALIGN.LEFT,
    )
    _add_accent_bar(slide, Inches(0.8), Inches(1.1), Inches(4), Pt(4))

    # Render each section as a numbered card-style row
    toc_top = 1.5
    num_sections = len(sections)
    available_h = 5.3  # inches available for TOC items
    row_h = min(0.7, available_h / max(num_sections, 1))
    row_gap = min(0.12, (available_h - row_h * num_sections) / max(num_sections, 1))

    for i, sec in enumerate(sections):
        y = toc_top + i * (row_h + row_gap)
        sec_title = sec.get("title", f"Section {i + 1}")

        # Number circle/badge
        badge = slide.shapes.add_shape(
            1, Inches(1.0), Inches(y + 0.05),
            Inches(0.45), Inches(row_h - 0.1),
        )
        badge.fill.solid()
        badge.fill.fore_color.rgb = PRIMARY
        badge.line.fill.background()
        btf = badge.text_frame
        btf.word_wrap = False
        bp = btf.paragraphs[0]
        bp.text = f"{i + 1:02d}"
        bp.font.size = Pt(14)
        bp.font.bold = True
        bp.font.color.rgb = WHITE
        bp.alignment = PP_ALIGN.CENTER

        # Section title
        _add_textbox(
            slide, Inches(1.65), Inches(y),
            Inches(9.5), Inches(row_h),
            sec_title, font_size=16, bold=False, color=DARK_TEXT,
        )

        # Subtle separator line
        if i < num_sections - 1:
            sep = slide.shapes.add_shape(
                1, Inches(1.0), Inches(y + row_h + row_gap * 0.3),
                Inches(10.2), Pt(1),
            )
            sep.fill.solid()
            sep.fill.fore_color.rgb = RGBColor(0xDD, 0xDD, 0xDD)
            sep.line.fill.background()

    # ════════════════════════════════════════════════════════════════
    # CONTENT SLIDES — layout constants (in inches)
    # ════════════════════════════════════════════════════════════════
    _C_TOP        = 1.3     # first content element y-position
    _C_LEFT       = 0.8
    _C_WIDTH      = 11.733
    _S_BOTTOM     = 6.8     # max y before footer area
    _ELEM_GAP     = 0.15    # vertical gap between elements

    def _est_text_h(text, font_pt, width_in):
        """Estimate rendered text height in inches from char count."""
        if not text:
            return 0.3
        chars_per_line = max(1, int(width_in * 72 / (font_pt * 0.55)))
        lines = sum(max(1, -(-len(p) // chars_per_line))
                     for p in text.split("\n"))
        return lines * font_pt * 1.4 / 72 + 0.08

    def _new_content_slide(title_text, continuation=False):
        """Create a content slide with a section title header."""
        sl = prs.slides.add_slide(blank_layout)
        label = title_text + " (cont.)" if continuation else title_text
        if label:
            _add_textbox(
                sl, Inches(_C_LEFT), Inches(0.3),
                Inches(_C_WIDTH), Inches(0.7),
                label, font_size=26, bold=True, color=PRIMARY,
            )
            _add_accent_bar(
                sl, Inches(_C_LEFT), Inches(0.95), Inches(3.5), Pt(3),
            )
        return sl

    def _estimate_block_height(block):
        """Pre-estimate a block's height in inches (without rendering)."""
        btype = block.get("type", "paragraph")
        if btype == "paragraph":
            text = block.get("text", "")
            return max(_est_text_h(text, 14, _C_WIDTH), 0.4) if text else 0
        elif btype == "heading":
            text = block.get("text", "")
            fsize = 22 if block.get("level", 2) <= 2 else 18
            return max(_est_text_h(text, fsize, _C_WIDTH), 0.35) if text else 0
        elif btype in ("bullet_list", "numbered_list"):
            items = block.get("items", [])[:8]
            if not items:
                return 0
            item_w = _C_WIDTH - 0.3
            return sum(max(_est_text_h(it, 13, item_w), 0.22) for it in items) + 0.1
        elif btype == "table":
            headers = block.get("headers", [])
            rows = block.get("rows", [])
            if not headers and not rows:
                return 0
            total_rows = (1 if headers else 0) + min(len(rows), 6)
            return 0.38 * total_rows + 0.15
        elif btype == "chart":
            return 3.8
        elif btype == "key_insight":
            text = block.get("text", "")
            return max(_est_text_h(f"KEY INSIGHT: {text}", 13, _C_WIDTH - 0.3), 0.5) if text else 0
        elif btype == "quote":
            text = block.get("text", "")
            return max(_est_text_h(f'"{text}"', 14, _C_WIDTH - 1.0), 0.4) if text else 0
        return 0.4

    for section in sections:
        section_title = section.get("title", "")
        section_content = section.get("content", [])

        # Pre-pass: estimate total content height to calculate even spacing
        block_heights = [_estimate_block_height(b) for b in section_content]
        non_zero = [(i, h) for i, h in enumerate(block_heights) if h > 0]
        total_content_h = sum(h for _, h in non_zero)
        available_h = _S_BOTTOM - _C_TOP
        num_blocks = len(non_zero)

        if num_blocks > 0 and total_content_h < available_h * 0.85:
            extra_space = available_h - total_content_h
            elem_gap = min(0.5, extra_space / (num_blocks + 1))
            start_offset = elem_gap * 0.4
        else:
            elem_gap = _ELEM_GAP
            start_offset = 0

        slide = _new_content_slide(section_title)
        cur_y = _C_TOP + start_offset

        for block in section_content:
            block_type = block.get("type", "paragraph")

            if block_type == "paragraph":
                text = block.get("text", "")
                if not text:
                    continue
                est_h = max(_est_text_h(text, 14, _C_WIDTH), 0.4)
                if cur_y + est_h > _S_BOTTOM:
                    slide = _new_content_slide(section_title, continuation=True)
                    cur_y = _C_TOP
                _add_textbox(
                    slide, Inches(_C_LEFT), Inches(cur_y),
                    Inches(_C_WIDTH), Inches(est_h),
                    text, font_size=14, color=DARK_TEXT,
                )
                cur_y += est_h + elem_gap

            elif block_type == "heading":
                text = block.get("text", "")
                if not text:
                    continue
                level = block.get("level", 2)
                fsize = 22 if level <= 2 else 18
                est_h = max(_est_text_h(text, fsize, _C_WIDTH), 0.35)
                if cur_y + est_h > _S_BOTTOM:
                    slide = _new_content_slide(section_title, continuation=True)
                    cur_y = _C_TOP
                _add_textbox(
                    slide, Inches(_C_LEFT), Inches(cur_y),
                    Inches(_C_WIDTH), Inches(est_h),
                    text, font_size=fsize, bold=True, color=SECONDARY,
                )
                cur_y += est_h + elem_gap

            elif block_type in ("bullet_list", "numbered_list"):
                items = block.get("items", [])
                if not items:
                    continue
                items = items[:8]
                item_width = _C_WIDTH - 0.3
                total_h = sum(
                    max(_est_text_h(it, 13, item_width), 0.22) for it in items
                ) + 0.1
                if cur_y + total_h > _S_BOTTOM:
                    slide = _new_content_slide(section_title, continuation=True)
                    cur_y = _C_TOP
                txBox = slide.shapes.add_textbox(
                    Inches(_C_LEFT + 0.3), Inches(cur_y),
                    Inches(item_width), Inches(total_h),
                )
                tf = txBox.text_frame
                tf.word_wrap = True
                for j, item in enumerate(items):
                    p = tf.add_paragraph() if j > 0 else tf.paragraphs[0]
                    prefix = f"{j+1}. " if block_type == "numbered_list" else "\u2022 "
                    p.text = f"{prefix}{item}"
                    p.font.size = Pt(13)
                    p.font.color.rgb = DARK_TEXT
                    p.space_after = Pt(4)
                cur_y += total_h + elem_gap

            elif block_type == "table":
                headers = block.get("headers", [])
                rows = block.get("rows", [])
                if not headers and not rows:
                    continue
                num_cols = max(len(headers), max((len(r) for r in rows), default=0))
                if num_cols == 0:
                    continue
                num_rows_display = min(len(rows), 6)
                total_rows = (1 if headers else 0) + num_rows_display
                row_h = 0.38
                table_h = row_h * total_rows + 0.15
                if cur_y + table_h > _S_BOTTOM:
                    slide = _new_content_slide(section_title, continuation=True)
                    cur_y = _C_TOP
                tbl = slide.shapes.add_table(
                    total_rows, num_cols,
                    Inches(_C_LEFT), Inches(cur_y),
                    Inches(_C_WIDTH), Inches(row_h * total_rows),
                )
                table = tbl.table

                row_idx = 0
                if headers:
                    for c, h in enumerate(headers[:num_cols]):
                        cell = table.cell(0, c)
                        cell.text = str(h)
                        for paragraph in cell.text_frame.paragraphs:
                            paragraph.font.size = Pt(11)
                            paragraph.font.bold = True
                            paragraph.font.color.rgb = WHITE
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = PRIMARY
                    row_idx = 1

                for r_i, row in enumerate(rows[:num_rows_display]):
                    for c, val in enumerate(row[:num_cols]):
                        cell = table.cell(row_idx, c)
                        cell.text = str(val)
                        for paragraph in cell.text_frame.paragraphs:
                            paragraph.font.size = Pt(10)
                            paragraph.font.color.rgb = DARK_TEXT
                        if r_i % 2 == 1:
                            cell.fill.solid()
                            cell.fill.fore_color.rgb = RGBColor(0xF5, 0xF8, 0xFC)
                    row_idx += 1

                cur_y += table_h + elem_gap

            elif block_type == "chart":
                chart_counter[0] += 1
                chart_path = os.path.join(work_dir, f"chart_{chart_counter[0]}.png")
                if not generate_plotly_chart(block, chart_path):
                    continue
                remaining = _S_BOTTOM - cur_y
                chart_h = min(3.8, max(2.5, remaining - 0.2))
                chart_w = chart_h * 2.0
                if cur_y + chart_h + 0.2 > _S_BOTTOM:
                    slide = _new_content_slide(section_title, continuation=True)
                    cur_y = _C_TOP
                    remaining = _S_BOTTOM - cur_y
                    chart_h = min(3.8, remaining - 0.2)
                    chart_w = chart_h * 2.0
                x_offset = (_C_WIDTH - chart_w) / 2 + _C_LEFT
                try:
                    slide.shapes.add_picture(
                        chart_path,
                        Inches(x_offset), Inches(cur_y),
                        Inches(chart_w), Inches(chart_h),
                    )
                    cur_y += chart_h + elem_gap
                except Exception as e:
                    log.error("Failed to embed chart in PPTX: %s", e)

            elif block_type == "key_insight":
                text = block.get("text", "")
                if not text:
                    continue
                est_h = max(_est_text_h(f"KEY INSIGHT: {text}", 13, _C_WIDTH - 0.3), 0.5)
                if cur_y + est_h > _S_BOTTOM:
                    slide = _new_content_slide(section_title, continuation=True)
                    cur_y = _C_TOP
                shape = slide.shapes.add_shape(
                    1,  # Rectangle
                    Inches(_C_LEFT), Inches(cur_y),
                    Inches(_C_WIDTH), Inches(est_h),
                )
                shape.fill.solid()
                shape.fill.fore_color.rgb = LIGHT_BG
                shape.line.color.rgb = PRIMARY
                shape.line.width = Pt(1.5)

                tf = shape.text_frame
                tf.word_wrap = True
                p = tf.paragraphs[0]
                p.text = f"KEY INSIGHT: {text}"
                p.font.size = Pt(13)
                p.font.bold = True
                p.font.color.rgb = PRIMARY
                cur_y += est_h + elem_gap

            elif block_type == "quote":
                text = block.get("text", "")
                if not text:
                    continue
                q_text = f'"{text}"'
                q_width = _C_WIDTH - 1.0
                est_h = max(_est_text_h(q_text, 14, q_width), 0.4)
                if cur_y + est_h > _S_BOTTOM:
                    slide = _new_content_slide(section_title, continuation=True)
                    cur_y = _C_TOP
                _add_textbox(
                    slide, Inches(_C_LEFT + 0.5), Inches(cur_y),
                    Inches(q_width), Inches(est_h),
                    q_text, font_size=14, color=GRAY_TEXT,
                )
                cur_y += est_h + elem_gap

    # ════════════════════════════════════════════════════════════════
    # REFERENCES SLIDE(S)
    # ════════════════════════════════════════════════════════════════
    if references:
        all_ref_texts = []
        for i, ref in enumerate(references[:20], 1):
            ref_text = (
                f"[{i}] {ref.get('author', 'Unknown')}. "
                f"({ref.get('year', 'n.d.')}). "
                f"{ref.get('title', 'Untitled')}."
            )
            source = ref.get("source", "")
            if source:
                ref_text += f" {source}."
            r_url = (ref.get("url") or "").strip()
            if r_url:
                ref_text += f" {r_url}"
            all_ref_texts.append(ref_text)

        refs_per_slide = 8
        for chunk_start in range(0, len(all_ref_texts), refs_per_slide):
            chunk = all_ref_texts[chunk_start:chunk_start + refs_per_slide]
            slide = prs.slides.add_slide(blank_layout)
            label = "References" if chunk_start == 0 else "References (cont.)"
            _add_textbox(
                slide, Inches(0.8), Inches(0.4), Inches(11.733), Inches(0.7),
                label, font_size=28, bold=True, color=PRIMARY,
            )
            _add_accent_bar(slide, Inches(0.8), Inches(1.05), Inches(3), Pt(3))
            _add_textbox(
                slide, Inches(0.8), Inches(1.4), Inches(11.733), Inches(5.3),
                "\n".join(chunk), font_size=11, color=DARK_TEXT,
            )

    # ════════════════════════════════════════════════════════════════
    # THANK YOU SLIDE
    # ════════════════════════════════════════════════════════════════
    slide = prs.slides.add_slide(blank_layout)
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = RGBColor(0xF4, 0xF8, 0xFD)

    _add_textbox(
        slide, Inches(1.5), Inches(2.5), Inches(10.333), Inches(1.5),
        "Thank You", font_size=40, bold=True, color=PRIMARY,
        alignment=PP_ALIGN.CENTER,
    )
    _add_textbox(
        slide, Inches(2), Inches(4.2), Inches(9.333), Inches(0.8),
        f"Questions? Contact: {author}", font_size=18, color=SECONDARY,
        alignment=PP_ALIGN.CENTER,
    )

    # ── Save ─────────────────────────────────────────────────────────
    output_path = os.path.join(work_dir, "presentation_output.pptx")
    prs.save(output_path)

    with open(output_path, "rb") as f:
        pptx_bytes = f.read()

    slide_count = len(prs.slides)
    log.info(
        "PPTX presentation generated: %d bytes, %d slides, %d charts",
        len(pptx_bytes), slide_count, chart_counter[0],
    )
    return pptx_bytes, chart_counter[0], slide_count


# ════════════════════════════════════════════════════════════════════════════
# JSON Content Parser & Validator
# ════════════════════════════════════════════════════════════════════════════

def _repair_truncated_json(text: str) -> Optional[str]:
    """
    Attempt to repair JSON that was truncated by a token limit.

    Uses a stack-based approach:
    1. Scan to determine nesting state (open strings, brackets, braces).
    2. Close any open string.
    3. Strip trailing incomplete tokens (commas, colons, partial keys).
    4. Close all remaining open brackets/braces.
    5. If it still doesn't parse, trim back to the last comma and retry.
    """
    t = text.rstrip()

    # If it already parses, nothing to do
    try:
        json.loads(t)
        return t
    except json.JSONDecodeError:
        pass

    for _round in range(60):  # safety limit
        # ── Scan to determine state ──────────────────────────────────
        in_string = False
        stack: list[str] = []  # expected closing chars: '}' or ']'
        i = 0
        while i < len(t):
            ch = t[i]
            if in_string:
                if ch == '\\' and i + 1 < len(t):
                    i += 2  # skip escaped character
                    continue
                if ch == '"':
                    in_string = False
            else:
                if ch == '"':
                    in_string = True
                elif ch == '{':
                    stack.append('}')
                elif ch == '[':
                    stack.append(']')
                elif ch == '}':
                    if stack and stack[-1] == '}':
                        stack.pop()
                elif ch == ']':
                    if stack and stack[-1] == ']':
                        stack.pop()
            i += 1

        # ── Close unclosed string ────────────────────────────────────
        if in_string:
            t += '"'
            continue  # re-scan after closing the string

        # ── Strip trailing commas, colons, whitespace ────────────────
        stripped = t.rstrip(' \t\n\r')
        if stripped and stripped[-1] in (',', ':'):
            t = stripped[:-1]
            continue  # re-scan

        # ── Try closing all open brackets ────────────────────────────
        suffix = ''.join(reversed(stack))
        candidate = t + suffix

        try:
            result = json.loads(candidate)
            # Verify it's a dict with sections (basic sanity)
            if isinstance(result, dict):
                return candidate
            return candidate
        except json.JSONDecodeError:
            pass

        # ── Still broken — trim back to last complete value ──────────
        # Find the last comma (entry separator) that's reasonably near the end
        last_comma = t.rfind(',')
        last_open_brace = t.rfind('{')
        last_open_bracket = t.rfind('[')

        # Pick the best trim point (furthest back that's still in the last 50%)
        trim_candidates = []
        half = len(t) // 2
        if last_comma > half:
            trim_candidates.append(last_comma)
        if last_open_brace > half:
            trim_candidates.append(last_open_brace + 1)
        if last_open_bracket > half:
            trim_candidates.append(last_open_bracket + 1)

        if trim_candidates:
            # Trim to the furthest-back candidate (most conservative trim)
            trim_to = max(trim_candidates)
            ch_at = t[trim_to - 1] if trim_to > 0 else ''
            if ch_at == ',':
                t = t[:trim_to - 1]  # remove trailing comma and partial entry
            else:
                t = t[:trim_to]
            continue
        else:
            break  # nothing left to trim

    return None


def parse_content_json(raw_text: str) -> Dict[str, Any]:
    """Parse and validate JSON content from Claude's output.

    Includes a truncated-JSON repair layer so that responses cut short
    by the token limit are still usable.
    """
    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text)
    text = text.strip()

    # Find the JSON object boundaries
    first_brace = text.find("{")
    if first_brace > 0:
        text = text[first_brace:]

    # Only trim to last } if the text ends with } (i.e., JSON looks complete).
    # If it doesn't end with }, the JSON is likely truncated — leave it for repair.
    stripped_end = text.rstrip()
    if stripped_end.endswith("}"):
        last_brace = text.rfind("}")
        text = text[:last_brace + 1]

    # Remove trailing commas before } or ]
    text = re.sub(r",\s*([}\]])", r"\1", text)

    # ── First try: direct parse ──────────────────────────────────────────
    try:
        content = json.loads(text)
    except json.JSONDecodeError as first_err:
        log.warning("JSON direct parse failed: %s — attempting repair …", first_err)
        log.debug("Last 200 chars: %s", text[-200:])

        # ── Second try: repair truncated JSON ────────────────────────────
        repaired = _repair_truncated_json(text)
        if repaired is not None:
            try:
                content = json.loads(repaired)
                log.info(
                    "JSON repair succeeded (original %d chars → repaired %d chars)",
                    len(text), len(repaired),
                )
            except json.JSONDecodeError as repair_err:
                log.error("JSON repair also failed: %s", repair_err)
                log.error("First 500 chars: %s", text[:500])
                raise ValueError(f"Invalid JSON from Claude: {first_err}")
        else:
            log.error("JSON parse error: %s", first_err)
            log.error("First 500 chars: %s", text[:500])
            raise ValueError(f"Invalid JSON from Claude: {first_err}")

    if "sections" not in content:
        if isinstance(content, dict):
            content.setdefault("metadata", {})
            content.setdefault("sections", [])
            content.setdefault("references", [])
        else:
            raise ValueError("JSON content must be an object with 'sections' key")

    return content


def parse_references_json(raw_text: str) -> List[Dict[str, str]]:
    """Parse references JSON from Claude's output.

    Applies truncated-JSON repair if the initial parse fails.
    """
    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text)
    text = text.strip()
    text = re.sub(r",\s*([}\]])", r"\1", text)

    def _extract_refs(parsed):
        if isinstance(parsed, list):
            return [r for r in parsed if isinstance(r, dict)]
        if isinstance(parsed, dict) and "references" in parsed:
            return _extract_refs(parsed["references"])
        return []

    # Find array boundaries
    first_bracket = text.find("[")
    last_bracket = text.rfind("]")

    # ── Attempt 1: trim to complete array ────────────────────────────────
    if first_bracket != -1 and last_bracket != -1 and last_bracket > first_bracket:
        trimmed = text[first_bracket:last_bracket + 1]
        try:
            refs = _extract_refs(json.loads(trimmed))
            if refs:
                return refs
        except json.JSONDecodeError:
            pass

    # ── Attempt 2: parse full text ───────────────────────────────────────
    try:
        refs = _extract_refs(json.loads(text))
        if refs:
            return refs
    except json.JSONDecodeError:
        pass

    # ── Attempt 3: repair truncated JSON ─────────────────────────────────
    log.warning("References JSON parse failed — attempting repair")
    repair_target = text[first_bracket:] if first_bracket != -1 else text
    repaired = _repair_truncated_json(repair_target)
    if repaired:
        try:
            refs = _extract_refs(json.loads(repaired))
            if refs:
                log.info("References JSON repair succeeded — %d refs recovered", len(refs))
                return refs
        except json.JSONDecodeError:
            pass

    log.error("References JSON could not be parsed even after repair")
    return []


def parse_strategy_json(raw_text: str) -> List[Dict[str, Any]]:
    """Parse strategy section JSON from Claude's output into content blocks.

    Applies multiple recovery strategies including truncated-JSON repair
    and regex-based block extraction.
    Never falls back to dumping raw JSON as paragraph text.
    """
    text = raw_text.strip()
    # Strip markdown fences (```json ... ``` or ``` ... ```)
    text = re.sub(r"^```(?:json)?\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text)
    text = text.strip()
    # Strip trailing commas before closing brackets
    text = re.sub(r",\s*([}\]])", r"\1", text)

    def _extract_blocks(parsed):
        """Convert parsed JSON (list or dict) into a list of content block dicts."""
        if isinstance(parsed, list):
            blocks = []
            for b in parsed:
                if isinstance(b, dict):
                    # Accept blocks with 'type' or infer type from keys present
                    if "type" in b:
                        blocks.append(b)
                    elif "text" in b and "level" in b:
                        b["type"] = "heading"
                        blocks.append(b)
                    elif "text" in b:
                        b["type"] = "paragraph"
                        blocks.append(b)
                    elif "items" in b:
                        b["type"] = "bullet_list"
                        blocks.append(b)
            return blocks
        if isinstance(parsed, dict):
            if "content" in parsed and isinstance(parsed["content"], list):
                return _extract_blocks(parsed["content"])
            if "sections" in parsed and isinstance(parsed["sections"], list):
                all_blocks = []
                for sec in parsed["sections"]:
                    if isinstance(sec, dict):
                        if sec.get("title"):
                            all_blocks.append({"type": "heading", "level": 2, "text": sec["title"]})
                        if isinstance(sec.get("content"), list):
                            all_blocks.extend(_extract_blocks(sec["content"]))
                return all_blocks
            if "blocks" in parsed and isinstance(parsed["blocks"], list):
                return _extract_blocks(parsed["blocks"])
            # Dict with key-value pairs → convert to heading+content blocks
            blocks = []
            for key, value in parsed.items():
                if key in ("metadata", "title", "type"):
                    continue
                blocks.append({"type": "heading", "level": 2, "text": str(key)})
                if isinstance(value, str):
                    blocks.append({"type": "paragraph", "text": value})
                elif isinstance(value, list):
                    if value and isinstance(value[0], dict):
                        blocks.extend(_extract_blocks(value))
                    else:
                        blocks.append({
                            "type": "bullet_list",
                            "items": [str(v) for v in value],
                        })
                elif isinstance(value, dict):
                    if value.get("text"):
                        blocks.append({"type": "paragraph", "text": value["text"]})
            return blocks
        return []

    # ── Attempt 1: direct parse ──────────────────────────────────────────
    try:
        parsed = json.loads(text)
        blocks = _extract_blocks(parsed)
        if blocks:
            return blocks
    except json.JSONDecodeError:
        pass

    # ── Attempt 2: find the outermost JSON array [ … ] or object { … } ───
    first_bracket = text.find("[")
    first_brace = text.find("{")
    start = -1
    if first_bracket != -1 and first_brace != -1:
        start = min(first_bracket, first_brace)
    elif first_bracket != -1:
        start = first_bracket
    elif first_brace != -1:
        start = first_brace

    if start != -1:
        candidate = text[start:]
        try:
            parsed = json.loads(candidate)
            blocks = _extract_blocks(parsed)
            if blocks:
                return blocks
        except json.JSONDecodeError:
            pass

    # ── Attempt 3: repair truncated JSON ─────────────────────────────────
    log.warning("Strategy JSON parse failed — attempting repair")
    repair_target = text[start:] if start != -1 else text
    repaired = _repair_truncated_json(repair_target)
    if repaired:
        try:
            parsed = json.loads(repaired)
            blocks = _extract_blocks(parsed)
            if blocks:
                log.info("Strategy JSON repair succeeded — %d blocks recovered", len(blocks))
                return blocks
        except json.JSONDecodeError:
            pass

    # ── Attempt 4: regex extraction of individual JSON objects ────────────
    # As a last resort, find individual {...} objects that look like content blocks
    log.warning("Strategy JSON repair failed — trying regex block extraction")
    block_pattern = re.compile(
        r'\{\s*"type"\s*:\s*"[^"]+".*?\}', re.DOTALL
    )
    extracted_blocks = []
    for m in block_pattern.finditer(text):
        try:
            obj = json.loads(m.group())
            if isinstance(obj, dict) and "type" in obj:
                extracted_blocks.append(obj)
        except json.JSONDecodeError:
            continue
    if extracted_blocks:
        log.info("Strategy JSON regex extraction recovered %d blocks", len(extracted_blocks))
        return extracted_blocks

    # ── Attempt 5: build blocks from plain text headings + paragraphs ────
    # If all JSON parsing fails, look for 5W1H headings in plain text
    heading_re = re.compile(r'^#+\s+(.+)', re.MULTILINE)
    headings = list(heading_re.finditer(text))
    if len(headings) >= 3:
        log.warning("Strategy JSON all parses failed — extracting from markdown headings")
        fallback_blocks = []
        for i, hm in enumerate(headings):
            fallback_blocks.append({"type": "heading", "level": 2, "text": hm.group(1).strip()})
            start_pos = hm.end()
            end_pos = headings[i + 1].start() if i + 1 < len(headings) else len(text)
            body = text[start_pos:end_pos].strip()
            if body:
                fallback_blocks.append({"type": "paragraph", "text": body[:500]})
        if fallback_blocks:
            log.info("Strategy markdown extraction recovered %d blocks", len(fallback_blocks))
            return fallback_blocks

    # ── Fallback: return empty (NOT raw JSON as text) ────────────────────
    log.error(
        "Strategy JSON could not be parsed even after repair — returning empty. "
        "Raw text starts with: %.200s", text[:200],
    )
    return []


# ════════════════════════════════════════════════════════════════════════════
# Section Ordering Utility
# ════════════════════════════════════════════════════════════════════════════

_TAIL_SECTION_PATTERNS = [
    re.compile(r"strategic\s+recommend", re.I),
    re.compile(r"5w1h|five\s*w", re.I),
    re.compile(r"strateg(y|ic)\s+(analysis|overview)", re.I),
]

_CONCLUSION_PATTERNS = [
    re.compile(r"\bconclusion\b", re.I),
    re.compile(r"\boutlook\b", re.I),
    re.compile(r"\bfinal\s+remarks\b", re.I),
    re.compile(r"\bconcluding\s+summary\b", re.I),
    re.compile(r"\bsummary\s+and\s+(outlook|conclusion|recommendation)", re.I),
]

# Sections that must always stay at the top (position 0, 1, …)
_HEAD_SECTION_PATTERNS = [
    re.compile(r"\bexecutive\s+summary\b", re.I),
    re.compile(r"\bintroduction\b", re.I),
    re.compile(r"\boverview\b", re.I),
]


def reorder_sections(sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Ensure the final section order is:
        [head sections (exec summary / intro)] →
        [main content] →
        [strategy/5W1H] →
        [conclusion] →
        (references via separate key)
    
    This is called by the merge_node after all sections are assembled.
    """
    head: List[Dict[str, Any]] = []
    main: List[Dict[str, Any]] = []
    strategy: List[Dict[str, Any]] = []
    conclusion: List[Dict[str, Any]] = []

    for sec in sections:
        title = sec.get("title", "").strip()
        is_head = any(p.search(title) for p in _HEAD_SECTION_PATTERNS)
        is_conclusion = any(p.search(title) for p in _CONCLUSION_PATTERNS)
        is_strategy = (
            not is_conclusion
            and not is_head
            and any(p.search(title) for p in _TAIL_SECTION_PATTERNS)
        )

        if is_head:
            head.append(sec)
        elif is_conclusion:
            conclusion.append(sec)
        elif is_strategy:
            strategy.append(sec)
        else:
            main.append(sec)

    return head + main + strategy + conclusion


# ════════════════════════════════════════════════════════════════════════════
# Programmatic content trimming — instant, deterministic, no Claude calls
# ════════════════════════════════════════════════════════════════════════════

def trim_content_for_pages(
    content: Dict[str, Any],
    target_pages: int,
    actual_pages: int,
    pass_num: int = 1,
) -> Dict[str, Any]:
    """
    Deterministically trim content to approach *target_pages*.

    Each *pass_num* (1-5) applies progressively more aggressive trimming:
      1 — reduce section count
      2 — also reduce blocks per section + trim references
      3 — also truncate paragraph / bullet text and table rows
      4 — also remove excess charts
      5 — aggressive: minimal blocks, very short text

    All limits scale with target_pages so that a 20-page report keeps
    proportionally more content than a 10-page report.

    Always operates on a **deep copy** — the original dict is never mutated.
    Returns the trimmed content dict.
    """
    import copy

    content = copy.deepcopy(content)
    sections = content.get("sections", [])
    if not sections or actual_pages <= target_pages:
        return content

    # How far over the target are we?  Only trim the excess.
    overshoot_ratio = actual_pages / max(target_pages, 1)
    # keep_ratio: fraction of current content to keep
    # For modest overshoot (1.3x) keep ~77%;  for 2x keep ~50%
    keep_ratio = 1.0 / overshoot_ratio
    # Each pass makes trimming ~15% more aggressive
    aggression = 1.0 + (pass_num - 1) * 0.15
    keep_ratio = keep_ratio / aggression
    keep_ratio = max(0.20, min(keep_ratio, 0.95))

    # Scale factor: how much bigger is this report than the 10-page baseline?
    scale = max(1.0, target_pages / 10.0)

    log.info(
        "[Trim Pass %d] keep_ratio=%.2f  (target=%d, actual=%d, aggression=%.2f, scale=%.1f)",
        pass_num, keep_ratio, target_pages, actual_pages, aggression, scale,
    )

    # ── Classify sections ─────────────────────────────────────────────
    protected_idx: set = set()
    for i, sec in enumerate(sections):
        title = (sec.get("title") or "").lower()
        if i == 0:
            protected_idx.add(i)
        elif any(kw in title for kw in ("conclusion", "outlook", "closing")):
            protected_idx.add(i)
        elif any(kw in title for kw in ("strategic", "strategy", "5w1h",
                                         "recommendation", "first principles")):
            protected_idx.add(i)

    # ── Pass 1+: Reduce section count ─────────────────────────────────
    # For 20 pages, allow up to ~16 sections; for 10 pages, ~9
    max_target_sections = max(int(target_pages * 0.8), len(protected_idx) + 2)
    target_sect = max(
        len(protected_idx) + 1,
        min(int(len(sections) * keep_ratio + 0.5), max_target_sections),
    )
    if len(sections) > target_sect:
        kept, extra = [], []
        for i, sec in enumerate(sections):
            (kept if i in protected_idx else extra).append((i, sec))
        slots = max(1, target_sect - len(kept))
        extra = extra[:slots]
        all_kept = sorted(kept + extra, key=lambda x: x[0])
        sections = [sec for _, sec in all_kept]
        content["sections"] = sections

    # ── Pass 2+: Reduce blocks per section + references ───────────────
    if pass_num >= 2:
        base_blocks = int(7 * scale)
        max_blocks = max(4, int(base_blocks * keep_ratio) + 2)
        for sec in sections:
            blocks = sec.get("content", [])
            if len(blocks) > max_blocks:
                sec["content"] = blocks[:max_blocks - 1] + [blocks[-1]]

        base_refs = int(8 * scale)
        max_refs = max(3, int(base_refs * keep_ratio))
        refs = content.get("references", [])
        if len(refs) > max_refs:
            content["references"] = refs[:max_refs]

    # ── Pass 3+: Truncate text + limit table rows ────────────────────
    if pass_num >= 3:
        base_words = int(80 * scale)
        max_words = max(40, int(base_words * keep_ratio) + 10)
        max_rows = max(3, int(6 * keep_ratio))
        max_bullet = max(3, int(6 * keep_ratio))
        for sec in sections:
            for block in sec.get("content", []):
                btype = block.get("type", "")
                if btype == "paragraph":
                    text = block.get("text") or ""
                    words = text.split()
                    if len(words) > max_words:
                        truncated = " ".join(words[:max_words])
                        # Cut at the last sentence boundary to avoid
                        # mid-word/mid-sentence fragments.
                        last_end = max(
                            truncated.rfind("."),
                            truncated.rfind("!"),
                            truncated.rfind("?"),
                        )
                        if last_end > len(truncated) * 0.5:
                            block["text"] = truncated[:last_end + 1]
                        else:
                            block["text"] = truncated.rstrip(",;: ") + "."
                elif btype == "bullet_list":
                    items = block.get("items", [])
                    block["items"] = items[:max_bullet]
                    for j, item in enumerate(block["items"]):
                        words = item.split()
                        if len(words) > max_words:
                            truncated = " ".join(words[:max_words])
                            last_end = truncated.rfind(".")
                            if last_end > len(truncated) * 0.5:
                                block["items"][j] = truncated[:last_end + 1]
                            else:
                                block["items"][j] = truncated.rstrip(",;: ") + "."
                elif btype == "table":
                    rows = block.get("rows", [])
                    if len(rows) > max_rows:
                        block["rows"] = rows[:max_rows]

    # ── Pass 4+: Remove excess charts ────────────────────────────────
    if pass_num >= 4:
        charts_kept = 0
        max_charts = max(1, int(4 * scale * keep_ratio))
        for sec in sections:
            new_blocks = []
            for block in sec.get("content", []):
                if block.get("type") == "chart":
                    if charts_kept < max_charts:
                        charts_kept += 1
                        new_blocks.append(block)
                    # else drop the chart
                else:
                    new_blocks.append(block)
            sec["content"] = new_blocks

    # ── Pass 5: Aggressive — minimal blocks, very short text ─────────
    if pass_num >= 5:
        agg_base = int(5 * scale)
        agg_max_blocks = max(3, int(agg_base * keep_ratio) + 1)
        agg_max_words = max(20, int(40 * scale * keep_ratio))
        for sec in sections:
            blocks = sec.get("content", [])
            if len(blocks) > agg_max_blocks:
                sec["content"] = blocks[:agg_max_blocks]
            for block in sec.get("content", []):
                btype = block.get("type", "")
                if btype == "paragraph":
                    words = (block.get("text") or "").split()
                    if len(words) > agg_max_words:
                        block["text"] = " ".join(words[:agg_max_words]) + "."
                elif btype == "bullet_list":
                    block["items"] = block.get("items", [])[:3]

    total_blocks = sum(len(s.get("content", [])) for s in sections)
    log.info(
        "[Trim Pass %d] Result: %d sections, %d total blocks",
        pass_num, len(sections), total_blocks,
    )
    return content


# ════════════════════════════════════════════════════════════════════════════
# Main Entry Point
# ════════════════════════════════════════════════════════════════════════════

def process_content_to_pdf(
    content_json: Dict[str, Any],
    output_type: str = "report",
    target_pages: int = 10,
) -> Tuple[bytes, int, int]:
    """
    Main entry point: render structured JSON content into a PDF.

    For reports: trims excess sections if content significantly exceeds target_pages.
    Returns (pdf_bytes, charts_generated, actual_page_count).
    """
    work_dir = tempfile.mkdtemp(prefix="reportlab_pdf_")
    try:
        # Reorder sections so strategy→conclusion come last
        if "sections" in content_json:
            content_json["sections"] = reorder_sections(
                content_json["sections"]
            )

        if output_type == "presentation":
            pdf_bytes = build_presentation_pdf(content_json, work_dir)
            # Presentation PDF: estimate slides as sections + title/toc/refs/thankyou
            actual_pages = len(content_json.get("sections", [])) + 3
        else:
            # ── Pre-render page-budget enforcement for reports ────────
            # Estimate total "weight" of content and trim if it clearly
            # exceeds the target page count.  Each page holds ~6-8
            # mixed content blocks; sections average 1.5-2 pages each.
            sections = content_json.get("sections", [])
            total_blocks = sum(
                len(s.get("content", [])) for s in sections
            )
            # Budget: ~7 blocks per page on average
            blocks_per_page = 7
            block_budget = target_pages * blocks_per_page
            estimated_pages = total_blocks / blocks_per_page + len(sections) * 0.5

            # Only pre-trim if we're significantly over (> 60% overshoot)
            if estimated_pages > target_pages * 1.6:
                log.info(
                    "Pre-render trim: %d sections / %d blocks "
                    "(est %.0f pages for %d-page target)",
                    len(sections), total_blocks,
                    estimated_pages, target_pages,
                )
                # 1) Cap section count — scale with target
                max_sections = max(4, int(target_pages * 0.85))
                if len(sections) > max_sections:
                    keep_head = min(2, len(sections))
                    keep_tail = min(2, len(sections) - keep_head)
                    middle = (
                        sections[keep_head:len(sections) - keep_tail]
                        if keep_tail else sections[keep_head:]
                    )
                    allowed_mid = max(1, max_sections - keep_head - keep_tail)
                    middle = middle[:allowed_mid]
                    sections = (
                        sections[:keep_head]
                        + middle
                        + (sections[-keep_tail:] if keep_tail else [])
                    )
                    content_json["sections"] = sections

                # 2) Cap blocks per section to budget / sections
                blocks_per_sec = max(
                    5, int(block_budget / max(len(sections), 1))
                )
                for sec in sections:
                    blocks = sec.get("content", [])
                    if len(blocks) > blocks_per_sec:
                        sec["content"] = (
                            blocks[: blocks_per_sec - 1] + [blocks[-1]]
                        )

                # 3) Cap table rows to 6
                for sec in sections:
                    for block in sec.get("content", []):
                        if block.get("type") == "table":
                            rows = block.get("rows", [])
                            if len(rows) > 6:
                                block["rows"] = rows[:6]

                trimmed_blocks = sum(
                    len(s.get("content", [])) for s in sections
                )
                log.info(
                    "Pre-render trim result: %d sections / %d blocks",
                    len(sections), trimmed_blocks,
                )

            pdf_bytes, actual_pages = build_report_pdf(content_json, work_dir)

        chart_files = [f for f in os.listdir(work_dir) if f.startswith("chart_")]
        return pdf_bytes, len(chart_files), actual_pages

    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
