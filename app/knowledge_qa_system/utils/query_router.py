#!/usr/bin/env python3
"""QueryRouter — Agentic RAG Phase 1: dynamic retrieval strategy selection.

Decides which MiniRAG retrieval mode (skip / naive / light / mini) is best
suited for a given query, using fast rule-based heuristics first and falling
back to a lightweight LLM classifier when rules are inconclusive.

Usage::

    from .query_router import QueryRouter, RoutingDecision

    router = QueryRouter()
    decision = router.route("对比 Mamba 和 Transformer 的注意力机制")
    # → RoutingDecision(mode="light", confidence=0.85, ...)

    decision = router.route("什么是 Mamba")
    # → RoutingDecision(mode="naive", confidence=0.90, ...)
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import List, Literal, Optional, Tuple

from .config_helpers import parse_bool_env, parse_float_env, extract_json

logger = logging.getLogger(__name__)


# ── decision dataclass ───────────────────────────────────────────────────────

RagMode = Literal["skip", "naive", "light", "mini"]
DecisionSource = Literal["rule", "llm", "fallback"]


@dataclass
class RoutingDecision:
    """Result of query routing analysis.

    Attributes
    ----------
    mode:
        Recommended retrieval mode.
    confidence:
        0.0 – 1.0 confidence score for the decision.
    reasoning:
        Short human-readable explanation (useful for logs / debugging).
    source:
        How the decision was made: ``"rule"``, ``"llm"``, or ``"fallback"``.
    multi_agent_score:
        0.0 – 1.0 complexity score for Phase 4 multi-agent activation.
        >= 0.6 suggests the query would benefit from multi-agent collaboration.
    """

    mode: RagMode = "naive"
    confidence: float = 0.0
    reasoning: str = ""
    source: DecisionSource = "fallback"
    multi_agent_score: float = 0.0

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "confidence": round(self.confidence, 4),
            "reasoning": self.reasoning,
            "source": self.source,
            "multi_agent_score": round(self.multi_agent_score, 4),
        }


# ── signal dictionaries ──────────────────────────────────────────────────────

_DEFAULT_SKIP_SIGNALS: List[str] = [
    "你好", "您好", "哈喽", "嗨", "在吗", "早上好", "中午好", "下午好",
    "晚上好", "晚安", "hi", "hello", "hey", "thanks", "thank you",
    "谢谢", "多谢", "再见", "拜拜", "bye", "goodbye",
]

_DEFAULT_SIMPLE_SIGNALS: List[str] = [
    "定义", "什么是", "是谁", "概述", "简介", "介绍", "总结",
    "define", "what is", "who is", "overview", "summary", "summarize",
    "简述", "列出", "list", "有哪些", "分类",
]

_DEFAULT_COMPLEX_SIGNALS: List[str] = [
    "对比", "比较", "区别", "不同", "优缺点", "优劣",
    "为什么", "原因", "机制", "原理", "如何", "怎么",
    "影响", "关系", "联系", "作用",
    "compare", "difference", "why", "how", "mechanism", "principle",
    "vs", "VS", "versus", "pros and cons",
    "分析", "评价", "评估",
]

_DEFAULT_DEEP_SIGNALS: List[str] = [
    "路径", "通路", "级联", "因果", "链",
    "pathway", "cascade", "causal", "chain",
    "上下游", "演化", "发展历程", "信号传导", "调控网络",
    "多步", "multi-hop", "multi-step",
    "推导", "论证", "推理",
]


def _parse_csv_env(name: str, defaults: List[str]) -> List[str]:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return defaults
    return [item.strip() for item in raw.split(",") if item.strip()]


# ── QueryRouter ──────────────────────────────────────────────────────────────


class QueryRouter:
    """Classify a user query to select the best RAG retrieval mode.

    Two-layer decision:
    1. **Fast rules** (~0 ms) — keyword-signal scoring across four buckets.
    2. **LLM classifier** (~200-500 ms) — only called when rules are
       inconclusive and ``LOCAL_RAG_ROUTER_LLM_ENABLED`` is true.

    Parameters
    ----------
    llm_enabled:
        Whether the LLM fallback classifier is allowed.
    default_mode:
        Mode to return when both rules and LLM fail to decide.
    confidence_threshold:
        Minimum confidence for an LLM decision to be accepted.
    """

    # ── initialisation ───────────────────────────────────────────────────

    def __init__(
        self,
        llm_enabled: Optional[bool] = None,
        default_mode: RagMode = "naive",
        confidence_threshold: Optional[float] = None,
    ):
        self._llm_enabled = (
            llm_enabled
            if llm_enabled is not None
            else parse_bool_env("LOCAL_RAG_ROUTER_LLM_ENABLED", True)
        )
        self._default_mode: RagMode = (
            (os.getenv("LOCAL_RAG_ROUTER_DEFAULT_MODE") or "").strip().lower() or default_mode  # type: ignore[assignment]
        )
        if self._default_mode not in ("skip", "naive", "light", "mini"):
            self._default_mode = "naive"
        self._confidence_threshold = (
            confidence_threshold
            if confidence_threshold is not None
            else parse_float_env("LOCAL_RAG_ROUTER_CONFIDENCE_THRESHOLD", 0.55, 0.0)
        )

        self.skip_signals = _parse_csv_env(
            "LOCAL_RAG_ROUTER_SKIP_SIGNALS", _DEFAULT_SKIP_SIGNALS
        )
        self.simple_signals = _parse_csv_env(
            "LOCAL_RAG_ROUTER_SIMPLE_SIGNALS", _DEFAULT_SIMPLE_SIGNALS
        )
        self.complex_signals = _parse_csv_env(
            "LOCAL_RAG_ROUTER_COMPLEX_SIGNALS", _DEFAULT_COMPLEX_SIGNALS
        )
        self.deep_signals = _parse_csv_env(
            "LOCAL_RAG_ROUTER_DEEP_SIGNALS", _DEFAULT_DEEP_SIGNALS
        )

        # Cached LLM client reference (lazy-init'd)
        self._chat_client: object = None
        self._chat_model: str = ""

    # ── public API ───────────────────────────────────────────────────────

    def route(self, query: str, history: Optional[List[dict]] = None) -> RoutingDecision:  # noqa: ARG002
        """Classify *query* and return a :class:`RoutingDecision`.

        Parameters
        ----------
        query:
            Raw user query string.
        history:
            (Reserved for future use) Conversation history for context-aware routing.
        """
        q = (query or "").strip()
        if not q:
            return RoutingDecision(
                mode="skip",
                confidence=1.0,
                reasoning="empty query",
                source="rule",
            )

        multi_score = self._compute_multi_agent_score(q)

        # 1. Fast rules
        decision = self._rule_based_route(q)
        if decision is not None and decision.confidence >= self._confidence_threshold:
            decision.multi_agent_score = multi_score
            return decision

        # 2. LLM classifier
        if self._llm_enabled:
            decision = self._llm_route(q)
            if decision is not None and decision.confidence >= self._confidence_threshold:
                decision.multi_agent_score = multi_score
                return decision

        # 3. Fallback
        return RoutingDecision(
            mode=self._default_mode,
            confidence=0.3,
            reasoning=f"fallback to {self._default_mode}",
            source="fallback",
            multi_agent_score=multi_score,
        )

    # ── rule-based layer ─────────────────────────────────────────────────

    def _rule_based_route(self, query: str) -> Optional[RoutingDecision]:
        """Score query against signal buckets and pick the best match."""
        q = query.strip().lower()
        normalised = re.sub(r"\s+", "", q)

        # Check for URL / file-path queries first → naive (no graph needed)
        if re.search(r"https?://|\b[A-Za-z]:\\|\.pdf\b|\.txt\b", q):
            return RoutingDecision(
                mode="naive",
                confidence=0.95,
                reasoning="URL / file path detected → naive",
                source="rule",
            )

        # Score each bucket
        skip_score = sum(1.0 for s in self.skip_signals if s and s.lower() in q)
        deep_score = sum(1.2 for s in self.deep_signals if s and s.lower() in q)
        complex_score = sum(1.0 for s in self.complex_signals if s and s.lower() in q)
        simple_score = sum(0.8 for s in self.simple_signals if s and s.lower() in q)

        # Length bonuses
        if len(normalised) <= 8:
            simple_score += 0.5
        if len(normalised) >= 30:
            complex_score += 0.4
            deep_score += 0.2
        if len(normalised) >= 60:
            complex_score += 0.3
            deep_score += 0.3

        # Question-mark / comparison punctuation bonus
        if any(ch in q for ch in ("vs.", " vs ", "VS ", "对比", "比较", "不同")):
            complex_score += 0.6

        # Pure punctuation → skip
        if re.fullmatch(r"[?？!！~。\s]+", q):
            skip_score += 2.0

        # Decide
        scores = [
            ("skip", skip_score),
            ("naive", simple_score),
            ("light", complex_score),
            ("mini", deep_score),
        ]

        sorted_scores = sorted(scores, key=lambda x: x[1], reverse=True)
        best_mode, best_score = sorted_scores[0]

        if best_score == 0.0:
            # No signal matched — choose a sensible default based on query length
            # instead of wasting an LLM call for simple classification.
            # Confidence is set above the LLM-fallback threshold so the cheap
            # rule-based path is preferred.
            if len(normalised) <= 8:
                default_mode = "naive"
                default_reason = "no signals, short query → naive"
            elif len(normalised) >= 30:
                default_mode = "light"
                default_reason = "no signals, long query → light"
            else:
                default_mode = "light"
                default_reason = "no signals, medium query → light"
            return RoutingDecision(
                mode=default_mode,  # type: ignore[arg-type]
                confidence=0.60,  # Above LLM-fallback threshold to skip unnecessary LLM
                reasoning=default_reason,
                source="rule",
            )

        # Confidence: difference between best and runner-up
        runner_up_score = sorted_scores[1][1] if len(sorted_scores) > 1 else 0.0
        margin = best_score - runner_up_score
        confidence = min(0.60 + margin * 0.30, 0.95)

        return RoutingDecision(
            mode=best_mode,  # type: ignore[arg-type]
            confidence=round(confidence, 4),
            reasoning=(
                f"rule: {best_mode} (score={best_score:.1f}, "
                f"skip={skip_score:.1f} simple={simple_score:.1f} "
                f"complex={complex_score:.1f} deep={deep_score:.1f})"
            ),
            source="rule",
        )

    # ── LLM-based layer ──────────────────────────────────────────────────

    def _compute_multi_agent_score(self, query: str) -> float:
        """Score 0.0-1.0 — how likely the query benefits from Phase 4 multi-agent.

        Uses signal matching, entity counting, length, and structural cues
        to estimate whether a query would benefit from multi-agent collaboration.
        """
        import re as _re

        q = (query or "").strip().lower()
        normalised = _re.sub(r"\s+", "", q)
        if not normalised:
            return 0.0

        score = 0.0

        # Deep signals (multi-hop, causal, pathway) — strongest indicator
        deep_hit = any(s and s.lower() in q for s in self.deep_signals)
        if deep_hit:
            score += 0.50

        # Complex signals (compare, why, how, mechanism) — extended list
        extended_complex = list(self.complex_signals) + [
            "差异", "性能", "优缺点", "优势", "劣势", "局限", "挑战",
            "哪个更好", "哪种更优", "各自", "综合",
        ]
        complex_hits = sum(1.0 for s in extended_complex if s and s.lower() in q)
        score += min(complex_hits * 0.28, 0.80)

        # Simple signals penalize (simple queries don't need multi-agent)
        simple_hits = sum(1.0 for s in self.simple_signals if s and s.lower() in q)
        score -= simple_hits * 0.12

        # Multiple "?" marks → multi-part question
        q_mark_count = q.count("?") + q.count("？")
        if q_mark_count >= 2:
            score += 0.25
        elif q_mark_count == 1:
            score += 0.08

        # Length bonuses
        if len(normalised) >= 100:
            score += 0.30
        elif len(normalised) >= 60:
            score += 0.22
        elif len(normalised) >= 30:
            score += 0.15

        # Named entity count (English technical terms with 4+ chars)
        entity_count = len(_re.findall(r"[a-zA-Z]{4,}", q))
        score += min(entity_count * 0.10, 0.25)

        # Contains both Chinese and English → likely technical comparison
        has_cjk = bool(_re.search(r"[一-鿿]", q))
        has_ascii_term = bool(_re.search(r"[a-zA-Z]{3,}", q))
        if has_cjk and has_ascii_term:
            score += 0.12

        # Multi-aspect indicators
        multi_aspect_signals = ["和", "与", "以及", "and", "or"]
        aspect_count = sum(q.count(s) for s in multi_aspect_signals)
        if aspect_count >= 3:
            score += 0.15

        return round(min(max(score, 0.0), 1.0), 4)


    # ── LLM-based layer (classifier) ─────────────────────────────────────

    _CLASSIFY_PROMPT = (
        "Classify the user query below into exactly one of these retrieval modes:\n\n"
        "- skip: small talk / greeting / thanks (no knowledge retrieval needed)\n"
        "- naive: simple fact or definition lookup from documents\n"
        "- light: moderately complex, needs entity linking and multi-source search\n"
        "- mini: complex multi-hop reasoning, graph traversal, or deep analysis\n\n"
        'Reply with ONLY a JSON object: {{"mode": "<mode>", "confidence": <0.0-1.0>}}\n\n'
        "Query: {query}"
    )

    def _llm_route(self, query: str) -> Optional[RoutingDecision]:
        """Use a lightweight LLM call to classify the query."""
        client, model = self._ensure_llm_client()
        if client is None:
            return None

        import json as _json

        prompt = self._CLASSIFY_PROMPT.format(query=query)
        try:
            completion = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "You are a query classifier. Reply with JSON only."},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=40,
                temperature=0.0,
                timeout=5.0,
            )
            raw = (completion.choices[0].message.content or "").strip()
            # Extract JSON object from response (robust against markdown fences)
            json_text = extract_json(raw)
            data = _json.loads(json_text)
            mode = str(data.get("mode", "naive")).strip().lower()
            if mode not in ("skip", "naive", "light", "mini"):
                mode = "naive"
            confidence = max(0.0, min(1.0, float(data.get("confidence", 0.5))))
            return RoutingDecision(
                mode=mode,  # type: ignore[arg-type]
                confidence=round(confidence, 4),
                reasoning=f"LLM classified as '{mode}' (confidence={confidence:.2f})",
                source="llm",
            )
        except Exception as exc:
            logger.warning("QueryRouter LLM classification failed: %s", exc)
            return None

    def _ensure_llm_client(self):
        if self._chat_client is not None:
            return self._chat_client, self._chat_model

        try:
            from .local_rag_client import (
                _get_openai_client,
                _resolve_provider_for,
                _resolve_provider_credentials,
            )
        except ImportError:
            try:
                from local_rag_client import (
                    _get_openai_client,
                    _resolve_provider_for,
                    _resolve_provider_credentials,
                )
            except ImportError:
                logger.warning("Cannot import local_rag_client; LLM routing disabled")
                return None, ""

        provider = _resolve_provider_for("chat")
        api_key, base_url = _resolve_provider_credentials(provider)
        if not api_key:
            return None, ""

        model = (
            os.getenv("LOCAL_RAG_CHAT_MODEL")
            or os.getenv("DASHSCOPE_MODEL")
            or "THUDM/GLM-4-9B-0414"
        )
        self._chat_client = _get_openai_client(provider, model, api_key, base_url, 30.0)
        self._chat_model = model
        return self._chat_client, self._chat_model


# ── module-level convenience ─────────────────────────────────────────────────

_router: Optional[QueryRouter] = None


def get_router() -> QueryRouter:
    """Return the module-level singleton :class:`QueryRouter`."""
    global _router
    if _router is None:
        _router = QueryRouter()
    return _router


def route_query(query: str, history: Optional[List[dict]] = None) -> RoutingDecision:
    """Convenience function — route a single query."""
    return get_router().route(query, history)
