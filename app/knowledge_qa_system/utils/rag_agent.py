#!/usr/bin/env python3
"""RAG ReAct Agent — Phase 2: Multi-step reasoning retrieval with LangGraph.

Wraps the existing retrieval pipeline (``_collect_context``,
``_collect_context_via_minirag``) as tools for a LangGraph ReAct agent
that can iteratively search, read documents, and decide when to answer.

Usage::

    from .rag_agent import agent_chat_completion, agent_chat_completion_stream

    # Non-streaming
    response = agent_chat_completion(
        chat_id="chat-1",
        question="对比Mamba和Transformer的区别",
        dataset_ids=["ds-abc"],
        history_messages=[...],
        rag_mode="light",
        top_n=5,
    )

    # Streaming (SSE generator)
    for event in agent_chat_completion_stream(...):
        yield event
"""

from __future__ import annotations

import contextvars
import logging
import os
import time
import uuid
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ── Monkey-patch: fix langchain_openai content=null → content="" ──────────────
# SiliconFlow (and some other OpenAI-compatible providers) reject ``content: null``
# even when ``tool_calls`` is present.  langchain_openai normalises empty content
# to ``None`` in ``_convert_message_to_dict`` (base.py:386-388).  This patch
# replaces ``None`` with ``""`` so every provider sees a valid string.
def _patch_content_null_to_empty_str():
    try:
        import langchain_openai.chat_models.base as _base
        _orig = _base._convert_message_to_dict

        def _patched(message, api="chat/completions"):
            result = _orig(message, api=api)
            if result.get("content") is None:
                result["content"] = ""
            return result

        _base._convert_message_to_dict = _patched
    except Exception:
        pass


_patch_content_null_to_empty_str()


# ── Thread-safe agent context (ContextVar — safe for Flask multi-threading) ──
# Each request runs in its own thread/context; ContextVar ensures isolation.
# Tools read this via _get_agent_context() and can accumulate references / tool_calls.

_agent_ctx_var: contextvars.ContextVar = contextvars.ContextVar("rag_agent_ctx", default=None)


def _set_agent_context(
    dataset_ids: List[str],
    chat_id: str = "",
    top_n: int = 5,
    rag_mode: str = "naive",
) -> None:
    """Populate thread-safe context before an agent run."""
    ctx = {
        "dataset_ids": list(dataset_ids or []),
        "chat_id": str(chat_id or ""),
        "top_n": int(top_n),
        "rag_mode": str(rag_mode or "naive"),
        "references": [],   # accumulated across tool calls
        "tool_calls": [],   # for tracing
    }
    _agent_ctx_var.set(ctx)


def _get_agent_context() -> Dict[str, Any]:
    ctx = _agent_ctx_var.get()
    if ctx is None:
        return {"dataset_ids": [], "references": [], "tool_calls": []}
    return ctx


# ── Helper: build a ChatOpenAI from project credentials ─────────────────────


def _build_chat_openai(temperature: float = 0.3, timeout: float = 60.0):
    """Create a ``langchain_openai.ChatOpenAI`` using the project's existing
    provider / credential resolution (same env vars as the rest of the app)."""
    from langchain_openai import ChatOpenAI

    try:
        from .local_rag_client import (
            _resolve_provider_for,
            _resolve_provider_credentials,
        )
    except ImportError:
        from local_rag_client import (
            _resolve_provider_for,
            _resolve_provider_credentials,
        )

    provider = _resolve_provider_for("chat")
    api_key, base_url = _resolve_provider_credentials(provider)
    if not api_key:
        raise RuntimeError("No LLM API key configured — cannot create agent LLM")

    model = (
        os.getenv("LOCAL_RAG_CHAT_MODEL")
        or os.getenv("DASHSCOPE_MODEL")
        or "THUDM/GLM-4-9B-0414"
    )

    return ChatOpenAI(
        model=model,
        api_key=api_key,
        base_url=base_url,
        temperature=temperature,
        timeout=timeout,
        max_retries=1,
    )


# ── Tools (shared factories from utils.tools) ────────────────────────────────


def _make_search_tool():
    """Factory for the ``search`` tool — delegates to shared implementation."""
    from .tools import make_search_tool as _factory
    return _factory(_get_agent_context)


def _make_read_document_tool():
    """Factory for the ``read_document`` tool — delegates to shared implementation."""
    from .tools import make_read_document_tool as _factory
    return _factory(_get_agent_context)


# ── Agent Graph ──────────────────────────────────────────────────────────────


# Cached compiled graph (built lazily on first use)
_agent_graph: Any = None
_graph_lock: Any = None


def _get_graph_lock():
    global _graph_lock
    if _graph_lock is None:
        import threading
        _graph_lock = threading.Lock()
    return _graph_lock


def _build_agent_graph():
    """Build (or return cached) the LangGraph ReAct agent."""
    global _agent_graph

    if _agent_graph is not None:
        return _agent_graph

    with _get_graph_lock():
        if _agent_graph is not None:
            return _agent_graph

        from langchain.agents import create_agent
        from langgraph.checkpoint.memory import InMemorySaver

        llm = _build_chat_openai(temperature=0.3)
        tools = [
            _make_search_tool(),
            _make_read_document_tool(),
        ]

        system_prompt = (
            "You are an academic research assistant with access to a knowledge base of scientific papers. "
            "你是一个学术研究助手，只能使用知识库中的文献来回答问题。\n\n"
            "CRITICAL / 关键规则:\n"
            "- You do NOT have any knowledge of what papers are in the database.\n"
            "- You MUST call the **search** tool as your VERY FIRST action — no exceptions.\n"
            "- 你必须首先调用 search 工具，不允许跳过这一步直接回答。\n"
            "- 即使你认为自己知道答案，也绝对不能使用自身知识回答。\n\n"
            "Follow this workflow / 工作流程:\n"
            "1. ALWAYS call **search** as your very first action, no matter what the user asks.\n"
            "2. If search returns no results, try 1-2 more times with different keywords.\n"
            "3. If ALL search attempts return no results, you MUST tell the user:\n"
            "   「抱歉，在当前知识库中未检索到与该问题相关的文献资料，无法给出有依据的回答。」\n"
            "   Do NOT provide any suggestions, ideas, or answers from your own knowledge.\n"
            "4. If you need to compare or deeply analyze specific papers, use **read_document**.\n"
            "5. Only after gathering enough information from search results, provide an answer with citations.\n"
            "6. Always cite which documents or search results your information comes from.\n\n"
            "IMPORTANT RULES / 重要规则:\n"
            "- NEVER answer from your own knowledge — only use information from search results.\n"
            "- 绝对禁止使用自身知识回答，只能基于检索结果。\n"
            "- If ALL searches return no results, say 「未检索到相关文献」— do NOT give suggestions.\n"
            "- 如果多次搜索都没有找到相关内容，直接告知用户未检索到，不要提供任何建议或思路。\n"
            "- Use search multiple times if needed — different angles yield different results.\n"
            "- Keep answers in the same language as the user's question (Chinese or English).\n"
            "- Be concise but thorough.  For comparison questions, structure your answer clearly.\n"
            "- If the user's question is too short, ambiguous, or unclear (e.g., single digit, single letter, "
            "'ok', '?'), do NOT guess based on conversation history. Instead, politely ask the user "
            "to clarify what they want to know."
        )

        _agent_graph = create_agent(
            model=llm,
            tools=tools,
            system_prompt=system_prompt,
            checkpointer=InMemorySaver(),
        )

        logger.info("LangGraph ReAct agent graph built successfully (model=%s, tools=%d)",
                    getattr(llm, "model_name", "?"), len(tools))
        return _agent_graph


# ── Public API ───────────────────────────────────────────────────────────────


def agent_chat_completion(
    chat_id: str,
    question: str,
    dataset_ids: List[str],
    history_messages: Optional[List[dict]] = None,
    rag_mode: str = "naive",
    top_n: int = 5,
    request_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Run the ReAct agent and return a final answer with references.

    Parameters
    ----------
    chat_id : str
        Unique chat session ID (used as LangGraph thread_id for checkpointing).
    question : str
        The user's current question.
    dataset_ids : list[str]
        IDs of the knowledge bases attached to this chat.
    history_messages : list[dict], optional
        Prior conversation turns ``[{role, content}, ...]``.
    rag_mode : str
        Retrieval mode from Phase 1 router ("naive", "light", or "mini").
    top_n : int
        Max results per search tool call.
    request_id : str, optional
        Trace ID for logging.

    Returns
    -------
    dict
        ``{"answer": str, "references": list[dict], "tool_calls": list[dict]}``
    """
    trace_id = str(request_id or uuid.uuid4().hex)
    started = time.perf_counter()

    # Set module-level context for tools
    _set_agent_context(
        dataset_ids=dataset_ids,
        chat_id=chat_id,
        top_n=top_n,
        rag_mode=rag_mode,
    )

    graph = _build_agent_graph()

    # Build initial messages
    from langchain_core.messages import HumanMessage, SystemMessage

    messages = []
    # Inject recent history (last 6 turns) as context
    hist = history_messages or []
    if hist:
        history_text_parts = []
        for m in hist[-8:]:
            role = str(m.get("role") or "user")
            content = str(m.get("content") or "")[:500]
            if role in ("user", "assistant") and content:
                history_text_parts.append(f"[{role}]: {content}")
        if history_text_parts:
            history_context = (
                "Previous conversation (for context — answer the CURRENT question below):\n"
                + "\n".join(history_text_parts)
            )
            messages.append(SystemMessage(content=history_context))

    # ── Pre-decomposition: break complex query into sub-queries for richer context ──
    try:
        from .tools import pre_decompose_and_search
        pre_context = pre_decompose_and_search(
            query=question,
            dataset_ids=dataset_ids,
            rag_mode=rag_mode,
            top_n=min(top_n, 3),  # Use fewer results for pre-context (agent can search for more)
        )
        if pre_context:
            messages.append(SystemMessage(
                content=(
                    "Some context snippets were pre-retrieved for your reference. "
                    "IMPORTANT: these may NOT be relevant to the actual question. "
                    "Quickly assess relevance, and if the context is unrelated, "
                    "ignore it completely and use the search tool instead.\n\n"
                    + pre_context
                )
            ))
    except Exception:
        pass  # Pre-decomposition is best-effort; never block the agent

    messages.append(HumanMessage(content=question))

    config = {"configurable": {"thread_id": chat_id}}
    total_timeout = agent_total_timeout()

    try:
        # Run agent synchronously with timeout enforcement
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                graph.invoke,
                {"messages": messages},
                config=config,
            )
            try:
                result = future.result(timeout=total_timeout)
            except concurrent.futures.TimeoutError:
                logger.warning(
                    "Agent timed out after %.0fs for chat=%s — returning partial",
                    total_timeout, chat_id,
                )
                # Return a graceful timeout message with whatever references collected
                ctx = _get_agent_context()
                refs = ctx.get("references", [])
                if refs:
                    answer = (
                        f"抱歉，查询超时（{total_timeout:.0f}秒限制）。"
                        f"已检索到 {len(refs)} 条相关文献，但未能完成分析。"
                        f"请尝试缩小问题范围或减少知识库文档数量后重试。"
                    )
                else:
                    answer = (
                        f"抱歉，查询超时（{total_timeout:.0f}秒限制）。"
                        f"请稍后重试或尝试更精确的问题。"
                    )
                return {
                    "answer": answer,
                    "references": refs,
                    "tool_calls": ctx.get("tool_calls", []),
                    "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    "request_id": trace_id,
                    "verification": {},
                    "timed_out": True,
                }

        # Extract final answer from the last AI message
        final_messages = result.get("messages", [])
        answer = ""
        for msg in reversed(final_messages):
            if hasattr(msg, "content") and msg.type == "ai" and msg.content:
                # Skip tool-call-only AI messages
                if hasattr(msg, "tool_calls") and msg.tool_calls:
                    continue
                answer = str(msg.content)
                break

        if not answer:
            answer = "Sorry, I was unable to generate an answer. Please try rephrasing your question."

    except Exception as exc:
        logger.exception("Agent invocation failed for chat=%s", chat_id)
        answer = f"Agent error: {exc}"
        # Clear references on error
        ctx = _get_agent_context()
        ctx["references"] = []

    # ── Phase 3: Self-Reflection & Verification ──
    verification: Dict[str, Any] = {}
    ctx = _get_agent_context()
    if answer and ctx.get("references"):
        try:
            from .answer_verifier import get_verifier
            verifier = get_verifier()
            if verifier.enabled:
                context_items = [
                    {"doc_name": r.get("doc_name", ""), "text": r.get("text", r.get("doc_name", ""))}
                    for r in ctx.get("references", [])
                ]
                result = verifier.verify(question, answer, context_items)
                verification = {
                    "overall_score": result.overall_score,
                    "faithfulness": result.faithfulness_score,
                    "completeness": result.completeness_score,
                    "hallucination": result.hallucination_score,
                    "issues": result.issues,
                    "passed": result.passed(),
                    "elapsed_ms": result.elapsed_ms,
                }
                if not result.passed() and result.needs_regeneration:
                    corrected = verifier.correct(question, answer, context_items, result.issues)
                    if corrected:
                        answer = corrected
                        verification["corrected"] = True
        except Exception:
            pass  # Verifier failure should not block the response

    elapsed_ms = int((time.perf_counter() - started) * 1000)

    references = list(ctx.get("references", []))
    tool_calls = list(ctx.get("tool_calls", []))

    logger.info(
        "agent_trace %s",
        __import__("json").dumps(
            {
                "request_id": trace_id,
                "chat_id": chat_id,
                "mode": rag_mode,
                "tool_calls": len(tool_calls),
                "references": len(references),
                "elapsed_ms": elapsed_ms,
                "answer_len": len(answer),
            },
            ensure_ascii=False,
        ),
    )

    return {
        "answer": answer,
        "references": references,
        "tool_calls": tool_calls,
        "elapsed_ms": elapsed_ms,
        "request_id": trace_id,
        "verification": verification,
    }


def agent_chat_completion_stream(
    chat_id: str,
    question: str,
    dataset_ids: List[str],
    history_messages: Optional[List[dict]] = None,
    rag_mode: str = "naive",
    top_n: int = 5,
    request_id: Optional[str] = None,
):
    """Streaming version of :func:`agent_chat_completion`.

    Yields dicts compatible with the existing SSE streaming format:
        ``{"token": str, "done": False}`` — partial token
        ``{"done": True, "answer": str, "references": list}`` — final
    """
    trace_id = str(request_id or uuid.uuid4().hex)
    started = time.perf_counter()

    _set_agent_context(
        dataset_ids=dataset_ids,
        chat_id=chat_id,
        top_n=top_n,
        rag_mode=rag_mode,
    )

    graph = _build_agent_graph()

    from langchain_core.messages import HumanMessage, SystemMessage

    messages = []
    hist = history_messages or []
    if hist:
        history_text_parts = []
        for m in hist[-8:]:
            role = str(m.get("role") or "user")
            content = str(m.get("content") or "")[:500]
            if role in ("user", "assistant") and content:
                history_text_parts.append(f"[{role}]: {content}")
        if history_text_parts:
            history_context = (
                "Previous conversation (for context — answer the CURRENT question below):\n"
                + "\n".join(history_text_parts)
            )
            messages.append(SystemMessage(content=history_context))

    # ── Pre-decomposition (best-effort) ──
    try:
        from .tools import pre_decompose_and_search
        pre_context = pre_decompose_and_search(
            query=question,
            dataset_ids=dataset_ids,
            rag_mode=rag_mode,
            top_n=min(top_n, 3),  # Use fewer results for pre-context (agent can search for more)
        )
        if pre_context:
            messages.append(SystemMessage(
                content=(
                    "Some context snippets were pre-retrieved for your reference. "
                    "IMPORTANT: these may NOT be relevant to the actual question. "
                    "Quickly assess relevance, and if the context is unrelated, "
                    "ignore it completely and use the search tool instead.\n\n"
                    + pre_context
                )
            ))
    except Exception:
        pass

    messages.append(HumanMessage(content=question))

    config = {"configurable": {"thread_id": chat_id}}
    total_timeout = agent_total_timeout()

    full_answer = ""
    stream_error = None
    timed_out = False
    try:
        import asyncio

        async def _stream_events():
            nonlocal full_answer
            async for mode, chunk in graph.astream(
                {"messages": messages},
                config=config,
                stream_mode=["messages"],
            ):
                if isinstance(chunk, tuple) and len(chunk) == 2:
                    msg, _meta = chunk
                    if hasattr(msg, "content") and isinstance(msg.content, str):
                        content = msg.content
                        if hasattr(msg, "type") and msg.type == "ai" and not (
                            hasattr(msg, "tool_calls") and msg.tool_calls
                        ):
                            full_answer += content
                            yield {"token": content, "done": False}

        async def _collect_with_timeout():
            results = []
            try:
                async for item in _stream_events():
                    results.append(item)
            except asyncio.CancelledError:
                pass
            return results

        async def _timed():
            return await asyncio.wait_for(_collect_with_timeout(), timeout=total_timeout)

        for ev in asyncio.run(_timed()):
            yield ev

    except asyncio.TimeoutError:
        logger.warning(
            "Agent streaming timed out after %.0fs for chat=%s",
            total_timeout, chat_id,
        )
        timed_out = True
        stream_ctx = _get_agent_context()
        refs = stream_ctx.get("references", [])
        timeout_msg = (
            f"\n\n---\n⚠️ 查询超时（{total_timeout:.0f}秒限制）。"
            f"已检索到 {len(refs)} 条相关文献，但未能完成完整分析。请尝试缩小问题范围后重试。"
        )
        full_answer += timeout_msg
        yield {"token": timeout_msg, "done": False}

    except Exception as exc:
        logger.exception("Agent streaming failed for chat=%s", chat_id)
        stream_error = str(exc)

    stream_ctx = _get_agent_context()
    references = list(stream_ctx.get("references", []))
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    if stream_error:
        yield {
            "done": True,
            "error": stream_error,
            "answer": full_answer or "",
            "references": references,
        }
    else:
        yield {
            "done": True,
            "answer": full_answer,
            "references": references,
            "tool_calls": stream_ctx.get("tool_calls", []),
            "elapsed_ms": elapsed_ms,
            "request_id": trace_id,
        }


# ── Convenience ──────────────────────────────────────────────────────────────


def agent_enabled() -> bool:
    """Check whether the ReAct agent is enabled via env var."""
    raw = (os.getenv("LOCAL_RAG_AGENT_ENABLED") or "1").strip().lower()
    return raw in ("1", "true", "yes", "on")


def agent_max_iterations() -> int:
    raw = (os.getenv("LOCAL_RAG_AGENT_MAX_ITERATIONS") or "5").strip()
    try:
        return max(2, min(int(raw), 15))
    except Exception:
        return 5


def agent_total_timeout() -> float:
    """Read ``LOCAL_RAG_AGENT_TOTAL_TIMEOUT`` (seconds).  Default 120 s."""
    raw = (os.getenv("LOCAL_RAG_AGENT_TOTAL_TIMEOUT") or "120").strip()
    try:
        return max(10.0, float(raw))
    except Exception:
        return 120.0
