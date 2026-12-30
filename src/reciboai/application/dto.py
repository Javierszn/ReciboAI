from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from reciboai.domain.receipts import (
    Amount,
    Category,
    Currency,
    DocumentKind,
    ExtractionMode,
    Folio,
    Merchant,
    Notes,
    Receipt,
    ReceiptData,
    ReceiptSource,
    ReceiptStatus,
    TaxId,
)


class ReceiptPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ReceiptStatus | None = None
    document_kind: DocumentKind | None = None
    merchant_or_bank: Merchant | None = None
    receipt_date: date | None = None
    total_amount: Amount | None = None
    currency: Currency | None = None
    tax_id_or_rfc: TaxId | None = None
    reference_or_folio: Folio | None = None
    category: Category | None = None
    notes: Notes | None = None

    @model_validator(mode="after")
    def validate_patch(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Indica al menos un campo para actualizar.")
        for field in self.model_fields_set & {"status", "document_kind", "category"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} no admite null.")
        return self


class ReceiptResponse(ReceiptData):
    id: UUID
    status: ReceiptStatus
    extraction_mode: ExtractionMode
    source: ReceiptSource
    file_name: str
    media_type: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_receipt(cls, receipt: Receipt) -> Self:
        return cls(
            **receipt.data.model_dump(),
            id=receipt.id,
            status=receipt.status,
            extraction_mode=receipt.mode,
            source=receipt.source,
            file_name=receipt.file_name,
            media_type=receipt.media_type,
            created_at=receipt.created_at,
            updated_at=receipt.updated_at,
        )


class ReceiptPage(BaseModel):
    items: list[ReceiptResponse]
    total: int
    limit: int
    offset: int


class CategoryTotal(BaseModel):
    category: Category
    currency: Currency
    total: Decimal


@dataclass(frozen=True, slots=True)
class ReceiptFilters:
    q: str = ""
    from_date: date | None = None
    to_date: date | None = None
    category: Category | None = None
    status: ReceiptStatus | None = None


class ReceiptSummary(BaseModel):
    total_confirmed_mxn: Decimal
    confirmed_count: int
    pending_count: int
    blocked_duplicates: int
    categories: list[CategoryTotal]


class FiscalPreview(BaseModel):
    issuer: str
    rfc: str
    issued_at: str
    total: Decimal
    currency: str
    uuid: str
    fiscal_version: str
    document_type: str | None


class ReceiptPreview(BaseModel):
    media_type: str
    page_count: int | None = None
    fiscal: FiscalPreview | None = None


class IntegrationStatus(BaseModel):
    extraction_mode: ExtractionMode
    min_confidence: float
    telegram_active: bool
    webhook_active: bool
