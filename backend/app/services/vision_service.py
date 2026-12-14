import asyncio
import base64
import io
import logging
from typing import Tuple
import httpx
from fastapi import HTTPException, status

from app.core.config import settings

logger = logging.getLogger("docuvault.vision")

_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

_TRANSCRIPTION_PROMPT = (
    "Transcribe ALL visible printed and handwritten text from this document image verbatim. "
    "Preserve line items, quantities, unit prices, line totals, subtotals, taxes, discounts, "
    "grand totals, dates, vendor/customer names, and invoice numbers accurately. "
    "Output plain text only without markdown code fences or commentary."
)


def _normalize_image_in_memory(image_bytes: bytes, mime_type: str, max_dim: int = 2048) -> Tuple[bytes, str]:
    """
    Normalizes phone camera photos strictly in RAM (auto-rotates EXIF orientation and
    downscales oversized images > 2048px to keep latency and payload size low).
    Falls back cleanly to raw bytes if Pillow is unavailable.
    """
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(image_bytes)) as img:
            transposed = ImageOps.exif_transpose(img)
            needs_resize = max(transposed.width, transposed.height) > max_dim
            if needs_resize:
                transposed.thumbnail((max_dim, max_dim))
            if needs_resize or transposed is not img:
                out = io.BytesIO()
                if transposed.mode not in ("RGB", "L"):
                    transposed = transposed.convert("RGB")
                transposed.save(out, format="JPEG", quality=88, optimize=True)
                return out.getvalue(), "image/jpeg"
    except Exception:
        pass
    return image_bytes, mime_type


class VisionService:
    """
    Zero-Disk Multimodal Vision OCR Service (Google AI Studio Free Tier).
    Used ONLY for uploaded images (.png/.jpg/.webp) and scanned/handwritten PDFs with no
    embedded text layer (0 Gemini tokens spent on standard digital PDFs).
    """

    async def transcribe_image(
        self,
        image_bytes: bytes,
        mime_type: str = "image/png",
    ) -> Tuple[str, int, int]:
        """
        Transcribes printed or handwritten text from raw in-memory image bytes via Gemini Vision.

        Returns:
            Tuple of (transcribed_text, prompt_tokens, completion_tokens)
        """
        if not settings.GEMINI_API_KEY:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="GEMINI_API_KEY is not configured for handwritten/image OCR.",
            )

        norm_bytes, norm_mime = await asyncio.to_thread(_normalize_image_in_memory, image_bytes, mime_type)
        b64_payload = base64.b64encode(norm_bytes).decode("ascii")
        url = f"{_GEMINI_API_BASE}/{settings.GEMINI_VISION_MODEL}:generateContent"

        request_body = {
            "contents": [
                {
                    "parts": [
                        {"text": _TRANSCRIPTION_PROMPT},
                        {"inline_data": {"mime_type": norm_mime, "data": b64_payload}},
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 2048,
            },
        }

        response = None
        for attempt in range(2):
            try:
                async with httpx.AsyncClient(timeout=45.0) as client:
                    response = await client.post(
                        url,
                        params={"key": settings.GEMINI_API_KEY},
                        json=request_body,
                    )
                if response.status_code in (429, 503) and attempt == 0:
                    logger.warning("Gemini Vision transient HTTP %d; retrying in 2s...", response.status_code)
                    await asyncio.sleep(2.0)
                    continue
                break
            except (httpx.ReadTimeout, httpx.ConnectTimeout) as timeout_err:
                if attempt == 0:
                    logger.warning("Gemini Vision timeout (%s); retrying once...", timeout_err)
                    await asyncio.sleep(1.5)
                    continue
                raise HTTPException(
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    detail="Gemini Vision OCR timed out while reading the image.",
                )

        if response is None or response.status_code != 200:
            code = response.status_code if response is not None else 502
            body = response.text[:300] if response is not None else "no response"
            logger.error("Gemini Vision API error (HTTP %d): %s", code, body)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Gemini Vision OCR failed (HTTP {code}).",
            )

        data = response.json()
        candidates = data.get("candidates") or []
        text_parts = []
        if candidates:
            parts = candidates[0].get("content", {}).get("parts", [])
            for part in parts:
                if "text" in part and part["text"]:
                    text_parts.append(part["text"].strip())

        transcribed = "\n".join(text_parts).strip()
        usage = data.get("usageMetadata") or {}
        prompt_tokens = int(usage.get("promptTokenCount", 0) or 0)
        completion_tokens = int(usage.get("candidatesTokenCount", 0) or 0)

        logger.info(
            "Gemini Vision (%s) transcribed %d chars (%d in / %d out tokens).",
            settings.GEMINI_VISION_MODEL,
            len(transcribed),
            prompt_tokens,
            completion_tokens,
        )
        return transcribed, prompt_tokens, completion_tokens


vision_service = VisionService()
