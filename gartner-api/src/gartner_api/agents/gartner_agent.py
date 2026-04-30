"""
Gartner Multi-Agent RAG System with LangGraph
==============================================

A multi-agent system for intelligent Gartner research document retrieval and analysis.

Architecture (4 Specialized Agents + Supervisor):

    ┌───────────────────────────────────────────────────────────┐
    │              Supervisor / Orchestrator                     │
    │           (GartnerAgent — LangGraph Graph)                │
    └──────┬──────────┬──────────────┬──────────────┬───────────┘
           │          │              │              │
    ┌──────▼──┐  ┌────▼───────┐  ┌──▼────────┐  ┌─▼───────────┐
    │ Intent  │  │  Research  │  │ Synthesis │  │  Quality    │
    │ Analyst │  │   Agent    │  │   Agent   │  │  Review     │
    │  Agent  │  │            │  │           │  │   Agent     │
    └─────────┘  └────────────┘  └───────────┘  └─────────────┘

    Flow:
        Intent → Research → Synthesis → Review
              ↖─── (retry) ──────────────┘  │
                                            ↓
                                          [END]

    The Review Agent can route BACK to Research (needs more data) or
    Synthesis (needs rewrite), creating a genuine multi-agent feedback loop.

Agents:
    1. IntentAnalystAgent   — Query understanding, intent extraction, question rewriting
    2. ResearchAgent        — Multi-index FAISS search, query expansion, relevance filtering
    3. SynthesisAgent       — Answer generation with citations and structured formatting
    4. QualityReviewAgent   — Answer validation, quality scoring, feedback loops

Features:
    - 4 specialized agents with distinct responsibilities
    - Feedback loop: ReviewAgent can trigger re-research or rewrite (max 1 retry)
    - Intent extraction (years, content types, comparison requests)
    - Multi-index search (main + uploads) with query expansion
    - Structured response generation with citations
    - Quality assurance with LLM-based scoring
    - Query result caching (30-min TTL)
    - Conversation memory per thread
"""

from __future__ import annotations

import os
import re
import json
import logging
import time
import asyncio
import hashlib
import threading
from collections import OrderedDict
from typing import List, Dict, Any, Optional, Literal, TypedDict, Annotated
from datetime import datetime
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache

from langchain_core.documents import Document
from langchain_core.messages import BaseMessage, HumanMessage, AIMessage, SystemMessage
from langgraph.graph import StateGraph, END
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field
from ..shared_resources import get_llm, get_embeddings, get_model_for_request
from ..gartner_db import get_cached_gartner_vectorstore, PineconeVectorStore

logger = logging.getLogger(__name__)


# ==============================================================================
# Enums and Constants
# ==============================================================================

class AgentRole(str, Enum):
    """Agent roles in the multi-agent system"""
    INTENT_ANALYST = "intent_analyst"
    RESEARCHER = "researcher"
    SYNTHESIZER = "synthesizer"
    QUALITY_REVIEWER = "quality_reviewer"
    SUPERVISOR = "supervisor"


class ReviewVerdict(str, Enum):
    """Quality review verdicts"""
    APPROVED = "approved"
    NEEDS_MORE_RESEARCH = "needs_more_research"
    NEEDS_REWRITE = "needs_rewrite"


class ContentType(str, Enum):
    """Document content types"""
    TEXT = "text"
    IMAGE = "image"
    TABLE = "table"
    ANY = "any"


# Regex patterns for intent extraction
YEAR_RE = re.compile(r"(?:year[:\s]*|in\s|for\s|from\s|of\s|during\s)?(20\d{2})", re.I)
BETWEEN_RE = re.compile(r"(?:between|from)\s+(20\d{2})\s+(?:and|to)\s+(20\d{2})", re.I)

# Retry loop disabled — re-researching a limited FAISS index rarely improves
# answers and doubles response time.  Set to 1+ to re-enable.
MAX_REVIEW_RETRIES = 0

# --- Thread history memory controls --------------------------------------
# Each chat turn appends to `GartnerAgent.thread_history[thread_id]`. Without
# bounds this dict grows forever (both in number of threads and per-thread
# string length) and is the single biggest source of long-running memory
# growth in the Gartner chat API.
GARTNER_MAX_THREADS = int(os.getenv("GARTNER_MAX_THREADS", "500"))
GARTNER_MAX_HISTORY_CHARS = int(os.getenv("GARTNER_MAX_HISTORY_CHARS", "8000"))


# ==============================================================================
# Pydantic Models for Structured Data
# ==============================================================================

class QueryIntent(BaseModel):
    """Extracted intent from user query"""
    years: List[str] = Field(default_factory=list, description="Years mentioned in query")
    content_type: Optional[str] = Field(None, description="Requested content type (image, table, text)")
    compare: bool = Field(False, description="Whether comparison is requested")
    keywords: List[str] = Field(default_factory=list, description="Key terms extracted")


class RetrievedDocument(BaseModel):
    """Structured retrieved document"""
    content: str
    filename: str
    page_number: int
    year: str
    content_type: str
    relevance_score: float = 0.0
    source_type: str = "main"  # "main" or "upload"


class GartnerResponse(BaseModel):
    """Final response from the multi-agent system"""
    answer: str
    standalone_question: str
    sources: List[RetrievedDocument]
    intent: QueryIntent
    context_chars: int
    used_fallback: bool
    execution_time_ms: float
    review_score: int = 0
    agents_used: List[str] = Field(default_factory=list)


# ==============================================================================
# Multi-Agent State Definition
# ==============================================================================

class GartnerMultiAgentState(TypedDict):
    """
    Shared state flowing between all agents in the multi-agent system.

    Each agent reads what it needs and writes its outputs back.
    The supervisor graph routes between agents based on `next_agent`.
    """
    # --- Input ---
    question: str
    thread_id: str
    k: int
    allow_gk_fallback: bool
    force_ocr: bool
    min_effective_chars: int
    index_source: str
    model_name: Optional[str]

    # --- Conversation history ---
    messages: Annotated[List[BaseMessage], add_messages]
    history_str: str

    # --- Control flow ---
    next_agent: str        # routing target after each node
    error: Optional[str]
    retry_count: int       # incremented by review agent on loops
    max_retries: int
    agents_trace: List[str]  # ordered list of agents that executed

    # --- Intent Agent output ---
    intent: Optional[Dict[str, Any]]
    standalone_question: str

    # --- Research Agent output ---
    retrieved_docs: List[Dict[str, Any]]
    context: str
    context_chars: int

    # --- Synthesis Agent output ---
    answer: str
    used_fallback: bool

    # --- Review Agent output ---
    review_verdict: str      # "approved", "needs_more_research", "needs_rewrite"
    review_score: int        # 1-10
    review_feedback: str     # actionable feedback for improvement

    # --- Timing ---
    start_time: float
    execution_time_ms: float

    # --- Latency / reliability (API-controlled) ---
    skip_quality_review: bool
    max_query_expansions: int


# ==============================================================================
# Shared Utility Functions
# ==============================================================================

def extract_intent(question: str) -> QueryIntent:
    """
    Extract structured intent from user query including:
    - years mentioned
    - content type filter
    - comparison intent
    - key terms
    """
    q_low = question.lower()

    # Extract years
    years: List[str] = []
    m2 = BETWEEN_RE.search(q_low)
    if m2:
        y1, y2 = m2.groups()
        try:
            r = range(int(y1), int(y2) + 1)
            years = [str(y) for y in r if 2000 <= y <= 2100]
        except Exception:
            years = [y1, y2]
    else:
        found = {m.group(1) for m in YEAR_RE.finditer(q_low)}
        years = sorted(list(found))

    # Extract content-type
    ctype = None
    if "images only" in q_low or "only images" in q_low or "image only" in q_low:
        ctype = "image"
    elif "tables only" in q_low or "only tables" in q_low or "table only" in q_low:
        ctype = "table"
    elif "text only" in q_low:
        ctype = "text"

    # Detect compare intent
    compare = "compare" in q_low or (" vs " in q_low and len(years) >= 2)

    # Extract keywords
    stopwords = {
        "what", "is", "the", "are", "how", "can", "do", "does",
        "in", "on", "at", "to", "for", "of", "and", "or", "a", "an",
    }
    words = re.findall(r'\b[a-zA-Z]{3,}\b', q_low)
    keywords = [w for w in words if w not in stopwords][:10]

    return QueryIntent(
        years=years, content_type=ctype, compare=compare, keywords=keywords
    )


def condense_question(history_str: str, question: str, *, model_name: Optional[str] = None) -> str:
    """Rewrite follow-up question to be standalone using conversation history.

    Uses the **default** fast chat model (not the user-selected heavyweight model) so
    follow-up rewriting does not double latency for CEO-grade models.
    """
    if not history_str.strip():
        return question

    # Intentionally not get_model_for_request(model_name): user may pick a slow model
    # for synthesis only; condense stays on the default deployment.
    from ..shared_resources import get_default_model

    llm = get_default_model()
    try:
        llm.temperature = 0.2
    except Exception:
        pass
    prompt = f"""You rewrite a follow-up into a standalone, specific question.
Use the chat history to add missing context.

Chat history:
{history_str}

Follow-up question: {question}

Standalone question:"""

    response = llm.invoke(prompt)
    return response.content.strip()


def expand_queries(question: str) -> List[str]:
    """Generate alternative queries using fast keyword manipulation (NO LLM call)."""
    q_low = question.lower().strip()
    stopwords = {
        "what", "is", "the", "are", "how", "can", "do", "does", "in", "on",
        "at", "to", "for", "of", "and", "or", "a", "an", "by", "with",
        "about", "tell", "me", "please", "could", "would", "should",
        "explain", "describe", "give", "show", "list", "find",
    }
    words = re.findall(r'\b[a-zA-Z]{2,}\b', q_low)
    keywords = [w for w in words if w not in stopwords]

    alternatives: List[str] = []
    if keywords:
        alternatives.append(" ".join(keywords))
        if len(keywords) > 2:
            alternatives.append(" ".join(keywords[::-1]))

    return [a for a in alternatives if a.strip() and a.strip() != q_low][:2]


def filtered_search(
    db,
    query: str,
    k: int,
    years: List[str],
    content_type: Optional[str],
) -> List[Document]:
    """Search Pinecone (or any vectorstore with similarity_search) with optional metadata filters."""
    if years or content_type:
        filter_base: Dict[str, Any] = {}
        if content_type:
            filter_base["content_type"] = content_type

        docs: List[Document] = []
        if years:
            for y in years:
                year_filter = {**filter_base, "year": y}
                try:
                    year_docs = db.similarity_search(query, k=k, filter=year_filter)
                    docs.extend(year_docs)
                except Exception:
                    pass
        else:
            try:
                docs = db.similarity_search(query, k=k, filter=filter_base)
            except Exception:
                docs = db.similarity_search(query, k=k)

        # Deduplicate
        seen = set()
        uniq = []
        for d in docs:
            m = d.metadata or {}
            key = m.get("doc_id") or (m.get("filename"), m.get("page_number"), m.get("chunk_index"))
            if key not in seen:
                seen.add(key)
                uniq.append(d)
        return uniq[:max(k, 5)]
    else:
        return db.similarity_search(query, k=k)


def search_combined_indexes(
    main_db,
    upload_db,
    query: str,
    k: int,
    years: List[str],
    content_type: Optional[str],
    index_source: str,
) -> List[Document]:
    """Search with in-memory result caching for repeated queries."""
    cache_key = _get_cache_key(query, k, years, content_type, index_source)
    cached = _get_cached_results(cache_key)
    if cached is not None:
        return cached

    all_docs = []

    if index_source == "Main Gartner Index" and main_db:
        all_docs = filtered_search(main_db, query, k, years, content_type)
    elif index_source == "Uploaded PDFs Index" and upload_db:
        all_docs = filtered_search(upload_db, query, k, years, content_type)
    elif index_source == "Both Indexes":
        if main_db:
            all_docs.extend(filtered_search(main_db, query, k // 2 + 1, years, content_type))
        if upload_db:
            all_docs.extend(filtered_search(upload_db, query, k // 2 + 1, years, content_type))

        seen = set()
        uniq = []
        for d in all_docs:
            m = d.metadata or {}
            key = m.get("doc_id") or (m.get("filename"), m.get("page_number"), m.get("chunk_index"))
            if key not in seen:
                seen.add(key)
                uniq.append(d)
        all_docs = uniq[:k]

    _cache_results(cache_key, all_docs)
    return all_docs


def build_context(docs: List[Document], force_ocr: bool = False) -> tuple[str, int]:
    """Build context string from retrieved documents."""
    blocks = []
    total_chars = 0

    for d in docs:
        m = d.metadata or {}
        src = m.get("filename") or os.path.basename(m.get("filepath", "unknown.pdf"))
        page = m.get("page_number", "NA")
        year = m.get("year", "N/A")
        ctype = m.get("content_type", "text")
        txt = (d.page_content or "").strip()
        txt = re.sub(r"\s+", " ", txt)
        total_chars += len(txt)
        blocks.append(
            f"--- Source: {src} | Page {page} | Year {year} | Type: {ctype} ---\n{txt[:2500]}"
        )

    return "\n\n".join(blocks), total_chars


# ==============================================================================
# Agent 1: Intent Analyst Agent
# ==============================================================================

class IntentAnalystAgent:
    """
    Specializes in understanding user queries.

    Responsibilities:
    - Extract structured intent (years, content type, comparison, keywords)
    - Rewrite follow-up questions using conversation history
    - Produce a standalone, search-optimized question
    """

    name = AgentRole.INTENT_ANALYST.value

    def execute(self, state: GartnerMultiAgentState) -> dict:
        """Execute intent analysis on the user's question."""
        logger.info(f"🧠 [{self.name}] Analyzing query: {state['question'][:60]}...")

        try:
            intent = extract_intent(state["question"])

            standalone = condense_question(
                state.get("history_str", ""), state["question"],
                model_name=state.get("model_name"),
            )

            logger.info(
                f"🧠 [{self.name}] Intent: years={intent.years}, "
                f"type={intent.content_type}, compare={intent.compare}"
            )

            return {
                "intent": intent.model_dump(),
                "standalone_question": standalone,
                "next_agent": "research_agent",
                "agents_trace": state.get("agents_trace", []) + [self.name],
                "error": None,
            }
        except Exception as e:
            logger.error(f"❌ [{self.name}] Failed: {e}")
            return {
                "error": f"Intent analysis failed: {e}",
                "next_agent": "error_handler",
                "agents_trace": state.get("agents_trace", []) + [self.name],
            }


# ==============================================================================
# Agent 2: Research Agent
# ==============================================================================

class ResearchAgent:
    """
    Specializes in document retrieval and search.

    Responsibilities:
    - Search FAISS vectorstores with metadata filters (year, content type)
    - Expand queries when initial results are insufficient
    - Assess context quality and sufficiency
    - Handle multi-index search (main + uploads)
    - Refine search based on ReviewAgent feedback (retry loop)
    """

    name = AgentRole.RESEARCHER.value

    def execute(self, state: GartnerMultiAgentState) -> dict:
        """Execute document retrieval."""
        logger.info(f"📚 [{self.name}] Searching for: {state['standalone_question'][:60]}...")

        try:
            main_db = get_cached_gartner_vectorstore()
            upload_db = None  # Extend to load uploads index if needed

            if main_db is None:
                return {
                    "error": "No vector indexes available (Pinecone connection failed)",
                    "next_agent": "error_handler",
                    "agents_trace": state.get("agents_trace", []) + [self.name],
                }

            intent = state.get("intent", {})
            years = intent.get("years", [])
            content_type = intent.get("content_type")
            review_feedback = state.get("review_feedback", "")

            # If this is a retry from ReviewAgent, refine the query
            search_query = state["standalone_question"]
            if review_feedback and state.get("retry_count", 0) > 0:
                logger.info(f"📚 [{self.name}] Refining search based on review feedback")
                search_query = f"{search_query} {review_feedback}"

            # Primary search
            docs = search_combined_indexes(
                main_db=main_db,
                upload_db=upload_db,
                query=search_query,
                k=state.get("k", 5),
                years=years,
                content_type=content_type,
                index_source=state.get("index_source", "Main Gartner Index"),
            )

            context, context_chars = build_context(docs, state.get("force_ocr", False))

            # Query expansion if context is insufficient
            min_chars = state.get("min_effective_chars", 600)
            max_exp = max(0, int(state.get("max_query_expansions", 3)))
            if len(docs) < 1 or context_chars < min(min_chars, 300):
                logger.info(f"📚 [{self.name}] Expanding queries for better coverage...")
                expansions = expand_queries(state["standalone_question"])

                for alt_query in expansions[:max_exp]:
                    more_docs = search_combined_indexes(
                        main_db=main_db,
                        upload_db=upload_db,
                        query=alt_query,
                        k=state.get("k", 5),
                        years=years,
                        content_type=content_type,
                        index_source=state.get("index_source", "Main Gartner Index"),
                    )
                    docs.extend(more_docs)

                # Deduplicate
                seen = set()
                uniq = []
                for d in docs:
                    m = d.metadata or {}
                    key = m.get("doc_id") or (
                        m.get("filename"),
                        m.get("page_number"),
                        m.get("chunk_index"),
                    )
                    if key not in seen:
                        seen.add(key)
                        uniq.append(d)
                docs = uniq[: max(state.get("k", 5), 8)]
                context, context_chars = build_context(docs, state.get("force_ocr", False))

            # Convert to serializable format
            retrieved_docs = []
            for d in docs:
                m = d.metadata or {}
                retrieved_docs.append(
                    {
                        "content": d.page_content[:1500],
                        "filename": m.get("filename", "unknown"),
                        "page_number": m.get("page_number", 0),
                        "year": m.get("year", "N/A"),
                        "content_type": m.get("content_type", "text"),
                        "source_type": m.get("source", "main"),
                    }
                )

            logger.info(f"📚 [{self.name}] Retrieved {len(docs)} docs, {context_chars} chars")

            return {
                "retrieved_docs": retrieved_docs,
                "context": context,
                "context_chars": context_chars,
                "next_agent": "synthesis_agent",
                "agents_trace": state.get("agents_trace", []) + [self.name],
                "error": None,
            }
        except Exception as e:
            logger.error(f"❌ [{self.name}] Failed: {e}")
            return {
                "error": f"Research failed: {e}",
                "next_agent": "error_handler",
                "agents_trace": state.get("agents_trace", []) + [self.name],
            }


# ==============================================================================
# Agent 3: Synthesis Agent
# ==============================================================================

class SynthesisAgent:
    """
    Specializes in generating comprehensive, citation-rich answers.

    Responsibilities:
    - Generate structured, executive-ready answers from context
    - Incorporate citations from source documents
    - Handle fallback to general knowledge when appropriate
    - Incorporate ReviewAgent feedback when doing a rewrite
    """

    name = AgentRole.SYNTHESIZER.value

    def execute(self, state: GartnerMultiAgentState) -> dict:
        """Generate answer from retrieved context."""
        logger.info(f"✍️  [{self.name}] Generating answer...")

        try:
            context = state.get("context", "")
            question = state["standalone_question"]
            review_feedback = state.get("review_feedback", "")
            allow_fallback = state.get("allow_gk_fallback", True)
            model_name = state.get("model_name")

            answer, used_fallback = self._generate(
                question, context, allow_fallback, review_feedback,
                model_name=model_name,
            )

            logger.info(
                f"✍️  [{self.name}] Generated {len(answer)} chars (fallback={used_fallback})"
            )

            return {
                "answer": answer,
                "used_fallback": used_fallback,
                "next_agent": "review_agent",
                "agents_trace": state.get("agents_trace", []) + [self.name],
                "error": None,
            }
        except Exception as e:
            logger.error(f"❌ [{self.name}] Failed: {e}")
            return {
                "error": f"Synthesis failed: {e}",
                "next_agent": "error_handler",
                "agents_trace": state.get("agents_trace", []) + [self.name],
            }

    def _generate(
        self,
        question: str,
        context: str,
        allow_fallback: bool,
        review_feedback: str = "",
        *,
        model_name: Optional[str] = None,
    ) -> tuple[str, bool]:
        """Generate answer using LLM - uses user-selected model or default."""
        llm = get_model_for_request(model_name)
        try:
            llm.temperature = 0.3
        except Exception:
            pass

        rewrite_instruction = ""
        if review_feedback:
            rewrite_instruction = f"""
## IMPORTANT: Revision Required
A quality review agent has flagged your previous answer. Please address this feedback:
{review_feedback}
"""

        if context.strip():
            answer_prompt = f"""You are **Gartner Research Analyst AI** — an expert at synthesizing Gartner research documents into comprehensive, executive-ready insights.
{rewrite_instruction}
## Instructions
1. **Answer thoroughly** — provide a detailed, well-structured response using ALL relevant information from the context below. Do not be brief; elaborate on key findings, trends, data points, and strategic implications.
2. **Structure your response clearly** using:
   - A concise **Executive Summary** (2-3 sentences) at the top.
   - **Key Findings** as numbered points with explanations.
   - **Supporting Details** with specifics (percentages, metrics, timelines, vendor names, technology terms) drawn from the sources.
   - A brief **Strategic Implications / Recommendations** section if the context supports it.
3. **Cite every claim** inline as *(Source: filename, p.PAGE, YEAR)*.
4. **Use professional language** — clear, precise, and analytical. Avoid vague filler.
5. **Highlight important terms** in bold where appropriate (vendor names, key metrics, Gartner frameworks like Magic Quadrant, Hype Cycle, etc.).
6. If multiple years of data are available, **compare and contrast** trends across years.
7. Do NOT invent information beyond what the context provides.

---

## User Question
{question}

## Retrieved Context
{context}

---

## Your Comprehensive Analysis:"""

            answer = llm.invoke(answer_prompt).content.strip()
            return answer, False

        elif allow_fallback:
            fallback_prompt = f"""You are a knowledgeable Gartner-style research analyst. The indexed document corpus did not contain a direct answer to this question, so provide a thorough response from your general knowledge of Gartner research, industry trends, and technology landscapes.

IMPORTANT: Do NOT fabricate specific Gartner citations or document references. Clearly state that this answer is based on general industry knowledge.

Structure your answer with:
- A brief overview
- Key points with explanations
- Relevant industry context or trends

Question: {question}

Detailed Answer:"""

            answer = llm.invoke(fallback_prompt).content.strip()
            return answer, True

        else:
            return (
                "The indexed Gartner documents don't appear to contain enough relevant text "
                "to answer this question. Please try rephrasing your query or broadening "
                "the search scope."
            ), False


# ==============================================================================
# Agent 4: Quality Review Agent
# ==============================================================================

class QualityReviewAgent:
    """
    Specializes in validating answer quality.

    Responsibilities:
    - Assess answer relevance to the original question
    - Verify citations and source usage
    - Score answer quality (1-10)
    - Decide: approve, request more research, or request rewrite
    - Provide actionable feedback for improvement loops

    This agent is the key to the multi-agent feedback loop.
    It can route back to ResearchAgent or SynthesisAgent for
    iterative improvement.
    """

    name = AgentRole.QUALITY_REVIEWER.value

    def execute(self, state: GartnerMultiAgentState) -> dict:
        """Review the generated answer for quality."""
        logger.info(f"🔍 [{self.name}] Reviewing answer quality...")

        try:
            if state.get("skip_quality_review"):
                logger.info(f"🔍 [{self.name}] Skipped (skip_quality_review) — saving one LLM round-trip")
                execution_time = (time.time() - state.get("start_time", time.time())) * 1000
                return {
                    "review_verdict": ReviewVerdict.APPROVED.value,
                    "review_score": 7,
                    "review_feedback": "",
                    "retry_count": state.get("retry_count", 0),
                    "next_agent": "end",
                    "execution_time_ms": execution_time,
                    "agents_trace": state.get("agents_trace", []) + [f"{self.name}_skipped"],
                    "error": None,
                }

            answer = state.get("answer", "")
            question = state["standalone_question"]
            context_chars = state.get("context_chars", 0)
            n_sources = len(state.get("retrieved_docs", []))
            retry_count = state.get("retry_count", 0)
            max_retries = state.get("max_retries", MAX_REVIEW_RETRIES)
            used_fallback = state.get("used_fallback", False)

            model_name = state.get("model_name")
            verdict, score, feedback = self._review(
                question, answer, n_sources, context_chars, used_fallback,
                model_name=model_name,
            )

            # Determine next action based on verdict and retry budget
            if verdict == ReviewVerdict.APPROVED.value or retry_count >= max_retries:
                next_agent = "end"
                if retry_count >= max_retries and verdict != ReviewVerdict.APPROVED.value:
                    logger.warning(
                        f"🔍 [{self.name}] Max retries ({max_retries}) reached, "
                        f"accepting current answer (score={score})"
                    )
            elif verdict == ReviewVerdict.NEEDS_MORE_RESEARCH.value:
                next_agent = "research_agent"
                retry_count += 1
            elif verdict == ReviewVerdict.NEEDS_REWRITE.value:
                next_agent = "synthesis_agent"
                retry_count += 1
            else:
                next_agent = "end"

            logger.info(
                f"🔍 [{self.name}] Verdict: {verdict} (score={score}/10) → {next_agent}"
            )

            execution_time = (time.time() - state.get("start_time", time.time())) * 1000

            return {
                "review_verdict": verdict,
                "review_score": score,
                "review_feedback": feedback if next_agent != "end" else "",
                "retry_count": retry_count,
                "next_agent": next_agent,
                "execution_time_ms": execution_time,
                "agents_trace": state.get("agents_trace", []) + [self.name],
                "error": None,
            }
        except Exception as e:
            logger.error(f"❌ [{self.name}] Review failed: {e}")
            execution_time = (time.time() - state.get("start_time", time.time())) * 1000
            # On review failure, approve by default so the user still gets an answer
            return {
                "review_verdict": ReviewVerdict.APPROVED.value,
                "review_score": 5,
                "review_feedback": "",
                "next_agent": "end",
                "execution_time_ms": execution_time,
                "agents_trace": state.get("agents_trace", []) + [self.name],
                "error": None,
            }

    def _review(
        self,
        question: str,
        answer: str,
        n_sources: int,
        context_chars: int,
        used_fallback: bool,
        *,
        model_name: Optional[str] = None,
    ) -> tuple[str, int, str]:
        """Use LLM to review answer quality."""
        if not answer or len(answer) < 50:
            return (
                ReviewVerdict.NEEDS_REWRITE.value,
                2,
                "Answer is too short or empty. Generate a more comprehensive response.",
            )

        if used_fallback:
            return ReviewVerdict.APPROVED.value, 6, ""

        if n_sources == 0 and context_chars == 0:
            return (
                ReviewVerdict.NEEDS_MORE_RESEARCH.value,
                3,
                "No sources were found. Try broader search terms.",
            )

        # Fast-path: auto-approve well-formed answers to avoid an expensive
        # LLM round-trip.
        has_citations = bool(re.search(r"\(Source:", answer))
        if len(answer) >= 500 and n_sources >= 1 and has_citations:
            logger.info(f"🔍 [{self.name}] Fast-path approved (len={len(answer)}, sources={n_sources})")
            return ReviewVerdict.APPROVED.value, 8, ""

        # Use the fast default model (GPT-4o) for internal QA scoring —
        # the user-selected model (e.g. Claude) is much slower and this
        # is not user-facing text.
        from ..shared_resources import get_default_model
        llm = get_default_model()
        try:
            llm.temperature = 0.1
        except Exception:
            pass

        review_prompt = f"""You are a Quality Review Agent for a Gartner research AI system.
Evaluate the following answer for quality and completeness.

**Original Question:** {question}

**Generated Answer** (first 1500 chars):
{answer[:1500]}

**Metadata:**
- Sources cited: {n_sources}
- Context size: {context_chars} chars

**Evaluate on these criteria (score each 1-10):**
1. Relevance: Does the answer address the question directly?
2. Completeness: Is the answer thorough enough?
3. Citations: Are sources properly cited?
4. Clarity: Is the answer well-structured and clear?

**Return ONLY valid JSON:**
{{
    "overall_score": <1-10>,
    "verdict": "<approved|needs_more_research|needs_rewrite>",
    "feedback": "<specific improvement suggestion if not approved, empty string if approved>"
}}

Guidelines:
- Score >= 5: "approved"
- Score 3-4 with weak sources: "needs_more_research"
- Score 3-4 with good sources but poor synthesis: "needs_rewrite"
- Score < 3: "needs_more_research" (likely wrong domain)"""

        try:
            response = llm.invoke(review_prompt).content.strip()

            json_match = re.search(r"\{[^}]+\}", response, re.DOTALL)
            if json_match:
                review_data = json.loads(json_match.group())
                score = int(review_data.get("overall_score", 7))
                verdict = review_data.get("verdict", "approved")
                feedback = review_data.get("feedback", "")

                valid_verdicts = {v.value for v in ReviewVerdict}
                if verdict not in valid_verdicts:
                    verdict = ReviewVerdict.APPROVED.value

                return verdict, min(max(score, 1), 10), feedback
            else:
                return ReviewVerdict.APPROVED.value, 7, ""
        except Exception as e:
            logger.warning(
                f"🔍 [{self.name}] Review parsing failed: {e}, approving by default"
            )
            return ReviewVerdict.APPROVED.value, 7, ""


# ==============================================================================
# Error Handler Node
# ==============================================================================

def error_handler_node(state: GartnerMultiAgentState) -> dict:
    """Handle errors gracefully — always produces a user-friendly answer."""
    logger.error(f"🚨 Error: {state.get('error', 'Unknown error')}")

    execution_time = (time.time() - state.get("start_time", time.time())) * 1000

    return {
        "answer": (
            f"I apologize, but an error occurred: {state.get('error', 'Unknown error')}. "
            "Please try again."
        ),
        "used_fallback": True,
        "review_verdict": "error",
        "review_score": 0,
        "execution_time_ms": execution_time,
        "next_agent": "end",
    }


# ==============================================================================
# Routing Functions (Supervisor Logic)
# ==============================================================================

def route_after_intent(state: GartnerMultiAgentState) -> str:
    """Route after Intent Analyst Agent."""
    if state.get("error"):
        return "error_handler"
    return "research_agent"


def route_after_research(state: GartnerMultiAgentState) -> str:
    """Route after Research Agent."""
    if state.get("error"):
        return "error_handler"
    return "synthesis_agent"


def route_after_synthesis(state: GartnerMultiAgentState) -> str:
    """Route after Synthesis Agent."""
    if state.get("error"):
        return "error_handler"
    return "review_agent"


def route_after_review(state: GartnerMultiAgentState) -> str:
    """
    Route after Quality Review Agent.

    This is the critical multi-agent decision point:
    - "approved" or max retries → END
    - "needs_more_research"    → back to Research Agent (loop)
    - "needs_rewrite"          → back to Synthesis Agent (loop)
    """
    next_agent = state.get("next_agent", "end")

    if next_agent == "research_agent":
        logger.info("🔄 Review Agent → Research Agent (feedback loop: needs more data)")
        return "research_agent"
    elif next_agent == "synthesis_agent":
        logger.info("🔄 Review Agent → Synthesis Agent (feedback loop: needs rewrite)")
        return "synthesis_agent"
    else:
        return END


# ==============================================================================
# Gartner Multi-Agent Orchestrator
# ==============================================================================

class GartnerAgent:
    """
    Multi-Agent Gartner Research System using LangGraph.

    Orchestrates 4 specialized agents in a directed graph:

        Intent Analyst → Research → Synthesis → Quality Review
              ↖──────── (retry) ────────────────┘   │
                                                    ↓
                                                  [END]

    The Quality Review Agent can loop back to Research (needs more data)
    or Synthesis (needs rewrite), up to `MAX_REVIEW_RETRIES` times.

    External API is unchanged — call `chat()` and get a `GartnerResponse`.
    """

    def __init__(self):
        """Initialize multi-agent system with 4 specialized agents."""
        self.intent_agent = IntentAnalystAgent()
        self.research_agent = ResearchAgent()
        self.synthesis_agent = SynthesisAgent()
        self.review_agent = QualityReviewAgent()
        self.graph = self._build_graph()
        # LRU-ordered map: oldest thread at the front, most recently used at
        # the back. Evicts oldest once we exceed GARTNER_MAX_THREADS so the
        # process doesn't accumulate conversation state forever.
        self.thread_history: "OrderedDict[str, str]" = OrderedDict()
        self._thread_history_lock = threading.Lock()
        logger.info(
            "🤖 GartnerAgent (Multi-Agent System) initialized — "
            "4 agents: IntentAnalyst, Researcher, Synthesizer, QualityReviewer"
        )

    def _get_history(self, thread_id: str) -> str:
        with self._thread_history_lock:
            history = self.thread_history.get(thread_id, "")
            if thread_id in self.thread_history:
                self.thread_history.move_to_end(thread_id)
            return history

    def _update_history(self, thread_id: str, new_history: str) -> None:
        # Cap per-thread history length (keep the tail, which is most recent)
        if len(new_history) > GARTNER_MAX_HISTORY_CHARS:
            new_history = new_history[-GARTNER_MAX_HISTORY_CHARS:]
        with self._thread_history_lock:
            self.thread_history[thread_id] = new_history
            self.thread_history.move_to_end(thread_id)
            while len(self.thread_history) > GARTNER_MAX_THREADS:
                evicted_id, _ = self.thread_history.popitem(last=False)
                logger.info(
                    f"[gartner-history] Evicted oldest thread to cap memory: {evicted_id}"
                )

    def _build_graph(self) -> StateGraph:
        """
        Build the multi-agent LangGraph workflow.

        Graph structure:
            intent_agent ──→ research_agent ──→ synthesis_agent ──→ review_agent
                  ↑                ↑                                     │
                  │                └──── needs_more_research ────────────┤
                  │                      needs_rewrite ──→ synthesis ────┤
                  │                                                      │
            error_handler ←── (any error) ──────────────────────────────┘
                  │                                           approved ──→ END
                  └──→ END
        """
        workflow = StateGraph(GartnerMultiAgentState)

        # Add agent nodes
        workflow.add_node("intent_agent", self.intent_agent.execute)
        workflow.add_node("research_agent", self.research_agent.execute)
        workflow.add_node("synthesis_agent", self.synthesis_agent.execute)
        workflow.add_node("review_agent", self.review_agent.execute)
        workflow.add_node("error_handler", error_handler_node)

        # Set entry point
        workflow.set_entry_point("intent_agent")

        # Add conditional edges (supervisor routing logic)
        workflow.add_conditional_edges("intent_agent", route_after_intent)
        workflow.add_conditional_edges("research_agent", route_after_research)
        workflow.add_conditional_edges("synthesis_agent", route_after_synthesis)

        # Review agent has the critical feedback loop
        workflow.add_conditional_edges("review_agent", route_after_review)

        # Error handler always ends
        workflow.add_edge("error_handler", END)

        return workflow.compile()

    def chat(
        self,
        question: str,
        thread_id: str,
        k: int = 8,
        allow_gk_fallback: bool = True,
        force_ocr: bool = True,
        min_effective_chars: int = 1200,
        index_source: str = "Main Gartner Index",
        model_name: Optional[str] = None,
        skip_quality_review: bool = True,
        max_query_expansions: Optional[int] = None,
    ) -> GartnerResponse:
        """
        Execute a chat query through the multi-agent system.

        Args:
            question: User's question
            thread_id: Conversation thread ID
            k: Number of documents to retrieve
            allow_gk_fallback: Allow general knowledge fallback
            force_ocr: Force OCR on pages
            min_effective_chars: Minimum context chars before query expansion
            index_source: Which index to search
            model_name: User-selected LLM model (gpt4o, gpt5, claude-sonnet-4.5, claude-sonnet-4.6)

        Returns:
            GartnerResponse with answer, metadata, review score, and agents trace
        """
        start_time = time.time()
        history_str = self._get_history(thread_id)

        expansions_cap = max_query_expansions
        if expansions_cap is None:
            expansions_cap = 1 if skip_quality_review else 3

        initial_state: GartnerMultiAgentState = {
            "question": question,
            "thread_id": thread_id,
            "k": k,
            "allow_gk_fallback": allow_gk_fallback,
            "force_ocr": force_ocr,
            "min_effective_chars": min_effective_chars,
            "index_source": index_source,
            "model_name": model_name,
            "messages": [HumanMessage(content=question)],
            "history_str": history_str,
            "next_agent": "intent_agent",
            "error": None,
            "retry_count": 0,
            "max_retries": MAX_REVIEW_RETRIES,
            "agents_trace": [],
            "intent": None,
            "standalone_question": question,
            "retrieved_docs": [],
            "context": "",
            "context_chars": 0,
            "answer": "",
            "used_fallback": False,
            "review_verdict": "",
            "review_score": 0,
            "review_feedback": "",
            "start_time": start_time,
            "execution_time_ms": 0,
            "skip_quality_review": skip_quality_review,
            "max_query_expansions": expansions_cap,
        }

        logger.info(f"🚀 Multi-Agent System executing for: {question[:60]}...")
        final_state = self.graph.invoke(initial_state)

        # Update conversation history (LRU-capped + per-thread char cap)
        self._update_history(
            thread_id,
            history_str
            + f"\nuser: {question}\nassistant: {final_state.get('answer', '')}\n",
        )

        # Build response
        sources = [
            RetrievedDocument(**doc)
            for doc in final_state.get("retrieved_docs", [])
        ]
        intent_data = final_state.get("intent", {})
        intent = QueryIntent(**intent_data) if intent_data else QueryIntent()

        agents_used = final_state.get("agents_trace", [])
        logger.info(f"✅ Completed. Agents used: {' → '.join(agents_used)}")

        return GartnerResponse(
            answer=final_state.get("answer", ""),
            standalone_question=final_state.get("standalone_question", question),
            sources=sources,
            intent=intent,
            context_chars=final_state.get("context_chars", 0),
            used_fallback=final_state.get("used_fallback", False),
            execution_time_ms=final_state.get("execution_time_ms", 0),
            review_score=final_state.get("review_score", 0),
            agents_used=agents_used,
        )

    def clear_history(self, thread_id: str):
        """Clear conversation history for a thread."""
        with self._thread_history_lock:
            if thread_id in self.thread_history:
                del self.thread_history[thread_id]
                logger.info(f"🗑️ Cleared history for thread: {thread_id}")


# ==============================================================================
# Query Result Cache
# ==============================================================================

_query_cache: Dict[str, tuple[List[Document], float]] = {}
_cache_ttl_seconds = 1800  # 30 minutes


def _get_cache_key(
    query: str, k: int, years: List[str], content_type: Optional[str], index_source: str
) -> str:
    """Generate cache key for query results."""
    key_parts = f"{query}|{k}|{'_'.join(sorted(years))}|{content_type or 'none'}|{index_source}"
    return hashlib.md5(key_parts.encode()).hexdigest()


def _get_cached_results(cache_key: str) -> Optional[List[Document]]:
    """Get cached search results if still valid."""
    if cache_key in _query_cache:
        results, timestamp = _query_cache[cache_key]
        if time.time() - timestamp < _cache_ttl_seconds:
            logger.info("✅ Cache hit for query")
            return results
        else:
            del _query_cache[cache_key]
    return None


def _cache_results(cache_key: str, results: List[Document]):
    """Cache search results with TTL."""
    _query_cache[cache_key] = (results, time.time())
    if len(_query_cache) > 100:
        oldest_key = min(_query_cache.keys(), key=lambda k: _query_cache[k][1])
        del _query_cache[oldest_key]


# ==============================================================================
# Singleton Instance
# ==============================================================================

_agent_instance: Optional[GartnerAgent] = None


def get_gartner_agent() -> GartnerAgent:
    """Get or create singleton multi-agent GartnerAgent instance."""
    global _agent_instance
    if _agent_instance is None:
        _agent_instance = GartnerAgent()
    return _agent_instance


# ==============================================================================
# Convenience Functions
# ==============================================================================

async def execute_gartner_query(
    question: str,
    thread_id: str,
    k: int = 8,
    allow_gk_fallback: bool = True,
    force_ocr: bool = True,
    min_effective_chars: int = 1200,
    index_source: str = "Main Gartner Index",
    model_name: Optional[str] = None,
    skip_quality_review: bool = True,
    max_query_expansions: Optional[int] = None,
) -> GartnerResponse:
    """Convenience async function to execute a Gartner query via the multi-agent system."""
    agent = get_gartner_agent()
    loop = asyncio.get_event_loop()
    response = await loop.run_in_executor(
        None,
        lambda: agent.chat(
            question=question,
            thread_id=thread_id,
            k=k,
            allow_gk_fallback=allow_gk_fallback,
            force_ocr=force_ocr,
            min_effective_chars=min_effective_chars,
            index_source=index_source,
            model_name=model_name,
            skip_quality_review=skip_quality_review,
            max_query_expansions=max_query_expansions,
        ),
    )
    return response
