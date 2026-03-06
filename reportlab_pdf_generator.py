"""
PDF generation using ReportLab and Plotly.

Generates professional reports and presentations from structured JSON content.
Downloads fonts and logos from Azure Blob Storage (same as LaTeX flow).
Charts are generated using Plotly and embedded as images.

Quality-critical: this module must produce output visually comparable to
the LuaLaTeX pipeline — proper font handling, section numbering, table
formatting, professional title pages, and correct section ordering.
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

# Azure Storage imports
from azure.storage.blob import BlobServiceClient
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
# Azure Download Helpers (same logic as lualatex_compiler)
# ════════════════════════════════════════════════════════════════════════════

def download_from_azure(container_name: str, blob_name: str, dest_path: str) -> bool:
    """Download a single blob from Azure Blob Storage."""
    try:
        conn = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
        if not conn:
            log.warning("AZURE_STORAGE_CONNECTION_STRING not configured")
            return False
        svc = BlobServiceClient.from_connection_string(conn)
        blob = svc.get_blob_client(container=container_name, blob=blob_name)
        with open(dest_path, "wb") as f:
            f.write(blob.download_blob().readall())
        log.info("Downloaded %s from Azure container '%s'", blob_name, container_name)
        return True
    except Exception as e:
        log.error("Failed to download %s from Azure: %s", blob_name, e)
        return False


def get_logo(work_dir: str, logo_filename: str) -> Optional[str]:
    """Download logo from Azure 'assets' container or find locally."""
    dest = os.path.join(work_dir, logo_filename)
    if download_from_azure("assets", logo_filename, dest):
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
    """Download font from Azure 'fonts' container or find locally."""
    dest = os.path.join(work_dir, font_filename)
    if download_from_azure("fonts", font_filename, dest):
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

def _find_bold_in_azure(font_filename: str) -> Optional[str]:
    """
    Check if a bold variant of font_filename exists in Azure 'fonts' container
    by listing blobs once (single API call) instead of trying multiple downloads.
    Returns the blob name if found, else None.
    """
    base, ext = os.path.splitext(font_filename)
    bold_patterns = {
        f"{base}_bold{ext}".lower(),
        f"{base}-bold{ext}".lower(),
        f"{base}bold{ext}".lower(),
        f"{base}_Bold{ext}".lower(),
        f"{base}-Bold{ext}".lower(),
    }
    conn = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
    if not conn:
        return None
    try:
        from azure.storage.blob import BlobServiceClient
        client = BlobServiceClient.from_connection_string(conn)
        container = client.get_container_client("fonts")
        for blob in container.list_blobs(name_starts_with=base[:base.find("_")] if "_" in base else base):
            if blob.name.lower() in bold_patterns:
                log.info("Found bold font in Azure: %s", blob.name)
                return blob.name
    except Exception as e:
        log.debug("Could not list font blobs in Azure: %s", e)
    return None


def register_custom_font_family(
    work_dir: str,
    font_filename: str,
    family_name: str = "CustomFont",
) -> Tuple[str, str]:
    """
    Download font (regular + bold if available) from Azure and register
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
    bold_blob = _find_bold_in_azure(font_filename)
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

def generate_plotly_chart(chart_data: Dict[str, Any], output_path: str) -> bool:
    """Generate a chart using Plotly and save as PNG."""
    try:
        chart_type = chart_data.get("chart_type", "bar").lower()
        title = chart_data.get("title", "")
        x_label = chart_data.get("x_label", "")
        y_label = chart_data.get("y_label", "")
        data = chart_data.get("data", {})
        labels = data.get("labels", [])
        datasets = data.get("datasets", [])

        if not datasets:
            log.warning("Chart has no datasets, skipping")
            return False

        fig = go.Figure()

        if chart_type in ("bar", "column"):
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Bar(
                    x=labels, y=ds.get("values", []),
                    name=ds.get("label", f"Series {i+1}"),
                    marker_color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)],
                ))

        elif chart_type == "stacked_bar":
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Bar(
                    x=labels, y=ds.get("values", []),
                    name=ds.get("label", f"Series {i+1}"),
                    marker_color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)],
                ))
            fig.update_layout(barmode="stack")

        elif chart_type == "line":
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Scatter(
                    x=labels, y=ds.get("values", []),
                    mode="lines+markers",
                    name=ds.get("label", f"Series {i+1}"),
                    line=dict(color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)], width=2.5),
                    marker=dict(size=8),
                ))

        elif chart_type == "pie":
            values = datasets[0].get("values", []) if datasets else []
            fig.add_trace(go.Pie(
                labels=labels, values=values,
                marker=dict(colors=PLOTLY_COLORS[:len(labels)]),
                textinfo="percent+label",
                hole=0.3,
            ))

        elif chart_type == "scatter":
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Scatter(
                    x=labels, y=ds.get("values", []),
                    mode="markers",
                    name=ds.get("label", f"Series {i+1}"),
                    marker=dict(color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)], size=10),
                ))

        elif chart_type in ("area", "stacked_area"):
            stackgroup = "one" if chart_type == "stacked_area" else None
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Scatter(
                    x=labels, y=ds.get("values", []),
                    mode="lines",
                    fill="tonexty" if i > 0 else "tozeroy",
                    name=ds.get("label", f"Series {i+1}"),
                    line=dict(color=PLOTLY_COLORS[i % len(PLOTLY_COLORS)]),
                    stackgroup=stackgroup,
                ))

        elif chart_type in ("histogram", "hist"):
            values = datasets[0].get("values", []) if datasets else []
            fig.add_trace(go.Histogram(x=values, marker_color=PLOTLY_COLORS[0]))

        else:
            for i, ds in enumerate(datasets):
                fig.add_trace(go.Bar(
                    x=labels, y=ds.get("values", []),
                    name=ds.get("label", f"Series {i+1}"),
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
        data = chart_data.get("data", {})
        labels = data.get("labels", [])
        datasets = data.get("datasets", [])
        if not datasets:
            return False

        values = datasets[0].get("values", [])
        plt.figure(figsize=(9, 4.8), dpi=200)

        if chart_type in ("bar", "column", "stacked_bar"):
            plt.bar(labels, values, color="#3478bc")
            plt.xticks(rotation=30, ha="right")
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
            plt.bar(labels, values, color="#3478bc")
            plt.xticks(rotation=30, ha="right")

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
    """A quote block with a colored left bar, like LaTeX quote environments."""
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

def build_report_pdf(content: Dict[str, Any], work_dir: str) -> bytes:
    """Build a professional A4 report PDF from structured JSON content."""
    metadata   = content.get("metadata", {})
    sections   = content.get("sections", [])
    references = content.get("references", [])

    title       = metadata.get("title", "Market Research Report")
    subtitle    = metadata.get("subtitle", "")
    author      = metadata.get("author", "Market Research Team")
    date_str    = metadata.get("date", datetime.now().strftime("%B %Y"))
    logo_file   = metadata.get("logo_file", "bgsw_logo.png")
    font_file   = metadata.get("font_file", "bgsw_font.ttf")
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
            r_author = ref.get("author", "Unknown")
            r_title  = ref.get("title", "Untitled")
            r_year   = ref.get("year", "n.d.")
            r_source = ref.get("source", "")
            r_url    = ref.get("url", "")

            ref_text = f"[{i}] {r_author}. ({r_year}). {r_title}."
            if r_source:
                ref_text += f" {r_source}."
            if r_url:
                ref_text += f" {r_url}"

            story.append(_safe_paragraph(ref_text, styles["ReferenceItem"]))

    # ════════════════════════════════════════════════════════════════════
    # BUILD PDF (multiBuild for TOC page numbers)
    # ════════════════════════════════════════════════════════════════════
    try:
        doc.multiBuild(story)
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

    with open(output_path, "rb") as f:
        pdf_bytes = f.read()

    log.info(
        "Report PDF generated: %d bytes, %d charts", len(pdf_bytes), chart_counter[0]
    )
    return pdf_bytes


# ════════════════════════════════════════════════════════════════════════════
# Presentation PDF Builder
# ════════════════════════════════════════════════════════════════════════════

def build_presentation_pdf(content: Dict[str, Any], work_dir: str) -> bytes:
    """Build a 16:9 landscape presentation PDF from structured JSON content."""
    metadata   = content.get("metadata", {})
    sections   = content.get("sections", [])
    references = content.get("references", [])

    title       = metadata.get("title", "Market Research Presentation")
    subtitle    = metadata.get("subtitle", "")
    author      = metadata.get("author", "Market Research Team")
    date_str    = metadata.get("date", datetime.now().strftime("%B %Y"))
    logo_file   = metadata.get("logo_file", "bgsw_logo.png")
    font_file   = metadata.get("font_file", "bgsw_font.ttf")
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

    Applies truncated-JSON repair if the initial parse fails.
    Never falls back to dumping raw JSON as paragraph text.
    """
    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text)
    text = text.strip()
    text = re.sub(r",\s*([}\]])", r"\1", text)

    def _extract_blocks(parsed):
        """Convert parsed JSON (list or dict) into a list of content block dicts."""
        if isinstance(parsed, list):
            # Validate each element is a dict with 'type'
            return [b for b in parsed if isinstance(b, dict) and "type" in b]
        if isinstance(parsed, dict):
            if "content" in parsed and isinstance(parsed["content"], list):
                return _extract_blocks(parsed["content"])
            if "sections" in parsed and isinstance(parsed["sections"], list):
                return _extract_blocks(parsed["sections"])
            # Dict with key-value pairs → convert to heading+content blocks
            blocks = []
            for key, value in parsed.items():
                blocks.append({"type": "heading", "level": 2, "text": str(key)})
                if isinstance(value, str):
                    blocks.append({"type": "paragraph", "text": value})
                elif isinstance(value, list):
                    blocks.append({
                        "type": "bullet_list",
                        "items": [str(v) for v in value],
                    })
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

    # ── Attempt 2: find the JSON array boundaries ────────────────────────
    first_bracket = text.find("[")
    if first_bracket != -1:
        array_text = text[first_bracket:]
        try:
            parsed = json.loads(array_text)
            blocks = _extract_blocks(parsed)
            if blocks:
                return blocks
        except json.JSONDecodeError:
            pass

    # ── Attempt 3: repair truncated JSON ─────────────────────────────────
    log.warning("Strategy JSON parse failed — attempting repair")
    repair_target = text[first_bracket:] if first_bracket != -1 else text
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

    # ── Fallback: return empty (NOT raw JSON as text) ────────────────────
    log.error("Strategy JSON could not be parsed even after repair — returning empty")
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
# Main Entry Point
# ════════════════════════════════════════════════════════════════════════════

def process_content_to_pdf(
    content_json: Dict[str, Any],
    output_type: str = "report",
) -> Tuple[bytes, int]:
    """
    Main entry point: render structured JSON content into a PDF.

    Returns (pdf_bytes, charts_generated).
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
        else:
            pdf_bytes = build_report_pdf(content_json, work_dir)

        chart_files = [f for f in os.listdir(work_dir) if f.startswith("chart_")]
        return pdf_bytes, len(chart_files)

    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
