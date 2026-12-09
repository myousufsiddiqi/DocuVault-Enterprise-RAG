import asyncio
import logging
import os
import tempfile
import threading
from typing import Any, Dict, List, Optional
from flashrank import Ranker, RerankRequest

from app.core.config import settings

logger = logging.getLogger("docuvault.reranker")


class RerankerService:
    """
    100% Free Local Cross-Encoder Reranker Service.
    Powered by FlashRank running locally on CPU in ~15ms.
    Evaluates (query, text) pairs via cross-attention for high-precision re-scoring.
    Zero API keys, zero internet calls, zero rate limits.
    """

    def __init__(self) -> None:
        self._ranker: Optional[Ranker] = None
        self._lock = threading.Lock()

    def _get_ranker(self) -> Ranker:
        """Lazy thread-safe initialization of the FlashRank Cross-Encoder model via double-checked locking."""
        if self._ranker is None:
            with self._lock:
                if self._ranker is None:
                    cache_dir = os.path.join(tempfile.gettempdir(), "flashrank_cache")
                    logger.info(
                        "Initializing local FlashRank model: %s (cache_dir=%s)",
                        settings.RERANK_MODEL,
                        cache_dir,
                    )
                    self._ranker = Ranker(model_name=settings.RERANK_MODEL, cache_dir=cache_dir)
        return self._ranker

    def _rerank_sync(self, query: str, passages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Synchronous reranking worker executed in a background thread.
        Each passage dict contains: {"id": str, "text": str, "meta": dict}.
        """
        ranker = self._get_ranker()
        rerank_req = RerankRequest(query=query, passages=passages)
        results = ranker.rerank(rerank_req)
        return results

    async def rerank(
        self, query: str, candidates: List[Dict[str, Any]], top_k: int = 5
    ) -> List[Dict[str, Any]]:
        """
        Asynchronously reranks a list of candidate chunks.

        Args:
            query: The search query string.
            candidates: List of candidate chunk dicts (must contain 'id' and 'content').
            top_k: Number of top-ranked items to return.

        Returns:
            List of reranked candidate dicts with added 'score' field.
        """
        if not candidates:
            return []

        passages = [
            {
                "id": str(c["id"]),
                "text": c["content"],
                "meta": c,
            }
            for c in candidates
        ]

        reranked_results = await asyncio.to_thread(self._rerank_sync, query, passages)
        return reranked_results[:top_k]


reranker_service = RerankerService()
