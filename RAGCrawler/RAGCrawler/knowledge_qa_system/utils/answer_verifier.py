#!/usr/bin/env python3
"""AnswerVerifier — Phase 3: real-time answer quality verification & auto-correction.

Runs three lightweight LLM checks after every answer is generated:
1. **faithfulness** — is every claim backed by the retrieved context?
2. **completeness** — does the answer cover the key info in the context?
3. **hallucination** — are there any fabricated facts not in the context?

When the overall score falls below the threshold the verifier can either
regenerate the answer with stricter prompting or trigger a re-retrieval.

Usage::

    from .answer_verifier import AnswerVerifier, VerificationResult

    verifier = AnswerVerifier()
    result = verifier.verify(question, answer, context_items)
    if result.overall_score < 0.7:
        answer = verifier.correct(question, answer, context_items, result.issues)
"""

from __future__ import annotations

import json as _json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .config_helpers import parse_bool_env, parse_float_env, parse_int_env, parse_json as _parse_json_shared

logger = logging.getLogger(__name__)


# ── result dataclass ─────────────────────────────────────────────────────────


@dataclass
class VerificationResult:
    """Output of :meth:`AnswerVerifier.verify`.

    Attributes
    ----------
    faithfulness_score : float
        0.0-1.0 — are claims supported by context?
    completeness_score : float
        0.0-1.0 — does the answer cover the context's key info?
    hallucination_score : float
        0.0-1.0 — 1.0 = zero hallucination, lower = more fabrications.
    overall_score : float
        Average of the three scores.
    issues : list[str]
        Human-readable issue descriptions.
    needs_retrieval : bool
        Should we re-search with different keywords?
    needs_regeneration : bool
        Should we regenerate the answer (with corrections)?
    verified_answer : str
        Corrected answer when the verifier fixed issues itself.
    elapsed_ms : int
        Verification latency in milliseconds.
    """

    faithfulness_score: float = 1.0
    completeness_score: float = 1.0
    hallucination_score: float = 1.0
    overall_score: float = 1.0
    issues: List[str] = field(default_factory=list)
    needs_retrieval: bool = False
    needs_regeneration: bool = False
    verified_answer: str = ""
    elapsed_ms: int = 0

    def passed(self, threshold: float = 0.7) -> bool:
        return self.overall_score >= threshold


# ── prompt templates ─────────────────────────────────────────────────────────

_VERIFY_FAST_PROMPT = """You are an answer quality verifier for a RAG (Retrieval-Augmented Generation) system.

## Your Task
Evaluate the generated answer against the retrieved context on three dimensions.
Score each dimension 0.0 - 1.0 (1.0 = perfect).

## Scoring Criteria
1. **faithfulness** (0.0-1.0):
   - 1.0 = EVERY claim in the answer can be directly verified in the context
   - 0.5 = Some claims are supported, some are not
   - 0.0 = The answer contradicts or is unrelated to the context

2. **completeness** (0.0-1.0):
   - 1.0 = The answer covers ALL key information from the context
   - 0.5 = The answer covers some but misses important points
   - 0.0 = The answer ignores the context entirely

3. **hallucination** (0.0-1.0):
   - 1.0 = NO made-up facts, data, or entities that don't exist in the context
   - 0.5 = Some fabrications present
   - 0.0 = Most of the answer is fabricated

## Context (retrieved documents)
{context}

## Answer to evaluate
{answer}

## Rules
- If the answer says "I don't know" or "no information found", all scores should be 1.0
- If there is NO context provided, ALL scores should be 1.0 (no way to verify)
- Be strict but fair — don't penalize the answer for stylistic issues
- List ONLY specific, actionable issues (not vague complaints)

Reply with a JSON object ONLY (no markdown fences, no extra text):
{{
  "faithfulness": <float>,
  "completeness": <float>,
  "hallucination": <float>,
  "issues": ["<specific issue 1>", "<specific issue 2>", ...],
  "needs_retrieval": <bool>,
  "needs_regeneration": <bool>
}}"""


_CORRECT_PROMPT = """You are an answer correction assistant. The original answer had some quality issues.

## User Question
{question}

## Original Answer (with issues)
{original_answer}

## Issues Found
{issues}

## Retrieved Context (authoritative source)
{context}

## Instructions
Rewrite the answer to fix ALL the issues listed above. The new answer must:
1. Only contain facts that are supported by the context
2. Cover the key information from the context
3. NOT add any facts, numbers, or entities not present in the context
4. Clearly cite which parts of the context each claim comes from

If the context does not contain enough information to answer, say so honestly.

Reply with the corrected answer only (no preamble, no JSON)."""


# ── AnswerVerifier ───────────────────────────────────────────────────────────


class AnswerVerifier:
    """Real-time answer quality checker.

    Parameters
    ----------
    enabled : bool, optional
        Master switch.  Default reads ``LOCAL_RAG_VERIFIER_ENABLED``.
    fast_mode : bool, optional
        When True (default) all three checks run in a single LLM call.
        When False, three separate calls provide more detailed scores.
    threshold : float, optional
        Overall score below which correction is triggered.
        Default reads ``LOCAL_RAG_VERIFIER_THRESHOLD``.
    max_retries : int, optional
        Maximum correction attempts.  Default reads ``LOCAL_RAG_VERIFIER_MAX_RETRIES``.
    """

    def __init__(
        self,
        enabled: Optional[bool] = None,
        fast_mode: Optional[bool] = None,
        threshold: Optional[float] = None,
        max_retries: Optional[int] = None,
    ):
        self._enabled = enabled if enabled is not None else parse_bool_env("LOCAL_RAG_VERIFIER_ENABLED", True)
        self._fast_mode = fast_mode if fast_mode is not None else parse_bool_env("LOCAL_RAG_VERIFIER_FAST_MODE", True)
        self._threshold = threshold if threshold is not None else parse_float_env("LOCAL_RAG_VERIFIER_THRESHOLD", 0.70, 0.0)
        self._max_retries = max_retries if max_retries is not None else parse_int_env("LOCAL_RAG_VERIFIER_MAX_RETRIES", 2, 0)
        self._client: Any = None
        self._model: str = ""

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def threshold(self) -> float:
        return self._threshold

    # ── public API ───────────────────────────────────────────────────────

    def verify(
        self,
        question: str,
        answer: str,
        context_items: List[dict],
        history: Optional[List[dict]] = None,  # noqa: ARG002 (reserved)
    ) -> VerificationResult:
        """Run all quality checks against *answer* and return a verdict."""
        if not self._enabled:
            return VerificationResult(overall_score=1.0)

        a = (answer or "").strip()
        if not a:
            return VerificationResult(
                faithfulness_score=1.0,
                completeness_score=1.0,
                hallucination_score=1.0,
                overall_score=1.0,
                issues=["empty answer"],
            )

        # Build compact context string
        context_str = self._format_context(context_items)
        if not context_str:
            return VerificationResult(
                overall_score=1.0,
                issues=["no context to verify against"],
            )

        started = time.perf_counter()
        try:
            if self._fast_mode:
                result = self._verify_fast(question, a, context_str)
            else:
                result = self._verify_thorough(question, a, context_str)
        except Exception as exc:
            logger.warning("AnswerVerifier failed: %s", exc)
            result = VerificationResult(overall_score=1.0, issues=[f"verifier error: {exc}"])

        result.elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "verifier: f=%.2f c=%.2f h=%.2f overall=%.2f issues=%d elapsed=%dms",
            result.faithfulness_score,
            result.completeness_score,
            result.hallucination_score,
            result.overall_score,
            len(result.issues),
            result.elapsed_ms,
        )
        return result

    def verify_and_correct(
        self,
        question: str,
        answer: str,
        context_items: List[dict],
        history: Optional[List[dict]] = None,
        retry_context_fn: Optional[callable] = None,
    ) -> tuple[str, VerificationResult]:
        """Verify and, if needed, auto-correct with retries.

        Parameters
        ----------
        retry_context_fn : callable, optional
            If provided, called to re-retrieve context when needed.
            Signature: ``fn(question) -> List[dict]``.

        Returns
        -------
        tuple[str, VerificationResult]
            (final_answer, final_verification_result)
        """
        current_answer = answer
        current_context = list(context_items or [])

        for attempt in range(self._max_retries + 1):
            result = self.verify(question, current_answer, current_context, history)

            if result.passed(self._threshold):
                return current_answer, result

            if attempt >= self._max_retries:
                break

            # Try correction
            if result.needs_retrieval and retry_context_fn:
                try:
                    new_ctx = retry_context_fn(question)
                    if new_ctx:
                        current_context = new_ctx
                except Exception:
                    pass

            try:
                corrected = self._correct(question, current_answer, current_context, result.issues)
                if corrected and corrected != current_answer:
                    current_answer = corrected
                    result.verified_answer = corrected
                else:
                    break  # correction produced nothing new
            except Exception as exc:
                logger.warning("AnswerVerifier correction failed: %s", exc)
                break

        return current_answer, result

    # ── internal methods ─────────────────────────────────────────────────

    @staticmethod
    def _format_context(items: List[dict]) -> str:
        if not items:
            return ""
        parts = []
        for i, item in enumerate(items, 1):
            doc_name = item.get("doc_name") or item.get("doc_id") or f"source-{i}"
            text = (item.get("text") or "")[:1500]
            parts.append(f"[{i}] {doc_name}:\n{text}")
        return "\n\n".join(parts)

    def _verify_fast(self, question: str, answer: str, context: str) -> VerificationResult:
        """Single LLM call → all three scores."""
        client, model = self._ensure_client()
        if client is None:
            return VerificationResult(overall_score=1.0)

        prompt = _VERIFY_FAST_PROMPT.format(
            context=context[:6000],
            answer=answer[:3000],
        )

        completion = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "You are an answer quality verifier. Reply with JSON ONLY."},
                {"role": "user", "content": prompt},
            ],
            max_tokens=500,
            temperature=0.0,
            timeout=30.0,
        )

        raw = (completion.choices[0].message.content or "").strip()
        data = _parse_json_shared(raw)

        f_score = max(0.0, min(1.0, float(data.get("faithfulness", 1.0))))
        c_score = max(0.0, min(1.0, float(data.get("completeness", 1.0))))
        h_score = max(0.0, min(1.0, float(data.get("hallucination", 1.0))))
        issues = list(data.get("issues", [])) if isinstance(data.get("issues"), list) else []

        return VerificationResult(
            faithfulness_score=f_score,
            completeness_score=c_score,
            hallucination_score=h_score,
            overall_score=round((f_score + c_score + h_score) / 3.0, 4),
            issues=issues,
            needs_retrieval=bool(data.get("needs_retrieval", False)),
            needs_regeneration=bool(data.get("needs_regeneration", False)),
        )

    def _verify_thorough(self, question: str, answer: str, context: str) -> VerificationResult:
        """Three separate LLM calls — one per quality dimension.

        Each dimension uses a focused prompt for more nuanced scoring.
        Slower (~3× latency) but more detailed than fast mode.
        """
        client, model = self._ensure_client()
        if client is None:
            return VerificationResult(overall_score=1.0)

        # Run three checks in sequence (could be parallel but sequential is simpler)
        f_score = self._check_faithfulness(client, model, question, answer, context)
        c_score = self._check_completeness(client, model, question, answer, context)
        h_score = self._check_hallucination(client, model, question, answer, context)

        all_issues = []
        if f_score < 0.8:
            all_issues.append(f"Faithfulness score {f_score:.2f}: some claims may be unsupported")
        if c_score < 0.8:
            all_issues.append(f"Completeness score {c_score:.2f}: key info may be missing")
        if h_score < 0.8:
            all_issues.append(f"Hallucination score {h_score:.2f}: possible fabricated facts")

        return VerificationResult(
            faithfulness_score=f_score,
            completeness_score=c_score,
            hallucination_score=h_score,
            overall_score=round((f_score + c_score + h_score) / 3.0, 4),
            issues=all_issues,
            needs_retrieval=(f_score < 0.6 or h_score < 0.5),
            needs_regeneration=((f_score + c_score + h_score) / 3.0) < self._threshold,
        )

    # ── per-dimension checks ──────────────────────────────────────────────

    _FAITHFULNESS_PROMPT = """Evaluate how faithfully the answer reflects the context.
Score 0.0-1.0 where 1.0 = EVERY claim is directly supported by the context.

Context:
{context}

Answer:
{answer}

Reply with a JSON object ONLY: {{"score": <0.0-1.0>, "reason": "<one sentence>"}}"""

    _COMPLETENESS_PROMPT = """Evaluate how completely the answer covers key info from the context.
Score 0.0-1.0 where 1.0 = ALL key information from context is present in answer.

Context:
{context}

Answer:
{answer}

Reply with a JSON object ONLY: {{"score": <0.0-1.0>, "reason": "<one sentence>"}}"""

    _HALLUCINATION_PROMPT = """Evaluate whether the answer contains fabricated facts.
Score 0.0-1.0 where 1.0 = NO made-up facts, data, or entities beyond the context.

Context:
{context}

Answer:
{answer}

Reply with a JSON object ONLY: {{"score": <0.0-1.0>, "reason": "<one sentence>"}}"""

    @staticmethod
    def _run_dimension_check(client, model: str, prompt_template: str,
                             question: str, answer: str, context: str) -> float:
        """Run a single dimension check and return 0.0-1.0 score."""
        prompt = prompt_template.format(
            context=context[:4000],
            answer=answer[:2000],
        )
        try:
            completion = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "You are an answer quality evaluator. Reply with JSON ONLY."},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=100,
                temperature=0.0,
                timeout=15.0,
            )
            raw = (completion.choices[0].message.content or "").strip()
            from .config_helpers import parse_json as _pj
            data = _pj(raw)
            score = float(data.get("score", 1.0))
            return max(0.0, min(1.0, score))
        except Exception as exc:
            logger.warning("Dimension check failed: %s", exc)
            return 1.0  # graceful degradation

    @classmethod
    def _check_faithfulness(cls, client, model: str, question: str, answer: str, context: str) -> float:
        return cls._run_dimension_check(client, model, cls._FAITHFULNESS_PROMPT, question, answer, context)

    @classmethod
    def _check_completeness(cls, client, model: str, question: str, answer: str, context: str) -> float:
        return cls._run_dimension_check(client, model, cls._COMPLETENESS_PROMPT, question, answer, context)

    @classmethod
    def _check_hallucination(cls, client, model: str, question: str, answer: str, context: str) -> float:
        return cls._run_dimension_check(client, model, cls._HALLUCINATION_PROMPT, question, answer, context)

    def correct(self, question: str, answer: str, context_items: List[dict], issues: List[str]) -> str:
        """Regenerate answer with issues addressed."""
        client, model = self._ensure_client()
        if client is None:
            return ""

        context_str = self._format_context(context_items)
        prompt = _CORRECT_PROMPT.format(
            question=question,
            original_answer=answer[:3000],
            issues="\n".join(f"- {i}" for i in (issues or [])[:10]),
            context=context_str[:6000],
        )

        completion = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "You are an answer correction assistant. Produce only the corrected answer."},
                {"role": "user", "content": prompt},
            ],
            max_tokens=2000,
            temperature=0.2,
            timeout=60.0,
        )

        corrected = (completion.choices[0].message.content or "").strip()
        return corrected if corrected else ""

    # backward-compatible alias
    _correct = correct

    def _ensure_client(self):
        if self._client is not None:
            return self._client, self._model

        try:
            from .local_rag_client import (
                _resolve_provider_for,
                _resolve_provider_credentials,
                _get_openai_client,
            )
        except ImportError:
            try:
                from local_rag_client import (
                    _resolve_provider_for,
                    _resolve_provider_credentials,
                    _get_openai_client,
                )
            except ImportError:
                logger.warning("Cannot import local_rag_client; verifier disabled")
                return None, ""

        provider = _resolve_provider_for("chat")
        api_key, base_url = _resolve_provider_credentials(provider)
        if not api_key:
            return None, ""

        # Use eval model if set, otherwise use the same chat model as the app
        eval_model = (os.getenv("LOCAL_RAG_EVAL_MODEL") or "").strip()
        if eval_model:
            # Eval model may use a different provider (e.g., qwen-turbo via DashScope)
            eval_api_key = (os.getenv("DASHSCOPE_API_KEY") or api_key).strip()
            eval_base_url = (os.getenv("DASHSCOPE_BASE_URL") or base_url).strip()
            model = eval_model
            api_key = eval_api_key
            base_url = eval_base_url
        else:
            model = os.getenv("LOCAL_RAG_CHAT_MODEL") or "THUDM/GLM-4-9B-0414"

        self._client = _get_openai_client(provider, model, api_key, base_url, 30.0)
        self._model = model
        return self._client, self._model


# ── module-level convenience ─────────────────────────────────────────────────

_verifier: Optional[AnswerVerifier] = None


def get_verifier() -> AnswerVerifier:
    """Return the module-level singleton :class:`AnswerVerifier`."""
    global _verifier
    if _verifier is None:
        _verifier = AnswerVerifier()
    return _verifier
