import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class DocumentKind(StrEnum):
    PURCHASE_TICKET = "PurchaseTicket"
    SPEI_TRANSFER = "SpeiTransfer"
    INVOICE_PDF = "InvoicePdf"
    INVOICE_XML = "InvoiceXml"
    OTHER = "Other"


class ReceiptStatus(StrEnum):
    PENDING_CONFIRMATION = "PendingConfirmation"
    NEEDS_REVIEW = "NeedsReview"
    CONFIRMED = "Confirmed"
    DISCARDED = "Discarded"


class Category(StrEnum):
    ALIMENTOS = "Alimentos"
    TRANSPORTE = "Transporte"
    SERVICIOS = "Servicios"
    PAPELERIA = "Papeleria"
    MANTENIMIENTO = "Mantenimiento"
    RENTA = "Renta"
    OTRO = "Otro"

    @property
    def label(self) -> str:
        return "Papelería" if self is Category.PAPELERIA else self.value


class ExtractionMode(StrEnum):
    GEMINI = "Gemini"
    LOCAL = "Extractor local"
    DEMO = "Modo Demo"
    CFDI = "CFDI XML"


class ReceiptSource(StrEnum):
    WEB = "Web"
    TELEGRAM = "Telegram"


type Merchant = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=254)
]
type Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
type TaxId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
type Folio = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
type Notes = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
type Amount = Annotated[Decimal, Field(ge=0, max_digits=24, decimal_places=6, allow_inf_nan=False)]
type Confidence = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class ReceiptData(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    document_kind: DocumentKind
    merchant_or_bank: Merchant | None
    receipt_date: date | None
    total_amount: Amount | None
    currency: Currency | None
    tax_id_or_rfc: TaxId | None
    reference_or_folio: Folio | None
    category: Category
    confidence: Confidence
    notes: Notes | None

    def missing_confirmation_fields(self) -> tuple[str, ...]:
        missing = [
            name
            for name in ("receipt_date", "total_amount", "currency")
            if getattr(self, name) is None
        ]
        if self.document_kind is DocumentKind.SPEI_TRANSFER and spei_key(self) is None:
            missing.append("reference_or_folio")
        return tuple(missing)


@dataclass(frozen=True, slots=True)
class Receipt:
    id: UUID
    data: ReceiptData
    status: ReceiptStatus
    mode: ExtractionMode
    source: ReceiptSource
    file_name: str
    media_type: str
    sha256: str
    created_at: datetime
    updated_at: datetime


def file_digest(content: bytes) -> str:
    return sha256(content).hexdigest()


def spei_key(data: ReceiptData) -> str | None:
    if data.document_kind is not DocumentKind.SPEI_TRANSFER or data.reference_or_folio is None:
        return None
    normalized = unicodedata.normalize("NFKC", data.reference_or_folio).casefold()
    key = "".join(
        char for char in normalized if not char.isspace() and unicodedata.category(char) != "Pd"
    )
    return key or None
