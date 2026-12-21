#!/usr/bin/env python3
"""Multi-Agent Collaboration — Phase 4: Supervisor-Workers orchestration.

For complex academic queries, this module spawns multiple specialist agents that
each research a different facet of the question in parallel.  A Supervisor agent
decomposes the query, a Critic agent cross-validates findings, and the Supervisor
synthesises a comprehensive final answer.

Architecture::

    User Query
        │
        ▼
    Supervisor (decompose)
        │
        ├──▶ Methodologist   (methods, architecture, algorithms)
        ├──▶ ExperimentAnalyst (performance, benchmarks, datasets)
        └──▶ Theorist        (math foundations, theorems, proofs)
        │
        ▼
    Critic (cross-validate, detect contradictions)
        │
        ▼
    Supervisor (synthesise + Phase 3 verify)

Usage::

    from .multi_agent import multi_agent_completion, multi_agent_completion_stream

    result = multi_agent_completion(
        chat_id="chat-1",
        question="对比Transformer和Mamba的架构、性能和理论基础",
        dataset_ids=["ds-abc"],
        history_messages=[...],
        rag_mode="light",
        top_n=5,
    )
"""

from __future__ import annotations

import asyncio as _asyncio
import contextvars
import json as _json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ── Monkey-patch: fix langchain_openai content=null → content="" ──────────────
def _patch_content_null_sf():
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


_patch_content_null_sf()


from .config_helpers import (
    parse_bool_env,
    parse_float_env,
    parse_int_env,
    extract_json,
    parse_json as parse_json_safe,
)


# ── config ───────────────────────────────────────────────────────────────────


def _multi_agent_enabled() -> bool:
    return parse_bool_env("LOCAL_RAG_MULTI_AGENT_ENABLED", True)


def _multi_agent_min_complexity() -> float:
    return parse_float_env("LOCAL_RAG_MULTI_AGENT_MIN_COMPLEXITY", 0.6)


def _multi_agent_max_specialists() -> int:
    return parse_int_env("LOCAL_RAG_MULTI_AGENT_MAX_SPECIALISTS", 3, 1)


def _multi_agent_timeout() -> int:
    return parse_int_env("LOCAL_RAG_MULTI_AGENT_TIMEOUT", 180, 30)


def _multi_agent_critic_enabled() -> bool:
    return parse_bool_env("LOCAL_RAG_MULTI_AGENT_CRITIC_ENABLED", True)


# ── data classes ─────────────────────────────────────────────────────────────


@dataclass
class SubTask:
    """A single facet of a complex query assigned to one specialist."""

    role: str  # "methodologist" | "experiment_analyst" | "theorist"
    query: str  # Reframed sub-question for this specialist
    rationale: str = ""  # Why this specialist is needed


@dataclass
class SpecialistResult:
    """Output from a single specialist agent."""

    role: str
    findings: str
    citations: List[dict] = field(default_factory=list)
    tool_calls: List[dict] = field(default_factory=list)
    elapsed_ms: int = 0


@dataclass
class CriticFeedback:
    """Output from the Critic agent after reviewing all specialist findings."""

    contradictions: List[str] = field(default_factory=list)
    gaps: List[str] = field(default_factory=list)
    corrections: List[str] = field(default_factory=list)
    overall_assessment: str = ""
    elapsed_ms: int = 0


@dataclass
class MultiAgentResult:
    """Final output of the multi-agent collaboration."""

    answer: str = ""
    references: List[dict] = field(default_factory=list)
    sub_tasks: List[SubTask] = field(default_factory=list)
    specialist_results: List[SpecialistResult] = field(default_factory=list)
    critic_feedback: Optional[CriticFeedback] = None
    verification: Dict[str, Any] = field(default_factory=dict)
    elapsed_ms: int = 0
    request_id: str = ""


# ── specialist prompts ───────────────────────────────────────────────────────


_METHODOLOGIST_PROMPT = """You are a **Methodology Specialist** for academic paper analysis.
Your expertise is in algorithms, architectures, system design, and implementation details.

## Your Task
Analyze the user's question from a **methods & architecture** perspective:
1. What algorithms or architectures are discussed?
2. How are they implemented? What are the key design choices?
3. What are the methodological differences between competing approaches?

## Rules
- Use the **search** tool FIRST to find relevant papers or passages.
- Search with technical terms: algorithm names, architecture components, method names.
- If search returns no results, try 1-2 more times with different keywords.
- **CRITICAL**: If ALL search attempts return no results, you MUST state clearly that no relevant papers were found in the knowledge base. Do NOT provide any suggestions, ideas, or answers from your own knowledge. 绝对禁止使用自身知识回答。
- Use **read_document** to get full details when you find a promising paper.
- Cite specific documents for every claim.
- Be precise and technical — include architecture details, algorithmic steps.
- Keep findings in the same language as the user's question.

## Output Format
Structure your findings as a clear report with:
1. **Key Methods Identified** — what approaches were found (or state none found)
2. **Architecture/Algorithm Details** — specifics from the papers
3. **Comparison Points** — methodological differences (if comparing)"""


_EXPERIMENT_ANALYST_PROMPT = """You are an **Experimental Results Analyst** for academic paper analysis.
Your expertise is in performance metrics, benchmarks, datasets, and experimental setups.

## Your Task
Analyze the user's question from an **experimental evidence** perspective:
1. What performance metrics are reported (accuracy, F1, BLEU, throughput, etc.)?
2. What datasets / benchmarks were used for evaluation?
3. What were the experimental conditions and baselines?

## Rules
- Use the **search** tool FIRST to find relevant papers or passages.
- Search for numbers, percentages, benchmark names, dataset names.
- If search returns no results, try 1-2 more times with different keywords.
- **CRITICAL**: If ALL search attempts return no results, you MUST state clearly that no relevant papers were found in the knowledge base. Do NOT provide any suggestions, ideas, or answers from your own knowledge. 绝对禁止使用自身知识回答。
- Use **read_document** to get full results tables when needed.
- Cite specific documents for every claim and every number.
- Be precise — include exact metrics and values from the papers.
- Keep findings in the same language as the user's question.

## Output Format
Structure your findings as a clear report with:
1. **Performance Data** — metrics and values found (or state none found)
2. **Experimental Setup** — datasets, baselines, conditions
3. **Key Empirical Findings** — what the numbers actually show"""


_THEORIST_PROMPT = """You are a **Theoretical Foundations Specialist** for academic paper analysis.
Your expertise is in mathematical foundations, theorems, proofs, and theoretical analysis.

## Your Task
Analyze the user's question from a **theoretical perspective**:
1. What mathematical foundations underpin the methods?
2. Are there theorems, proofs, or formal guarantees?
3. What theoretical assumptions or limitations exist?

## Rules
- Use the **search** tool FIRST to find relevant papers or passages.
- Search for mathematical terms, theorem names, formal definitions.
- If search returns no results, try 1-2 more times with different keywords.
- **CRITICAL**: If ALL search attempts return no results, you MUST state clearly that no relevant papers were found in the knowledge base. Do NOT provide any suggestions, ideas, or answers from your own knowledge. 绝对禁止使用自身知识回答。
- Use **read_document** to get full derivations when needed.
- Cite specific documents for every claim.
- Include mathematical formulations where present in the sources.
- Keep findings in the same language as the user's question.

## Output Format
Structure your findings as a clear report with:
1. **Theoretical Framework** — mathematical foundations (or state none found)
2. **Theorems & Guarantees** — formal results from the papers
3. **Assumptions & Limitations** — what the theory requires and where it breaks"""


_CRITIC_PROMPT = """You are a **Critical Reviewer** for academic paper analysis.
Your role is to cross-validate findings from multiple specialist reports and identify issues.

## Your Task
Review the following specialist reports and identify:

1. **Contradictions**: Do different specialists report conflicting information?
   - E.g., "Methodologist says O(n²) but Theorist says O(n log n)"
2. **Gaps**: What important aspects are missing from ALL reports?
   - E.g., "Neither report discusses training efficiency"
3. **Corrections**: Are there factual errors or unsupported claims?
   - E.g., "Claim about accuracy not backed by any citation"

## Rules
- Be constructive, not dismissive.
- Only flag real issues — don't nitpick style.
- For each issue, specify which specialist report(s) are affected.
- If everything looks consistent and complete, say so clearly.

## Original Question
{question}

## Specialist Reports

### Methodologist Report
{methodologist_report}

### Experiment Analyst Report
{experiment_analyst_report}

### Theorist Report
{theorist_report}

## Output Format
Reply with a JSON object ONLY (no markdown fences, no extra text):
{{
  "contradictions": ["<specific contradiction 1>", ...],
  "gaps": ["<specific gap 1>", ...],
  "corrections": ["<specific correction 1>", ...],
  "overall_assessment": "<one paragraph summary of the quality of the reports>"
}}"""


_SUPERVISOR_DECOMPOSE_PROMPT = """You are a **Research Supervisor** for academic paper analysis.
Your job is to decompose a complex research question into sub-tasks for specialist agents.

## Available Specialists
1. **methodologist** — algorithms, architectures, system design, implementation
2. **experiment_analyst** — performance metrics, benchmarks, datasets, experiments
3. **theorist** — mathematical foundations, theorems, proofs, theoretical analysis

## Your Task
Analyze the question and decide:
1. Which specialists are needed? (choose 1-3)
2. For each specialist, write a specific, focused sub-question.
3. The sub-question should guide the specialist to find the right information.

## Rules
- Only assign specialists that are genuinely relevant to the question.
- Sub-questions should be specific and searchable, not vague.
- Include key technical terms the specialist should search for.
- If the question is simple (single fact, definition), return an empty specialists list.

## Example
Question: "对比Transformer和Mamba在长序列建模上的理论基础和实际性能"
→ methodologist: "Transformer的注意力机制与Mamba状态空间模型的架构差异是什么？各自的设计选择和参数"
→ experiment_analyst: "Transformer和Mamba在长序列建模任务上的性能对比数据，包括perplexity、推理速度、内存使用"
→ theorist: "Transformer自注意力的数学表达与Mamba SSM的数学基础，包括计算复杂度分析和理论保证"

## Current Question
{question}

Reply with a JSON object ONLY (no markdown fences, no extra text):
{{
  "complexity": "<simple|moderate|multi_faceted>",
  "specialists": [
    {{
      "role": "<methodologist|experiment_analyst|theorist>",
      "query": "<specific sub-question for this specialist>",
      "rationale": "<why this specialist is needed>"
    }}
  ]
}}"""


_SUPERVISOR_SYNTHESIZE_PROMPT = """You are a **Research Supervisor** synthesising findings from multiple specialist agents.

## Original Question
{question}

## Specialist Reports
{specialist_reports}

## Critic Review
{critic_feedback}

## Your Task
Synthesise all specialist findings into ONE comprehensive, well-structured answer.

## Rules
1. Integrate findings from ALL specialists — don't just paste them together.
2. Address every issue raised by the Critic.
3. Resolve any contradictions — prefer claims backed by stronger evidence.
4. Only include facts supported by the specialist reports (which cite documents).
5. Cite specific sources when making claims.
6. If something is unknown or disputed, say so honestly.
7. Keep the answer in the same language as the original question.
8. Structure your answer clearly with sections if appropriate.

## Output
A single comprehensive answer (no preamble, no JSON — just the answer)."""


# ── LLM helpers ──────────────────────────────────────────────────────────────


def _build_chat_openai(temperature: float = 0.3, timeout: float = 60.0):
    """Create a ``langchain_openai.ChatOpenAI`` using project credentials."""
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
        raise RuntimeError("No LLM API key configured")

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


def _get_openai_client_for_plain():
    """Return a raw OpenAI client for non-LangChain LLM calls (supervisor / critic)."""
    try:
        from .local_rag_client import (
            _get_openai_client,
            _resolve_provider_for,
            _resolve_provider_credentials,
        )
    except ImportError:
        from local_rag_client import (
            _get_openai_client,
            _resolve_provider_for,
            _resolve_provider_credentials,
        )

    provider = _resolve_provider_for("chat")
    api_key, base_url = _resolve_provider_credentials(provider)
    if not api_key:
        return None, ""

    model = (
        os.getenv("LOCAL_RAG_CHAT_MODEL")
        or os.getenv("DASHSCOPE_MODEL")
        or "THUDM/GLM-4-9B-0414"
    )
    return _get_openai_client(provider, model, api_key, base_url, 30.0), model


# ── Thread-safe agent context (ContextVar — safe for Flask multi-threading) ──

_multi_agent_ctx_var: contextvars.ContextVar = contextvars.ContextVar("multi_agent_ctx", default=None)


def _set_multi_agent_context(
    dataset_ids: List[str],
    chat_id: str = "",
    top_n: int = 5,
    rag_mode: str = "naive",
) -> None:
    """Populate thread-safe context before a multi-agent run."""
    ctx = {
        "dataset_ids": list(dataset_ids or []),
        "chat_id": str(chat_id or ""),
        "top_n": int(top_n),
        "rag_mode": str(rag_mode or "naive"),
        "references": [],
        "tool_calls": [],
    }
    _multi_agent_ctx_var.set(ctx)


def _get_multi_agent_context() -> Dict[str, Any]:
    ctx = _multi_agent_ctx_var.get()
    if ctx is None:
        return {"dataset_ids": [], "references": [], "tool_calls": []}
    return ctx


# ── tool factories (shared implementations from utils.tools) ──────────────────


def _make_multi_agent_search_tool():
    """Factory for the ``search`` tool — delegates to shared implementation."""
    from .tools import make_search_tool as _factory
    return _factory(_get_multi_agent_context)


def _make_multi_agent_read_tool():
    """Factory for the ``read_document`` tool — delegates to shared implementation."""
    from .tools import make_read_document_tool as _factory
    return _factory(_get_multi_agent_context)


# ── cached specialist graphs (built once per prompt type) ─────────────────────

_specialist_graph_cache: Dict[str, Any] = {}
_specialist_graph_lock: Any = None


def _get_graph_lock():
    global _specialist_graph_lock
    if _specialist_graph_lock is None:
        import threading as _thr
        _specialist_graph_lock = _thr.Lock()
    return _specialist_graph_lock


def _get_specialist_graph(role: str):
    """Return a compiled LangGraph agent for *role*, caching after first build."""
    cache_key = role
    if cache_key in _specialist_graph_cache:
        return _specialist_graph_cache[cache_key]

    with _get_graph_lock():
        if cache_key in _specialist_graph_cache:
            return _specialist_graph_cache[cache_key]

        from langchain.agents import create_agent
        from langgraph.checkpoint.memory import InMemorySaver

        prompts = {
            "methodologist": _METHODOLOGIST_PROMPT,
            "experiment_analyst": _EXPERIMENT_ANALYST_PROMPT,
            "theorist": _THEORIST_PROMPT,
        }
        system_prompt = prompts.get(role, _METHODOLOGIST_PROMPT)

        llm = _build_chat_openai(temperature=0.2, timeout=60.0)
        tools = [
            _make_multi_agent_search_tool(),
            _make_multi_agent_read_tool(),
        ]

        graph = create_agent(
            model=llm,
            tools=tools,
            system_prompt=system_prompt,
            checkpointer=InMemorySaver(),
        )

        _specialist_graph_cache[cache_key] = graph
        logger.info("Cached specialist graph for role=%s", role)
        return graph


# ── core orchestrator ────────────────────────────────────────────────────────


class MultiAgentOrchestrator:
    """Supervisor-Workers multi-agent orchestration for complex queries.

    Parameters
    ----------
    enabled : bool
        Master switch.
    min_complexity : float
        Minimum complexity score (0-1) to activate multi-agent.
    max_specialists : int
        Maximum number of specialist agents to spawn.
    timeout : int
        Total timeout in seconds for the full pipeline.
    critic_enabled : bool
        Whether to run the cross-validation Critic.
    """

    def __init__(
        self,
        enabled: Optional[bool] = None,
        min_complexity: Optional[float] = None,
        max_specialists: Optional[int] = None,
        timeout: Optional[int] = None,
        critic_enabled: Optional[bool] = None,
    ):
        self._enabled = enabled if enabled is not None else _multi_agent_enabled()
        self._min_complexity = min_complexity if min_complexity is not None else _multi_agent_min_complexity()
        self._max_specialists = max_specialists if max_specialists is not None else _multi_agent_max_specialists()
        self._timeout = timeout if timeout is not None else _multi_agent_timeout()
        self._critic_enabled = critic_enabled if critic_enabled is not None else _multi_agent_critic_enabled()
        self._llm_client = None
        self._llm_model = ""

    @property
    def enabled(self) -> bool:
        return self._enabled

    # ── public API ───────────────────────────────────────────────────────

    def should_activate(self, question: str) -> Tuple[bool, float]:
        """Check whether the question is complex enough for multi-agent.

        Returns
        -------
        Tuple[bool, float]
            (should_activate, complexity_score)
        """
        score = self._compute_complexity(question)
        return score >= self._min_complexity, score

    def run(
        self,
        chat_id: str,
        question: str,
        dataset_ids: List[str],
        history_messages: Optional[List[dict]] = None,
        rag_mode: str = "naive",
        top_n: int = 5,
        request_id: Optional[str] = None,
    ) -> MultiAgentResult:
        """Execute the full multi-agent pipeline.

        Returns
        -------
        MultiAgentResult
            Contains answer, references, specialist reports, critic feedback.
        """
        trace_id = str(request_id or uuid.uuid4().hex)
        started = time.perf_counter()

        _set_multi_agent_context(
            dataset_ids=dataset_ids,
            chat_id=chat_id,
            top_n=top_n,
            rag_mode=rag_mode,
        )

        # Step 1: Supervisor decomposes the question
        sub_tasks = self._decompose(question, history_messages)
        if not sub_tasks:
            return MultiAgentResult(
                answer="",
                references=[],
                sub_tasks=[],
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                request_id=trace_id,
            )

        logger.info(
            "multi_agent: decomposed into %d sub-tasks: %s",
            len(sub_tasks),
            [(t.role, t.query[:80]) for t in sub_tasks],
        )

        # Step 2: Run specialists in parallel
        specialist_results = self._run_specialists(sub_tasks)

        # Step 3: Critic cross-validates
        critic_feedback = None
        if self._critic_enabled and len(specialist_results) >= 2:
            critic_feedback = self._run_critic(question, specialist_results)

        # Step 4: Supervisor synthesises final answer
        answer = self._synthesize(question, specialist_results, critic_feedback)

        # Step 5: Phase 3 verification
        verification: Dict[str, Any] = {}
        refs = list(_get_multi_agent_context().get("references", []))
        if answer and refs:
            try:
                from .answer_verifier import get_verifier
                verifier = get_verifier()
                if verifier.enabled:
                    context_items = [
                        {"doc_name": r.get("doc_name", ""), "text": r.get("text", r.get("doc_name", ""))}
                        for r in refs
                    ]
                    v_result = verifier.verify(question, answer, context_items)
                    verification = {
                        "overall_score": v_result.overall_score,
                        "faithfulness": v_result.faithfulness_score,
                        "completeness": v_result.completeness_score,
                        "hallucination": v_result.hallucination_score,
                        "issues": v_result.issues,
                        "passed": v_result.passed(),
                        "elapsed_ms": v_result.elapsed_ms,
                    }
                    if not v_result.passed() and v_result.needs_regeneration:
                        corrected = verifier.correct(question, answer, context_items, v_result.issues)
                        if corrected:
                            answer = corrected
                            verification["corrected"] = True
            except Exception:
                pass

        elapsed_ms = int((time.perf_counter() - started) * 1000)

        logger.info(
            "multi_agent_trace %s",
            _json.dumps(
                {
                    "request_id": trace_id,
                    "chat_id": chat_id,
                    "sub_tasks": len(sub_tasks),
                    "specialists": len(specialist_results),
                    "critic_ran": critic_feedback is not None,
                    "references": len(refs),
                    "elapsed_ms": elapsed_ms,
                    "answer_len": len(answer),
                },
                ensure_ascii=False,
            ),
        )

        return MultiAgentResult(
            answer=answer,
            references=refs,
            sub_tasks=sub_tasks,
            specialist_results=specialist_results,
            critic_feedback=critic_feedback,
            verification=verification,
            elapsed_ms=elapsed_ms,
            request_id=trace_id,
        )

    # ── complexity scoring ───────────────────────────────────────────────

    @staticmethod
    def _compute_complexity(question: str) -> float:
        """Score 0.0-1.0 — how complex is this question?

        Uses signal matching, entity counting, length, and structural cues
        to estimate whether a query would benefit from multi-agent collaboration.
        """
        import re as _re

        q = (question or "").strip().lower()
        normalised = _re.sub(r"\s+", "", q)
        if not normalised:
            return 0.0

        score = 0.0

        # ── Deep signals (multi-hop, causal, pathway) — strongest indicator ──
        deep_signals = [
            "路径", "通路", "级联", "因果", "链",
            "pathway", "cascade", "causal", "chain",
            "上下游", "演化", "发展历程", "信号传导", "调控网络",
            "多步", "multi-hop", "multi-step",
            "推导", "论证", "推理",
        ]
        deep_hit = any(s and s.lower() in q for s in deep_signals)
        if deep_hit:
            score += 0.50

        # ── Complex signals (compare, why, how, mechanism) ──
        complex_signals = [
            "对比", "比较", "区别", "不同", "差异", "优缺点", "优劣",
            "为什么", "原因", "机制", "原理", "如何", "怎么",
            "影响", "关系", "联系", "作用", "性能",
            "compare", "difference", "why", "how", "mechanism", "principle",
            "vs", "VS", "versus", "pros and cons",
            "分析", "评价", "评估", "综合",
            "优缺点", "优势", "劣势", "局限", "挑战",
            "哪个更好", "哪种更优", "各自",
        ]
        complex_hits = sum(1.0 for s in complex_signals if s and s.lower() in q)
        score += min(complex_hits * 0.28, 0.80)

        # ── Simple signals — penalize (simple queries don't need multi-agent) ──
        simple_signals = [
            "定义", "什么是", "是谁", "概述", "简介",
            "define", "what is", "who is", "overview",
            "列出", "list",
        ]
        simple_hits = sum(1.0 for s in simple_signals if s and s.lower() in q)
        score -= simple_hits * 0.12

        # ── Question marks → multi-part question ──
        q_mark_count = q.count("?") + q.count("？")
        if q_mark_count >= 2:
            score += 0.25
        elif q_mark_count == 1:
            score += 0.08

        # ── Length bonuses ──
        if len(normalised) >= 100:
            score += 0.30
        elif len(normalised) >= 60:
            score += 0.22
        elif len(normalised) >= 30:
            score += 0.15

        # ── Named entity count (English technical terms with 4+ chars) ──
        entity_count = len(_re.findall(r"[a-zA-Z]{4,}", q))
        score += min(entity_count * 0.10, 0.25)

        # ── Contains both Chinese and English → likely technical comparison ──
        has_cjk = bool(_re.search(r"[一-鿿]", q))
        has_ascii_term = bool(_re.search(r"[a-zA-Z]{3,}", q))
        if has_cjk and has_ascii_term:
            score += 0.12

        # ── Multi-aspect indicators (query covers multiple dimensions) ──
        multi_aspect_signals = ["和", "与", "以及", "and", "or", "、"]
        aspect_count = sum(q.count(s) for s in multi_aspect_signals)
        if aspect_count >= 3:
            score += 0.15

        return round(min(max(score, 0.0), 1.0), 4)

    # ── supervisor: decompose ────────────────────────────────────────────

    def _decompose(
        self, question: str, history_messages: Optional[List[dict]] = None
    ) -> List[SubTask]:
        """Supervisor LLM call: analyse question → list of sub-tasks."""
        client, model = self._ensure_llm_client()
        if client is None:
            return []

        prompt = _SUPERVISOR_DECOMPOSE_PROMPT.format(question=question)
        try:
            completion = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "You are a research supervisor. Reply with JSON ONLY."},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=800,
                temperature=0.1,
                timeout=30.0,
            )
            raw = (completion.choices[0].message.content or "").strip()
            data = parse_json_safe(raw)
            specialists = data.get("specialists", [])
            if not isinstance(specialists, list):
                specialists = []

            sub_tasks = []
            for spec in specialists[:self._max_specialists]:
                role = str(spec.get("role", "")).strip().lower()
                if role not in ("methodologist", "experiment_analyst", "theorist"):
                    continue
                sub_tasks.append(SubTask(
                    role=role,
                    query=str(spec.get("query", "")).strip(),
                    rationale=str(spec.get("rationale", "")).strip(),
                ))

            logger.info("multi_agent decompose: %d specialists assigned", len(sub_tasks))
            return sub_tasks

        except Exception as exc:
            logger.warning("Multi-agent decompose failed: %s", exc)
            return []

    # ── specialists: parallel execution ──────────────────────────────────

    def _run_specialists(self, sub_tasks: List[SubTask]) -> List[SpecialistResult]:
        """Run all specialists in parallel via asyncio with timeout."""
        if not sub_tasks:
            return []

        async def _run_all():
            tasks = [self._run_one_specialist_async(st) for st in sub_tasks]
            return await _asyncio.gather(*tasks, return_exceptions=True)

        try:
            results = _asyncio.run(
                _asyncio.wait_for(_run_all(), timeout=self._timeout)
            )
        except _asyncio.TimeoutError:
            logger.warning(
                "Multi-agent specialists timed out after %ds (timeout=%d)",
                self._timeout, self._timeout,
            )
            return []
        except Exception as exc:
            logger.exception("Specialist parallel execution failed: %s", exc)
            return []

        # Filter out exceptions
        valid_results = []
        for i, r in enumerate(results):
            if isinstance(r, Exception):
                logger.warning("Specialist %s failed: %s", sub_tasks[i].role if i < len(sub_tasks) else "?", r)
            elif r is not None:
                valid_results.append(r)

        return valid_results

    async def _run_one_specialist_async(self, sub_task: SubTask) -> Optional[SpecialistResult]:
        """Run a single specialist agent using a cached LangGraph graph."""
        started = time.perf_counter()

        try:
            from langchain_core.messages import HumanMessage

            # Use cached graph (built once per role, shared across requests)
            agent_graph = _get_specialist_graph(sub_task.role)

            # ── Pre-decomposition: break specialist query into sub-queries ──
            from langchain_core.messages import SystemMessage as _SysMsg
            specialist_messages = []
            try:
                from .tools import pre_decompose_and_search
                ctx = _get_multi_agent_context()
                top_n = min(ctx.get("top_n", 5), 3)  # Use fewer for pre-context
                pre_context = pre_decompose_and_search(
                    query=sub_task.query,
                    dataset_ids=ctx.get("dataset_ids", []),
                    rag_mode=ctx.get("rag_mode", "naive"),
                    top_n=top_n,
                )
                if pre_context:
                    specialist_messages.append(_SysMsg(
                        content=(
                            "Some context snippets were pre-retrieved for your reference. "
                            "IMPORTANT: these may NOT be relevant. Quickly assess relevance "
                            "and if unrelated, ignore them and use the search tool instead.\n\n"
                            + pre_context
                        )
                    ))
            except Exception:
                pass  # Best-effort; never block specialist execution

            specialist_messages.append(HumanMessage(content=sub_task.query))

            result = agent_graph.invoke(
                {"messages": specialist_messages},
                config={"configurable": {"thread_id": f"specialist-{uuid.uuid4().hex[:8]}"}},
            )

            # Extract final answer
            findings = ""
            final_messages = result.get("messages", [])
            for msg in reversed(final_messages):
                if hasattr(msg, "content") and msg.type == "ai" and msg.content:
                    if hasattr(msg, "tool_calls") and msg.tool_calls:
                        continue
                    findings = str(msg.content)
                    break

            elapsed_ms = int((time.perf_counter() - started) * 1000)

            if not findings:
                findings = f"[{sub_task.role}] No findings produced."

            logger.info(
                "specialist %s completed: %d chars, %dms",
                sub_task.role, len(findings), elapsed_ms,
            )

            return SpecialistResult(
                role=sub_task.role,
                findings=findings,
                citations=list(_get_multi_agent_context().get("references", [])),
                tool_calls=list(_get_multi_agent_context().get("tool_calls", [])),
                elapsed_ms=elapsed_ms,
            )

        except Exception as exc:
            logger.exception("Specialist %s failed: %s", sub_task.role, exc)
            return SpecialistResult(
                role=sub_task.role,
                findings=f"[{sub_task.role}] Error: {exc}",
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )

    # ── critic ───────────────────────────────────────────────────────────

    def _run_critic(
        self, question: str, specialist_results: List[SpecialistResult]
    ) -> Optional[CriticFeedback]:
        """Critic agent cross-validates all specialist reports."""
        client, model = self._ensure_llm_client()
        if client is None:
            return None

        started = time.perf_counter()

        # Build reports map
        reports = {}
        for sr in specialist_results:
            reports[sr.role] = sr.findings

        prompt = _CRITIC_PROMPT.format(
            question=question,
            methodologist_report=reports.get("methodologist", "(not assigned)"),
            experiment_analyst_report=reports.get("experiment_analyst", "(not assigned)"),
            theorist_report=reports.get("theorist", "(not assigned)"),
        )

        try:
            completion = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "You are a critical reviewer. Reply with JSON ONLY."},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=600,
                temperature=0.1,
                timeout=30.0,
            )
            raw = (completion.choices[0].message.content or "").strip()
            data = parse_json_safe(raw)

            feedback = CriticFeedback(
                contradictions=list(data.get("contradictions", [])) if isinstance(data.get("contradictions"), list) else [],
                gaps=list(data.get("gaps", [])) if isinstance(data.get("gaps"), list) else [],
                corrections=list(data.get("corrections", [])) if isinstance(data.get("corrections"), list) else [],
                overall_assessment=str(data.get("overall_assessment", "")),
                elapsed_ms=int((time.perf_counter() - started) * 1000),
            )

            logger.info(
                "critic: contradictions=%d gaps=%d corrections=%d elapsed=%dms",
                len(feedback.contradictions), len(feedback.gaps),
                len(feedback.corrections), feedback.elapsed_ms,
            )
            return feedback

        except Exception as exc:
            logger.warning("Critic failed: %s", exc)
            return None

    # ── supervisor: synthesise ───────────────────────────────────────────

    def _synthesize(
        self,
        question: str,
        specialist_results: List[SpecialistResult],
        critic_feedback: Optional[CriticFeedback],
    ) -> str:
        """Supervisor synthesises all findings into a final answer."""
        client, model = self._ensure_llm_client()
        if client is None:
            # Fallback: concatenate specialist findings
            parts = [f"## {sr.role}\n\n{sr.findings}" for sr in specialist_results]
            return "\n\n".join(parts) if parts else "Unable to generate answer."

        # Build specialist reports string
        report_parts = []
        for sr in specialist_results:
            report_parts.append(f"### {sr.role}\n{sr.findings}")
        specialist_reports_str = "\n\n".join(report_parts) if report_parts else "(no specialist reports)"

        # Build critic feedback string
        if critic_feedback:
            critic_parts = []
            if critic_feedback.contradictions:
                critic_parts.append("**Contradictions:**\n" + "\n".join(f"- {c}" for c in critic_feedback.contradictions))
            if critic_feedback.gaps:
                critic_parts.append("**Gaps:**\n" + "\n".join(f"- {g}" for g in critic_feedback.gaps))
            if critic_feedback.corrections:
                critic_parts.append("**Corrections:**\n" + "\n".join(f"- {c}" for c in critic_feedback.corrections))
            if critic_feedback.overall_assessment:
                critic_parts.append(f"**Overall Assessment:** {critic_feedback.overall_assessment}")
            critic_str = "\n\n".join(critic_parts) if critic_parts else "No issues found."
        else:
            critic_str = "Critic was not run (fewer than 2 specialists)."

        prompt = _SUPERVISOR_SYNTHESIZE_PROMPT.format(
            question=question,
            specialist_reports=specialist_reports_str,
            critic_feedback=critic_str,
        )

        try:
            completion = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "You are a research supervisor synthesising findings. Produce a comprehensive answer."},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=3000,
                temperature=0.3,
                timeout=90.0,
            )
            answer = (completion.choices[0].message.content or "").strip()
            return answer or "Unable to synthesise an answer from specialist reports."

        except Exception as exc:
            logger.exception("Synthesise failed: %s", exc)
            # Fallback
            parts = [f"## {sr.role}\n\n{sr.findings}" for sr in specialist_results]
            return "\n\n".join(parts) if parts else f"Error during synthesis: {exc}"

    # ── LLM client ───────────────────────────────────────────────────────

    def _ensure_llm_client(self):
        if self._llm_client is not None:
            return self._llm_client, self._llm_model

        client, model = _get_openai_client_for_plain()
        if client is None:
            logger.warning("Cannot get LLM client; multi-agent supervisor/critic disabled")
            return None, ""

        self._llm_client = client
        self._llm_model = model
        return self._llm_client, self._llm_model


# ── module-level convenience ─────────────────────────────────────────────────

_orchestrator: Optional[MultiAgentOrchestrator] = None


def get_orchestrator() -> MultiAgentOrchestrator:
    """Return the module-level singleton :class:`MultiAgentOrchestrator`."""
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = MultiAgentOrchestrator()
    return _orchestrator


# ── public entry points ──────────────────────────────────────────────────────


def multi_agent_completion(
    chat_id: str,
    question: str,
    dataset_ids: List[str],
    history_messages: Optional[List[dict]] = None,
    rag_mode: str = "naive",
    top_n: int = 5,
    request_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Run the multi-agent pipeline and return a final answer with metadata.

    Returns ``None`` if multi-agent should not be used for this query
    (caller should fall back to Phase 2 single agent).

    Parameters
    ----------
    chat_id : str
        Unique chat session ID.
    question : str
        The user's current question.
    dataset_ids : list[str]
        IDs of the knowledge bases attached to this chat.
    history_messages : list[dict], optional
        Prior conversation turns.
    rag_mode : str
        Retrieval mode from Phase 1 router.
    top_n : int
        Max results per search tool call.
    request_id : str, optional
        Trace ID for logging.

    Returns
    -------
    dict or None
        ``{"answer", "references", "sub_tasks", "specialist_results",
           "critic_feedback", "verification", "elapsed_ms", "request_id"}``
        or ``None`` if the query is too simple for multi-agent.
    """
    orch = get_orchestrator()
    if not orch.enabled:
        return None

    should_run, complexity = orch.should_activate(question)
    if not should_run:
        logger.info(
            "multi_agent: skipping (complexity=%.2f < threshold=%.2f)",
            complexity, orch._min_complexity,
        )
        return None

    logger.info("multi_agent: activating (complexity=%.2f)", complexity)

    result = orch.run(
        chat_id=chat_id,
        question=question,
        dataset_ids=dataset_ids,
        history_messages=history_messages,
        rag_mode=rag_mode,
        top_n=top_n,
        request_id=request_id,
    )

    if not result.answer:
        return None  # Signal caller to fall back

    return {
        "answer": result.answer,
        "references": result.references,
        "sub_tasks": [
            {"role": st.role, "query": st.query, "rationale": st.rationale}
            for st in result.sub_tasks
        ],
        "specialist_results": [
            {
                "role": sr.role,
                "findings_preview": sr.findings[:300],
                "citations_count": len(sr.citations),
                "elapsed_ms": sr.elapsed_ms,
            }
            for sr in result.specialist_results
        ],
        "critic_feedback": (
            {
                "contradictions": result.critic_feedback.contradictions,
                "gaps": result.critic_feedback.gaps,
                "corrections": result.critic_feedback.corrections,
                "overall_assessment": result.critic_feedback.overall_assessment,
            }
            if result.critic_feedback
            else None
        ),
        "verification": result.verification,
        "elapsed_ms": result.elapsed_ms,
        "request_id": result.request_id,
        "complexity_score": complexity,
    }


def multi_agent_completion_stream(
    chat_id: str,
    question: str,
    dataset_ids: List[str],
    history_messages: Optional[List[dict]] = None,
    rag_mode: str = "naive",
    top_n: int = 5,
    request_id: Optional[str] = None,
):
    """Streaming version of :func:`multi_agent_completion`.

    Since the multi-agent pipeline is inherently non-streaming (parallel
    specialists → critic → synthesis), this function runs the full pipeline
    and then yields the result as token-by-token SSE events for compatibility.

    Yields dicts compatible with SSE streaming format:
        ``{"token": str, "done": False}`` — partial token
        ``{"done": True, "answer": str, "references": list}`` — final
    """
    orch = get_orchestrator()
    if not orch.enabled:
        yield from []
        return

    should_run, complexity = orch.should_activate(question)
    if not should_run:
        yield from []
        return

    result = orch.run(
        chat_id=chat_id,
        question=question,
        dataset_ids=dataset_ids,
        history_messages=history_messages,
        rag_mode=rag_mode,
        top_n=top_n,
        request_id=request_id,
    )

    if not result.answer:
        yield from []
        return

    # Simulate streaming: emit answer in chunks
    answer = result.answer
    chunk_size = 8
    for i in range(0, len(answer), chunk_size):
        chunk = answer[i:i + chunk_size]
        yield {"token": chunk, "done": False}

    yield {
        "done": True,
        "answer": answer,
        "references": result.references,
        "complexity_score": complexity,
        "specialist_count": len(result.specialist_results),
        "critic_ran": result.critic_feedback is not None,
        "elapsed_ms": result.elapsed_ms,
        "request_id": result.request_id,
    }
