"""
Hybrid Search: Dense (vector similarity) + Sparse (BM25) weighted fusion.

Usage::

    from minirag.retrieval import HybridRetriever

    retriever = HybridRetriever(dense_weight=0.7, sparse_weight=0.3)
    retriever.index_chunks({"chunk_1": "text...", "chunk_2": "text..."})

    dense_hits = [{"id": "chunk_1", "distance": 0.89}, ...]
    fused = retriever.search("query text", dense_hits, top_k=10)

Configuration env vars:
    - ``HYBRID_DENSE_WEIGHT`` (float, default 0.7)
    - ``HYBRID_SPARSE_WEIGHT`` (float, default 0.3)
    - ``HYBRID_ENABLED`` (bool, default true when both weights > 0)
"""

import math
import os
import re
from collections import Counter
from typing import Dict, List, Tuple, Optional

import numpy as np


# ── tokenizer ────────────────────────────────────────────────────────────

_WORD_RE = re.compile(r"[a-zA-Z0-9]+")
_CJK_RE = re.compile(r"[一-鿿㐀-䶿　-〿＀-￯]+")


def _tokenize(text: str) -> List[str]:
    """Tokenize into lowercased words + CJK character bigrams.

    English text: standard word-level tokens.
    CJK text:    character bigrams so that BM25 can match sub-phrase overlap.
    Mixed text:  both word tokens and bigram tokens.
    """
    text_lower = text.lower()
    tokens: List[str] = []

    # English / alphanumeric words
    for w in _WORD_RE.findall(text_lower):
        tokens.append(w)

    # CJK character bigrams (sliding window of 2 characters)
    for cjk_run in _CJK_RE.findall(text_lower):
        for i in range(len(cjk_run) - 1):
            tokens.append(cjk_run[i:i + 2])

    return tokens


# ── BM25 scorer ──────────────────────────────────────────────────────────

class BM25Scorer:
    """Standard BM25 sparse retrieval over an in-memory text corpus.

    Parameters
    ----------
    k1 : float
        Term-frequency saturation parameter (default 1.5).
    b : float
        Length-normalisation parameter (default 0.75).
    """

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self._corpus: List[str] = []
        self._doc_len: List[int] = []
        self._avgdl: float = 0.0
        self._idf: Dict[str, float] = {}
        self._doc_tfs: List[Counter] = []
        self._N: int = 0
        self._built: bool = False

    # ------------------------------------------------------------------
    def index(self, documents: List[str]) -> None:
        """Build the BM25 index from *documents* (one string per chunk)."""
        self._corpus = documents
        self._N = len(documents)
        if self._N == 0:
            self._built = True
            return

        self._doc_len = [len(_tokenize(d)) for d in documents]
        self._avgdl = sum(self._doc_len) / max(self._N, 1)

        df: Dict[str, int] = Counter()
        self._doc_tfs = []
        for doc in documents:
            tf = Counter(_tokenize(doc))
            self._doc_tfs.append(tf)
            for term in tf:
                df[term] += 1

        self._idf = {}
        for term, freq in df.items():
            self._idf[term] = math.log(
                (self._N - freq + 0.5) / (freq + 0.5) + 1.0
            )

        self._built = True

    # ------------------------------------------------------------------
    def search(self, query: str, top_k: int = 10) -> List[Tuple[int, float]]:
        """Return ``[(doc_index, bm25_score), …]`` sorted by score desc."""
        if not self._built or self._N == 0:
            return []

        query_tokens = _tokenize(query)
        scores = np.zeros(self._N, dtype=np.float64)

        for term in query_tokens:
            idf = self._idf.get(term, 0.0)
            if idf == 0.0:
                continue
            for i in range(self._N):
                tf = self._doc_tfs[i].get(term, 0)
                if tf == 0:
                    continue
                dl = self._doc_len[i]
                num = tf * (self.k1 + 1)
                den = tf + self.k1 * (1 - self.b + self.b * dl / max(self._avgdl, 1))
                scores[i] += idf * num / den

        if top_k >= self._N:
            top_idx = list(range(self._N))
        else:
            top_idx = np.argpartition(scores, -top_k)[-top_k:]
            top_idx = top_idx[np.argsort(scores[top_idx])[::-1]]

        return [(int(i), float(scores[i])) for i in top_idx if scores[i] > 0.0]


# ── keyword index searcher ────────────────────────────────────────────────

class KeywordIndexSearcher:
    """Searches a pre-built keyword -> chunk_ids inverted index.

    The index is a simple ``{keyword_str: [chunk_id, ...]}`` mapping that
    can be persisted as JSON and reloaded.
    """

    def __init__(self):
        self._index: dict[str, list[str]] = {}
        self._loaded: bool = False

    # ------------------------------------------------------------------
    def load(self, index: dict[str, list[str]]) -> None:
        """Load the keyword inverted index."""
        self._index = {k.lower(): v for k, v in (index or {}).items()}
        self._loaded = True

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    # ------------------------------------------------------------------
    def search(
        self, query_keywords: list[str], top_k: int = 30
    ) -> list[tuple[str, float]]:
        """Return ``[(chunk_id, score), ...]`` for matching keywords.

        Score is based on how many query keywords match the chunk (weighted
        by inverse document frequency across the keyword index).
        """
        if not self._loaded or not query_keywords:
            return []

        # Compute IDF-like weights for each keyword in the index
        total_docs = max(
            len(set(cid for ids in self._index.values() for cid in ids)), 1
        )
        kw_idf: dict[str, float] = {}
        for kw, ids in self._index.items():
            df = len(ids)
            kw_idf[kw] = math.log((total_docs - df + 0.5) / (df + 0.5) + 1.0)

        scores: dict[str, float] = {}
        query_kw_set = {kw.strip().lower() for kw in query_keywords}

        for kw in query_kw_set:
            matching_chunks = self._index.get(kw, [])
            idf = kw_idf.get(kw, 1.0)
            for cid in matching_chunks:
                scores[cid] = scores.get(cid, 0.0) + idf

        sorted_items = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        return [(cid, s) for cid, s in sorted_items[:top_k]]


# ── hybrid retriever ─────────────────────────────────────────────────────

class HybridRetriever:
    """Dense (cosine similarity) + Sparse (BM25) weighted fusion.

    Parameters
    ----------
    dense_weight : float
        Weight for the normalised dense-vector score in [0, 1].
    sparse_weight : float
        Weight for the normalised BM25 score in [0, 1].
    bm25_k1 / bm25_b :
        Passed through to :class:`BM25Scorer`.
    """

    def __init__(
        self,
        dense_weight: float = 0.7,
        sparse_weight: float = 0.3,
        keyword_weight: float = 0.15,
        bm25_k1: float = 1.5,
        bm25_b: float = 0.75,
    ):
        self.dense_weight = dense_weight
        self.sparse_weight = sparse_weight
        self.keyword_weight = keyword_weight
        self.bm25 = BM25Scorer(k1=bm25_k1, b=bm25_b)
        self.keyword_searcher = KeywordIndexSearcher()
        self._chunk_ids: List[str] = []
        self._chunk_texts: Dict[str, str] = {}

    # ------------------------------------------------------------------
    @property
    def chunk_count(self) -> int:
        return len(self._chunk_ids)

    # ------------------------------------------------------------------
    def index_chunks(self, chunks: Dict[str, str]) -> None:
        """Build BM25 index from ``{chunk_id: text, …}``."""
        if not chunks:
            self._chunk_ids = []
            self._chunk_texts = {}
            self.bm25.index([])
            return
        self._chunk_ids = list(chunks.keys())
        self._chunk_texts = dict(chunks)
        texts = [chunks[cid] for cid in self._chunk_ids]
        self.bm25.index(texts)

    # ------------------------------------------------------------------
    def load_keyword_index(self, index: dict[str, list[str]]) -> None:
        """Load a pre-built keyword inverted index for keyword-aware fusion."""
        self.keyword_searcher.load(index)

    # ------------------------------------------------------------------
    def search(
        self,
        query: str,
        dense_results: List[dict],
        top_k: int = 10,
        query_keywords: list[str] | None = None,
    ) -> List[dict]:
        """Fuse dense, sparse, and keyword-index results into a single ranked list.

        Parameters
        ----------
        query : str
            Raw query text.
        dense_results : list[dict]
            Items from the vector DB: ``[{"id": …, "distance": …}, …]``.
            ``distance`` should be a cosine similarity in [0, 1] (higher = better).
        top_k : int
            Max results to return.
        query_keywords : list[str] | None
            Pre-extracted keywords from the query for keyword-index matching.
            When ``None`` or the keyword index is not loaded, falls back to
            the original two-way (dense + sparse) fusion.

        Returns
        -------
        list[dict]
            ``[{"id": …, "score": fused, "dense_score": …, "sparse_score": …,
            "keyword_score": …}, …]`` sorted by *score* descending.
        """
        # ---- 1. normalise dense scores to [0, 1] ---------------------------
        dense_scores: Dict[str, float] = {}
        if dense_results:
            vals = [r.get("distance", 0.0) for r in dense_results]
            d_min, d_max = min(vals), max(vals)
            span = d_max - d_min if d_max > d_min else 1.0
            for r in dense_results:
                cid = r.get("id", "")
                if cid:
                    dense_scores[cid] = (r.get("distance", 0.0) - d_min) / span

        # ---- 2. sparse (BM25) search ---------------------------------------
        sparse_raw = self.bm25.search(query, top_k=max(top_k * 3, 30))
        sparse_scores: Dict[str, float] = {}
        if sparse_raw:
            s_vals = [s for _, s in sparse_raw]
            s_min, s_max = min(s_vals), max(s_vals)
            span = s_max - s_min if s_max > s_min else 1.0
            for idx, score in sparse_raw:
                if 0 <= idx < len(self._chunk_ids):
                    cid = self._chunk_ids[idx]
                    sparse_scores[cid] = (score - s_min) / span

        # ---- 3. keyword index search (NEW) ---------------------------------
        kw_scores: Dict[str, float] = {}
        kw_enabled = (
            query_keywords
            and self.keyword_weight > 0.0
            and self.keyword_searcher.is_loaded
        )
        if kw_enabled:
            kw_raw = self.keyword_searcher.search(
                query_keywords, top_k=max(top_k * 3, 30)
            )
            if kw_raw:
                kw_vals = [s for _, s in kw_raw]
                kw_min, kw_max = min(kw_vals), max(kw_vals)
                span = kw_max - kw_min if kw_max > kw_min else 1.0
                for cid, score in kw_raw:
                    kw_scores[cid] = (score - kw_min) / span

        # ---- 4. weighted fusion --------------------------------------------
        all_ids = (
            set(dense_scores.keys())
            | set(sparse_scores.keys())
            | set(kw_scores.keys())
        )
        fused: List[dict] = []
        dw = self.dense_weight
        sw = self.sparse_weight
        kw_w = self.keyword_weight if kw_enabled else 0.0
        total_w = dw + sw + kw_w if (dw + sw + kw_w) > 0 else 1.0

        for cid in all_ids:
            d = dense_scores.get(cid, 0.0)
            s = sparse_scores.get(cid, 0.0)
            k = kw_scores.get(cid, 0.0)
            fused_score = (dw * d + sw * s + kw_w * k) / total_w
            fused.append({
                "id": cid,
                "score": round(float(fused_score), 6),
                "dense_score": round(float(d), 6),
                "sparse_score": round(float(s), 6),
                "keyword_score": round(float(k), 6),
            })

        fused.sort(key=lambda x: x["score"], reverse=True)
        return fused[:top_k]


# ── helper to load config from env ────────────────────────────────────────

def _parse_float_env(name: str, default: float, min_val: float = 0.0) -> float:
    try:
        v = float(os.getenv(name, ""))
        return max(min_val, v)
    except (TypeError, ValueError):
        return default


def create_retriever_from_env() -> Optional[HybridRetriever]:
    """Create a :class:`HybridRetriever` configured via environment variables.

    Reads:
        - ``HYBRID_ENABLED`` (default: ``"1"``)
        - ``HYBRID_DENSE_WEIGHT`` (default: ``0.7``)
        - ``HYBRID_SPARSE_WEIGHT`` (default: ``0.3``)

    Returns ``None`` when ``HYBRID_ENABLED`` is falsy.
    """
    enabled = (os.getenv("HYBRID_ENABLED", "1") or "1").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        return None
    dw = _parse_float_env("HYBRID_DENSE_WEIGHT", 0.7)
    sw = _parse_float_env("HYBRID_SPARSE_WEIGHT", 0.3)
    kw = _parse_float_env("HYBRID_KEYWORD_WEIGHT", 0.15)
    if dw <= 0.0 and sw <= 0.0:
        return None
    return HybridRetriever(dense_weight=dw, sparse_weight=sw, keyword_weight=kw)


# ═══════════════════════════════════════════════════════════════════════════
# ── Cross-Encoder Reranker ───────────────────────────────────────────────
# ═══════════════════════════════════════════════════════════════════════════

import requests as _requests  # noqa: E402
import logging as _logging    # noqa: E402

_log = _logging.getLogger("minirag.retrieval")


class Reranker:
    """Cross-Encoder re-ranker via SiliconFlow (OpenAI-compatible) API.

    Uses ``POST /v1/rerank`` to score ``(query, document)`` pairs with a
    model like ``BAAI/bge-reranker-v2-m3``.

    Parameters
    ----------
    model : str
        Rerank model name, e.g. ``"BAAI/bge-reranker-v2-m3"``.
    api_key : str
        API key for the rerank provider.
    base_url : str
        Base URL (default: ``https://api.siliconflow.cn/v1``).
    max_chunks_per_doc : int | None
        Max sub-chunks per long document (model default: 1024).
    overlap_tokens : int | None
        Token overlap for sub-chunks (0–80).
    timeout : int
        HTTP timeout in seconds.
    """

    def __init__(
        self,
        model: str = "BAAI/bge-reranker-v2-m3",
        api_key: str = "",
        base_url: str = "https://api.siliconflow.cn/v1",
        max_chunks_per_doc: Optional[int] = None,
        overlap_tokens: Optional[int] = None,
        timeout: int = 30,
    ):
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.max_chunks_per_doc = max_chunks_per_doc
        self.overlap_tokens = overlap_tokens
        self.timeout = timeout

    # ------------------------------------------------------------------
    def rerank(
        self,
        query: str,
        documents: List[str],
        top_n: int = 5,
    ) -> List[Tuple[int, float]]:
        """Re-rank *documents* against *query*.

        Parameters
        ----------
        query : str
            Search query.
        documents : list[str]
            Candidate document texts to re-rank.
        top_n : int
            Max results to return.

        Returns
        -------
        list[tuple[int, float]]
            ``[(original_index, relevance_score), …]`` sorted by score desc.
        """
        if not documents:
            return []

        if not self.api_key:
            _log.warning("Reranker: no api_key configured, skipping")
            # fallback: return first top_n as-is
            return [(i, 1.0) for i in range(min(top_n, len(documents)))]

        url = f"{self.base_url}/rerank"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict = {
            "model": self.model,
            "query": query,
            "documents": documents,
            "top_n": top_n,
            "return_documents": False,
        }
        if self.max_chunks_per_doc is not None:
            payload["max_chunks_per_doc"] = self.max_chunks_per_doc
        if self.overlap_tokens is not None:
            payload["overlap_tokens"] = self.overlap_tokens

        try:
            resp = _requests.post(url, headers=headers, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            _log.error("Reranker API call failed: %s", exc)
            # fallback: return first top_n
            return [(i, 1.0) for i in range(min(top_n, len(documents)))]

        results: List[Tuple[int, float]] = []
        for item in data.get("results", []):
            idx = int(item.get("index", 0))
            score = float(item.get("relevance_score", 0.0))
            if 0 <= idx < len(documents):
                results.append((idx, score))

        results.sort(key=lambda x: x[1], reverse=True)
        return results[:top_n]

    # ------------------------------------------------------------------
    def rerank_hits(
        self,
        query: str,
        hits: List[dict],
        text_key: str = "text",
        top_n: int = 5,
    ) -> List[dict]:
        """Re-rank retrieval hits and attach ``rerank_score``.

        Parameters
        ----------
        query : str
            Search query.
        hits : list[dict]
            Retrieval hits, each with at least *text_key*.
        text_key : str
            Key in each hit dict for the document text.
        top_n : int
            Max results to return.

        Returns
        -------
        list[dict]
            Hits enriched with ``rerank_score``, sorted desc, truncated to *top_n*.
        """
        if not hits:
            return []

        texts = [h.get(text_key, "") for h in hits]
        scores = self.rerank(query, texts, top_n=top_n)

        reranked: List[dict] = []
        for idx, score in scores:
            if 0 <= idx < len(hits):
                h = dict(hits[idx])
                h["rerank_score"] = round(score, 6)
                # When rerank is used, promote its score to the primary "score" field
                h["score"] = round(score, 6)
                reranked.append(h)

        return reranked


# ── factory ──────────────────────────────────────────────────────────────

def create_reranker_from_env() -> Optional[Reranker]:
    """Create a :class:`Reranker` configured via environment variables.

    Reads:
        - ``LOCAL_RAG_RERANK_MODEL`` (default: ``""`` → disabled)
        - ``RAG_RERANK_ENABLED`` (default: ``"1"`` when model is set)
        - API key & base URL from the active embedding provider.

    Returns ``None`` when no rerank model is configured or the feature is disabled.
    """
    model = (os.getenv("LOCAL_RAG_RERANK_MODEL") or "").strip()
    if not model:
        return None
    enabled = (os.getenv("RAG_RERANK_ENABLED", "1") or "1").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        return None

    # Re-use embedding provider credentials (same API key / base)
    provider = os.getenv("RAG_EMBEDDING_PROVIDER") or os.getenv("RAG_CHAT_PROVIDER") or "siliconflow"
    api_key = ""
    base_url = "https://api.siliconflow.cn/v1"

    # Try provider-specific env vars first
    if provider == "siliconflow":
        api_key = os.getenv("SILICONFLOW_API_KEY", "")
        base_url = os.getenv("SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1")
    elif provider == "openai":
        api_key = os.getenv("OPENAI_API_KEY", "")
        base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    else:
        api_key = os.getenv("OPENAI_API_KEY", "") or os.getenv("SILICONFLOW_API_KEY", "")

    if not api_key:
        _log.warning("Reranker: no API key found for provider '%s'", provider)
        return None

    return Reranker(model=model, api_key=api_key, base_url=base_url)
