import asyncio
import fitz  # PyMuPDF
from app.schemas.extraction import (
    InvoiceExtractionSchema,
    LineItemSchema,
    StrictInvoiceExtractionSchema,
    StrictLineItemSchema,
)
from app.services.chunking_service import chunking_service
from app.services.pdf_service import pdf_service


def test_pydantic_arithmetic_validation_pass():
    """Verifies that balanced line items, discounts, and subtotals pass strict Pydantic validation."""
    valid_invoice = StrictInvoiceExtractionSchema(
        invoice_number="INV-2026-001",
        invoice_date="2026-10-25",
        vendor_name="Acme Corp",
        customer_name="Globex Inc",
        line_items=[
            StrictLineItemSchema(description="Cloud Servers", quantity=2.0, unit_price=50.0, total=100.0),
            StrictLineItemSchema(description="Database Storage", quantity=1.0, unit_price=150.0, total=150.0),
        ],
        subtotal=250.0,
        tax_amount=25.0,
        discount_amount=10.0,
        grand_total=265.0,
    )
    assert valid_invoice.subtotal == 250.0
    assert valid_invoice.grand_total == 265.0
    is_valid, err = valid_invoice.check_arithmetic_consistency()
    assert is_valid is True
    assert err is None


def test_pydantic_arithmetic_validation_fail_triggers_reflection():
    """Verifies that an arithmetic discrepancy raises ValueError for the self-healing reflection loop."""
    try:
        StrictInvoiceExtractionSchema(
            invoice_number="INV-BAD-MATH",
            invoice_date="2026-10-25",
            vendor_name="Buggy Vendor",
            customer_name="Client",
            line_items=[
                StrictLineItemSchema(description="Item 1", quantity=1.0, unit_price=100.0, total=100.0),
                StrictLineItemSchema(description="Item 2", quantity=1.0, unit_price=150.0, total=150.0),
            ],
            subtotal=300.0,  # Wrong: 100 + 150 = 250
            tax_amount=0.0,
            discount_amount=0.0,
            grand_total=300.0,
        )
        assert False, "Should have raised ValueError on subtotal mismatch!"
    except ValueError as e:
        assert "Subtotal Arithmetic Mismatch" in str(e)


def test_resilient_schema_flags_without_crashing():
    """Verifies resilient fallback schema flags non-standard math without raising exceptions."""
    non_standard = InvoiceExtractionSchema(
        invoice_number="NON-INV",
        vendor_name="Vendor",
        line_items=[LineItemSchema(description="Fee", quantity=1.0, unit_price=100.0, total=100.0)],
        subtotal=150.0,
        grand_total=150.0,
    )
    is_valid, err = non_standard.check_arithmetic_consistency()
    assert is_valid is False
    assert err is not None


def test_in_memory_pdf_and_chunking():
    """Verifies end-to-end in-memory PDF creation and chunking without disk I/O."""
    async def _run_async_test():
        doc = fitz.open()
        page1 = doc.new_page()
        page1.insert_text((50, 72), "DocuVault AI Invoice Test Document. Page 1 content with enterprise terms.")
        page2 = doc.new_page()
        page2.insert_text((50, 72), "Page 2 content: Line items summary and payment terms for Hybrid RAG retrieval.")

        pdf_bytes = doc.tobytes()
        doc.close()

        full_text, pages_data, page_count, content_hash = await pdf_service.extract_pdf_in_memory(pdf_bytes)
        assert page_count == 2
        assert "DocuVault AI Invoice" in full_text
        assert len(content_hash) == 64

        chunks = await chunking_service.split_document_pages(pages_data)
        assert len(chunks) >= 2
        assert chunks[0]["page_number"] == 1
        assert chunks[1]["page_number"] == 2

    asyncio.run(_run_async_test())


if __name__ == "__main__":
    test_pydantic_arithmetic_validation_pass()
    test_pydantic_arithmetic_validation_fail_triggers_reflection()
    test_resilient_schema_flags_without_crashing()
    test_in_memory_pdf_and_chunking()
    print("--- All Unit Tests Passed Successfully ---")
