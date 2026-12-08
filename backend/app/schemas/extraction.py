from typing import List, Optional, Tuple
from pydantic import BaseModel, Field, model_validator


class LineItemSchema(BaseModel):
    """Represents a single purchased item or billed service in a document."""

    description: str = Field(default="Item", description="Description of the goods or services provided")
    quantity: float = Field(default=1.0, description="Quantity or hours billed")
    unit_price: float = Field(default=0.0, description="Unit price or rate per item")
    total: float = Field(default=0.0, description="Total line item cost before tax")


class StrictLineItemSchema(LineItemSchema):
    """Enforces quantity * unit_price == total for standard invoices."""

    @model_validator(mode="after")
    def validate_line_total(self) -> "StrictLineItemSchema":
        if self.quantity > 0 and self.unit_price > 0:
            expected_total = round(self.quantity * self.unit_price, 2)
            actual_total = round(self.total, 2)
            # 5 cent tolerance for rounding variances
            if abs(expected_total - actual_total) > 0.05:
                raise ValueError(
                    f"Line item '{self.description}' arithmetic mismatch: "
                    f"quantity ({self.quantity}) * unit_price ({self.unit_price:.2f}) = {expected_total:.2f}, "
                    f"but extracted total is {actual_total:.2f}. Discrepancy: {abs(expected_total - actual_total):.2f}"
                )
        return self


class InvoiceExtractionSchema(BaseModel):
    """
    Enterprise Structured Document Schema (Track A).
    Represents typed relational extraction fields with non-throwing arithmetic audit support.
    """

    invoice_number: str = Field(default="N/A", description="Unique invoice, statement, or contract identifier")
    invoice_date: str = Field(default="", description="Date of invoice issuance (YYYY-MM-DD or as stated)")
    due_date: Optional[str] = Field(default=None, description="Due date for payment if stated")
    vendor_name: str = Field(default="N/A", description="Name of the billing company, vendor, or supplier")
    vendor_address: Optional[str] = Field(default=None, description="Vendor street or mailing address")
    customer_name: str = Field(default="N/A", description="Name of the billed customer or receiving organization")
    customer_address: Optional[str] = Field(default=None, description="Customer street or mailing address")

    line_items: List[LineItemSchema] = Field(
        default_factory=list, description="List of individual line items extracted from the document"
    )

    subtotal: float = Field(default=0.0, description="Subtotal amount before taxes, fees, and discounts")
    tax_amount: float = Field(default=0.0, description="Total sales tax, VAT, or duties applied")
    discount_amount: float = Field(default=0.0, description="Total discount subtracted, if applicable")
    grand_total: float = Field(default=0.0, description="Final payable invoice balance or grand total")
    currency: str = Field(default="USD", description="Currency ISO code or symbol (e.g. USD, EUR, $)")

    def check_arithmetic_consistency(self) -> Tuple[bool, Optional[str]]:
        """Audits mathematical consistency without throwing exceptions."""
        if self.line_items:
            calculated_subtotal = round(sum(item.total for item in self.line_items), 2)
            actual_subtotal = round(self.subtotal, 2)
            if abs(calculated_subtotal - actual_subtotal) > 0.15:
                return False, (
                    f"Subtotal Arithmetic Mismatch: sum of line items "
                    f"(${calculated_subtotal:.2f}) != subtotal (${actual_subtotal:.2f})"
                )

        expected_grand_total = round(self.subtotal + self.tax_amount - self.discount_amount, 2)
        actual_grand_total = round(self.grand_total, 2)
        if abs(expected_grand_total - actual_grand_total) > 0.15:
            return False, (
                f"Grand Total Arithmetic Mismatch: Subtotal (${self.subtotal:.2f}) + "
                f"Tax (${self.tax_amount:.2f}) - Discount (${self.discount_amount:.2f}) = "
                f"${expected_grand_total:.2f} != Grand Total (${actual_grand_total:.2f})"
            )

        return True, None


class StrictInvoiceExtractionSchema(InvoiceExtractionSchema):
    """Strict schema that enforces mathematical self-healing reflection loops."""

    line_items: List[StrictLineItemSchema] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_totals_math(self) -> "StrictInvoiceExtractionSchema":
        is_valid, error_msg = self.check_arithmetic_consistency()
        if not is_valid and error_msg:
            raise ValueError(error_msg)
        return self
