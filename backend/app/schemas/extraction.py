from typing import List, Optional, Tuple
from pydantic import AliasChoices, BaseModel, Field, model_validator


class LineItemSchema(BaseModel):
    description: str = Field(..., description="Item or service")
    quantity: float = Field(..., description="Qty")
    unit_price: float = Field(..., description="Unit price")
    total: float = Field(
        ...,
        validation_alias=AliasChoices("total", "line_total", "amount"),
        description="Line total (use key 'total')",
    )


class StrictLineItemSchema(LineItemSchema):
    @model_validator(mode="after")
    def validate_line_total(self) -> "StrictLineItemSchema":
        if self.quantity > 0 and self.unit_price > 0:
            expected_total = round(self.quantity * self.unit_price, 2)
            actual_total = round(self.total, 2)
            if abs(expected_total - actual_total) > 0.05:
                raise ValueError(
                    f"Line item '{self.description}' arithmetic mismatch: "
                    f"{self.quantity} * {self.unit_price:.2f} = {expected_total:.2f}, "
                    f"got {actual_total:.2f}"
                )
        return self


class InvoiceExtractionSchema(BaseModel):
    invoice_number: str = Field(default="N/A", description="Invoice/doc ID")
    invoice_date: str = Field(default="", description="YYYY-MM-DD")
    due_date: Optional[str] = Field(default=None, description="Due date")
    vendor_name: str = Field(default="N/A", description="Vendor")
    vendor_address: Optional[str] = Field(default=None, description="Vendor address")
    customer_name: str = Field(default="N/A", description="Customer")
    customer_address: Optional[str] = Field(default=None, description="Customer address")
    line_items: List[LineItemSchema] = Field(default_factory=list, description="Line items")
    subtotal: float = Field(default=0.0, description="Subtotal")
    tax_amount: float = Field(default=0.0, description="Tax")
    discount_amount: float = Field(default=0.0, description="Discount")
    grand_total: float = Field(default=0.0, description="Grand total")
    currency: str = Field(default="USD", description="ISO currency")

    def has_financial_data(self) -> bool:
        """Returns True if any line items or non-zero monetary figures were extracted."""
        return bool(self.line_items) or any(
            abs(val) > 0.0 for val in (self.subtotal, self.tax_amount, self.discount_amount, self.grand_total)
        )

    def check_arithmetic_consistency(self) -> Tuple[bool, Optional[str]]:
        """Audits line-item and ledger math in Python without raising exceptions."""
        for item in self.line_items:
            if item.quantity > 0 and item.unit_price > 0:
                expected_line = round(item.quantity * item.unit_price, 2)
                actual_line = round(item.total, 2)
                if abs(expected_line - actual_line) > 0.05:
                    return False, (
                        f"Line Item Arithmetic Mismatch ('{item.description}'): "
                        f"{item.quantity} * ${item.unit_price:.2f} = ${expected_line:.2f} != ${actual_line:.2f}"
                    )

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
    line_items: List[StrictLineItemSchema] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_totals_math(self) -> "StrictInvoiceExtractionSchema":
        is_valid, error_msg = self.check_arithmetic_consistency()
        if not is_valid and error_msg:
            raise ValueError(error_msg)
        return self
