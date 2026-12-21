"""
Qdrant Vector Storage for MiniRAG.

Uses Qdrant's REST API (default: http://localhost:6333).

Configuration via ``vector_db_storage_cls_kwargs``:

    {
        "host": "localhost",
        "port": 6333,
        "api_key": null,
        "use_https": false,
        "prefer_grpc": false,
        "collection_settings": {
            "hnsw:m": 16,
            "hnsw:ef_construct": 128,
            "hnsw:ef": 128,
            "optimizers:default_segment_number": 2
        }
    }
"""

import asyncio
import os
from dataclasses import dataclass
from typing import Union

import numpy as np

from minirag.base import BaseVectorStorage
from minirag.utils import logger
from minirag.utils import merge_tuples  # noqa: F401


@dataclass
class QdrantVectorDBStorage(BaseVectorStorage):
    """Qdrant vector storage — high-performance ANN index with HNSW."""

    cosine_better_than_threshold: float = float(
        os.getenv("COSINE_THRESHOLD", "0.2")
    )

    def __post_init__(self):
        try:
            from qdrant_client import QdrantClient, models
            self._qdrant_models = models
        except ImportError:
            logger.error(
                "Qdrant client not installed. Run: pip install qdrant-client"
            )
            raise

        config = self.global_config.get("vector_db_storage_cls_kwargs", {})
        self.cosine_better_than_threshold = config.get(
            "cosine_better_than_threshold", self.cosine_better_than_threshold
        )

        # ── connection ───────────────────────────────────────────────
        local_path = config.get("local_path") or None  # e.g. "./qdrant_data" or ":memory:"
        host = config.get("host") or None
        port = int(config.get("port", 6333))
        api_key = config.get("api_key") or None
        use_https = bool(config.get("use_https", False))
        prefer_grpc = bool(config.get("prefer_grpc", False))

        if local_path:
            # Local / in-memory mode (no server needed)
            kwargs = {"path": local_path} if local_path != ":memory:" else {"location": ":memory:"}
            self._client = QdrantClient(**kwargs)
            logger.info("Qdrant local mode: %s", local_path)
        elif host:
            self._client = QdrantClient(
                host=host,
                port=port,
                api_key=api_key,
                https=use_https,
                prefer_grpc=prefer_grpc,
            )
        else:
            # Fallback to in-memory
            self._client = QdrantClient(location=":memory:")
            logger.info("Qdrant: using in-memory mode (no host or path configured)")

        # ── collection settings (HNSW defaults) ──────────────────────
        user_settings = config.get("collection_settings", {})
        hnsw_m = int(user_settings.get("hnsw:m", 16))
        hnsw_ef_construct = int(user_settings.get("hnsw:ef_construct", 128))
        hnsw_ef = int(user_settings.get("hnsw:ef", 128))

        self._collection_name = self.namespace
        self._vector_size = self.embedding_func.embedding_dim

        # Create or verify collection
        collections = self._client.get_collections()
        existing_names = {c.name for c in collections.collections}

        if self._collection_name not in existing_names:
            self._client.create_collection(
                collection_name=self._collection_name,
                vectors_config=self._qdrant_models.VectorParams(
                    size=self._vector_size,
                    distance=self._qdrant_models.Distance.COSINE,
                    hnsw_config=self._qdrant_models.HnswConfigDiff(
                        m=hnsw_m,
                        ef_construct=hnsw_ef_construct,
                    ),
                ),
                optimizers_config=self._qdrant_models.OptimizersConfigDiff(
                    default_segment_number=int(
                        user_settings.get("optimizers:default_segment_number", 2)
                    )
                ),
            )
            logger.info(
                "Created Qdrant collection '%s' dim=%d HNSW(m=%d,ef_construct=%d)",
                self._collection_name,
                self._vector_size,
                hnsw_m,
                hnsw_ef_construct,
            )
        else:
            # Update HNSW ef search param on existing collection
            try:
                self._client.update_collection(
                    collection_name=self._collection_name,
                    hnsw_config=self._qdrant_models.HnswConfigDiff(ef=hnsw_ef),
                )
            except Exception:
                pass

        self._max_batch_size = self.global_config.get(
            "embedding_batch_num", 32
        )

    # ── upsert ───────────────────────────────────────────────────────
    async def upsert(self, data: dict[str, dict]):
        if not data:
            logger.warning("Empty data provided to vector DB")
            return []

        try:
            ids = list(data.keys())
            documents = [v["content"] for v in data.values()]

            # Generate embeddings in batches
            batches = [
                documents[i : i + self._max_batch_size]
                for i in range(0, len(documents), self._max_batch_size)
            ]
            embedding_tasks = [self.embedding_func(batch) for batch in batches]
            embeddings_list = await asyncio.gather(*embedding_tasks)
            embeddings = np.concatenate(embeddings_list)

            # Build Qdrant points
            points = []
            for i, key in enumerate(ids):
                payload = {
                    k: v
                    for k, v in data[key].items()
                    if k != "content"
                }
                payload["content"] = data[key].get("content", "")
                points.append(
                    self._qdrant_models.PointStruct(
                        id=self._make_point_id(key),
                        vector=embeddings[i].tolist(),
                        payload=payload,
                    )
                )

            # Upsert in sub-batches (Qdrant recommends ≤ 64 MB per request)
            sub_batch = 64
            for i in range(0, len(points), sub_batch):
                self._client.upsert(
                    collection_name=self._collection_name,
                    points=points[i : i + sub_batch],
                    wait=True,
                )

            logger.info(
                "Upserted %d vectors into Qdrant collection '%s'",
                len(points),
                self._collection_name,
            )
            return ids

        except Exception as e:
            logger.error("Error during Qdrant upsert: %s", str(e))
            raise

    # ── query ────────────────────────────────────────────────────────
    async def query(self, query: str, top_k: int = 5) -> Union[dict, list[dict]]:
        try:
            embedding = await self.embedding_func([query])
            query_vector = embedding[0].tolist()

            results = self._client.search(
                collection_name=self._collection_name,
                query_vector=query_vector,
                limit=top_k,
                score_threshold=self.cosine_better_than_threshold,
                with_payload=True,
            )

            return [
                {
                    "id": self._reverse_point_id(point.id),
                    "distance": point.score,
                    **point.payload,
                }
                for point in results
            ]

        except Exception as e:
            logger.error("Error during Qdrant query: %s", str(e))
            raise

    # ── delete ───────────────────────────────────────────────────────
    async def delete(self, ids: list[str]):
        try:
            point_ids = [self._make_point_id(i) for i in ids]
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=self._qdrant_models.PointIdsList(
                    points=point_ids
                ),
                wait=True,
            )
            logger.info(
                "Deleted %d vectors from Qdrant collection '%s'",
                len(ids),
                self._collection_name,
            )
        except Exception as e:
            logger.error("Error during Qdrant delete: %s", str(e))
            raise

    # ── id mapping (Qdrant requires UUID or positive int) ────────────
    @staticmethod
    def _make_point_id(chunk_key: str) -> str:
        """Convert arbitrary string id to UUID.
        Qdrant accepts UUID strings directly.
        """
        import uuid
        import hashlib

        digest = hashlib.md5(chunk_key.encode("utf-8")).digest()
        return str(uuid.UUID(bytes=digest))

    @staticmethod
    def _reverse_point_id(point_id: str) -> str:
        """Point ids are mapped back to original keys via payload, so this
        returns the id as-is for display purposes."""
        return point_id

    async def index_done_callback(self):
        # Qdrant handles persistence and indexing automatically
        pass

    async def query_done_callback(self):
        pass
