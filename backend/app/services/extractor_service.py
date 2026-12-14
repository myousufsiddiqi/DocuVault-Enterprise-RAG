import asyncio
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from fastapi import HTTPException, status
import instructor
from groq import AsyncGroq

from app.core.config import settings
from app.schemas.extraction import InvoiceExtractionSchema

logger = logging.getLogger("docuvault.extractor")

_PAGE_BOILERPLATE_RE = re.compile(r"^\s*page\s+\d+(\s*(of|/)\s*\d+)?\s*$", re.IGNORECASE)


def compress_and_clean_document_text(raw_text: str, max_chars: int = 6000) -> str:
    """
    Minimizes LLM prompt token consumption without dropping factual data:
    1. Normalizes horizontal whitespace and collapses decorative ASCII borders.
    2. Strips standalone 'Page X of Y' boilerplate lines.
    3. Deduplicates repeated multi-page running headers/footers (non-numeric lines).
    4. Bounds oversized documents to max_chars while prioritizing header + numeric lines.
    """
    if not raw_text:
        return ""

    cleaned = re.sub(r"[ \t]+", " ", raw_text)
    cleaned = re.sub(r"[-=_*]{4,}", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)

    lines: List[str] = []
    seen_non_numeric = set()
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line or _PAGE_BOILERPLATE_RE.match(line):
            continue
        # Deduplicate repeated running headers/footers that contain no digits
        if not any(ch.isdigit() for ch in line):
            key = line.lower()
            if key in seen_non_numeric:
                continue
            seen_non_numeric.add(key)
        lines.append(line)

    full_text = "\n".join(lines)
    if len(full_text) <= max_chars:
        return full_text

    financial_markers = {
        "invoice", "total", "subtotal", "tax", "vat", "due", "balance", "amount",
        "price", "rate", "qty", "quantity", "item", "discount", "date", "$", "eur", "usd",
    }

    selected_lines = list(lines[:10])
    current_len = sum(len(line) + 1 for line in selected_lines)

    scored_rest = []
    for idx, line in enumerate(lines[10:], start=10):
        lower = line.lower()
        score = sum(1 for m in financial_markers if m in lower)
        if any(char.isdigit() for char in line):
            score += 2
        scored_rest.append((score, idx, line))

    # Pick highest-signal lines within budget, then restore original document order
    chosen: List[Tuple[int, str]] = []
    for _, idx, line in sorted(scored_rest, key=lambda x: x[0], reverse=True):
        if current_len + len(line) + 1 > max_chars:
            break
        chosen.append((idx, line))
        current_len += len(line) + 1

    chosen.sort(key=lambda x: x[0])
    selected_lines.extend(line for _, line in chosen)
    return "\n".join(selected_lines)


def minify_json_string(raw_json: str) -> str:
    """Removes structural whitespace to minimize reflection prompt tokens."""
    try:
        parsed = json.loads(raw_json)
        return json.dumps(parsed, separators=(",", ":"))
    except Exception:
        return re.sub(r"\s+", " ", raw_json).strip()


def _extract_usage_tokens(completion: Any) -> Tuple[int, int]:
    """Reads exact prompt and completion token counts from Groq's completion.usage object."""
    usage = getattr(completion, "usage", None)
    if usage is None:
        return 0, 0
    return int(getattr(usage, "prompt_tokens", 0) or 0), int(getattr(usage, "completion_tokens", 0) or 0)


class ExtractorService:
    """
    Enterprise Structured Document Extraction Service (Track A).
    Uses token-minimal single-pass extraction via Groq + Instructor with zero-token local
    arithmetic auditing and at most 1 targeted reflection retry when real figures mismatch.
    Never returns pre-defined or hardcoded mock invoice data.
    """

    def __init__(self) -> None:
        self._client: Optional[AsyncGroq] = None
        self._instructor_client: Optional[Any] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def _get_client(self) -> Optional[Any]:
        """Initializes patched AsyncGroq client tied to the active running asyncio event loop."""
        if not settings.GROQ_API_KEY:
            return None

        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        if self._instructor_client is None or self._loop is not current_loop:
            self._loop = current_loop
            self._client = AsyncGroq(api_key=settings.GROQ_API_KEY)
            self._instructor_client = instructor.from_groq(self._client, mode=instructor.Mode.JSON)

        return self._instructor_client

    async def _invoke_groq(
        self,
        client: Any,
        model: str,
        messages: List[Dict[str, str]],
    ) -> Tuple[InvoiceExtractionSchema, int, int, str]:
        """Executes one token-capped Groq call with automatic model-not-found / 429 handling."""
        model_to_use = model
        for backoff_step in range(2):
            try:
                extraction, completion = await client.chat.completions.create_with_completion(
                    model=model_to_use,
                    response_model=InvoiceExtractionSchema,
                    messages=messages,
                    temperature=0.0,
                    max_tokens=1500,
                    max_retries=1,
                )
                p_tok, c_tok = _extract_usage_tokens(completion)
                return extraction, p_tok, c_tok, model_to_use
            except Exception as exc:
                err_str = str(exc).lower()
                if ("model_not_found" in err_str or "does not exist" in err_str) and model_to_use != "openai/gpt-oss-120b":
                    logger.warning("Model '%s' unavailable; switching to 'openai/gpt-oss-120b'.", model_to_use)
                    model_to_use = "openai/gpt-oss-120b"
                    continue
                if ("rate_limit" in err_str or "429" in err_str or "too many requests" in err_str) and backoff_step == 0:
                    logger.warning("Groq 429 rate limit; backing off 1.5s before single retry...")
                    await asyncio.sleep(1.5)
                    continue
                raise
        raise RuntimeError("Groq extraction invocation exhausted retries.")

    async def extract_with_telemetry(
        self, document_text: str, max_reflection_retries: int = 1
    ) -> Tuple[InvoiceExtractionSchema, int, float, bool, int, int]:
        """
        Token-optimal extraction pipeline:
        1. Compresses document text to eliminate boilerplate tokens.
        2. Executes a SINGLE Groq pass using InvoiceExtractionSchema (non-throwing, max_tokens=1500).
        3. Audits line-item & ledger math locally in Python (0 tokens).
        4. Skips retries for non-financial documents (no line items / all zero totals).
        5. Runs at most 1 targeted reflection retry ONLY if real financial numbers fail math audit.

        Returns:
            (extraction, retries_used, latency_ms, validation_passed, prompt_tokens, completion_tokens)
        """
        start_time = time.perf_counter()
        client = self._get_client()

        if client is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="GROQ_API_KEY is not configured in environment.",
            )

        optimized_text = compress_and_clean_document_text(document_text, max_chars=6000)

        base_messages = [
            {
                "role": "system",
                "content": (
                    "Extract financial invoice fields strictly from the provided text as JSON. "
                    "Never invent data: if the document is not an invoice, keep defaults (N/A, 0, []). "
                    "For each line item use keys: description, quantity, unit_price, total. "
                    "Ensure quantity*unit_price=total, sum(line_items)=subtotal, subtotal+tax-discount=grand_total."
                ),
            },
            {
                "role": "user",
                "content": optimized_text,
            },
        ]

        total_prompt_tokens = 0
        total_completion_tokens = 0
        retries_used = 0
        model_to_use = settings.GROQ_EXTRACTION_MODEL

        # Pass 1: Single non-throwing structured extraction call
        extraction, p_tok, c_tok, model_to_use = await self._invoke_groq(client, model_to_use, base_messages)
        total_prompt_tokens += p_tok
        total_completion_tokens += c_tok

        # Non-financial document: do not waste extra API calls retrying
        if not extraction.has_financial_data():
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            logger.info(
                "No financial figures detected (non-invoice); skipping retries (%.1f ms, %d in / %d out tokens).",
                elapsed_ms,
                total_prompt_tokens,
                total_completion_tokens,
            )
            return extraction, 0, elapsed_ms, False, total_prompt_tokens, total_completion_tokens

        # Zero-token local Python math audit
        is_valid, error_msg = extraction.check_arithmetic_consistency()

        # Conditional Pass 2: Only if real financial numbers genuinely failed arithmetic audit
        if not is_valid and error_msg and max_reflection_retries > 0:
            retries_used = 1
            logger.warning("Arithmetic audit failed on Pass 1 (%s); running single targeted reflection...", error_msg)
            minified_prev = minify_json_string(extraction.model_dump_json())
            reflection_messages = list(base_messages) + [
                {"role": "assistant", "content": minified_prev},
                {
                    "role": "user",
                    "content": f"Fix math error: {error_msg}. Return corrected JSON strictly matching the source text.",
                },
            ]
            try:
                corrected, rp_tok, rc_tok, _ = await self._invoke_groq(client, model_to_use, reflection_messages)
                total_prompt_tokens += rp_tok
                total_completion_tokens += rc_tok
                extraction = corrected
                is_valid, _ = extraction.check_arithmetic_consistency()
            except Exception as reflect_err:
                logger.warning("Reflection retry failed; retaining Pass 1 extraction: %s", reflect_err)

        elapsed_ms = (time.perf_counter() - start_time) * 1000.0
        logger.info(
            "Extraction complete (valid=%s, retries=%d, %.1f ms, %d in / %d out tokens).",
            is_valid,
            retries_used,
            elapsed_ms,
            total_prompt_tokens,
            total_completion_tokens,
        )
        return extraction, retries_used, elapsed_ms, is_valid, total_prompt_tokens, total_completion_tokens

    async def extract_structured_data(
        self, document_text: str, max_retries: int = 1
    ) -> Tuple[InvoiceExtractionSchema, int, float, bool]:
        """Backward-compatible wrapper returning (extraction, retries_used, latency_ms, validation_passed)."""
        extraction, retries_used, elapsed_ms, is_valid, _, _ = await self.extract_with_telemetry(
            document_text, max_reflection_retries=max_retries
        )
        return extraction, retries_used, elapsed_ms, is_valid


extractor_service = ExtractorService()
