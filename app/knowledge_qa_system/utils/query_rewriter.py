"""Query rewriting strategies for improved RAG retrieval.

Three strategies adapted from the evaluation requirements (5.4.2–5.4.5):

1. **History completion** — resolve pronouns and missing context from chat history
2. **Query decomposition** — break complex questions into multiple sub-queries
3. **HyDE** — generate a hypothetical answer document for embedding alignment

Strategy selection is automatic based on query characteristics.
"""

import os
import logging
from typing import List, Optional

logger = logging.getLogger(__name__)

# ── LLM helpers (reuse project infrastructure) ──────────────────────────

def _get_chat_client():
    """Lazy-import and resolve the chat LLM client from local_rag_client."""
    from .local_rag_client import (
        _get_openai_client,
        _resolve_provider_for,
        _resolve_provider_credentials,
    )

    provider = _resolve_provider_for("chat")
    api_key, base_url = _resolve_provider_credentials(provider)
    if not api_key:
        return None, None, None

    model = (
        os.getenv("LOCAL_RAG_CHAT_MODEL")
        or os.getenv("DASHSCOPE_MODEL")
        or "THUDM/GLM-4-9B-0414"
    )
    client = _get_openai_client(provider, model, api_key, base_url, 30.0)
    return client, model, provider


def _quick_llm(system_prompt: str, user_prompt: str, max_tokens: int = 300) -> str:
    """Lightweight LLM call with retry-once pattern."""
    client, model, _ = _get_chat_client()
    if not client:
        return ""

    try:
        completion = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=max_tokens,
            temperature=0.2,
            timeout=30.0,
        )
        return (completion.choices[0].message.content or "").strip()
    except Exception:
        # One retry
        try:
            completion = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=max_tokens,
                temperature=0.2,
                timeout=30.0,
            )
            return (completion.choices[0].message.content or "").strip()
        except Exception as e:
            logger.warning("Query rewrite LLM call failed: %s", e)
            return ""


# ── Strategy 1: History Completion ──────────────────────────────────────

REWRITE_WITH_HISTORY_SYSTEM = """你是一个查询改写助手。根据对话历史，将用户模糊的问题改写为一个完整的、独立的检索查询。

## 改写规则：
1. 将指代词替换为具体实体。如"那个东西" → 从历史中找到指代的具体物品名
2. 补充历史中提到的约束条件。如用户之前说了"预算 500"，改写成"500元以内的..."
3. 保留原问题的核心意图，不要添加无关信息
4. 只输出改写后的查询，不要添加解释

## 示例：
历史：用户：我想买个蓝牙耳机。助手：有什么要求吗？用户：降噪好一点的。
当前问题：多少钱
改写：降噪好的蓝牙耳机价格"""


def rewrite_with_history(history: list, query: str) -> str:
    """Resolve pronouns and add context from chat history.

    Args:
        history: List of message dicts with ``role`` and ``content`` keys.
        query: The current user query (may contain pronouns or be context-dependent).

    Returns:
        A rewritten, self-contained query string.  Returns the original *query*
        if LLM is unavailable or the rewrite fails.
    """
    if not history:
        return (query or "").strip()

    # Only use recent 6 messages for context
    recent = history[-6:] if len(history) > 6 else history
    history_text = "\n".join(
        f"{m.get('role', 'user')}: {m.get('content', '')}" for m in recent
    )

    rewritten = _quick_llm(
        system_prompt=REWRITE_WITH_HISTORY_SYSTEM,
        user_prompt=f"对话历史：\n{history_text}\n\n当前问题：{query}\n\n改写后的查询：",
        max_tokens=200,
    )

    return rewritten if rewritten else (query or "").strip()


# ── Strategy 2: Query Decomposition ─────────────────────────────────────

DECOMPOSE_SYSTEM = """将用户的复杂查询分解为 2~4 个独立的子查询，每个子查询单独检索能得到更准确的结果。

## 示例：
用户：蓝牙耳机和有线耳机哪个音质好？
分解：
蓝牙耳机音质评测
有线耳机音质评测
蓝牙耳机与有线耳机音质对比

输出格式：每行一个子查询，不要编号，不要其他解释。"""


def decompose_query(query: str) -> List[str]:
    """Break a complex query into multiple independent sub-queries.

    Args:
        query: A complex question, typically containing comparison or multi-aspect language.

    Returns:
        List of sub-query strings.  Returns ``[query]`` if decomposition fails
        or the query is too simple to decompose.
    """
    if not query or not query.strip():
        return []

    response = _quick_llm(
        system_prompt=DECOMPOSE_SYSTEM,
        user_prompt=query,
        max_tokens=300,
    )

    if not response:
        return [(query or "").strip()]

    sub_queries = [
        line.strip("-•· ").strip()
        for line in response.split("\n")
        if line.strip()
    ]
    return sub_queries if sub_queries else [(query or "").strip()]


# ── Strategy 3: HyDE (Hypothetical Document Embeddings) ─────────────────

HYDE_SYSTEM = """你是一个文档生成助手。根据用户的问题，生成一段假设性的文档内容。
这段内容应该像是一篇正式文档中的段落，语言风格应该是说明性的、详细的。

注意：你不需要保证内容的准确性，你只需要生成一段"看起来像文档"的文本。
这段文本会被用来做向量检索，所以风格越接近真实文档越好。"""


def generate_hypothetical_doc(query: str) -> str:
    """Generate a hypothetical document passage for HyDE retrieval.

    The generated text matches the style of real documents in the knowledge base,
    improving embedding alignment when the original query is short or colloquial.

    Args:
        query: A short, conversational user query.

    Returns:
        A hypothetical document passage.  Returns the original *query* if
        generation fails.
    """
    if not query or not query.strip():
        return ""

    hypothetical = _quick_llm(
        system_prompt=HYDE_SYSTEM,
        user_prompt=f"问题：{query}\n\n假设文档片段：",
        max_tokens=400,
    )

    return hypothetical if hypothetical else (query or "").strip()


# ── Strategy Selection ──────────────────────────────────────────────────

# Signals that indicate a complex / multi-aspect query → decompose
_DECOMPOSE_SIGNALS = [
    "和", "与", "相比", "区别", "对比", "比较", "不同",
    "哪个好", "哪种", "优缺点", "优劣", "分别", "各自",
    "vs", "VS", "versus",
]

# If query length (Chinese characters + words) ≤ this → HyDE (too short)
_HYDE_MAX_QUERY_LENGTH = 12


def classify_query_strategy(query: str) -> str:
    """Automatically decide the best rewriting strategy for a query.

    Rules (in priority order):
    1. If query contains comparison/contrast signals → ``"decompose"``
    2. If query is very short (≤ 12 chars) → ``"hyde"``
    3. Otherwise → ``"history"`` (always applied when history exists)

    Returns:
        One of ``"decompose"``, ``"hyde"``, or ``"history"``.
    """
    q = (query or "").strip()
    if not q:
        return "history"

    # Check decomposition signals
    for signal in _DECOMPOSE_SIGNALS:
        if signal in q:
            return "decompose"

    # Check short query → HyDE
    if len(q) <= _HYDE_MAX_QUERY_LENGTH:
        return "hyde"

    return "history"


# ── Main Entry Point ────────────────────────────────────────────────────

def rewrite_query(history: list, query: str) -> dict:
    """Rewrite a user query using the best strategy based on its characteristics.

    This is the main entry point called before retrieval.

    Args:
        history: Recent chat history messages ``[{role, content}, ...]``.
        query: The raw user query string.

    Returns:
        A dict with keys:
        - ``queries``: list of query strings (always a list, single item for
          history/hyde strategies, multiple for decompose)
        - ``strategy``: the strategy used (``"history"``, ``"decompose"``, ``"hyde"``)
        - ``original``: the original query (for logging/reference)
    """
    strategy = classify_query_strategy(query)

    result = {
        "strategy": strategy,
        "original": (query or "").strip(),
    }

    if strategy == "decompose":
        sub_queries = decompose_query(query)
        result["queries"] = sub_queries if sub_queries else [(query or "").strip()]
    elif strategy == "hyde":
        hyde_query = generate_hypothetical_doc(query)
        # Always also keep the original as a fallback sub-query
        result["queries"] = [hyde_query] if hyde_query else [(query or "").strip()]
    else:
        # history — rewrite using chat context if available
        rewritten = rewrite_with_history(history, query)
        result["queries"] = [rewritten]

    return result


# ── Helpers for multi-query retrieval merging ───────────────────────────

def _merge_and_dedup_results(
    all_results: List[List[dict]],
    top_k: int = 5,
) -> List[dict]:
    """Merge results from multiple sub-queries, deduplicate by content, and
    keep the highest-scoring entry per document.

    Args:
        all_results: List of result lists from each sub-query retrieval.
        top_k: Number of final results to return.

    Returns:
        Deduplicated, score-sorted list of result dicts.
    """
    seen_content: set = set()
    merged: dict = {}  # doc_id -> result dict

    for results in all_results:
        for item in results or []:
            doc_id = str(item.get("doc_id") or "")
            text = str(item.get("text") or "")
            content_key = text[:200]  # dedup by content prefix

            if content_key in seen_content:
                # Keep the higher-scoring entry
                existing = merged.get(doc_id)
                if existing and float(item.get("score") or 0) > float(existing.get("score") or 0):
                    merged[doc_id] = item
                continue

            seen_content.add(content_key)
            if doc_id not in merged or float(item.get("score") or 0) > float(
                merged[doc_id].get("score") or 0
            ):
                merged[doc_id] = item

    scored = sorted(
        merged.values(),
        key=lambda x: float(x.get("score") or 0),
        reverse=True,
    )
    return scored[:top_k]
