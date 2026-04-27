"""
External News Agent client.

Fetches real-time web content and citations from the external news/search API
and converts the markdown answer into the structured content-block schema that
reportlab_pdf_generator.py consumes.

The result is merged into the main PDF/PPTX pipeline as:
  - A new section ("Current News & Real-Time Insights") injected right after
    any Executive Summary / Overview.
  - A set of real-URL references merged into content["references"].

Fault tolerance:
  - Any network / timeout / parse failure is swallowed and logged; the rest of
    the pipeline (Claude-only content + Claude-generated references) continues
    to work unchanged.
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

log = logging.getLogger("market-intelligence-backend")


# ════════════════════════════════════════════════════════════════════════════
# Configuration
# ════════════════════════════════════════════════════════════════════════════

# Default endpoint / key — can be overridden via environment variables so we
# can rotate credentials without a code change.
_DEFAULT_URL = (
    "https://external-news-agent-saarthi-dev-bnbzfcfmb0a9d4dj."
    "eastus-01.azurewebsites.net/ext-chat"
)
_DEFAULT_KEY = "UmFrz_L89tIFyOj6FivD3BFbKtfC-WTirYlW3LHkBpw"

# Keep the request bounded so a slow external API can't block the fan-out.
_REQUEST_TIMEOUT_S = 120.0

# Local development behind the Bosch proxy can require a custom CA bundle.
_LOCAL_CA_BUNDLE_CANDIDATES = [
    Path.home() / ".conda/envs/am-saarathi-dev/Library/ssl/cacert.pem",
    Path("/etc/ssl/certs/ca-certificates.crt"),
]

# The API answer sometimes starts with a top-level "# Title" markdown heading
# we don't want to duplicate as a block, because we already use it as the
# section title.
_TOP_LEVEL_HEADING_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)


def _resolve_http_verify() -> bool | str:
    """Return an httpx-compatible verify value for local corporate TLS."""
    for env_name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        env_value = os.getenv(env_name, "").strip()
        if env_value and Path(env_value).exists():
            return env_value

    for ca_path in _LOCAL_CA_BUNDLE_CANDIDATES:
        if ca_path.exists():
            ca_str = str(ca_path)
            os.environ.setdefault("REQUESTS_CA_BUNDLE", ca_str)
            os.environ.setdefault("SSL_CERT_FILE", ca_str)
            log.info("[External News] Using local CA bundle: %s", ca_str)
            return ca_str

    return True


# ════════════════════════════════════════════════════════════════════════════
# API call
# ════════════════════════════════════════════════════════════════════════════

async def fetch_external_news(
    query: str,
    user_id: str = "saarthi-market-intel",
    include_evidence: bool = False,
) -> Optional[Dict[str, Any]]:
    """Call the /ext-chat endpoint and return its raw JSON response.

    Returns ``None`` on any failure (the pipeline treats this as "no news
    available" and proceeds with Claude-only content).
    """
    url = os.getenv("EXTERNAL_NEWS_API_URL", _DEFAULT_URL).strip()
    api_key = os.getenv("EXTERNAL_NEWS_API_KEY", _DEFAULT_KEY).strip()

    if not url or not api_key:
        log.warning("[External News] URL or API key not configured — skipping")
        return None

    payload = {
        "query": query,
        "user_id": user_id,
        "include_evidence": include_evidence,
    }
    headers = {
        "content-type": "application/json",
        "x-api-key": api_key,
    }
    verify = _resolve_http_verify()

    log.info("[External News] Calling %s with query: %s", url, query[:120])

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_REQUEST_TIMEOUT_S),
            verify=verify,
            proxy=None,  # bypass corporate proxy — Azure endpoint is direct
        ) as client:
            resp = await client.post(url, headers=headers, json=payload)
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        log.warning(
            "[External News] Request failed (%s): %s — pipeline will continue without news",
            type(exc).__name__, exc or "(no details)",
        )
        return None

    if resp.status_code != 200:
        log.warning(
            "[External News] API returned %d: %s — pipeline will continue without news",
            resp.status_code, resp.text[:200],
        )
        return None

    try:
        data = resp.json()
    except ValueError as exc:
        log.warning("[External News] Invalid JSON response: %s", exc)
        return None

    answer_len = len(data.get("answer", "") or "")
    ref_count = len(data.get("references", []) or [])
    log.info(
        "[External News] Received %d-char answer with %d references",
        answer_len, ref_count,
    )
    return data


# ════════════════════════════════════════════════════════════════════════════
# Markdown → content blocks
# ════════════════════════════════════════════════════════════════════════════

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", re.DOTALL)
_BULLET_RE = re.compile(r"^\s*[-*]\s+(.*)$")
_NUMBERED_RE = re.compile(r"^\s*\d+\.\s+(.*)$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_SOURCES_HEADING_RE = re.compile(r"^#{1,6}\s+(sources?|references?|citations?)\s*$", re.I)


def _strip_md_inline(text: str) -> str:
    """Strip markdown inline markers (**bold**, *italic*) to plain text.

    We can't emit ReportLab ``<b>`` tags because paragraphs go through
    ``_html_escape`` which would escape the tags. Plain text is the safe
    lowest common denominator.
    """
    text = _BOLD_RE.sub(r"\1", text)
    text = _ITALIC_RE.sub(r"\1", text)
    return text.strip()


def _flush_paragraph(lines: List[str], out: List[Dict[str, Any]]) -> None:
    if not lines:
        return
    text = " ".join(l.strip() for l in lines if l.strip())
    text = _strip_md_inline(text)
    if text:
        out.append({"type": "paragraph", "text": text})
    lines.clear()


def _flush_bullets(bullets: List[str], out: List[Dict[str, Any]], numbered: bool = False) -> None:
    if not bullets:
        return
    items = [_strip_md_inline(b) for b in bullets if b.strip()]
    if items:
        out.append({
            "type": "numbered_list" if numbered else "bullet_list",
            "items": items,
        })
    bullets.clear()


def markdown_to_blocks(md: str) -> List[Dict[str, Any]]:
    """Parse a subset of markdown into the content-block schema.

    Supports:
      - Headings (## → level 2, ### → level 3, # → level 2 as a fallback)
      - Bullet lists (``-`` or ``*``)
      - Numbered lists (``1.`` ``2.`` …)
      - Paragraphs (everything else, blank-line separated)

    The trailing "## Sources" / "## References" section is dropped because
    the real references (with URLs) are merged separately.
    """
    if not md:
        return []

    # Drop the first top-level "# ..." heading (we use it as the section title).
    md = _TOP_LEVEL_HEADING_RE.sub("", md, count=1).strip()

    blocks: List[Dict[str, Any]] = []
    para_lines: List[str] = []
    bullet_buf: List[str] = []
    numbered_buf: List[str] = []
    in_sources = False

    for raw_line in md.splitlines():
        line = raw_line.rstrip()

        # Once we hit a "Sources" / "References" heading, skip the rest.
        if _SOURCES_HEADING_RE.match(line):
            in_sources = True
            _flush_paragraph(para_lines, blocks)
            _flush_bullets(bullet_buf, blocks, numbered=False)
            _flush_bullets(numbered_buf, blocks, numbered=True)
            continue
        if in_sources:
            continue

        if not line.strip():
            # Blank line ends the current paragraph/list
            _flush_paragraph(para_lines, blocks)
            _flush_bullets(bullet_buf, blocks, numbered=False)
            _flush_bullets(numbered_buf, blocks, numbered=True)
            continue

        h_match = _HEADING_RE.match(line)
        if h_match:
            _flush_paragraph(para_lines, blocks)
            _flush_bullets(bullet_buf, blocks, numbered=False)
            _flush_bullets(numbered_buf, blocks, numbered=True)
            hashes, text = h_match.group(1), h_match.group(2)
            level = len(hashes)
            # Normalise: top of our section tree is already the section title,
            # so level 1/2 map to heading level 2, level 3+ map to level 3.
            heading_level = 2 if level <= 2 else 3
            blocks.append({
                "type": "heading",
                "level": heading_level,
                "text": _strip_md_inline(text),
            })
            continue

        bullet_match = _BULLET_RE.match(line)
        if bullet_match:
            _flush_paragraph(para_lines, blocks)
            _flush_bullets(numbered_buf, blocks, numbered=True)
            bullet_buf.append(bullet_match.group(1))
            continue

        numbered_match = _NUMBERED_RE.match(line)
        if numbered_match:
            _flush_paragraph(para_lines, blocks)
            _flush_bullets(bullet_buf, blocks, numbered=False)
            numbered_buf.append(numbered_match.group(1))
            continue

        # Plain text line — part of the current paragraph.
        # Also flushes any open list first.
        _flush_bullets(bullet_buf, blocks, numbered=False)
        _flush_bullets(numbered_buf, blocks, numbered=True)
        para_lines.append(line)

    # Final flush
    _flush_paragraph(para_lines, blocks)
    _flush_bullets(bullet_buf, blocks, numbered=False)
    _flush_bullets(numbered_buf, blocks, numbered=True)

    return blocks


# ════════════════════════════════════════════════════════════════════════════
# References mapping
# ════════════════════════════════════════════════════════════════════════════

def _sanitize_key(raw: str, idx: int) -> str:
    key = re.sub(r"[^a-zA-Z0-9]+", "_", raw or "").strip("_").lower()
    if not key:
        key = "external"
    return f"ext_{idx:02d}_{key}"[:48]


def news_references_to_schema(
    raw_refs: List[Dict[str, Any]],
) -> List[Dict[str, str]]:
    """Convert the ``references`` array returned by /ext-chat into the
    internal PDF-reference schema (``key, author, title, year, source, url``).

    We keep the URL as-is (it's the grounding-redirect URL but remains
    clickable and resolves to the real source).
    """
    out: List[Dict[str, str]] = []
    for i, ref in enumerate(raw_refs or [], start=1):
        if not isinstance(ref, dict):
            continue
        url = (ref.get("url") or "").strip()
        title = (ref.get("title") or ref.get("source") or "Web Source").strip()
        source = (ref.get("source") or title).strip()
        if not url and not title:
            continue
        out.append({
            "key": _sanitize_key(source, i),
            "author": "External News Agent",
            "title": title,
            "year": "2026",
            "source": source,
            "url": url,
        })
    return out


# ════════════════════════════════════════════════════════════════════════════
# High-level helper used by the pipeline
# ════════════════════════════════════════════════════════════════════════════

async def build_news_section(
    query: str,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, str]]]:
    """Fetch external news and return (section, references).

    - ``section`` is a ready-to-merge section dict with ``title`` + ``content``
      blocks, or ``None`` if the call failed / returned nothing useful.
    - ``references`` is a list of reference dicts ready to append to
      content["references"], or [] on failure.

    This helper NEVER raises — the caller can always fall back to
    Claude-only content.
    """
    if not query or not query.strip():
        return None, []

    try:
        data = await fetch_external_news(query.strip())
    except Exception as exc:  # noqa: BLE001 — defensive catch
        log.warning("[External News] Unexpected error in fetch (%s): %s", type(exc).__name__, exc)
        return None, []

    if not data:
        log.warning("[External News] No data returned — report will use Claude-only content")
        return None, []

    answer_md = (data.get("answer") or "").strip()
    raw_refs = data.get("references") or []
    topic = (data.get("topic") or "").strip()

    if not answer_md:
        log.info("[External News] Empty answer — nothing to inject")
        return None, news_references_to_schema(raw_refs)

    try:
        blocks = markdown_to_blocks(answer_md)
    except Exception as exc:  # noqa: BLE001 — defensive catch
        log.warning("[External News] Failed to parse markdown: %s", exc)
        return None, news_references_to_schema(raw_refs)

    if not blocks:
        return None, news_references_to_schema(raw_refs)

    # Prepend a short lead-in insight so the reader knows this section is
    # sourced from real-time web data (not Claude's training data).
    lead_insight = {
        "type": "key_insight",
        "text": (
            "The following insights are sourced from real-time web research "
            "and cite the latest publicly available reporting. See the "
            "References section at the end of this document for sources."
        ),
    }
    section_blocks: List[Dict[str, Any]] = [lead_insight] + blocks

    section_title = "Current News & Real-Time Insights"
    if topic:
        # Humanise the topic a bit (capitalise words, drop trailing punctuation).
        pretty = topic.strip().rstrip(".")
        if pretty and len(pretty) < 80:
            section_title = f"Current News: {pretty.title()}"

    section = {
        "title": section_title,
        "content": section_blocks,
    }

    refs = news_references_to_schema(raw_refs)
    log.info(
        "[External News] Built section '%s' with %d blocks and %d references",
        section_title, len(section_blocks), len(refs),
    )
    return section, refs
