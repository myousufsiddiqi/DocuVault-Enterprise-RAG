import asyncio
import json
import logging
import time
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID
from fastapi import HTTPException, status
from groq import AsyncGroq
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.redis_client import get_redis_client
from app.schemas.search import AskResponse, ChunkSearchResult, SearchMode
from app.services.embedding_service import embedding_service
from app.services.rag_service import _cosine_similarity, rag_service

logger = logging.getLogger("docuvault.qa")

_MAX_CONTEXT_CHARS = 4500


class QAService:
    """
    Grounded Document Q&A Service (Track B — Retrieval + Generation).
    Retrieves only the Top-K cited chunks via Hybrid RAG + FlashRank, then synthesizes
    a concise, strictly grounded answer using Groq LPU with Redis semantic caching.
    """

    def __init__(self) -> None:
        self._client: Optional[AsyncGroq] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def _get_client(self) -> Optional[AsyncGroq]:
        if not settings.GROQ_API_KEY:
            return None
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        if self._client is None or self._loop is not current_loop:
            self._loop = current_loop
            self._client = AsyncGroq(api_key=settings.GROQ_API_KEY)
        return self._client

    def _check_qa_cache_sync(
        self, cache_scope: str, query_embedding: List[float]
    ) -> Optional[Dict[str, Any]]:
        try:
            client = get_redis_client(decode_responses=True)
            for raw_entry in client.lrange(cache_scope, 0, 24):
                entry = json.loads(raw_entry)
                if _cosine_similarity(query_embedding, entry.get("embedding", [])) >= settings.SEMANTIC_CACHE_THRESHOLD:
                    return entry.get("response")
        except Exception as exc:
            logger.debug("QA semantic cache lookup skipped: %s", exc)
        return None

    def _store_qa_cache_sync(
        self, cache_scope: str, query_embedding: List[float], response_dict: Dict[str, Any]
    ) -> None:
        try:
            client = get_redis_client(decode_responses=True)
            payload = json.dumps({"embedding": query_embedding, "response": response_dict})
            client.lpush(cache_scope, payload)
            client.ltrim(cache_scope, 0, 24)
            client.expire(cache_scope, settings.SEMANTIC_CACHE_TTL_SECONDS)
        except Exception as exc:
            logger.debug("QA semantic cache write skipped: %s", exc)

    @staticmethod
    def _normalize_text(text: str) -> str:
        return (
            text.strip()
            .replace("\u202f", " ")
            .replace("\u00a0", " ")
            .replace("\u2011", "-")
        )

    @staticmethod
    def _build_context(chunks: List[ChunkSearchResult]) -> str:
        """Builds a compact, citation-tagged context window bounded to _MAX_CONTEXT_CHARS."""
        parts: List[str] = []
        total_len = 0
        for ch in chunks:
            block = f"[Page {ch.page_number} | Chunk {ch.chunk_index}]\n{ch.content.strip()}"
            if total_len + len(block) + 2 > _MAX_CONTEXT_CHARS and parts:
                break
            parts.append(block)
            total_len += len(block) + 2
        return "\n\n".join(parts)

    async def _rewrite_query(
        self, client: AsyncGroq, question: str, model_to_use: str
    ) -> Tuple[str, int, int]:
        """
        Stage 1 (AI Query Understanding):
        Sends the raw user question to Groq AI first to fix spelling/grammar errors,
        interpret intent/context, and produce a clean search query for Track B Hybrid RAG.
        Falls back cleanly to the original question on any transient failure.
        """
        try:
            completion = await client.chat.completions.create(
                model=model_to_use,
                temperature=0.0,
                max_tokens=256,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You are a query understanding and rewriting assistant for an enterprise document RAG search engine. "
                            "The user's input may contain spelling mistakes, grammar errors, typos, slang, or abbreviations. "
                            "Understand the user's true intent and rewrite it as one concise, grammatically correct, "
                            "keyword-rich search query to retrieve the exact relevant passages from a document. "
                            "Output ONLY the rewritten query in plain text with no quotes, bullet points, or explanations."
                        ),
                    },
                    {
                        "role": "user",
                        "content": question,
                    },
                ],
            )
            usage = getattr(completion, "usage", None)
            p_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
            c_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
            rewritten = self._normalize_text(completion.choices[0].message.content or "").strip("\"'`")
            if rewritten:
                return rewritten, p_tokens, c_tokens
            return question.strip(), p_tokens, c_tokens
        except Exception as exc:
            logger.warning("AI query rewrite failed; falling back to raw question: %s", exc)
            return question.strip(), 0, 0

    async def ask_question(
        self,
        db: AsyncSession,
        question: str,
        tenant_id: Optional[UUID] = None,
        mode: SearchMode = SearchMode.HYBRID,
        document_id: Optional[UUID] = None,
        top_k: int = 4,
        rerank: bool = True,
        use_semantic_cache: bool = True,
    ) -> AskResponse:
        """
        Executes AI-Guided Grounded RAG Q&A:
        1. Checks Redis semantic QA cache (>= 0.95 cosine similarity) -> 0 Groq tokens on hit.
        2. Sends the raw user question to Groq AI to fix spelling/grammar and understand intent.
        3. Runs Track B Hybrid RAG + FlashRank using the AI-understood query to retrieve Top-K cited chunks.
        4. Synthesizes a strictly grounded answer via Groq with [Page X] citations.
        """
        start_total = time.perf_counter()
        active_tenant = tenant_id or UUID(settings.DEFAULT_TENANT_ID)
        cache_scope = (
            f"qa_cache:{active_tenant}:{mode.value}:{document_id or 'all'}:{top_k}:{int(rerank)}"
        )

        query_embedding: Optional[List[float]] = None
        if use_semantic_cache:
            query_embedding = await embedding_service.generate_query_embedding(question)
            cached = await asyncio.to_thread(self._check_qa_cache_sync, cache_scope, query_embedding)
            if cached:
                cached["cache_hit"] = True
                cached["question"] = question
                cached["prompt_tokens"] = 0
                cached["completion_tokens"] = 0
                cached["generation_time_ms"] = 0.0
                cached["total_time_ms"] = round((time.perf_counter() - start_total) * 1000.0, 2)
                return AskResponse(**cached)

        client = self._get_client()
        if client is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="GROQ_API_KEY is not configured for grounded Q&A.",
            )

        model_to_use = settings.GROQ_EXTRACTION_MODEL

        # Stage 1: AI Query Understanding & Spelling/Grammar Normalization
        rewrite_start = time.perf_counter()
        rewritten_query, rewrite_p_tokens, rewrite_c_tokens = await self._rewrite_query(
            client=client, question=question, model_to_use=model_to_use
        )
        rewrite_ms = (time.perf_counter() - rewrite_start) * 1000.0

        # Check semantic cache again against the clean AI-understood query (catches typo variants)
        rewritten_embedding: Optional[List[float]] = None
        if use_semantic_cache and rewritten_query.lower() != question.strip().lower():
            rewritten_embedding = await embedding_service.generate_query_embedding(rewritten_query)
            cached_clean = await asyncio.to_thread(
                self._check_qa_cache_sync, cache_scope, rewritten_embedding
            )
            if cached_clean:
                cached_clean["cache_hit"] = True
                cached_clean["question"] = question
                cached_clean["rewritten_query"] = rewritten_query
                cached_clean["prompt_tokens"] = rewrite_p_tokens
                cached_clean["completion_tokens"] = rewrite_c_tokens
                cached_clean["generation_time_ms"] = round(rewrite_ms, 2)
                cached_clean["total_time_ms"] = round((time.perf_counter() - start_total) * 1000.0, 2)
                return AskResponse(**cached_clean)

        # Stage 2: Retrieve top cited chunks via Track B Hybrid RAG using the AI-understood query
        search_resp = await rag_service.execute_search(
            db=db,
            query=rewritten_query,
            tenant_id=active_tenant,
            mode=mode,
            document_id=document_id,
            top_k=top_k,
            rerank=rerank,
            use_semantic_cache=use_semantic_cache,
        )

        # Short-circuit without calling answer synthesis if no chunks matched
        if not search_resp.results:
            return AskResponse(
                question=question,
                rewritten_query=rewritten_query,
                answer="No relevant passages were found in the indexed document(s) to answer this question.",
                grounded=False,
                cache_hit=False,
                model_used=model_to_use,
                prompt_tokens=rewrite_p_tokens,
                completion_tokens=rewrite_c_tokens,
                generation_time_ms=round(rewrite_ms, 2),
                total_time_ms=round((time.perf_counter() - start_total) * 1000.0, 2),
                sources=[],
                search_telemetry=search_resp.telemetry,
            )

        context_text = self._build_context(search_resp.results)
        question_prompt = (
            f"User Question: {question}\nInterpreted Question: {rewritten_query}"
            if rewritten_query.lower() != question.strip().lower()
            else f"Question: {question}"
        )

        # Stage 3: Grounded AI Answer Synthesis
        gen_start = time.perf_counter()
        completion = await client.chat.completions.create(
            model=model_to_use,
            temperature=0.0,
            max_tokens=512,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are DocuVault AI, a strict enterprise document analyst. "
                        "Answer the user's question using ONLY the provided document excerpts. "
                        "Always cite exact page numbers in brackets like [Page 2]. "
                        "If the excerpts do not contain enough information, state clearly that the document does not specify it. "
                        "Answer in 1 to 3 concise sentences unless the user explicitly asks for a full list or detailed breakdown. "
                        "Respond in crisp plain text (no Markdown bold/asterisks), be accurate, and never invent facts."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Document Excerpts:\n{context_text}\n\n{question_prompt}",
                },
            ],
        )
        gen_ms = round(rewrite_ms + (time.perf_counter() - gen_start) * 1000.0, 2)

        answer_text = self._normalize_text(completion.choices[0].message.content or "")
        usage = getattr(completion, "usage", None)
        answer_p_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        answer_c_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        prompt_tokens = rewrite_p_tokens + answer_p_tokens
        completion_tokens = rewrite_c_tokens + answer_c_tokens

        response = AskResponse(
            question=question,
            rewritten_query=rewritten_query,
            answer=answer_text,
            grounded=True,
            cache_hit=False,
            model_used=model_to_use,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            generation_time_ms=gen_ms,
            total_time_ms=round((time.perf_counter() - start_total) * 1000.0, 2),
            sources=search_resp.results,
            search_telemetry=search_resp.telemetry,
        )

        if use_semantic_cache and answer_text:
            response_payload = response.model_dump(mode="json")
            if query_embedding is not None:
                await asyncio.to_thread(
                    self._store_qa_cache_sync, cache_scope, query_embedding, response_payload
                )
            if rewritten_embedding is not None:
                await asyncio.to_thread(
                    self._store_qa_cache_sync, cache_scope, rewritten_embedding, response_payload
                )

        logger.info(
            "Grounded Q&A answered in %.1f ms (rewrite+gen %.1f ms, %d in / %d out tokens, query=%r -> %r).",
            response.total_time_ms,
            gen_ms,
            prompt_tokens,
            completion_tokens,
            question,
            rewritten_query,
        )
        return response


qa_service = QAService()
