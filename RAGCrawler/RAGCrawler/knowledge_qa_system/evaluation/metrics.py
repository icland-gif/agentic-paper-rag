"""
Ragas metric computation wrapper.
Configures evaluator LLM using the project's existing credentials.
All ragas imports are lazy to avoid startup errors from optional dependencies.

Ragas 0.4.x: llm_factory + OpenAI client 替代废弃的 LangchainLLMWrapper。
Metrics 使用 ragas.metrics (兼容 evaluate()) 而非 ragas.metrics.collections (不兼容)。
"""
import logging
import math
import os
import traceback
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


def _build_eval_llm(model_override: Optional[str] = None):
    """Build evaluation LLM for Ragas 0.4.x evaluate().

    评分模型默认使用 qwen-turbo (DashScope)，结构化输出更稳定。
    可通过 LOCAL_RAG_EVAL_MODEL 环境变量覆盖。
    """
    from openai import OpenAI
    from ragas.llms import llm_factory

    from ..utils.local_rag_client import (
        _resolve_provider_for,
        _resolve_provider_credentials,
    )

    model = (
        model_override
        or os.getenv("LOCAL_RAG_EVAL_MODEL")
        or os.getenv("DASHSCOPE_MODEL")
        or "qwen-plus"
    )

    # qwen 系列模型走 DashScope（结构化输出更稳），其他走默认 chat provider
    if "qwen" in model.lower():
        api_key = os.getenv("DASHSCOPE_API_KEY")
        base_url = os.getenv(
            "DASHSCOPE_BASE_URL",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
        )
    else:
        provider = _resolve_provider_for("chat")
        api_key, base_url = _resolve_provider_credentials(provider)

    client = OpenAI(api_key=api_key, base_url=base_url, timeout=180.0)
    # qwen-turbo 默认 max_tokens 太小（~1500），Faithfulness 的 NLI JSON 核验会被截断
    # 通过 max_tokens=4096 确保结构化输出不被截断
    llm = llm_factory(model, client=client, max_tokens=4096)
    return llm, model


def _build_eval_embeddings():
    """Build embeddings adapter for metrics that need it (AnswerRelevancy, AnswerCorrectness).

    Uses BAAI/bge-m3 via SiliconFlow (OpenAI-compatible).
    Wraps Ragas OpenAIEmbeddings to expose embed_query/embed_documents (LangChain interface)
    expected by ragas.metrics.AnswerRelevancy / AnswerCorrectness.
    """
    from openai import OpenAI
    from ragas.embeddings import embedding_factory

    api_key = os.getenv("SILICONFLOW_API_KEY")
    base_url = os.getenv("SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1")
    emb_model = os.getenv("LOCAL_RAG_EMBEDDING_MODEL", "BAAI/bge-m3")

    emb_client = OpenAI(api_key=api_key, base_url=base_url, timeout=60.0)
    ragas_emb = embedding_factory("openai", model=emb_model, client=emb_client)

    # Adapter: exposes BOTH LangChain interface (embed_query/embed_documents)
    # and Ragas sync+async interface (embed_text/aembed_text/embed_texts/aembed_texts).
    # AnswerRelevancy → embed_query; AnswerCorrectness → aembed_text (async).
    class _EmbeddingsAdapter:
        def __init__(self, ragas_embeddings):
            self._emb = ragas_embeddings

        # ── LangChain interface (used by AnswerRelevancy) ──
        def embed_query(self, text: str):
            vec = self._emb.embed_text(text)
            if hasattr(vec, "tolist"):
                return vec.tolist()
            return list(vec) if vec else []

        def embed_documents(self, texts):
            vecs = self._emb.embed_texts(texts)
            return [v.tolist() if hasattr(v, "tolist") else list(v) for v in vecs]

        # ── Ragas sync interface ──
        def embed_text(self, text: str):
            return self._emb.embed_text(text)

        def embed_texts(self, texts):
            return self._emb.embed_texts(texts)

        # ── Ragas async interface (used by AnswerCorrectness) ──
        # Run sync embed_text in a thread because the OpenAI client is sync-only.
        async def aembed_text(self, text: str):
            import asyncio
            return await asyncio.to_thread(self._emb.embed_text, text)

        async def aembed_texts(self, texts):
            import asyncio
            return await asyncio.to_thread(self._emb.embed_texts, texts)

    return _EmbeddingsAdapter(ragas_emb)


# 评测 LLM 使用 qwen-turbo (8K context)，过长的上下文会导致 max_tokens 截断
# Faithfulness/ContextPrecision 会将全部 contexts 拼接进 prompt，必须限制长度
_MAX_CONTEXTS_PER_SAMPLE = 5        # 最多保留前 N 个检索结果
_MAX_CHARS_PER_CONTEXT = 1200        # 每个 context 最多保留字符数


def _build_eval_dataset(samples: List[Dict]):
    """Build a HuggingFace Dataset from collected RAG samples.

    自动截断过长的 contexts 避免超出评测 LLM 的 context window。
    """
    from datasets import Dataset

    data = {
        "question": [],
        "answer": [],
        "contexts": [],
    }
    has_ground_truth = False
    ground_truths = []
    references = []

    for s in samples:
        data["question"].append(s.get("question", ""))
        data["answer"].append(s.get("answer", ""))
        # 截断过长的上下文，避免超出评测 LLM 的 context window（qwen-turbo: 8K）
        raw_contexts = s.get("contexts", [])
        truncated = []
        for ctx in raw_contexts[: _MAX_CONTEXTS_PER_SAMPLE]:
            if len(ctx) > _MAX_CHARS_PER_CONTEXT:
                truncated.append(ctx[:_MAX_CHARS_PER_CONTEXT] + "...")
            else:
                truncated.append(ctx)
        data["contexts"].append(truncated)
        gt = s.get("ground_truth")
        if gt:
            has_ground_truth = True
        ground_truths.append(gt or "")
        references.append(gt or "")

    if has_ground_truth:
        data["ground_truth"] = ground_truths
        data["reference"] = references

    return Dataset.from_dict(data)


def compute_metrics(
    samples: List[Dict],
    model_override: Optional[str] = None,
) -> Dict:
    """
    Compute Ragas evaluation metrics for a list of RAG samples.

    每个指标独立运行，一个挂了不影响其他的。
    LLM 通过 llm_factory (OpenAI client) 创建，超时配置可靠。
    """
    if not samples:
        return {"metrics_summary": {}, "per_question": [], "eval_model": ""}

    # ── Lazy imports ──
    # ragas.metrics (旧路径) 兼容 evaluate()，ragas.metrics.collections 不兼容
    from ragas import evaluate
    from ragas.metrics import (
        Faithfulness,
        AnswerRelevancy,
    )
    from ragas.run_config import RunConfig

    eval_llm, eval_model = _build_eval_llm(model_override)
    eval_embeddings = _build_eval_embeddings()
    dataset = _build_eval_dataset(samples)
    has_ground_truth = "ground_truth" in dataset.column_names

    # Faithfulness + AnswerRelevancy always available (no ground_truth needed)
    # AnswerRelevancy needs embeddings in Ragas 0.4.x
    metrics_list = [
        Faithfulness(),
        AnswerRelevancy(embeddings=eval_embeddings),
    ]

    # ContextPrecision + ContextRecall + AnswerCorrectness need 'ground_truth' / 'reference'
    if has_ground_truth:
        try:
            from ragas.metrics import ContextPrecision, ContextRecall, AnswerCorrectness
            metrics_list.append(ContextPrecision())
            metrics_list.append(ContextRecall())
            metrics_list.append(
                AnswerCorrectness(embeddings=eval_embeddings)
            )
        except ImportError:
            pass

    # ── 逐个指标独立运行 ──
    # evaluate() 会修改 dataset（转换列名），因此每个指标必须用全新的 dataset
    # timeout=240: AnswerRelevancy 需生成子问题，LLM 调用较多
    run_config = RunConfig(timeout=240)

    metric_cols = {
        "faithfulness": "faithfulness",
        "answer_relevancy": "answer_relevancy",
        "context_precision": "context_precision",
        "context_recall": "context_recall",
        "answer_correctness": "answer_correctness",
    }

    n_questions = len(samples)
    metrics_summary = {}
    per_question_scores = {}  # metric_key -> list of scores per question

    for metric in metrics_list:
        metric_name = metric.name
        try:
            # 每次 evaluate 使用全新的 dataset，避免前一指标修改列名导致后续失败
            metric_dataset = _build_eval_dataset(samples)
            result = evaluate(
                dataset=metric_dataset,
                metrics=[metric],
                llm=eval_llm,
                run_config=run_config,
            )
            result_df = result.to_pandas()

            # 提取该指标的逐题分数
            scores = []
            found_col = None
            found_col_name = None
            for col_key, col_name in metric_cols.items():
                if col_name in result_df.columns:
                    found_col = col_key
                    found_col_name = col_name
                    for i in range(len(result_df)):
                        try:
                            val = result_df[col_name].iloc[i]
                            if hasattr(val, "item"):
                                val = val.item()
                            val = float(val) if val is not None else None
                            val = (
                                round(val, 4)
                                if (val is not None and not math.isnan(val))
                                else None
                            )
                            scores.append(val)
                        except Exception:
                            scores.append(None)
                    break

            if found_col and found_col_name:
                per_question_scores[found_col] = scores
                try:
                    mean_val = float(result_df[found_col_name].mean())
                    metrics_summary[found_col] = (
                        round(mean_val, 4)
                        if not math.isnan(mean_val)
                        else None
                    )
                except Exception:
                    metrics_summary[found_col] = None
            else:
                metrics_summary[metric_name] = None
                per_question_scores[metric_name] = [None] * n_questions

        except Exception:
            # 该指标失败，填 null，继续下一个
            logger.warning(
                f"Metric '{metric_name}' failed: {traceback.format_exc()}"
            )
            matched = False
            for col_key, col_name in metric_cols.items():
                if metric_name in (col_key, col_name):
                    metrics_summary[col_key] = None
                    per_question_scores[col_key] = [None] * n_questions
                    matched = True
                    break
            if not matched:
                metrics_summary[metric_name] = None
                per_question_scores[metric_name] = [None] * n_questions

    # ── 组装 per_question 结果 ──
    per_question = []
    for i, sample in enumerate(samples):
        entry = {
            "question": sample.get("question", ""),
            "answer": sample.get("answer", ""),
            "contexts": sample.get("contexts", []),
            "reference_docs": sample.get("reference_docs", []),
            "retrieval_ms": sample.get("retrieval_ms"),
            "llm_ms": sample.get("llm_ms"),
        }
        if sample.get("ground_truth"):
            entry["ground_truth"] = sample["ground_truth"]

        for key in metric_cols:
            scores = per_question_scores.get(key, [])
            entry[key] = scores[i] if i < len(scores) else None

        per_question.append(entry)

    return {
        "metrics_summary": metrics_summary,
        "per_question": per_question,
        "eval_model": eval_model,
    }
