#!/usr/bin/env python3
"""Shared configuration helpers used across the Agentic RAG pipeline.

All Phase modules (QueryRouter, ReAct Agent, AnswerVerifier, Multi-Agent)
import these from one place to avoid duplicated code.
"""

from __future__ import annotations

import json as _json
import logging
import os
import re as _re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ── env-var parsers ──────────────────────────────────────────────────────────


def parse_bool_env(name: str, default: bool) -> bool:
    """Read a boolean environment variable.

    Accepts ``1/true/yes/on`` (case-insensitive); everything else is False.
    """
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def parse_float_env(name: str, default: float, min_value: float = 0.0) -> float:
    """Read a float environment variable, clamped to *min_value*."""
    raw = (os.getenv(name) or "").strip()
    try:
        return max(min_value, float(raw))
    except Exception:
        return default


def parse_int_env(name: str, default: int, min_value: int = 0) -> int:
    """Read an int environment variable, clamped to *min_value*."""
    raw = (os.getenv(name) or "").strip()
    try:
        return max(min_value, int(raw))
    except Exception:
        return default


# ── JSON helpers ─────────────────────────────────────────────────────────────


def extract_json(text: str) -> str:
    """Extract the first JSON object from *text*, handling markdown fences.

    Returns the raw JSON substring or the original *text* if no braces found.
    """
    text = _re.sub(r"```(?:json)?\s*", "", text)
    text = _re.sub(r"```", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return text[start:end + 1]
    return text


def parse_json(text: str) -> dict:
    """Parse a JSON object from *text*, tolerant of markdown fences.

    Returns an empty dict on failure (never raises).
    """
    try:
        return _json.loads(extract_json(text))
    except (_json.JSONDecodeError, ValueError):
        return {}


# ── LLM client helpers ──────────────────────────────────────────────────────


def resolve_provider(provider_type: str = "chat") -> str:
    """Resolve which LLM provider to use from environment variables.

    Returns the provider name (e.g. ``"siliconflow"``).
    """
    try:
        from .local_rag_client import _resolve_provider_for
    except ImportError:
        try:
            from local_rag_client import _resolve_provider_for
        except ImportError:
            logger.warning("Cannot import local_rag_client; provider resolution disabled")
            return ""
    return _resolve_provider_for(provider_type)


def resolve_credentials(provider: str) -> tuple:
    """Return ``(api_key, base_url)`` for *provider*.

    Returns ``("", "")`` on failure.
    """
    try:
        from .local_rag_client import _resolve_provider_credentials
    except ImportError:
        try:
            from local_rag_client import _resolve_provider_credentials
        except ImportError:
            logger.warning("Cannot import local_rag_client; credential resolution disabled")
            return "", ""
    return _resolve_provider_credentials(provider)


def get_chat_model_name() -> str:
    """Return the chat model name from environment, with fallback."""
    return (
        os.getenv("LOCAL_RAG_CHAT_MODEL")
        or os.getenv("DASHSCOPE_MODEL")
        or "THUDM/GLM-4-9B-0414"
    )
