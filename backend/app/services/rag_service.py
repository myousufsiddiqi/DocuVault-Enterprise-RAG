import asyncio
import json
import logging
import math
import re
import time
from typing import Any, Dict, List, Optional
from uuid import UUID
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.redis_client import get_redis_client
from app.database import set_session_tenant
from app.schemas.search import ChunkSearchResult, SearchMode, SearchResponse, SearchTelemetry
from app.services.embedding_service import embedding_service
from app.services.reranker_service import reranker_service

logger = logging.getLogger("docuvault.rag")

# Standard English stopword set aligned with PostgreSQL's 'english' FTS dictionary
_ENGLISH_STOPWORDS = frozenset({
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and",
    "any", "are", "as", "at", "be", "because", "been", "before", "being", "below",
    "between", "both", "but", "by", "can", "did", "do", "does", "doing", "don",
    "down", "during", "each", "few", "for", "from", "further", "had", "has", "have",
    "having", "he", "her", "here", "hers", "herself", "him", "himself", "his", "how",
    "i", "if", "in", "into", "is", "it", "its", "itself", "just", "me", "more",
    "most", "my", "myself", "no", "nor", "not", "now", "of", "off", "on", "once",
    "only", "or", "other", "our", "ours", "ourselves", "out", "over", "own", "s",
    "same", "she", "should", "so", "some", "such", "t", "than", "that", "the",
    "their", "theirs", "them", "themselves", "then", "there", "these", "they",
    "this", "those", "through", "to", "too", "under", "until", "up", "very", "was",
    "we", "were", "what", "when", "where", "which", "while", "who", "whom", "why",
    "will", "with", "you", "your", "yours", "yourself", "yourselves",
})


def is_lexically_meaningful(query: str) -> bool:
    """
    Returns True if the query contains at least one alphanumeric token that is
    not an English stopword (prevents empty PostgreSQL websearch_to_tsquery queries).
    """
    tokens = re.findall(r"[a-zA-Z0-9]+", query.lower())
    return any(tok not in _ENGLISH_STOPWORDS for tok in tokens)


def _cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    """Computes cosine similarity between two equal-length dense vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class RAGService:
    """
    Track B: Enterprise Hybrid RAG Engine.
    Executes Redis semantic caching (>0.95 similarity), dense pgvector Cosine similarity,
    sparse PostgreSQL Full-Text Search, Reciprocal Rank Fusion (RRF k=60),
    and local FlashRank Cross-Encoder reranking with strict tenant isolation.
    """

    def _check_semantic_cache_sync(
        self,
        cache_scope: str,
        query_embedding: List[float],
    ) -> Optional[Dict[str, Any]]:
        try:
            client = get_redis_client(decode_responses=True)
            entries = client.lrange(cache_scope, 0, 24)
            for raw_entry in entries:
                entry = json.loads(raw_entry)
                sim = _cosine_similarity(query_embedding, entry.get("embedding", []))
                if sim >= settings.SEMANTIC_CACHE_THRESHOLD:
                    return entry.get("response")
        except Exception as exc:
            logger.debug("Semantic cache lookup skipped: %s", exc)
        return None

    def _store_semantic_cache_sync(
        self,
        cache_scope: str,
        query_embedding: List[float],
        response_dict: Dict[str, Any],
    ) -> None:
        try:
            client = get_redis_client(decode_responses=True)
            payload = json.dumps({"embedding": query_embedding, "response": response_dict})
            client.lpush(cache_scope, payload)
            client.ltrim(cache_scope, 0, 24)
            client.expire(cache_scope, settings.SEMANTIC_CACHE_TTL_SECONDS)
        except Exception as exc:
            logger.debug("Semantic cache write skipped: %s", exc)

    async def execute_search(
        self,
        db: AsyncSession,
        query: str,
        tenant_id: Optional[UUID] = None,
        mode: SearchMode = SearchMode.HYBRID,
        document_id: Optional[UUID] = None,
        top_k: int = 5,
        rerank: bool = True,
        use_semantic_cache: bool = True,
    ) -> SearchResponse:
        """
        Executes multi-stage hybrid search with tenant isolation, semantic caching,
        and live telemetry timing.
        """
        start_total = time.perf_counter()
        telemetry = SearchTelemetry()
        active_tenant = tenant_id or UUID(settings.DEFAULT_TENANT_ID)

        # Enforce Row-Level Security tenant variable on the transaction
        await set_session_tenant(db, active_tenant)

        cache_scope = (
            f"semantic_cache:{active_tenant}:{mode.value}:{document_id or 'all'}:{top_k}:{int(rerank)}"
        )

        # Precompute query embedding if needed for semantic cache or dense search
        query_embedding: Optional[List[float]] = None
        if use_semantic_cache or mode in (SearchMode.HYBRID, SearchMode.VECTOR):
            query_embedding = await embedding_service.generate_query_embedding(query)

        # ---------------------------------------------------------
        # STAGE 0: Redis Semantic Cache (>0.95 Cosine Similarity)
        # ---------------------------------------------------------
        if use_semantic_cache and query_embedding is not None:
            cached = await asyncio.to_thread(
                self._check_semantic_cache_sync, cache_scope, query_embedding
            )
            if cached:
                cached["cache_hit"] = True
                cached["query"] = query
                cached["telemetry"]["total_time_ms"] = round(
                    (time.perf_counter() - start_total) * 1000.0, 2
                )
                return SearchResponse(**cached)

        vector_results: List[Dict[str, Any]] = []
        keyword_results: List[Dict[str, Any]] = []

        filter_clauses = ["c.tenant_id = :tenant_id"]
        query_params: Dict[str, Any] = {
            "limit": top_k * 4,
            "tenant_id": str(active_tenant),
        }
        if document_id:
            filter_clauses.append("c.document_id = :doc_id")
            query_params["doc_id"] = str(document_id)

        where_filter = " AND ".join(filter_clauses)

        # ---------------------------------------------------------
        # STAGE 1: Dense Vector Search (pgvector Cosine Sim <=> HNSW)
        # ---------------------------------------------------------
        if mode in (SearchMode.HYBRID, SearchMode.VECTOR) and query_embedding is not None:
            start_dense = time.perf_counter()
            query_params["query_vector"] = str(query_embedding)

            vector_sql = f"""
                SELECT
                    c.id,
                    c.document_id,
                    d.filename,
                    c.page_number,
                    c.chunk_index,
                    c.content,
                    1 - (c.embedding <=> CAST(:query_vector AS vector)) AS vector_score
                FROM document_chunks c
                JOIN documents d ON c.document_id = d.id
                WHERE c.embedding IS NOT NULL AND {where_filter}
                ORDER BY c.embedding <=> CAST(:query_vector AS vector) ASC
                LIMIT :limit;
            """
            result = await db.execute(text(vector_sql), query_params)
            vector_results = [dict(row._mapping) for row in result.fetchall()]
            telemetry.dense_time_ms = (time.perf_counter() - start_dense) * 1000.0

        # ---------------------------------------------------------
        # STAGE 2: Sparse Keyword Search (PostgreSQL TSVECTOR + GIN)
        # ---------------------------------------------------------
        lexically_meaningful = is_lexically_meaningful(query)
        if mode in (SearchMode.HYBRID, SearchMode.KEYWORD) and lexically_meaningful:
            start_sparse = time.perf_counter()
            keyword_sql = f"""
                SELECT
                    c.id,
                    c.document_id,
                    d.filename,
                    c.page_number,
                    c.chunk_index,
                    c.content,
                    ts_rank_cd(c.tsv_content, websearch_to_tsquery('english', :search_query)) AS keyword_score
                FROM document_chunks c
                JOIN documents d ON c.document_id = d.id
                WHERE c.tsv_content @@ websearch_to_tsquery('english', :search_query) AND {where_filter}
                ORDER BY keyword_score DESC
                LIMIT :limit;
            """
            sparse_params = {**query_params, "search_query": query}
            result = await db.execute(text(keyword_sql), sparse_params)
            keyword_results = [dict(row._mapping) for row in result.fetchall()]
            telemetry.sparse_time_ms = (time.perf_counter() - start_sparse) * 1000.0
        elif mode in (SearchMode.HYBRID, SearchMode.KEYWORD) and not lexically_meaningful:
            logger.debug(
                "Query '%s' has no lexically meaningful non-stopword tokens; skipping Stage 2 (FTS) and Stage 3 (RRF).",
                query,
            )

        # ---------------------------------------------------------
        # STAGE 3: Reciprocal Rank Fusion (RRF k=60)
        # ---------------------------------------------------------
        if mode == SearchMode.HYBRID and lexically_meaningful:
            start_rrf = time.perf_counter()
            k_constant = 60.0
            fused_candidates: Dict[UUID, Dict[str, Any]] = {}

            for rank_idx, item in enumerate(vector_results):
                cid = item["id"]
                item["vector_rank"] = rank_idx + 1
                item["rrf_score"] = 1.0 / (k_constant + rank_idx + 1)
                fused_candidates[cid] = item

            for rank_idx, item in enumerate(keyword_results):
                cid = item["id"]
                item["keyword_rank"] = rank_idx + 1
                rrf_contrib = 1.0 / (k_constant + rank_idx + 1)
                if cid in fused_candidates:
                    fused_candidates[cid]["keyword_score"] = item["keyword_score"]
                    fused_candidates[cid]["rrf_score"] += rrf_contrib
                else:
                    item["rrf_score"] = rrf_contrib
                    fused_candidates[cid] = item

            candidate_list = sorted(
                fused_candidates.values(), key=lambda x: x.get("rrf_score", 0.0), reverse=True
            )
            telemetry.rrf_time_ms = (time.perf_counter() - start_rrf) * 1000.0
        elif mode in (SearchMode.HYBRID, SearchMode.VECTOR):
            candidate_list = vector_results
        else:
            candidate_list = keyword_results

        # ---------------------------------------------------------
        # STAGE 4: Local FlashRank Cross-Encoder Reranking
        # ---------------------------------------------------------
        rerank_applied = False
        final_list = candidate_list

        if rerank and candidate_list:
            start_rerank = time.perf_counter()
            rerank_candidates = candidate_list[: top_k * 3]
            try:
                reranked_output = await reranker_service.rerank(query, rerank_candidates, top_k=top_k)

                final_list = []
                for item in reranked_output:
                    meta = item["meta"]
                    meta["rerank_score"] = round(float(item["score"]), 4)
                    final_list.append(meta)

                # Filter out near-zero relevance filler chunks (e.g., Rerank: 0.000)
                # while always preserving at least the top #1 candidate if any existed.
                if final_list:
                    relevant = [m for m in final_list if m["rerank_score"] >= 0.01]
                    final_list = relevant if relevant else final_list[:1]

                rerank_applied = True
            except Exception:
                logger.warning(
                    "FlashRank cross-encoder reranking failed; falling back to pre-rerank candidate order.",
                    exc_info=True,
                )
                rerank_applied = False
                final_list = rerank_candidates[:top_k]
            telemetry.rerank_time_ms = (time.perf_counter() - start_rerank) * 1000.0
        else:
            final_list = candidate_list[:top_k]

        telemetry.total_time_ms = (time.perf_counter() - start_total) * 1000.0

        search_results: List[ChunkSearchResult] = []
        for idx, item in enumerate(final_list):
            search_results.append(
                ChunkSearchResult(
                    chunk_id=item["id"],
                    document_id=item["document_id"],
                    filename=item["filename"],
                    page_number=item["page_number"],
                    chunk_index=item["chunk_index"],
                    content=item["content"],
                    vector_score=(
                        round(float(item["vector_score"]), 4)
                        if item.get("vector_score") is not None
                        else None
                    ),
                    keyword_score=(
                        round(float(item["keyword_score"]), 4)
                        if item.get("keyword_score") is not None
                        else None
                    ),
                    rrf_score=(
                        round(float(item["rrf_score"]), 5)
                        if item.get("rrf_score") is not None
                        else None
                    ),
                    rerank_score=item.get("rerank_score"),
                    final_rank=idx + 1,
                )
            )

        response = SearchResponse(
            query=query,
            mode=mode,
            rerank_applied=rerank_applied,
            cache_hit=False,
            total_candidates_retrieved=len(candidate_list),
            results=search_results,
            telemetry=telemetry,
        )

        # Populate semantic cache asynchronously if enabled and results were found
        if use_semantic_cache and query_embedding is not None and search_results:
            await asyncio.to_thread(
                self._store_semantic_cache_sync,
                cache_scope,
                query_embedding,
                response.model_dump(mode="json"),
            )

        return response


rag_service = RAGService()
