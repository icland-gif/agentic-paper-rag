#!/usr/bin/env python3
"""Shared RAG tools used by both Phase 2 (ReAct Agent) and Phase 4 (Multi-Agent).

Each tool factory accepts a context-accessor callable so the tool can read
thread/context-local state (dataset_ids, top_n, rag_mode, references, etc.)
without module-level globals.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List

logger = logging.getLogger(__name__)


# ── Pre-retrieval query decomposition ────────────────────────────────────────


def pre_decompose_and_search(
    query: str,
    dataset_ids: List[str],
    rag_mode: str = "naive",
    top_n: int = 5,
) -> str:
    """Decompose *query* into sub-queries, search each, and return merged context.

    This bridges the gap between the existing query rewriter's decompose strategy
    and the Phase 2/4 agent pipelines.  When complex queries are routed to the
    ReAct agent or multi-agent system, the retrieval-level sub-query decomposition
    is still applied so each agent starts with richer, multi-angle context.

    Parameters
    ----------
    query : str
        The (potentially complex) question.
    dataset_ids : list[str]
        Knowledge base IDs.
    rag_mode : str
        Retrieval mode from Phase 1 router.
    top_n : int
        Max results per sub-query search.

    Returns
    -------
    str
        Pre-retrieved context text ready to inject into the agent prompt.
        Empty string if decomposition fails or yields nothing.
    """
    if not query or not dataset_ids:
        return ""

    try:
        from .query_rewriter import decompose_query, _merge_and_dedup_results
        from .local_rag_client import _collect_context, _collect_context_via_minirag
    except ImportError:
        logger.warning("Cannot import query_rewriter; skipping pre-decomposition")
        return ""

    # Step 1: Check if decomposition is appropriate for this query type.
    # Skip the LLM call for queries that don't match decompose signals.
    try:
        from .query_rewriter import classify_query_strategy
        strategy = classify_query_strategy(query)
        if strategy != "decompose":
            logger.info("pre_decompose: skipping — strategy=%s for query=%r", strategy, query[:100])
            return ""
        sub_queries = decompose_query(query)
    except Exception as exc:
        logger.warning("Query decomposition failed: %s", exc)
        return ""

    if not sub_queries or len(sub_queries) <= 1:
        return ""  # No decomposition needed

    logger.info(
        "pre_decompose: %d sub-queries for query=%r",
        len(sub_queries), query[:100],
    )

    # Step 2: Search each sub-query independently
    all_results = []
    for sq in sub_queries:
        try:
            if rag_mode in ("light", "mini"):
                items = _collect_context_via_minirag(
                    sq, dataset_ids, top_n=max(top_n, 3), mode=rag_mode
                )
            else:
                items = _collect_context(sq, dataset_ids, top_n=max(top_n, 3), force_strict=True)
                if not items:
                    items = _collect_context(sq, dataset_ids, top_n=max(top_n, 3), force_strict=False)
            if items:
                all_results.append(items)
        except Exception as exc:
            logger.warning("Sub-query search failed for %r: %s", sq[:80], exc)

    if not all_results:
        return ""

    # Step 3: Merge & dedup
    try:
        merged = _merge_and_dedup_results(all_results, top_k=top_n)
    except Exception:
        # Fallback: simple concat + dedup by doc_id
        seen = set()
        merged = []
        for group in all_results:
            for item in group:
                did = item.get("doc_id", "")
                if did and did not in seen:
                    seen.add(did)
                    merged.append(item)
        merged = merged[:top_n]

    if not merged:
        return ""

    # Step 4: Format as context text — be conservative with size.
    # Large irrelevant pre-context is worse than none: it bloats the agent prompt,
    # slows down every subsequent LLM call, and confuses the model.
    # Strategy: short snippets (300 chars), strict total limit (2000 chars),
    # and a disclaimer that the context may be irrelevant.
    MAX_PER_SOURCE = 300
    MAX_TOTAL_CHARS = 2000

    lines = [
        "[Note: the context below was pre-retrieved automatically and may not be "
        "relevant to the question. If it is unrelated, disregard it and use the "
        "search tool to find relevant documents.]\n"
    ]
    total = 0
    for i, item in enumerate(merged, 1):
        doc_name = item.get("doc_name") or item.get("doc_id") or "source"
        text = (item.get("text") or "")[:MAX_PER_SOURCE]
        entry = f"--- Source {i} ({doc_name}) ---\n{text}"
        if total + len(entry) > MAX_TOTAL_CHARS:
            break
        lines.append(entry)
        total += len(entry)
    return "\n".join(lines)


# ── Tool factories ───────────────────────────────────────────────────────────


def make_search_tool(get_ctx: Callable[[], Dict[str, Any]]):
    """Factory for the ``search`` tool used by LangGraph ReAct agents.

    Parameters
    ----------
    get_ctx : callable
        Returns the current agent context dict with keys:
        ``dataset_ids``, ``rag_mode``, ``references``, ``tool_calls``.
    """
    from langchain_core.tools import tool

    @tool
    def search(query: str, top_k: int = 5) -> str:
        """Search the knowledge base for documents matching a query.

        Use this tool to find relevant papers, facts, or passages. If the
        first search doesn't give you what you need, try different keywords
        or a more specific query.

        Parameters
        ----------
        query : str
            Search query. Be specific — use technical terms, entity names,
            or key phrases from the user's question.
        top_k : int, optional
            Number of results to return (default 5, max 10).
        """
        ctx = get_ctx()
        dataset_ids = ctx.get("dataset_ids", [])
        rag_mode = ctx.get("rag_mode", "naive")
        top_n = min(max(int(top_k), 1), 10)

        if not dataset_ids:
            return "[search] No knowledge base is attached to this chat. Tell the user to add documents first."

        try:
            from .local_rag_client import _collect_context, _collect_context_via_minirag

            start = time.perf_counter()
            if rag_mode in ("light", "mini"):
                items = _collect_context_via_minirag(
                    query, dataset_ids, top_n=top_n, mode=rag_mode
                )
            else:
                items = _collect_context(query, dataset_ids, top_n=top_n, force_strict=True)
                if not items and dataset_ids:
                    items = _collect_context(query, dataset_ids, top_n=top_n, force_strict=False)

            elapsed = int((time.perf_counter() - start) * 1000)
            logger.info(
                "tool 'search' query=%r mode=%s results=%d elapsed=%dms",
                query[:120], rag_mode, len(items), elapsed,
            )

            # Accumulate references with text snippets for Phase 3 verification
            for item in items:
                ref = {
                    "doc_id": item.get("doc_id", ""),
                    "doc_name": item.get("doc_name", ""),
                    "score": item.get("score", 0.0),
                    "text": (item.get("text") or "")[:800],
                }
                if ref not in ctx.get("references", []):
                    ctx.setdefault("references", []).append(ref)

            ctx.setdefault("tool_calls", []).append({
                "tool": "search",
                "query": query[:200],
                "results": len(items),
                "elapsed_ms": elapsed,
            })

            if not items:
                return (
                    f"[search] No results found for '{query[:120]}'. "
                    "Try broadening your search or using different keywords. "
                    "You can also try reading specific documents if you know their names."
                )

            lines = [f"Search results for '{query[:120]}' ({len(items)} items):\n"]
            for i, item in enumerate(items, 1):
                doc_name = item.get("doc_name") or item.get("doc_id") or "Unknown"
                score = item.get("score", 0.0)
                text = (item.get("text") or "")[:600]
                lines.append(
                    f"--- Result {i} (doc: {doc_name}, score: {score:.3f}) ---\n{text}"
                )
            return "\n".join(lines)

        except Exception as exc:
            logger.exception("Tool 'search' failed")
            return f"[search] Error during search: {exc}"

    return search


def make_read_document_tool(get_ctx: Callable[[], Dict[str, Any]]):
    """Factory for the ``read_document`` tool used by LangGraph ReAct agents.

    Parameters
    ----------
    get_ctx : callable
        Returns the current agent context dict with keys:
        ``dataset_ids``, ``tool_calls``.
    """
    from langchain_core.tools import tool

    @tool
    def read_document(doc_name_or_id: str) -> str:
        """Read the full content of a specific document by its name or ID.

        Use this tool when you found a promising document via search and
        want to read it in detail — e.g. to extract specific data, methods,
        or compare with another document.

        Parameters
        ----------
        doc_name_or_id : str
            The document name (title) or document ID as shown in search results.
        """
        ctx = get_ctx()
        dataset_ids = ctx.get("dataset_ids", [])
        if not dataset_ids:
            return "[read] No knowledge base is attached to this chat."

        try:
            from .local_rag_client import _read_docs, _extract_text_from_path

            for ds_id in dataset_ids:
                docs = _read_docs(ds_id)
                target = None
                needle = str(doc_name_or_id).strip().lower()

                for doc in docs:
                    if str(doc.get("id") or "").strip().lower() == needle:
                        target = doc
                        break
                if target is None:
                    for doc in docs:
                        if needle in str(doc.get("name") or "").strip().lower():
                            target = doc
                            break

                if target is None:
                    continue

                doc_name = target.get("name") or target.get("id") or "Unknown"
                text = target.get("text_preview") or ""
                if not text:
                    path = target.get("path") or ""
                    if path:
                        text = _extract_text_from_path(path) or ""

                if not text:
                    return f"[read] Document '{doc_name}' has no extractable text."

                max_len = 8000
                truncated = text[:max_len]
                suffix = (
                    f"\n\n[... truncated at {max_len} chars, total {len(text)} chars]"
                    if len(text) > max_len
                    else ""
                )

                ctx.setdefault("tool_calls", []).append({
                    "tool": "read_document",
                    "doc": doc_name,
                })

                return f"--- Document: {doc_name} ---\n\n{truncated}{suffix}"

            return f"[read] Document '{doc_name_or_id}' not found in any attached knowledge base."

        except Exception as exc:
            logger.exception("Tool 'read_document' failed")
            return f"[read] Error reading document: {exc}"

    return read_document
