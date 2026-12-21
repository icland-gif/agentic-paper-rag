"""
RAG pipeline adapter for evaluation.
Directly calls internal RAG functions — bypasses the Flask HTTP layer.
"""
import time
from typing import Dict, List, Optional


def query_rag_for_eval(chat_id: str, question: str) -> Dict:
    """
    Run a single question through the RAG pipeline and return structured data.

    Returns:
        dict with keys:
            - question (str): original question
            - answer (str): generated answer
            - contexts (List[str]): retrieved text chunks
            - reference_docs (List[dict]): metadata for retrieved docs
            - retrieval_ms (int): retrieval time in ms
            - llm_ms (int): LLM generation time in ms
    """
    from ..utils.local_rag_client import (
        _find_chat,
        _resolve_chat_dataset_ids,
        _classify_chat_intent,
        _collect_context,
        _llm_answer,
    )

    chat = _find_chat(chat_id)
    if not chat:
        raise ValueError(f"Chat {chat_id} not found")

    dataset_ids = _resolve_chat_dataset_ids(chat)

    top_n = 5
    if isinstance(chat.get("prompt"), dict):
        try:
            top_n = int(chat["prompt"].get("top_n") or 5)
        except Exception:
            top_n = 5
    top_n = max(1, min(top_n, 20))

    retrieval_started = time.perf_counter()
    contexts = _collect_context(question, dataset_ids, top_n=top_n, force_strict=True)
    if not contexts and dataset_ids:
        contexts = _collect_context(question, dataset_ids, top_n=top_n, force_strict=False)
    retrieval_elapsed_ms = int((time.perf_counter() - retrieval_started) * 1000)

    llm_started = time.perf_counter()
    answer = _llm_answer(question, contexts, chat)
    llm_elapsed_ms = int((time.perf_counter() - llm_started) * 1000)

    return {
        "question": question,
        "answer": answer,
        "contexts": [c.get("text", "") for c in contexts],
        "reference_docs": [
            {
                "doc_name": c.get("doc_name"),
                "doc_id": c.get("doc_id"),
                "dataset_id": c.get("dataset_id"),
                "score": c.get("score"),
            }
            for c in contexts
        ],
        "retrieval_ms": retrieval_elapsed_ms,
        "llm_ms": llm_elapsed_ms,
    }
