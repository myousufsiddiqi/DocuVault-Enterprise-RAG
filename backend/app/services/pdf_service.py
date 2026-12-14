import asyncio
import hashlib
from typing import Any, Dict, List, Tuple
import pymupdf


class PDFService:
    """
    In-memory PDF Ingestion Service.
    Enforces the zero-disk-I/O guardrail: uploaded bytes stream directly into PyMuPDF.
    CPU-bound parsing operations are offloaded to an asynchronous threadpool.
    """

    @staticmethod
    def _parse_bytes_sync(file_bytes: bytes) -> Tuple[str, List[Dict[str, Any]], int, str]:
        """
        Synchronous worker method executed inside asyncio.to_thread.
        Extracts raw text, per-page content, and computes SHA-256 content hash.
        """
        doc = pymupdf.open(stream=file_bytes, filetype="pdf")
        total_pages = doc.page_count
        pages_data: List[Dict[str, Any]] = []
        full_text_parts: List[str] = []

        for page_idx in range(total_pages):
            page = doc.load_page(page_idx)
            # Extract layout blocks to preserve genuine paragraph boundaries (\n\n)
            # instead of collapsing an entire page into one flat stream.
            raw_blocks = page.get_text("blocks")
            text_blocks = [
                b for b in raw_blocks if len(b) >= 7 and b[6] == 0 and str(b[4]).strip()
            ]
            text_blocks.sort(key=lambda b: (round(float(b[1]), 1), round(float(b[0]), 1)))
            paragraphs = [" ".join(str(b[4]).split()) for b in text_blocks]
            page_text = "\n\n".join(p for p in paragraphs if p)
            if not page_text:
                page_text = page.get_text("text").strip()
            pages_data.append({
                "page_number": page_idx + 1,
                "text": page_text,
                "char_count": len(page_text),
            })
            if page_text:
                full_text_parts.append(page_text)

        doc.close()

        full_text = "\n\n".join(full_text_parts)
        content_hash = hashlib.sha256(file_bytes).hexdigest()

        return full_text, pages_data, total_pages, content_hash

    async def extract_pdf_in_memory(
        self, file_bytes: bytes
    ) -> Tuple[str, List[Dict[str, Any]], int, str]:
        """
        Asynchronously parses an in-memory PDF without blocking the event loop.

        Returns:
            Tuple of:
            - full_text (str): All concatenated text.
            - pages_data (List[dict]): Page-by-page text and metadata.
            - page_count (int): Total number of pages.
            - content_hash (str): SHA-256 fingerprint for deduplication.
        """
        return await asyncio.to_thread(self._parse_bytes_sync, file_bytes)

    @staticmethod
    def _render_pages_png_sync(
        file_bytes: bytes, max_pages: int = 5, dpi: int = 150
    ) -> List[Tuple[int, bytes]]:
        """Renders PDF pages directly to in-memory PNG bytes for scanned/handwritten Vision OCR."""
        doc = pymupdf.open(stream=file_bytes, filetype="pdf")
        rendered: List[Tuple[int, bytes]] = []
        limit = min(doc.page_count, max_pages)
        for page_idx in range(limit):
            page = doc.load_page(page_idx)
            pix = page.get_pixmap(dpi=dpi)
            rendered.append((page_idx + 1, pix.tobytes("png")))
        doc.close()
        return rendered

    async def render_pdf_pages_as_png_in_memory(
        self, file_bytes: bytes, max_pages: int = 5, dpi: int = 150
    ) -> List[Tuple[int, bytes]]:
        """Asynchronously renders scanned PDF pages to PNG bytes strictly in RAM."""
        return await asyncio.to_thread(self._render_pages_png_sync, file_bytes, max_pages, dpi)


pdf_service = PDFService()
